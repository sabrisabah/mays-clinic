from django.contrib import admin

from .models import ContourPlan, ContourSession, Device, DeviceSettingField, SessionAuditLog


class DeviceSettingFieldInline(admin.TabularInline):
    model = DeviceSettingField
    extra = 1
    fields = ("label", "field_type", "unit", "choices_text", "is_required", "is_active", "sort_order")


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "default_energy_unit", "is_active", "sort_order")
    list_editable = ("is_active", "sort_order")
    search_fields = ("name",)
    inlines = [DeviceSettingFieldInline]

    def has_delete_permission(self, request, obj=None):
        # لا يُحذف جهاز: يُعطَّل فقط ليبقى سجل الجلسات السابقة سليماً.
        return False


@admin.register(ContourSession)
class ContourSessionAdmin(admin.ModelAdmin):
    list_display = ("patient", "session_number", "session_date", "status", "device_name")
    list_filter = ("status", "procedure_type")
    search_fields = ("patient__file_number", "patient__user__full_name")
    readonly_fields = [f.name for f in ContourSession._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SessionAuditLog)
class SessionAuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "patient", "actor", "action", "session_number")
    readonly_fields = [f.name for f in SessionAuditLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
