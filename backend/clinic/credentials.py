"""Delivering a new patient's login PIN.

Patient accounts are created by clinic staff (the secretary's registration
page, or creating a patient from an online booking request). In both cases
the PIN is generated server-side (utils.generate_patient_password) and sent
straight to the patient's phone over the clinic's WhatsApp bridge — the
secretary never types or sees it on the normal path.

Sending is best-effort: a WhatsApp failure must never undo the account that
was just created, so it's reported back instead, together with the PIN as a
fallback the secretary can relay by hand, and written to the audit log.
"""
from reminders.services.whatsapp import WhatsAppServiceError, normalize_phone, send_via_bridge

from .utils import log_action


def send_new_patient_credentials(actor, patient, full_name, password):
    """Sends the login details to `patient`'s phone. Returns a dict to merge
    into the API response: {"whatsapp_sent": True} on success, otherwise
    {"whatsapp_sent": False, "temp_password": ..., "whatsapp_error": ...}."""
    phone = patient.user.phone
    try:
        send_via_bridge(
            normalize_phone(phone),
            f"مرحباً {full_name}،\n"
            f"تم تسجيلك في نظام عيادة دكتورة ميس الربيعي.\n"
            f"رقم الهاتف: {phone}\n"
            f"كلمة المرور: {password}",
        )
        return {"whatsapp_sent": True}
    except WhatsAppServiceError as exc:
        log_action(
            actor, "patient_registered_whatsapp_failed",
            detail=f"مريض #{patient.file_number} ({phone}): {exc.user_message}",
        )
        return {"whatsapp_sent": False, "temp_password": password, "whatsapp_error": exc.user_message}
