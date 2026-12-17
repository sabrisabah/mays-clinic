import logging
import time
from datetime import datetime, timedelta

from django.core import signing
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.middleware.csrf import CsrfViewMiddleware, get_token
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from rest_framework import status
from rest_framework.exceptions import PermissionDenied, ValidationError, NotFound
from rest_framework.parsers import FormParser, MultiPartParser, JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from clinic import serializers as clinic_sz
from clinic import visits
from clinic.models import Assessment, ClinicVisit, Patient, User
from clinic.permissions import IsClinicStaff, IsDoctor
from clinic.credentials import send_new_patient_credentials
from clinic.utils import generate_patient_password, next_file_number

from . import serializers as sz
from .models import (BookingRequest, BookingRequestEvent, BookingSettings, BookingSettingsChangeLog,
                     StaffNotification)
from .services import (GOVERNORATES, ProofError, appointment_window, baghdad_today, clinic_datetime,
                       hash_ip, phone_match_key, sanitize_proof_image)

log = logging.getLogger(__name__)  # never log patient data or images

FORM_TOKEN_SALT = "booking-form-token"
MIN_FILL_SECONDS = 3
SUBMITS_PER_HOUR_PER_IP = 6
ATTEMPTS_PER_HOUR_PER_IP = 30


def _enforce_csrf(request):
    """DRF APIViews are csrf_exempt; the public form is anonymous (no
    session auth), so CSRF is enforced explicitly here."""
    def _dummy(req):
        return None
    check = CsrfViewMiddleware(_dummy)
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        raise PermissionDenied("انتهت صلاحية الصفحة، أعد تحميلها ثم حاول مرة أخرى")


def _rate_limit(key, limit, window=3600):
    full = f"booking-rl:{key}"
    added = cache.add(full, 1, window)
    if added:
        return
    try:
        n = cache.incr(full)
    except ValueError:
        cache.set(full, 1, window)
        return
    if n > limit:
        raise ValidationError({"detail": "عدد كبير من المحاولات. الرجاء المحاولة بعد قليل."})


def _event(req, action, detail="", actor=None):
    BookingRequestEvent.objects.create(request=req, action=action, detail=detail[:500], actor=actor)


def _fmt_iqd(n):
    return f"{n:,}".replace(",", "٬")


def _notify_staff(req_id):
    req = BookingRequest.objects.get(id=req_id)
    pay = ""
    if req.is_online:
        pay = " — " + ("بانتظار التحقق من الدفع" if req.payment_status == BookingRequest.PAY_PROOF_UPLOADED
                       else "بانتظار الدفع")
    msg = (f"طلب حجز جديد من {req.full_name} — {req.get_visit_type_display()} — "
           f"التاريخ المطلوب {req.requested_date:%Y-%m-%d}{pay}")
    recipients = User.objects.filter(is_active=True, role__in=["secretary", "doctor"])
    for u in recipients:
        try:
            with transaction.atomic():
                StaffNotification.objects.get_or_create(
                    recipient=u, kind=StaffNotification.KIND_NEW_BOOKING, booking_request=req,
                    defaults={"message": msg[:300]},
                )
        except IntegrityError:
            pass


# ======================= PUBLIC =======================

class PublicBookingConfigView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request):
        s = BookingSettings.load()
        get_token(request)  # sets the csrftoken cookie
        today = baghdad_today()
        resp = Response({
            "online_fee_iqd": s.online_fee_iqd,
            "online_fee_display": _fmt_iqd(s.online_fee_iqd),
            "card_number": s.card_number,
            "governorates": GOVERNORATES,
            "today": today.isoformat(),
            "max_date": (today + timedelta(days=sz.MAX_DAYS_AHEAD)).isoformat(),
            "form_token": signing.dumps(int(time.time()), salt=FORM_TOKEN_SALT),
        })
        add_never_cache_headers(resp)
        return resp


class PublicBookingSubmitView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def post(self, request):
        _enforce_csrf(request)
        ip_hash = hash_ip(request)
        _rate_limit(f"attempt:{ip_hash}", ATTEMPTS_PER_HOUR_PER_IP)

        ser = sz.BookingSubmitSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data

        if data.get("website"):  # honeypot filled → bot
            raise ValidationError({"detail": "تعذر إرسال الطلب"})
        try:
            started = signing.loads(data["form_token"], salt=FORM_TOKEN_SALT, max_age=86400)
        except signing.BadSignature:
            raise ValidationError({"detail": "انتهت صلاحية الصفحة، أعد تحميلها ثم حاول مرة أخرى"})
        if time.time() - started < MIN_FILL_SECONDS:
            raise ValidationError({"detail": "تعذر إرسال الطلب، حاول مرة أخرى"})

        # Idempotent retry: same key → same request, never a duplicate.
        existing = BookingRequest.objects.filter(idempotency_key=data["idempotency_key"]).first()
        if existing:
            if existing.phone != data["phone"]:
                raise ValidationError({"detail": "تعذر إرسال الطلب، أعد تحميل الصفحة"})
            return Response(self._result(existing), status=status.HTTP_200_OK)

        proof_file = request.FILES.get("payment_proof")
        clean_proof = None
        if proof_file is not None:
            if data["visit_type"] != BookingRequest.VISIT_ONLINE:
                proof_file = None  # clinic visits never carry a proof
            else:
                try:
                    clean_proof, _ext = sanitize_proof_image(proof_file)
                except ProofError as e:
                    raise ValidationError({"payment_proof": [str(e)]})

        _rate_limit(f"submit:{ip_hash}", SUBMITS_PER_HOUR_PER_IP)
        s = BookingSettings.load()
        online = data["visit_type"] == BookingRequest.VISIT_ONLINE
        now = timezone.now()
        try:
            with transaction.atomic():
                req = BookingRequest(
                    idempotency_key=data["idempotency_key"],
                    full_name=data["full_name"], age=data["age"], phone=data["phone"],
                    phone_raw=str(request.data.get("phone", ""))[:40],
                    governorate=data["governorate"], area=data["area"],
                    requested_date=data["requested_date"], visit_type=data["visit_type"],
                    notes=data.get("notes", ""), consent_given=True, consent_at=now,
                    payment_status=(BookingRequest.PAY_PROOF_UPLOADED if (online and clean_proof)
                                    else BookingRequest.PAY_AWAITING if online
                                    else BookingRequest.PAY_NOT_REQUIRED),
                    fee_iqd=s.online_fee_iqd if online else 0,
                    client_ip_hash=ip_hash,
                )
                req.created_at = now  # used by upload_to
                if clean_proof:
                    req.payment_proof.save(clean_proof.name, clean_proof, save=False)
                    req.payment_proof_uploaded_at = now
                req.save()
                _event(req, "created", "طلب جديد من صفحة الحجز" + (" مع إثبات دفع" if clean_proof else ""))
                transaction.on_commit(lambda rid=req.id: _notify_staff(rid))
        except IntegrityError:
            # Concurrent double-submit with the same key.
            existing = BookingRequest.objects.filter(idempotency_key=data["idempotency_key"]).first()
            if existing and existing.phone == data["phone"]:
                return Response(self._result(existing), status=status.HTTP_200_OK)
            raise
        return Response(self._result(req), status=status.HTTP_201_CREATED)

    @staticmethod
    def _result(req):
        return {
            "tracking_code": req.tracking_code,
            "visit_type": req.visit_type,
            "payment_status": req.payment_status,
            "payment_status_label": req.get_payment_status_display(),
            "fee_display": _fmt_iqd(req.fee_iqd) if req.fee_iqd else None,
        }


class PublicProofUploadView(APIView):
    """Lets an online patient attach the payment proof after submitting
    (tracking code + same phone). Never marks the payment as verified."""
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        _enforce_csrf(request)
        ip_hash = hash_ip(request)
        _rate_limit(f"attempt:{ip_hash}", ATTEMPTS_PER_HOUR_PER_IP)
        from .services import normalize_iraqi_phone
        code = str(request.data.get("tracking_code", "")).strip().upper()
        phone = normalize_iraqi_phone(request.data.get("phone", ""))
        f = request.FILES.get("payment_proof")
        if not f:
            raise ValidationError({"payment_proof": ["اختر صورة إثبات الدفع"]})
        req = BookingRequest.objects.filter(tracking_code=code, phone=phone or "-").first()
        if not req or not req.is_online or req.status == BookingRequest.STATUS_CANCELLED:
            raise ValidationError({"detail": "لم يتم العثور على طلب أونلاين بهذه البيانات"})
        if req.payment_status == BookingRequest.PAY_VERIFIED:
            raise ValidationError({"detail": "تم التحقق من الدفع لهذا الطلب مسبقاً"})
        try:
            clean, _ = sanitize_proof_image(f)
        except ProofError as e:
            raise ValidationError({"payment_proof": [str(e)]})
        with transaction.atomic():
            old = req.payment_proof.name if req.payment_proof else None
            req.created_at = req.created_at or timezone.now()
            req.payment_proof.save(clean.name, clean, save=False)
            req.payment_proof_uploaded_at = timezone.now()
            req.payment_status = BookingRequest.PAY_PROOF_UPLOADED
            req.save(update_fields=["payment_proof", "payment_proof_uploaded_at", "payment_status", "updated_at"])
            _event(req, "proof_uploaded", "رفع المريض إثبات دفع" + (" (استبدال إثبات سابق)" if old else ""))
        return Response(PublicBookingSubmitView._result(req))


# ======================= STAFF =======================

class _StaffView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = "no-store, private"
        return response

    @staticmethod
    def get_req(rid):
        try:
            return BookingRequest.objects.select_related("patient__user", "reviewed_by", "payment_verified_by",
                                                         "confirmed_by", "cancelled_by").get(id=rid)
        except (BookingRequest.DoesNotExist, ValueError):
            raise NotFound("الطلب غير موجود")


class StaffBookingListView(_StaffView):
    PAGE_SIZE = 20

    def get(self, request):
        qp = request.query_params
        qs = BookingRequest.objects.all()
        q = (qp.get("q") or "").strip()
        if q:
            key = phone_match_key(q)
            cond = Q(full_name__icontains=q) | Q(tracking_code__iexact=q.upper())
            if len(key) >= 4 and key.isdigit():
                cond |= Q(phone__contains=key)
            qs = qs.filter(cond)
        for field in ("status", "payment_status", "visit_type"):
            v = qp.get(field)
            if v:
                qs = qs.filter(**{f"{field}__in": [x for x in v.split(",") if x]})
        if qp.get("date_from"):
            qs = qs.filter(requested_date__gte=qp["date_from"])
        if qp.get("date_to"):
            qs = qs.filter(requested_date__lte=qp["date_to"])
        qs = qs.order_by("-created_at")

        try:
            page_no = max(1, int(qp.get("page", 1)))
        except ValueError:
            page_no = 1
        pager = Paginator(qs, self.PAGE_SIZE)
        page = pager.get_page(page_no)

        agg = BookingRequest.objects.aggregate(
            new=Count("id", filter=Q(status=BookingRequest.STATUS_PENDING)),
            confirmed=Count("id", filter=Q(status=BookingRequest.STATUS_CONFIRMED)),
            cancelled=Count("id", filter=Q(status=BookingRequest.STATUS_CANCELLED)),
            online_awaiting=Count("id", filter=Q(visit_type=BookingRequest.VISIT_ONLINE,
                                                  status=BookingRequest.STATUS_PENDING,
                                                  payment_status__in=[BookingRequest.PAY_AWAITING,
                                                                      BookingRequest.PAY_PROOF_UPLOADED])),
        )
        return Response({
            "stats": agg,
            "count": pager.count,
            "page": page.number,
            "num_pages": pager.num_pages,
            "results": sz.BookingListItemSerializer(page.object_list, many=True).data,
        })


class StaffBookingDetailView(_StaffView):
    def get(self, request, rid):
        req = self.get_req(rid)
        if not req.reviewed_by_id:
            req.reviewed_by = request.user
            req.reviewed_at = timezone.now()
            req.save(update_fields=["reviewed_by", "reviewed_at"])
            _event(req, "opened", "فُتح الطلب للمراجعة", request.user)
        # Opening the request marks its notification read for this user.
        StaffNotification.objects.filter(recipient=request.user, booking_request=req, is_read=False) \
            .update(is_read=True, read_at=timezone.now())
        data = sz.BookingDetailSerializer(req).data
        s = BookingSettings.load()
        data["appointment_minutes"] = s.appointment_minutes
        return Response(data)


class StaffBookingProofView(_StaffView):
    def get(self, request, rid):
        req = self.get_req(rid)
        if not req.payment_proof:
            raise NotFound("لا يوجد إثبات دفع")
        try:
            fh = req.payment_proof.open("rb")
        except FileNotFoundError:
            raise NotFound("ملف الإثبات غير موجود على الخادم")
        ext = req.payment_proof.name.rsplit(".", 1)[-1]
        ctype = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}.get(ext, "application/octet-stream")
        resp = FileResponse(fh, content_type=ctype)
        resp["Content-Disposition"] = f'inline; filename="proof-{req.tracking_code}.{ext}"'
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Cache-Control"] = "no-store, private"
        return resp


class StaffBookingCandidatesView(_StaffView):
    """Possible existing patient records (by phone and by name). The
    secretary picks one — nothing is merged automatically."""

    def get(self, request, rid):
        req = self.get_req(rid)
        q = (request.query_params.get("q") or "").strip()
        key = phone_match_key(req.phone)
        by_phone = Patient.objects.select_related("user").filter(user__phone__contains=key[-9:]) if key else Patient.objects.none()
        parts = [p for p in req.full_name.split() if len(p) > 1][:2]
        name_q = Q()
        for p in parts:
            name_q &= Q(user__full_name__icontains=p)
        by_name = Patient.objects.select_related("user").filter(name_q) if parts else Patient.objects.none()
        manual = Patient.objects.none()
        if q:
            mk = phone_match_key(q)
            cond = Q(user__full_name__icontains=q) | Q(file_number__icontains=q) | Q(national_id=q)
            if mk.isdigit() and len(mk) >= 6:
                cond |= Q(user__phone__contains=mk[-9:])
            manual = Patient.objects.select_related("user").filter(cond)

        seen, out = set(), []
        for reason, qs in (("رقم الهاتف", by_phone), ("الاسم", by_name), ("البحث", manual)):
            for p in qs[:15]:
                if p.id in seen:
                    for o in out:
                        if o["patient_id"] == p.id and reason not in o["match"]:
                            o["match"].append(reason)
                    continue
                seen.add(p.id)
                a = getattr(p, "assessment", None)
                out.append({
                    "patient_id": p.id, "full_name": p.user.full_name, "file_number": p.file_number,
                    "phone": p.user.phone, "age": p.age, "address": p.address, "match": [reason],
                    "appointment_booked": bool(a and a.appointment_booked),
                    "next_visit": a.visit_date if a and a.appointment_booked else None,
                })
        return Response(out)


class StaffBookingActionView(_StaffView):
    def post(self, request, rid):
        action = request.data.get("action")
        handler = getattr(self, f"do_{action}", None) if isinstance(action, str) else None
        if not handler:
            raise ValidationError({"detail": "إجراء غير معروف"})
        with transaction.atomic():
            req = self.get_req(rid)
            # Re-read inside the transaction: acts on current state only.
            req = BookingRequest.objects.select_for_update().get(id=req.id)
            result = handler(request, req)
        req.refresh_from_db()
        data = sz.BookingDetailSerializer(req).data
        if isinstance(result, dict):
            data.update(result)
        return Response(data)

    # --- editing ---
    def do_edit(self, request, req):
        self._not_cancelled(req)
        ser = sz.StaffEditSerializer(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        changed = []
        for k, v in ser.validated_data.items():
            if getattr(req, k) != v:
                changed.append(k)
                setattr(req, k, v)
        if changed:
            req.save()
            labels = {"full_name": "الاسم", "age": "العمر", "phone": "الهاتف", "governorate": "المحافظة",
                      "area": "المنطقة", "notes": "الملاحظات"}
            _event(req, "edited", "تعديل: " + "، ".join(labels.get(c, c) for c in changed), request.user)

    def do_verify_payment(self, request, req):
        self._not_cancelled(req)
        if not req.is_online:
            raise ValidationError({"detail": "الدفع غير مطلوب لزيارة العيادة"})
        if req.payment_status == BookingRequest.PAY_VERIFIED:
            return
        req.payment_status = BookingRequest.PAY_VERIFIED
        req.payment_verified_by = request.user
        req.payment_verified_at = timezone.now()
        req.save()
        _event(req, "payment_verified", f"تم التحقق من استلام الكشفية ({_fmt_iqd(req.fee_iqd)} د.ع)", request.user)

    def do_unverify_payment(self, request, req):
        self._not_cancelled(req)
        if req.status == BookingRequest.STATUS_CONFIRMED:
            raise ValidationError({"detail": "لا يمكن التراجع عن التحقق بعد تأكيد الموعد — ألغِ الموعد أولاً"})
        if req.payment_status != BookingRequest.PAY_VERIFIED:
            return
        req.payment_status = BookingRequest.PAY_PROOF_UPLOADED if req.payment_proof else BookingRequest.PAY_AWAITING
        req.payment_verified_by = None
        req.payment_verified_at = None
        req.save()
        _event(req, "payment_unverified", "تم التراجع عن تسجيل التحقق من الدفع", request.user)

    def do_note(self, request, req):
        text = str(request.data.get("text", "")).strip()[:500]
        if not text:
            raise ValidationError({"detail": "اكتب الملاحظة"})
        _event(req, "note", text, request.user)

    def do_whatsapp_opened(self, request, req):
        # Only records that the manual link was opened — NOT that a message was sent.
        _event(req, "whatsapp_link_opened", "فُتح رابط واتساب يدوياً (لا يعني أن الرسالة أُرسلت)", request.user)

    # --- patient linking ---
    def do_link_patient(self, request, req):
        self._not_cancelled(req)
        if req.status == BookingRequest.STATUS_CONFIRMED:
            raise ValidationError({"detail": "لا يمكن تغيير المريض بعد تأكيد الموعد"})
        try:
            patient = Patient.objects.select_related("user").get(id=int(request.data.get("patient_id")))
        except (Patient.DoesNotExist, TypeError, ValueError):
            raise ValidationError({"detail": "المريض غير موجود"})
        req.patient = patient
        req.save()
        _event(req, "patient_linked", f"رُبط بملف موجود: {patient.file_number} — {patient.user.full_name}", request.user)

    def do_unlink_patient(self, request, req):
        if req.status == BookingRequest.STATUS_CONFIRMED:
            raise ValidationError({"detail": "لا يمكن فك الربط بعد تأكيد الموعد"})
        if req.patient_id:
            req.patient = None
            req.save()
            _event(req, "patient_unlinked", "فُك ربط المريض", request.user)

    def do_create_patient(self, request, req):
        """Creates a patient from the reviewed request using the clinic's
        own registration rules (same serializer as the secretary's
        registration page)."""
        self._not_cancelled(req)
        if req.patient_id:
            raise ValidationError({"detail": "الطلب مرتبط بمريض مسبقاً"})
        payload = dict(request.data.get("patient") or {})
        payload.setdefault("age", req.age)
        payload.setdefault("visit_date", baghdad_today().isoformat())
        reg = clinic_sz.RegisterSerializer(data=payload)
        reg.is_valid(raise_exception=True)
        d = reg.validated_data
        full_name = " ".join(x for x in [d["name_first"], d["name_father"], d.get("name_grandfather", "")] if x).strip()
        # PIN is generated here and sent to the patient over WhatsApp, same
        # as the registration page — the secretary no longer types one.
        password = generate_patient_password()
        last_error = None
        for _ in range(5):
            try:
                with transaction.atomic():
                    user = User.objects.create_user(
                        email=f"patient-{d['phone']}@mays.local", password=password,
                        full_name=full_name, phone=d["phone"], role="patient",
                    )
                    patient = Patient.objects.create(
                        user=user, file_number=next_file_number(), national_id=d["national_id"],
                        name_first=d["name_first"], name_father=d["name_father"],
                        name_grandfather=d.get("name_grandfather", ""),
                        address=d.get("address", "") or f"{req.governorate} — {req.area}",
                        age=d["age"], gender=d["gender"], occupation=d.get("occupation", ""),
                    )
                    Assessment.objects.create(patient=patient, visit_date=clinic_datetime(d["visit_date"], d.get("visit_time") or datetime.min.time()))
                break
            except IntegrityError as exc:
                last_error = exc
        else:
            raise ValidationError({"detail": "تعذر إنشاء ملف المريض، حاول مرة أخرى"}) from last_error
        req.patient = patient
        req.save()
        _event(req, "patient_created", f"أُنشئ ملف مريض جديد: {patient.file_number}", request.user)
        return send_new_patient_credentials(request.user, patient, full_name, password)

    # --- confirm / cancel / reschedule ---
    def _book(self, request, req, *, rescheduling):
        ser = sz.ConfirmSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        if not req.patient_id:
            raise ValidationError({"detail": "اربطي الطلب بملف مريض موجود أو أنشئي ملفاً جديداً قبل التأكيد"})
        if req.is_online and req.payment_status != BookingRequest.PAY_VERIFIED:
            raise ValidationError({"detail": "لا يمكن تأكيد موعد الأونلاين قبل تسجيل التحقق من استلام الكشفية"})
        s = BookingSettings.load()
        start = clinic_datetime(d["date"], d["time"])
        lo, hi = appointment_window(start, s.appointment_minutes)
        conflicts = (Assessment.objects.select_related("patient__user")
                     .filter(appointment_booked=True, visit_date__gt=lo, visit_date__lt=hi)
                     .exclude(patient_id=req.patient_id))
        if conflicts.exists() and not d.get("allow_overlap"):
            names = "، ".join(f"{a.patient.user.full_name} ({timezone.localtime(a.visit_date):%H:%M})" for a in conflicts[:3])
            raise ValidationError({"conflict": True,
                                   "detail": f"يوجد تعارض مع موعد آخر خلال {s.appointment_minutes} دقيقة: {names}"})
        # A patient has one appointment record; another confirmed booking
        # request already holding it must not be silently overwritten.
        other = (BookingRequest.objects.filter(patient_id=req.patient_id, status=BookingRequest.STATUS_CONFIRMED)
                 .exclude(id=req.id).exclude(appointment_at__isnull=True))
        if other.filter(appointment_at__gte=timezone.now()).exists():
            raise ValidationError({"detail": "لهذا المريض موعد مؤكد آخر من طلب حجز سابق لم يحن بعد — راجعيه أولاً"})

        # One ClinicVisit per booked time (a reschedule keeps the old one as
        # history); the service also mirrors it into Assessment.
        visits.schedule_visit(req.patient, start, by=request.user, source=ClinicVisit.SOURCE_WEBSITE,
                              visit_type=req.visit_type, booking_request=req)
        assessment = Assessment.objects.get(patient_id=req.patient_id)

        old = req.appointment_at
        req.appointment = assessment
        req.appointment_at = start
        if not rescheduling:
            req.status = BookingRequest.STATUS_CONFIRMED
            req.confirmed_by = request.user
            req.confirmed_at = timezone.now()
        req.save()
        when = f"{d['date']:%Y-%m-%d} الساعة {d['time']:%H:%M} (بتوقيت العراق)"
        if rescheduling:
            _event(req, "rescheduled", f"تعديل الموعد من {timezone.localtime(old):%Y-%m-%d %H:%M} إلى {when}", request.user)
        else:
            _event(req, "confirmed", f"تأكيد الموعد: {when}" + (" — مع السماح بالتداخل" if conflicts.exists() else ""), request.user)

    def do_confirm(self, request, req):
        self._not_cancelled(req)
        if req.status == BookingRequest.STATUS_CONFIRMED:
            raise ValidationError({"detail": "الطلب مؤكد مسبقاً"})
        self._book(request, req, rescheduling=False)

    def do_reschedule(self, request, req):
        if req.status != BookingRequest.STATUS_CONFIRMED:
            raise ValidationError({"detail": "تعديل الموعد متاح للطلبات المؤكدة فقط"})
        self._book(request, req, rescheduling=True)

    def do_cancel(self, request, req):
        if req.status == BookingRequest.STATUS_CANCELLED:
            return
        reason = str(request.data.get("reason", "")).strip()[:255]
        was_confirmed = req.status == BookingRequest.STATUS_CONFIRMED
        linked = req.visits.exclude(status__in=[ClinicVisit.RESCHEDULED, ClinicVisit.CANCELLED])
        if linked.filter(status__in=ClinicVisit.ATTENDED).exists():
            raise ValidationError({"detail": "لا يمكن إلغاء الحجز: المريض حضر هذا الموعد — راجعي حالة الزيارة بدلاً من ذلك"})
        if was_confirmed:
            live = linked.filter(status__in=[ClinicVisit.CONFIRMED, ClinicVisit.NEEDS_REVIEW]).first()
            if live:
                # Un-books Assessment only if it still points at this
                # appointment (staff may have rebooked it manually since).
                visits.cancel_visit(live, by=request.user, reason=reason)
            elif req.appointment_id:
                # Confirmed before ClinicVisit existed: old behaviour.
                a = Assessment.objects.filter(id=req.appointment_id).first()
                if a and a.appointment_booked and a.visit_date == req.appointment_at:
                    a.appointment_booked = False
                    a.save(update_fields=["appointment_booked"])
        req.status = BookingRequest.STATUS_CANCELLED
        req.cancelled_by = request.user
        req.cancelled_at = timezone.now()
        req.cancel_reason = reason
        req.save()
        _event(req, "cancelled", "إلغاء الطلب" + (" وإلغاء الموعد المرتبط" if was_confirmed else "") + (f": {reason}" if reason else ""), request.user)

    @staticmethod
    def _not_cancelled(req):
        if req.status == BookingRequest.STATUS_CANCELLED:
            raise ValidationError({"detail": "هذا الطلب ملغى"})


class StaffNotificationsView(_StaffView):
    def get(self, request):
        qs = StaffNotification.objects.filter(recipient=request.user).select_related("booking_request")
        unread = qs.filter(is_read=False).count()
        items = [{
            "id": n.id, "message": n.message, "is_read": n.is_read, "created_at": n.created_at,
            "booking_id": str(n.booking_request_id) if n.booking_request_id else None,
            "visit_type": n.booking_request.visit_type if n.booking_request else None,
        } for n in qs[:20]]
        return Response({"unread": unread, "items": items})

    def post(self, request):
        qs = StaffNotification.objects.filter(recipient=request.user, is_read=False)
        if request.data.get("all"):
            n = qs.update(is_read=True, read_at=timezone.now())
        else:
            n = qs.filter(id=request.data.get("id")).update(is_read=True, read_at=timezone.now())
        return Response({"marked": n})


class StaffBookingSettingsView(_StaffView):
    def get(self, request):
        s = BookingSettings.load()
        logs = [{"field": l.field, "old": l.old_value, "new": l.new_value,
                 "by": l.changed_by.full_name if l.changed_by else None, "at": l.changed_at}
                for l in BookingSettingsChangeLog.objects.select_related("changed_by")[:30]]
        return Response({"online_fee_iqd": s.online_fee_iqd, "card_number": s.card_number,
                         "appointment_minutes": s.appointment_minutes, "can_edit": request.user.role == "doctor",
                         "log": logs})

    def put(self, request):
        if request.user.role != "doctor":
            raise PermissionDenied("تعديل إعدادات الحجز متاح للطبيبة فقط")
        ser = sz.SettingsSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        with transaction.atomic():
            s = BookingSettings.objects.select_for_update().get_or_create(pk=1)[0]
            for k, v in ser.validated_data.items():
                v = v.strip() if isinstance(v, str) else v
                if getattr(s, k) != v:
                    BookingSettingsChangeLog.objects.create(field=k, old_value=str(getattr(s, k)), new_value=str(v),
                                                            changed_by=request.user)
                    setattr(s, k, v)
            s.updated_by = request.user
            s.save()
        return self.get(request)
