# تصميم: إدارة الحضور الفعلي ودقة الداشبورد

- **المتطلبات الأصلية:** `docs/superpowers/specs/2026-12-14-clinic-attendance-requirements.md` (تبقى المرجع لكل تفصيل غير مذكور هنا).
- **الفرع:** `feature/clinic-attendance-management` (من `main` عند `9e73f09`).
- **الحالة:** مسودة بانتظار موافقة صاحب المشروع.

## 1. الهدف ولماذا

الداشبورد الحالي يحسب "المرضى" من `Patient.created_at`، أي التسجيل وليس الحضور. كما أن الموعد مخزّن في `Assessment` (سجل واحد لكل مريض)، فكل موعد جديد يمسح الموعد السابق وحالة حضوره. النتيجة: لا يوجد تاريخ زيارات، ولا رقم حضور يمكن الوثوق به.

المطلوب سجل زيارة مستقل لكل موعد أو حضور (`ClinicVisit`)، تبنى عليه شاشة يومية للسكرتيرة، وطابور للطبيبة، ومؤشرات داشبورد صحيحة، وربط اختياري للفاتورة بالزيارة.

**الأهداف:**
- رقم "زيارات فعلية" و"مرضى حضروا فعلاً" يعتمد على دليل حضور (وصل / قيد المعاينة / مكتملة) فقط.
- عدم فقدان أي موعد سابق عند الحجز الجديد أو التأجيل.
- لا يتعطل أي شيء موجود: الحجز الإلكتروني، و`tracking_code`، والتحقق من الدفع، وتذكيرات واتساب، والفواتير وصلاحياتها.

**غير مشمول:**
- إعادة بناء المشروع.
- نظام فواتير جديد.
- Redis أو WebSocket.
- تغيير `TIME_ZONE`.

**يعتبر فشلاً حتى لو اشتغل الكود:**
- احتساب تأكيد الحجز، أو دفع الكشفية، أو فتح ملف المريض، أو ProgressEntry، أو فاتورة كحضور.
- احتساب الزيارة مرتين.
- تعديل قاعدة الإنتاج قبل الموافقة ووجود نسخة احتياطية.

## 2. حقائق من الكود تحكم التصميم

1. **أمر التشغيل على Railway يشغّل `migrate` مع كل نشر.** أي دمج في `main` يرحّل قاعدة الإنتاج فوراً، لذلك لا دمج قبل اكتمال كل المراحل وموافقتك.
   - *(تصحيح أثناء المرحلة 5)* قاعدة الإنتاج **SQLite** على الـ volume (`MAYS_DB_PATH`) وليست PostgreSQL.
   - أمر التشغيل في `railway.toml` يشغّل `backup_db` (نسخة متحقق منها في `MAYS_DB_BACKUP_DIR`) قبل `migrate` في كل نشر.
   - النسخة تكون على نفس الـ volume، لذلك نأخذ نسخة إضافية خارج الخادم قبل الدمج.
2. **اتفاقية الوقت للمواعيد:** `AppointmentView` و`booking.services.clinic_datetime` يخزنان **ساعة بغداد كما هي وكأنها UTC** (موعد 10:00 بغداد يخزن 10:00Z). نصوص تذكير واتساب وفحص التعارض يعتمدان على ذلك. القرار:
   - `ClinicVisit.scheduled_at` يتبع **نفس الاتفاقية** (نسخة من `Assessment.visit_date`).
   - أوقات الأحداث الحقيقية (`checked_in_at`, `started_at`, `completed_at`, `visit_at`, `no_show_at`, `cancelled_at`) تخزن **UTC حقيقي** (`timezone.now()`).
   - وحدة مساعدة واحدة (`clinic/visit_time.py`) تحوّل كلاً منهما إلى "يوم بغداد". حدود يوم المواعيد = منتصف ليل UTC للتاريخ نفسه، وحدود يوم الأحداث = منتصف ليل بغداد. هذا مغطى باختبار حدود الشهر.
3. **تذكيرات واتساب** (`reminders/views.py`) و**فحص تعارض الحجز** يقرآن من `Assessment.appointment_booked/visit_date`. لذلك يبقى Assessment **مرآة متزامنة** لموعد المريض القادم (وليس للتوافق فقط)، ولا تُلمس هاتان الوظيفتان.
4. **أماكن تكتب الموعد اليوم** (تمر كلها عبر خدمة واحدة جديدة):
   - `AppointmentView.put`
   - `FollowUpRecord` (المتابعة بعد X يوم/أسبوع)، `clinic/views.py:1096`
   - `StaffBookingActionView._book`
   - `do_cancel`

   إنشاء المريض (`views.py:142`، `booking/views.py:500`) يضع تاريخاً افتراضياً دون حجز، **ولا ينشئ زيارة**.
5. **المواعيد الموجودة قبل النشر لا تملك `ClinicVisit`.** لذلك "المريض وصل" يتعامل معها بجسر: إذا لم توجد زيارة نشطة وكان `Assessment.appointment_booked=True`، تُنشأ الزيارة من `visit_date` لحظتها (`source=manual`) ثم يُسجل الحضور. المرحلة 5 تملأ الباقي.

## 3. الموديل `ClinicVisit` (تطبيق clinic، migration `0041`)

**الحقول** كما في المتطلبات، بالأسماء نفسها:
- `patient`، `booking_request` (nullable، `SET_NULL`)، `scheduled_at`، `visit_at`
- `checked_in_at` / `checked_in_by`، `started_at`، `completed_at`، `status` (مفهرس)
- `source`، `visit_type`
- `cancellation_reason` / `cancelled_at` / `cancelled_by`
- `no_show_at`، `previous_visit` (self)
- `created_by`، `created_at`، `updated_at`

مع إضافتين:
- **`status_note`:** آخر سبب تصحيح.
- **`invoice` على الفاتورة:** مرحلة 4، وليس هنا.

**الحالات:** `confirmed`, `checked_in`, `in_progress`, `completed`, `no_show`, `cancelled`, `rescheduled`, `needs_review`. لا توجد `pending` لأن الطلبات غير المؤكدة تبقى في `BookingRequest`.

**المصادر:** `website` / `manual` / `walk_in` / `historical`.

**نوع الزيارة:** `clinic` / `online` / `unknown`.

**القيود** (partial unique، تعمل على SQLite وPostgreSQL):
- موعد مؤكد واحد كحد أقصى لكل مريض: `unique(patient) where status='confirmed'`. هذا يطابق اليوم "موعد قادم واحد لكل مريض" الذي تفترضه التذكيرات.
- حضور مفتوح واحد كحد أقصى لكل مريض: `unique(patient) where status in (checked_in, in_progress)`. يمنع تكرار "المريض وصل".
- حجز إلكتروني واحد ← زيارة حية واحدة: `unique(booking_request) where booking_request not null and status not in (rescheduled, cancelled)`.

**الفهارس:** `(status, scheduled_at)`، و`(status, checked_in_at)`، و`(patient, scheduled_at)`.

**الانتقالات المسموحة** (كل انتقال يكتب `AuditLogEntry` عبر `log_action`، بـ action يبدأ بـ `visit_`):

| من | إلى | من يستطيع |
|---|---|---|
| confirmed | checked_in, no_show, cancelled, rescheduled | سكرتيرة، طبيبة |
| checked_in | in_progress, completed | طبيبة |
| in_progress | completed | طبيبة |
| no_show | checked_in (وصل متأخراً، سبب إجباري) | سكرتيرة، طبيبة |
| أي حالة | أي حالة (تصحيح، سبب إجباري) | طبيبة فقط |

- **"لم يحضر"** مسموح فقط بعد `scheduled_at + مدة السماح`.
- **إلغاء زيارة** `checked_in/in_progress/completed` عبر مسار الإلغاء العادي أو إلغاء الحجز: مرفوض.

## 4. طبقة الخدمة (`clinic/visits.py`)

كل الكتابة على الزيارات تمر من هنا، داخل `transaction.atomic` مع `select_for_update` على صفوف المريض المعنية:

- **`schedule_visit(patient, scheduled_at, *, by, source, visit_type, booking_request=None)`:**
  - إذا وُجدت زيارة `confirmed` لنفس المريض **موعدها لم يمض بعد**، تصبح `rescheduled`، وتُنشأ الجديدة مع `previous_visit`.
  - إذا كان موعدها **قد مضى** دون حسم (لم يضغط أحد "وصل" أو "لم يحضر")، تصبح `needs_review` وليس `rescheduled`، حتى لا يضيع احتمال أنه حضر. تظهر للسكرتيرة لتحسمها.
  - لا يمس أي زيارة مكتملة أو حاضرة. يزامن Assessment بالضبط كما اليوم (`visit_date`, `checked_in=False`, `appointment_booked=True`, `appointment_booked_at`).
- **`check_in(patient, *, by, visit_id=None)`:**
  - يحدد الزيارة بـ `visit_id` إن أُعطي، وإلا الزيارة `confirmed` الوحيدة، وإلا الجسر (فقرة 2.5)، وإلا خطأ يقترح "زيارة بدون حجز".
  - **Idempotent:** ضغطة ثانية على زيارة حاضرة ترجع نفس الزيارة دون تغيير.
  - يضع `visit_at = checked_in_at = now` ويزامن `Assessment.checked_in=True`.
- **`register_walk_in(patient, *, by, visit_type)`:** ينشئ زيارة `checked_in` مباشرة بـ `source=walk_in`. يرفض إن وجد حضور مفتوح.
- **`mark_no_show`، `cancel_visit`، `start_visit`، `complete_visit`، `correct_status`:** حسب الجدول.
  - إلغاء أو no-show للزيارة التي يعكسها Assessment يضع `appointment_booked=False`، وهو سلوك الإلغاء الحالي نفسه.

**الربط بالواجهات الحالية:**
- **`AppointmentView.put`:** يستدعي `schedule_visit`. الاستجابة القديمة كما هي، مع إضافة `visit_id`.
- **`AppointmentView.post`:** يستدعي `check_in`، ويقبل `visit_id` اختيارياً. الاستجابة القديمة كما هي، مع إضافة `visit_id`.
- **متابعة X يوم:** يستدعي `schedule_visit`.
- **الحجز:**
  - `_book` يستدعي `schedule_visit(..., booking_request=req, visit_type=req.visit_type, source="website")`.
  - التأجيل يجعل الزيارة القديمة `rescheduled` والجديدة مربوطة بنفس الطلب، ويبقى `BookingRequestEvent`.
  - `do_cancel` يلغي الزيارة الحية المرتبطة، ويرفض إن كان صاحبها حضر.
  - فحص التعارض والتحقق من الدفع وواجهة الحجز العامة: **دون تغيير**.

## 5. الـ API الجديد (staff فقط: `IsAuthenticated` + `IsClinicStaff` + فحص الدور في الخادم)

- **`GET /api/visits`:** فلاتر `date_from`/`date_to` (أيام بغداد) أو `period=today|week|month|year`، و`status`، و`visit_type`، و`payment` (من الفاتورة المربوطة، مرحلة 4)، و`q` (اسم، رقم ملف، هاتف). الاستجابة: صفوف + ملخص بالأرقام للبطاقات.
- **`GET /api/visits/overdue`:** `confirmed` تجاوزت `scheduled_at + grace` ولم تُحسم.
- **`POST /api/visits/walk-in`:** `{patient_id, visit_type}`.
- **`POST /api/visits/<id>/action`:** `{action: check_in|no_show|cancel|start|complete|reschedule|correct, ...}`، بنفس نمط `InvoiceActionView`.

**الإعدادات:** حقلان جديدان في `BookingSettings` (singleton موجود، يعدله الطبيب):
- `no_show_grace_minutes`: الافتراضي 30.
- `auto_no_show_enabled`: الافتراضي **False**.

يضاف أمر `mark_no_shows` لا يفعل شيئاً ما دام الإعداد معطلاً. لا توجد جدولة الآن، وتفعيلها قرار لاحق.

## 6. المراحل (كل مرحلة: كود + اختبارات + commit على الفرع، ثم مراجعتك قبل التالية)

1. **الأساس:** الموديل والقيود و migration `0041` + `booking` migration للإعدادين + `visits.py` + ربط الأماكن الأربعة + الـ API.
   - الاختبارات: 1، 2، 4، 6، 7، 8، 9، 10، 11، 12، 15، 16، 17، 18 من المتطلبات.
   - الواجهات الحالية تستمر بلا تغيير مرئي.
2. **الواجهات:**
   - داشبورد السكرتيرة: البطاقات السبع، والأزرار، والفلاتر، وقائمة المتأخرين، وتحديث خفيف كل 60 ثانية.
   - طابور الطبيبة في `doctor/dashboard.html`: وصلوا، بانتظار المعاينة، قيد المعاينة، مكتملة.
   - أرسل لك صوراً من بيئة محلية ببيانات تجريبية.
3. **داشبورد الطبيبة:**
   - `DoctorDashboardStatsView` بالمؤشرات الـ19 مع الإبقاء على المفاتيح القديمة.
   - فترة "شهر تقويمي" منفصلة عن "آخر 30 يوماً".
   - BMI والأهداف للمرضى الحاضرين فقط، بعنوان "حسب أحدث تقييم".
   - اختبار معيار القبول (100 حجز ← 50 زيارة، 40 مريض، 66.67% / 33.33%).
4. **المالية:**
   - `Invoice.visit` (nullable، مع تحقق تطابق المريض).
   - `PaymentTransaction` (`invoice`، `amount`، `transaction_type`، `payment_method`، `transaction_at`، `recorded_by`، `idempotency_key` unique) يُكتب داخل `record_payment` والاسترداد في نفس الـ atomic.
   - `amount_paid` يبقى كما هو.
   - الإيرادات المحصلة في الفترة من الـ ledger فقط، بدون تواريخ تاريخية مخترعة.
   - الاختبارات 3، 5، 13.
5. **البيانات القديمة:** أمر `backfill_clinic_visits` بوضع `--dry-run` افتراضياً، يعطي تقريراً:
   - قابلة للترحيل.
   - غير مؤكدة.
   - حجوزات مكررة.
   - تحتاج مراجعة.
   - فواتير قابلة للربط.

   قواعده:
   - مواعيد مستقبلية مؤكدة ← `confirmed`.
   - حجوزات `BookingRequest` مؤكدة سابقة ← `needs_review` (لا no-show تلقائي).
   - `Assessment.checked_in=True` مع `appointment_booked` ← زيارة واحدة فقط بتاريخ `visit_date` بحالة `needs_review` (لا يُستنتج منها حضور مواعيد أخرى).
   - كل صف يحمل `source=historical` ومفتاح منع تكرار.
   - التراجع = حذف `source=historical`.
   - الاختبار 14.

**بعد المرحلة 5:** نتبع خطة النشر في `2026-12-14-clinic-attendance-rollout.md`:
1. نسخة احتياطية، وتنزيل نسخة خارج الخادم.
2. دمج بموافقتك.
3. تقرير تجريبي (dry-run).
4. التنفيذ.

## 7. قرارات اتخذتها (يمكنك تغيير أي منها)

- مدة السماح لـ"لم يحضر" 30 دقيقة، والتحويل التلقائي معطل.
- "بدء المعاينة" و"إنهاء الزيارة" للطبيبة فقط. السكرتيرة تسجل الحضور وعدم الحضور والإلغاء والتأجيل والزيارة بدون حجز.
- زيارة الأونلاين: "وصل" يعني بدء الجلسة أونلاين، وتحسب في `online_completed_visits` وليس في الحضور الجسدي.
- نسبة الحضور = حضروا / (حضروا + لم يحضروا) للمواعيد المحجوزة فقط، باستثناء الزيارات بدون حجز.
- التحديث الدوري كل 60 ثانية فقط، والصفحة مفتوحة.
- إذا لم تضغط الطبيبة "إنهاء الزيارة"، تبقى الزيارة `checked_in` وتحسب حضوراً فعلياً في كل المؤشرات، لكنها لا تدخل في `completed_visits`.
- تأجيل الموعد يدوياً من ملف المريض لموعد جاء من حجز إلكتروني: الزيارة الجديدة لا ترث `booking_request`، وطلب الحجز يبقى كما هو اليوم.

## 8. خطة التراجع

- كل migration إضافية فقط (جداول وأعمدة nullable وقيود جديدة)، فلا تتأثر بيانات موجودة.
- التراجع قبل الدمج: لا شيء يُلمس.
- بعد تشغيل أمر الترحيل التاريخي: `backfill_clinic_visits --rollback` يحذف صفوف `historical` التي لم تُلمس بعد.
- بعد الدمج:
  - `git revert` للدمج.
  - `migrate clinic 0040` و`migrate booking 0002`.
  - استعادة نسخة `backup_db` (SQLite) إن لزم: إيقاف الخدمة، ثم نسخ الملف فوق `MAYS_DB_PATH`.
- Assessment يبقى متزامناً طوال الوقت، لذلك الواجهات القديمة والتذكيرات تعمل حتى لو أُلغيت الجداول الجديدة.
