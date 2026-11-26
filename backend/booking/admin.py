from django.contrib import admin

from .models import BookingRequest, BookingRequestEvent, BookingSettings, BookingSettingsChangeLog, StaffNotification


class EventInline(admin.TabularInline):
    model = BookingRequestEvent
    extra = 0
    can_delete = False
    readonly_fields = ("action", "detail", "actor", "created_at")


@admin.register(BookingRequest)
class BookingRequestAdmin(admin.ModelAdmin):
    list_display = ("tracking_code", "full_name", "phone", "visit_type", "requested_date", "status", "payment_status", "created_at")
    list_filter = ("status", "payment_status", "visit_type")
    search_fields = ("tracking_code", "full_name", "phone")
    exclude = ("payment_proof", "client_ip_hash", "idempotency_key")  # proof viewed via the protected staff page
    readonly_fields = ("tracking_code", "created_at", "updated_at")
    inlines = [EventInline]


@admin.register(BookingSettings)
class BookingSettingsAdmin(admin.ModelAdmin):
    list_display = ("online_fee_iqd", "card_number", "appointment_minutes", "updated_by", "updated_at")
    readonly_fields = ("updated_by", "updated_at")

    def has_add_permission(self, request):
        return not BookingSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        if change:
            for f in form.changed_data:
                BookingSettingsChangeLog.objects.create(field=f, old_value=str(form.initial.get(f, "")),
                                                        new_value=str(form.cleaned_data.get(f, "")), changed_by=request.user)
        obj.updated_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(BookingSettingsChangeLog)
class BookingSettingsChangeLogAdmin(admin.ModelAdmin):
    list_display = ("field", "old_value", "new_value", "changed_by", "changed_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


admin.site.register(StaffNotification)
