from django.contrib import admin

from .models import IVSession


@admin.register(IVSession)
class IVSessionAdmin(admin.ModelAdmin):
    list_display = ("patient", "session_date", "services", "iron_type")
    search_fields = ("patient__file_number", "patient__user__full_name")
