"""منطق التحقق والحساب لقسم جلسات تكسير الدهون وشد ونحت الجسم."""
from datetime import datetime

from django.utils.dateparse import parse_date, parse_datetime, parse_time

from .models import (
    AREA_LABELS, MEASURE_LABELS, ContourPlan, ContourSession, allowed_measures,
)

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫،,", "01234567890123456789...")
MAX_WEIGHT = 400
MAX_CIRCUMFERENCE = 300


def to_number(raw):
    """رقم عشري من نص أو رقم (الأرقام العربية مقبولة)، أو None إن كان فارغاً.
    ValueError إن لم يكن رقماً."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise ValueError("قيمة غير صحيحة")
    if isinstance(raw, (int, float)):
        return float(raw)
    return float(str(raw).strip().translate(_DIGITS))


def clean_measures(raw, keys, errors, field):
    """يُبقي المفاتيح المسموحة فقط. القيم الفارغة تُهمل (لا تُعتبر صفراً)،
    والسالبة مرفوضة، والعشرية مقبولة."""
    out = {}
    raw = raw if isinstance(raw, dict) else {}
    for k in keys:
        try:
            v = to_number(raw.get(k))
        except ValueError:
            errors.setdefault(field, []).append(f"{MEASURE_LABELS[k]}: أدخل رقماً صحيحاً")
            continue
        if v is None:
            continue
        if v < 0:
            errors.setdefault(field, []).append(f"{MEASURE_LABELS[k]}: لا يمكن أن يكون سالباً")
        elif v > (MAX_WEIGHT if k == "weight" else MAX_CIRCUMFERENCE):
            errors.setdefault(field, []).append(f"{MEASURE_LABELS[k]}: القيمة كبيرة بشكل غير معقول")
        else:
            out[k] = round(v, 2)
    return out


def compute_diffs(before, after):
    """بعد الجلسة − قبل الجلسة. إن غابت إحدى القيمتين: None (تُعرض «—»)."""
    diffs = {}
    for k in MEASURE_LABELS:
        b, a = (before or {}).get(k), (after or {}).get(k)
        diffs[k] = None if b is None or a is None else round(a - b, 2)
    return diffs


def clean_device_settings(device, raw, status, errors):
    """يتحقق من إعدادات الجهاز حسب حقوله الفعّالة ويحفظ نسخة (label/unit/value)."""
    out = []
    raw = raw if isinstance(raw, dict) else {}
    if device is None:
        return out
    for f in device.setting_fields.filter(is_active=True):
        val = raw.get(str(f.id))
        val = "" if val is None else str(val).strip()
        if not val:
            if f.is_required and status == ContourSession.COMPLETED:
                errors.setdefault("device_settings", []).append(f"{f.label}: حقل إلزامي")
            continue
        if f.field_type == f.NUMBER:
            try:
                val = to_number(val)
                val = int(val) if val == int(val) else val
            except ValueError:
                errors.setdefault("device_settings", []).append(f"{f.label}: أدخل رقماً صحيحاً")
                continue
        elif f.field_type == f.CHOICE and val not in f.choices_list():
            errors.setdefault("device_settings", []).append(f"{f.label}: اختر من القائمة")
            continue
        out.append({"field_id": f.id, "label": f.label, "unit": f.unit, "value": val})
    return out


def validate_session_payload(data, current_device=None):
    """يُرجع (clean, errors). `current_device` هو جهاز الجلسة عند التعديل: يُسمح
    بإبقائه حتى لو عُطِّل لاحقاً."""
    from .models import Device

    errors, clean = {}, {}

    d = parse_date(str(data.get("session_date") or ""))
    if not d:
        errors["session_date"] = ["تاريخ الجلسة مطلوب"]
    clean["session_date"] = d

    t_raw = data.get("session_time")
    t = parse_time(str(t_raw)) if t_raw else None
    if t_raw and not t:
        errors["session_time"] = ["وقت غير صحيح"]
    clean["session_time"] = t

    status = data.get("status") or ContourSession.COMPLETED
    if status not in dict(ContourSession.STATUS_CHOICES):
        errors["status"] = ["حالة غير صحيحة"]
    clean["status"] = status

    proc = data.get("procedure_type") or ContourSession.FAT_BREAKING
    if proc not in dict(ContourSession.PROCEDURE_CHOICES):
        errors["procedure_type"] = ["نوع الإجراء غير صحيح"]
    clean["procedure_type"] = proc

    areas = data.get("areas") or []
    if not isinstance(areas, list) or any(a not in AREA_LABELS for a in areas):
        errors["areas"] = ["منطقة غير صحيحة"]
        areas = []
    clean["areas"] = [a for a in AREA_LABELS if a in areas]

    device = None
    dev_id = data.get("device_id")
    if dev_id:
        device = Device.objects.filter(id=dev_id).first()
        if not device:
            errors["device_id"] = ["الجهاز غير موجود"]
        elif not device.is_active and (current_device is None or current_device.id != device.id):
            errors["device_id"] = ["هذا الجهاز معطّل"]
    elif status == ContourSession.COMPLETED:
        errors["device_id"] = ["اختر الجهاز المستخدم"]
    clean["device"] = device
    clean["device_name"] = device.name if device else ""

    for field, label in (("duration_minutes", "مدة الجلسة"), ("energy_value", "الطاقة")):
        try:
            v = to_number(data.get(field))
        except ValueError:
            errors[field] = [f"{label}: أدخل رقماً صحيحاً"]
            v = None
        if v is not None and v < 0:
            errors[field] = [f"{label}: لا يمكن أن تكون سالبة"]
            v = None
        if field == "duration_minutes" and v is not None:
            if v != int(v) or v > 600:
                errors[field] = ["مدة الجلسة بالدقائق (رقم صحيح حتى 600)"]
                v = None
            else:
                v = int(v)
        clean[field] = v
    clean["energy_unit"] = str(data.get("energy_unit") or "").strip()[:30]

    clean["device_settings"] = clean_device_settings(device, data.get("device_settings"), status, errors)

    keys = allowed_measures(clean["areas"])
    clean["measures_before"] = clean_measures(data.get("measures_before"), keys, errors, "measures_before")
    clean["measures_after"] = clean_measures(data.get("measures_after"), keys, errors, "measures_after")

    for f in ("notes", "doctor_notes", "patient_response", "side_effects"):
        clean[f] = str(data.get(f) or "").strip()
    return clean, errors


def parse_plan_payload(data):
    errors, clean = {}, {}
    try:
        n = to_number(data.get("planned_sessions"))
    except ValueError:
        n = None
        errors["planned_sessions"] = ["أدخل رقماً صحيحاً"]
    if n is not None and (n < 0 or n != int(n) or n > 200):
        errors["planned_sessions"] = ["عدد الجلسات رقم صحيح بين 0 و200"]
        n = None
    clean["planned_sessions"] = int(n or 0)

    raw = data.get("next_session_at")
    if raw:
        dt = parse_datetime(str(raw))
        if dt is None:
            d = parse_date(str(raw))
            dt = datetime.combine(d, datetime.min.time()) if d else None
        if dt is None:
            errors["next_session_at"] = ["تاريخ غير صحيح"]
        elif dt.tzinfo is None:
            from django.utils import timezone
            dt = timezone.make_aware(dt)
        clean["next_session_at"] = dt
    else:
        clean["next_session_at"] = None
    clean["assessment"] = str(data.get("assessment") or "").strip()
    clean["contraindications"] = str(data.get("contraindications") or "").strip()
    return clean, errors


def serialize_session(s):
    return {
        "id": s.id,
        "session_number": s.session_number,
        "session_date": s.session_date.isoformat(),
        "session_time": s.session_time.strftime("%H:%M") if s.session_time else "",
        "status": s.status,
        "status_label": s.get_status_display(),
        "device_id": s.device_id,
        "device_name": s.device_name or (s.device.name if s.device_id else ""),
        "procedure_type": s.procedure_type,
        "procedure_label": s.get_procedure_type_display(),
        "areas": s.areas,
        "areas_label": "، ".join(AREA_LABELS.get(a, a) for a in s.areas),
        "duration_minutes": s.duration_minutes,
        "energy_value": s.energy_value,
        "energy_unit": s.energy_unit,
        "device_settings": s.device_settings,
        "notes": s.notes,
        "measures_before": s.measures_before,
        "measures_after": s.measures_after,
        "diffs": compute_diffs(s.measures_before, s.measures_after),
        "doctor_notes": s.doctor_notes,
        "patient_response": s.patient_response,
        "side_effects": s.side_effects,
    }


def plan_summary(patient):
    plan = ContourPlan.objects.filter(patient=patient).first()
    completed = patient.contour_sessions.filter(status=ContourSession.COMPLETED).count()
    planned = plan.planned_sessions if plan else 0
    return {
        "planned_sessions": planned,
        "completed_sessions": completed,
        "remaining_sessions": max(planned - completed, 0),
        "next_session_at": plan.next_session_at.isoformat() if plan and plan.next_session_at else None,
        "assessment": plan.assessment if plan else "",
        "contraindications": plan.contraindications if plan else "",
    }


def latest_body_data(patient):
    """أحدث وزن وطول مع تاريخ القياس، من أحدث مصدر بين: استمارة التقييم،
    زيارات المتابعة، وجلسات هذا القسم. الطول بالمتر في الاستمارة ويُعرض بالسم."""
    weight = weight_at = None
    height_cm = height_at = None

    a = getattr(patient, "assessment", None)
    if a is not None:
        if a.weight:
            weight, weight_at = a.weight, a.updated_at
        if a.height:
            height_cm, height_at = round(a.height * 100, 1), a.updated_at

    pe = patient.progress_entries.filter(weight__gt=0).order_by("-date").first()
    if pe and (weight_at is None or pe.date > weight_at):
        weight, weight_at = pe.weight, pe.date

    for s in patient.contour_sessions.filter(status=ContourSession.COMPLETED).order_by("-session_date", "-session_number"):
        w = (s.measures_after or {}).get("weight") or (s.measures_before or {}).get("weight")
        if w:
            from django.utils import timezone
            when = timezone.make_aware(datetime.combine(s.session_date, s.session_time or datetime.min.time()))
            if weight_at is None or when > weight_at:
                weight, weight_at = w, when
            break

    return {
        "weight": weight,
        "weight_date": weight_at.date().isoformat() if weight_at else None,
        "height_cm": height_cm,
        "height_date": height_at.date().isoformat() if height_at else None,
    }
