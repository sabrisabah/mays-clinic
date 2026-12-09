import datetime

from .models import IRON_KEY, IV_SERVICES, SERVICE_KEYS


def validate(data, can_set_iron=True):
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
    # نوع الحديد تكتبه الطبيبة فقط (اختياري).
    iron = str(data.get("iron_type") or "").strip()[:200]
    if can_set_iron:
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


def log(patient, actor, action, session, before=None):
    from .models import IVLog
    before = before or []
    now = session.services
    IVLog.objects.create(
        patient=patient, session_id=session.id, actor=actor, actor_role=actor.role, action=action,
        session_date=session.session_date, services=now, iron_type=session.iron_type,
        added=[k for k in now if k not in before] if action == "update" else [],
        removed=[k for k in before if k not in now] if action == "update" else [])


def serialize_log(l, show_iron):
    return {
        "id": l.id, "action": l.action, "action_label": l.get_action_display(),
        "actor": l.actor.full_name if l.actor else "", "actor_role": l.actor_role,
        "session_date": l.session_date.isoformat() if l.session_date else None,
        "services": l.services, "added": l.added, "removed": l.removed,
        "iron_type": l.iron_type if show_iron else "",
        "at": l.created_at.isoformat(),
    }
