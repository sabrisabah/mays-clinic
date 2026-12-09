import datetime

from .models import IRON_KEY, IV_SERVICES, SERVICE_KEYS


def validate(data):
    errors, clean = {}, {}
    raw = data.get("services")
    services = [s for s in SERVICE_KEYS if isinstance(raw, list) and s in raw]
    if not services:
        errors["services"] = "اختر خدمة واحدة على الأقل"
    clean["services"] = services
    try:
        clean["session_date"] = datetime.date.fromisoformat(str(data.get("session_date") or ""))
    except ValueError:
        errors["session_date"] = "تاريخ غير صالح"
    iron = str(data.get("iron_type") or "").strip()[:200]
    if IRON_KEY in services and not iron:
        errors["iron_type"] = "اكتب نوع الحديد المستخدم"
    clean["iron_type"] = iron if IRON_KEY in services else ""
    clean["notes"] = str(data.get("notes") or "").strip()[:2000]
    return clean, errors


def serialize(s):
    return {
        "id": s.id, "session_date": s.session_date.isoformat(), "services": s.services,
        "iron_type": s.iron_type, "notes": s.notes,
        "created_by": s.created_by.full_name if s.created_by else "",
        "created_at": s.created_at.isoformat(),
    }


def meta():
    return {"services": [{"key": k, "name": n, "desc": d} for k, n, d in IV_SERVICES], "iron_key": IRON_KEY}
