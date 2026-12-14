# Mays Clinic — Attendance Management & Dashboard Accuracy

## المهمة

أنت تعمل على مشروع mays-clinic-main الحالي الخاص بعيادة د. ميس الربيعي.

المطلوب تنفيذ تطوير متكامل لنظام إدارة المواعيد والحضور الفعلي للمرضى، ومعالجة مشكلة Patient Overestimation في الداشبورد، بحيث تنعكس التعديلات على واجهة الطبيبة والسكرتيرة بصورة متزامنة.

لا تقم بإعادة بناء المشروع أو تغيير بنيته الأساسية.

## 1. Existing Architecture

المشروع الحالي يستخدم Django وDjango REST Framework وواجهات HTML/CSS/JavaScript.

الموديلات الموجودة:

- clinic.Patient
- clinic.Assessment
- clinic.ProgressEntry
- clinic.FollowUpRecord
- clinic.Invoice
- clinic.InvoiceItem
- clinic.AuditLogEntry
- booking.BookingRequest
- booking.BookingRequestEvent
- booking.BookingSettings

المسارات الرئيسية المطلوب مراجعتها:

- backend/clinic/models.py
- backend/clinic/views.py
- backend/clinic/serializers.py
- backend/clinic/urls.py
- backend/booking/models.py
- backend/booking/views.py
- backend/booking/serializers.py
- backend/booking/services.py
- frontend/doctor/dashboard.html
- frontend/doctor/patient.html
- frontend/doctor/summary.html
- frontend/doctor/reports.html
- frontend/doctor/invoice.html
- frontend/doctor/invoices.html
- frontend/secretary/dashboard.html
- frontend/secretary/register.html
- frontend/secretary/booking.html
- frontend/secretary/bookings.html

افحص كذلك جميع ملفات JavaScript والـ API consumers المرتبطة بهذه الصفحات.

## 2. Confirmed Existing Problems

### Dashboard Overestimation

DoctorDashboardStatsView في backend/clinic/views.py يعتمد حالياً على:

```python
period_patients = Patient.objects.filter(created_at__gte=since)
total_patients = period_patients.count()
```

هذا يحتسب المرضى المسجلين وليس الحضور الفعلي.

### Appointment History Overwriting

Assessment يستخدم OneToOneField مع Patient ويحتوي على:

- visit_date
- checked_in
- appointment_booked
- appointment_booked_at

عند إنشاء موعد جديد يتم استبدال visit_date وإعادة checked_in إلى False.

هذا يمنع الحصول على تاريخ مستقل ودقيق لجميع الزيارات السابقة.

### Invoice Relationship

Invoice مرتبط حالياً بـ Patient فقط.

لا يوجد رابط مستقل يحدد الزيارة التي تخصها الفاتورة.

### Booking Status

BookingRequest يحتوي حالياً على:

- pending
- confirmed
- cancelled

وعملية reschedule تعدل الموعد الحالي وتسجل BookingRequestEvent.

يجب المحافظة على هذه البنية وتطوير الحضور بصورة منفصلة لتجنب كسر نظام الحجز الإلكتروني.

## 3. New ClinicVisit Model

إنشاء موديل ClinicVisit داخل تطبيق clinic.

الحقول المقترحة:

- patient: ForeignKey to Patient.
- booking_request: Nullable ForeignKey to booking.BookingRequest.
- scheduled_at: Nullable DateTimeField.
- visit_at: Nullable DateTimeField لتاريخ الزيارة الفعلي.
- checked_in_at: Nullable DateTimeField.
- checked_in_by: Nullable ForeignKey to User.
- started_at: Nullable DateTimeField.
- completed_at: Nullable DateTimeField.
- status: Indexed CharField.
- source: website / manual / walk_in / historical.
- visit_type: clinic / online / unknown.
- cancellation_reason.
- cancelled_at.
- cancelled_by.
- no_show_at.
- previous_visit: Nullable ForeignKey to self for rescheduling.
- created_by.
- created_at.
- updated_at.

استخدم أسماء الحقول بما يتوافق مع conventions الموجودة.

الحالات:

- confirmed
- checked_in
- in_progress
- completed
- no_show
- cancelled
- rescheduled
- needs_review

تضاف حالة pending على مستوى سجل الزيارة فقط إذا كانت ضرورية فعلياً.

طلبات الحجز الإلكتروني Pending التي لم ترتبط بمريض تبقى ضمن BookingRequest ولا يجب إنشاء Patient أو ClinicVisit لها بصورة إجبارية.

أضف Database Constraints وIndexes لمنع تكرار الزيارة الناتجة عن نفس الحجز أو نفس عملية تسجيل الحضور.

لا تستخدم unique constraint على patient وحده لأن المريض يستطيع مراجعة العيادة عدة مرات.

## 4. Integration With Existing AppointmentView

تعديل AppointmentView الموجود في backend/clinic/views.py.

المسار الحالي:

`/api/patients/<patient_id>/appointment`

عند PUT:

- الحفاظ على آلية حجز الموعد الموجودة.
- إنشاء ClinicVisit أو تعديل الموعد النشط المناسب وفق نوع العملية.
- عند التأجيل حفظ الموعد السابق وعدم الكتابة فوق سجل زيارة مكتملة.
- المحافظة على Assessment باعتباره compatibility layer مؤقتاً.

عند POST:

- الحفاظ على وظيفة زر المريض وصل.
- تسجيل checked_in_at وchecked_in_by في ClinicVisit.
- تحديث الحالة إلى checked_in.
- تحديث Assessment.checked_in للتوافق مع الواجهات السابقة.
- منع إنشاء زيارات مكررة باستخدام transaction.atomic وselect_for_update وقيود قاعدة البيانات المناسبة.

يجب تحديد الزيارة بواسطة visit_id عند توفره، لا بواسطة patient_id وحده عند وجود أكثر من موعد.

راجع أيضاً جميع المواضع الأخرى التي تعدل Assessment.visit_date أو appointment_booked.

## 5. Booking Integration

تعديل StaffBookingActionView في backend/booking/views.py، خصوصاً:

- _book
- do_confirm
- do_reschedule
- do_cancel

عند تأكيد الحجز:

- الاحتفاظ بعملية ربط المريض الحالية.
- إنشاء ClinicVisit مرتبط بـ BookingRequest.
- المحافظة على appointment_at وconfirmed_at والحقول الموجودة.
- عدم اعتبار تأكيد الحجز حضوراً فعلياً.

عند تأجيل الحجز:

- حفظ الموعد القديم كسجل مؤجل.
- إنشاء أو ربط الموعد البديل.
- الحفاظ على BookingRequestEvent.
- عدم احتساب الموعدين كحضورين.

عند الإلغاء:

- تحديث الموعد المرتبط إلى cancelled.
- منع إلغاء زيارة حضر صاحبها أو اكتملت باستخدام مسار إلغاء حجز عادي.
- المحافظة على آلية التحقق من تعارض المواعيد وتوثيق الأحداث.

لا تغير آلية التحقق من الدفع الإلكتروني الحالية.

لا تغير public booking API بطريقة تكسر موقع الحجز أو tracking_code.

## 6. Secretary Dashboard

تطوير frontend/secretary/dashboard.html.

إضافة Summary Cards:

- إجمالي مواعيد اليوم.
- المواعيد المؤكدة.
- المرضى الذين حضروا.
- لم يحضروا.
- المواعيد الملغاة.
- المرضى بانتظار المعاينة.
- الزيارات المكتملة.

إضافة أزرار:

- المريض وصل.
- لم يحضر.
- تأجيل الموعد.
- إلغاء الموعد.
- تسجيل زيارة بدون حجز.
- فتح ملف المريض.
- فتح الفاتورة.

إضافة فلترة حسب:

- تاريخ الموعد.
- حالة الحضور.
- حالة الدفع.
- نوع الزيارة.
- اسم المريض أو رقم الملف أو الهاتف.

عدم اعتبار جميع المرضى الموجودين في PatientListView ضمن مواعيد اليوم.

يجب جلب المواعيد من ClinicVisit API الجديد، مع الاحتفاظ بقائمة المرضى العامة بصورة مستقلة.

تحديث الواجهة بعد كل عملية ناجحة، وتحديث دوري خفيف عند فتح الصفحة، دون إضافة Redis أو WebSocket إذا لم تكن ضرورية.

## 7. Doctor Dashboard

تعديل DoctorDashboardStatsView والمسارات والواجهات المستهلكة له.

إضافة مؤشرات منفصلة:

- registered_patients
- unique_attended_patients
- actual_visits
- new_attended_patients
- returning_patients
- confirmed_appointments
- pending_booking_requests
- completed_visits
- in_progress_visits
- no_show_appointments
- cancelled_appointments
- rescheduled_appointments
- online_completed_visits
- walk_in_visits
- paid_visits
- partially_paid_visits
- unpaid_visits
- attendance_rate
- no_show_rate

عدد المرضى المسجلين يبقى مؤشراً إدارياً مستقلاً، ولا يستخدم لتمثيل المرضى الذين حضروا.

الحضور الفعلي يعتمد على وجود دليل حضور موثوق وحالة صالحة:

checked_in / in_progress / completed

ووجود visit_at أو checked_in_at المناسب، وليس فقط وجود Patient.

Unique Attended Patients = distinct patient_id.

Actual Visits = count of eligible ClinicVisit records.

إذا كان المريض قد حضر ثلاث مرات، يحتسب مريضاً واحداً وثلاث زيارات.

افصل زيارات الأونلاين المكتملة عن الحضور الجسدي للعيادة، ويمكن عرض إجمالي الرعاية المقدمة كمؤشر مستقل.

تعديل إحصائيات BMI وTreatment Goals حتى لا تشمل مرضى لم يحضروا عند عرض مؤشرات المرضى الفعليين، مع تسمية أي إحصائيات تعتمد على أحدث تقييم طبي بوضوح.

راجع مؤشرات Mounjaro وOzempic وRetatrutide وDiet وBody Contouring، ولا تستخدم تحديث ملف المريض كدليل تلقائي على الحضور.

حافظ على توافق مفاتيح API القديمة خلال الانتقال، وحدث جميع المستهلكين المتأثرين.

## 8. Doctor Patient Queue

إضافة قائمة للطبيبة تشمل:

- المرضى الذين وصلوا للعيادة.
- بانتظار المعاينة.
- قيد المعاينة.
- الزيارات المكتملة.

الطبيبة تستطيع بدء المعاينة وإنهاء الزيارة.

فتح ملف المريض وحده لا يثبت حضوره، ولا يجب استخدام doctor_first_opened_at كدليل حضور.

لا تغير آلية قفل Treatment Goals الموجودة في Patient.

## 9. Financial Integration

إضافة حقل nullable باسم visit إلى Invoice مرتبط بـ ClinicVisit.

الحفاظ على patient ForeignKey الموجود.

عدم إنشاء نظام فواتير جديد.

الحفاظ على حالات الفواتير العربية الموجودة فعلياً:

- غير مدفوعة
- مدفوعة جزئيا
- مدفوعة
- ملغاة
- مستردة

عدم تغيير:

- Invoice.total_due()
- Invoice.compute_discount()
- InvoiceItem
- Service
- ServiceVariant
- العروض الحالية
- الخصومات
- المتابعة المجانية
- إرسال الفواتير عبر WhatsApp
- آلية قفل الفواتير
- صلاحيات تصحيح الفواتير المقفلة
- صلاحيات الإلغاء والاسترداد

الحفاظ على صلاحية الطبيبة الحصرية لإلغاء الفاتورة أو استردادها.

عند إنشاء فاتورة من زيارة، يجب ربط الفاتورة بالزيارة المختارة والتحقق أن patient في الفاتورة يطابق patient في الزيارة.

السماح باستمرار الفواتير المستقلة التي لا ترتبط بزيارة، مثل بعض الخدمات والعلاجات.

لا يعتبر دفع الحجز الإلكتروني حضوراً فعلياً.

لا تعتبر الزيارة غير المدفوعة عدم حضور.

لا يتم احتساب الكشفية المدفوعة إلكترونياً مرتين عند ربطها بفاتورة.

إذا كانت الفاتورة تغطي عدة خدمات أو زيارات، فلا تنسب كامل مبلغها إلى زيارة واحدة دون تحقق.

## 10. Payment Transaction History

Invoice.amount_paid يمثل حالياً المبلغ التراكمي، ولا يوجد في Invoice سجل مستقل لكل تاريخ دفع.

راجع AuditLogEntry وrecord_payment قبل التنفيذ.

إذا لم يوجد Payment Transaction Ledger موثوق، أضف سجلاً بسيطاً لعمليات الدفع والاسترداد الجديدة يحتوي على:

- invoice
- amount
- transaction_type
- payment_method
- transaction_at
- recorded_by
- idempotency_key

اربطه بعملية InvoiceActionView.record_payment الحالية داخل transaction.atomic.

حافظ على Invoice.amount_paid باعتباره قيمة متوافقة مع النظام الحالي.

منع احتساب الإيرادات مرتين أو تكرار تسجيل الدفع.

لا تخترع تواريخ دفع تاريخية لا توجد أدلة عليها.

فصل الإيرادات المحصلة فعلياً خلال الفترة عن قيمة الفواتير المنشأة خلال الفترة.

## 11. No Show Workflow

إضافة حالة لم يحضر No Show.

السكرتيرة تستطيع تحديدها بعد تجاوز موعد الحجز ومدة السماح.

إظهار المواعيد المتأخرة وغير المحسومة بقائمة منفصلة.

لا تحول الحجوزات السابقة تلقائياً إلى No Show عند ترحيل البيانات.

اجعل التحويل التلقائي اختيارياً ومعطلاً افتراضياً إلى أن توافق إدارة العيادة عليه.

إذا تم تفعيله استخدم آلية الجدولة الموجودة في المشروع إن توفرت.

إضافة آلية تصحيح الحالة في حال حضر المريض متأخراً، مع تسجيل المستخدم والسبب والتاريخ.

## 12. Date Handling

المشروع الحالي يستخدم TIME_ZONE = UTC.

حافظ على تخزين التواريخ بصيغة UTC.

استخدم Asia/Baghdad عند تحديد حدود اليوم والأسبوع والشهر والسنة وعرض الأوقات للمستخدم.

لا تغير إعداد TIME_ZONE العام دون مراجعة تأثير ذلك على النظام والمواعيد وتذكيرات WhatsApp.

إضافة فلترة:

- اليوم.
- الأسبوع الحالي.
- الشهر الحالي.
- السنة الحالية.
- فترة مخصصة.

تمييز الشهر التقويمي عن آخر 30 يوماً الموجود حالياً في DoctorDashboardStatsView.

الزيارات تعتمد على التاريخ الفعلي.

المواعيد تعتمد على scheduled_at.

المرضى المسجلون يعتمدون على Patient.created_at.

الإيرادات تعتمد على تاريخ عملية الدفع.

## 13. Historical Data Migration

آخر migration موجود في النسخة المرفقة لتطبيق clinic هو:

0040_invoice_correction_reason_recorded_by

تحقق من آخر migration في الفرع الفعلي قبل إنشاء migration جديدة.

إنشاء migrations إضافية فقط دون تعديل migrations السابقة.

خذ نسخة احتياطية من قاعدة البيانات قبل الترحيل.

راجع:

- Assessment.checked_in
- Assessment.visit_date
- Assessment.appointment_booked
- BookingRequest.appointment_at
- BookingRequestEvent
- ProgressEntry
- AuditLogEntry
- Invoice

استخدم الأدلة الواضحة فقط لتحديد الزيارات التاريخية.

لا تعتبر ProgressEntry أو الفاتورة أو التسجيل وحده دليلاً قاطعاً على الحضور الجسدي.

لا تعتبر Assessment.visit_date الافتراضي تاريخ زيارة فعلية.

لا تستخدم checked_in الحالي لاستنتاج حضور جميع المواعيد السابقة لنفس المريض.

إذا تعذر إثبات حضور سجل قديم، صنفه Needs Review.

إنشاء management command يدعم dry-run، مع تقرير عن:

- السجلات القابلة للترحيل.
- السجلات غير المؤكدة.
- الحجوزات المكررة.
- الزيارات المحتملة التي تحتاج مراجعة.
- الفواتير التي يمكن ربطها بصورة موثوقة.

يجب أن تكون عملية الترحيل idempotent وقابلة للتراجع.

## 14. Permissions and Security

السكرتيرة:

- تأكيد الحجز.
- تسجيل الحضور.
- تسجيل عدم الحضور.
- إلغاء وتأجيل الموعد.
- تسجيل زيارة بدون حجز.
- إدارة الفواتير ضمن الصلاحيات الحالية.

الطبيبة:

- جميع صلاحيات متابعة المواعيد اللازمة.
- بدء المعاينة.
- إكمال الزيارة.
- مراجعة وتصحيح حالة الزيارة وفق سجل تدقيق.
- صلاحيات الفواتير الحالية دون تغيير.

استخدام IsAuthenticated وIsClinicStaff وrole checks الموجودة.

التحقق من الصلاحيات داخل Backend وليس JavaScript فقط.

عدم كشف معلومات المرضى أو بيانات الفواتير عبر Public Booking API.

## 15. Testing Requirements

إضافة اختبارات إلى clinic/tests.py وbooking/tests.py أو وحدات الاختبار المناسبة.

اختبار الحالات التالية:

1. إنشاء ملف مريض دون حضور.
2. تأكيد حجز دون حضور.
3. حضور مريض مع فاتورة مدفوعة.
4. حضور مريض دون دفع.
5. دفع حجز إلكتروني دون تنفيذ الزيارة.
6. إلغاء الحجز.
7. تأجيل الموعد.
8. حضور المريض بدون حجز.
9. مراجعة المريض عدة مرات خلال الشهر.
10. حجز موعد جديد بعد زيارة مكتملة.
11. الضغط المتكرر على المريض وصل.
12. تنفيذ الحضور من واجهتين بالتزامن.
13. الفواتير الجزئية والاسترداد.
14. الزيارات التاريخية.
15. مواعيد الأونلاين.
16. حدود الشهر حسب توقيت بغداد.
17. عدم تغيير الصلاحيات الحالية.
18. استمرار عمل الحجز الإلكتروني والتذكيرات.

## 16. Acceptance Criteria

إذا كانت هناك 100 حجز موزعة كالتالي:

- 50 حضوراً فعلياً.
- 25 لم يحضروا.
- 10 ملغاة.
- 10 مؤكدة وقادمة.
- 5 بانتظار التأكيد.

يجب أن تظهر 50 زيارة فعلية فقط.

إذا كانت الزيارات الخمسون تخص 40 مريضاً:

- Unique Attended Patients = 40
- Actual Visits = 50
- Attendance Rate = 66.67%
- No Show Rate = 33.33%

نسب الحضور تحسب من المواعيد المحسومة بالحضور أو عدم الحضور، وتستبعد المواعيد القادمة والملغاة والمؤجلة والزيارات بدون حجز.

إذا حضر مريض في شهر ديسمبر وحجز موعداً جديداً في يناير، يجب أن يبقى حضوره في إحصائيات ديسمبر.

## 17. Deployment and Delivery

نفذ العمل على development branch مستقل باسم:

feature/clinic-attendance-management

استخدم migrations متوافقة مع SQLite للتطوير وPostgreSQL للإنتاج.

نفذ:

- python manage.py check
- python manage.py makemigrations --check
- python manage.py migrate --plan
- الاختبارات المناسبة لجميع التطبيقات المتأثرة.

اختبر على قاعدة بيانات تجريبية أولاً.

لا تنشر على Railway Production ولا تنفذ migrations على قاعدة الإنتاج قبل الموافقة.

قدم تقريراً نهائياً بالملفات المعدلة ونتائج الاختبارات وصور الواجهات للطبيبة والسكرتيرة وخطة ترحيل البيانات وخطة التراجع.

لا تكتفِ بشرح نظري. نفذ الكود واختبره، مع المحافظة على جميع وظائف النظام الحالية.