import hashlib
import io
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.files.base import ContentFile
from django.utils import timezone
from PIL import Image, ImageOps, UnidentifiedImageError

BAGHDAD = ZoneInfo("Asia/Baghdad")

GOVERNORATES = [
    "بغداد", "البصرة", "نينوى", "أربيل", "النجف", "كربلاء", "بابل", "الأنبار", "ديالى",
    "ذي قار", "السليمانية", "صلاح الدين", "كركوك", "واسط", "ميسان", "المثنى", "القادسية",
    "دهوك", "حلبجة", "خارج العراق",
]

_DIGIT_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def to_latin_digits(value):
    return str(value or "").translate(_DIGIT_MAP)


def normalize_iraqi_phone(raw):
    """Accepts 07XXXXXXXXX, 7XXXXXXXXX, 9647XXXXXXXXX, +9647…, 009647…
    (Arabic or Latin digits, spaces/dashes ignored). Returns +9647XXXXXXXXX
    or None if it isn't an Iraqi mobile number."""
    s = to_latin_digits(raw).strip()
    s = re.sub(r"[\s\-().]", "", s)
    if s.startswith("+"):
        s = s[1:]
    elif s.startswith("00"):
        s = s[2:]
    if not s.isdigit():
        return None
    if s.startswith("964"):
        s = s[3:]
    if s.startswith("0"):
        s = s[1:]
    if not re.fullmatch(r"7\d{9}", s):
        return None
    return "+964" + s


def phone_match_key(raw):
    """Last 10 digits (7XXXXXXXXX) — used to find existing patients whose
    phone may be stored as 07…, +964… etc."""
    digits = re.sub(r"\D", "", to_latin_digits(raw))
    return digits[-10:] if len(digits) >= 10 else digits


def baghdad_today():
    return timezone.now().astimezone(BAGHDAD).date()


def hash_ip(request):
    ip = (request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0].strip()
          or request.META.get("REMOTE_ADDR", ""))
    return hashlib.sha256((settings.SECRET_KEY + "|" + ip).encode()).hexdigest()


# ---- Payment proof images ----
MAX_PROOF_BYTES = 5 * 1024 * 1024
ALLOWED_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
MAX_PIXELS = 40_000_000


class ProofError(ValueError):
    pass


def sanitize_proof_image(uploaded):
    """Checks the real content (not the extension), re-encodes the image
    (dropping EXIF/metadata) and returns (ContentFile, ext)."""
    if uploaded.size > MAX_PROOF_BYTES:
        raise ProofError("حجم الصورة أكبر من 5 ميغابايت")
    data = uploaded.read()
    if len(data) > MAX_PROOF_BYTES:
        raise ProofError("حجم الصورة أكبر من 5 ميغابايت")
    try:
        probe = Image.open(io.BytesIO(data))
        fmt = probe.format
        probe.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ProofError("الملف ليس صورة صالحة. المسموح: JPG أو PNG أو WebP")
    if fmt not in ALLOWED_FORMATS:
        raise ProofError("نوع الصورة غير مسموح. المسموح: JPG أو PNG أو WebP")
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:
            raise ProofError("أبعاد الصورة كبيرة جداً")
        img.load()
        img = ImageOps.exif_transpose(img)
    except ProofError:
        raise
    except Exception:
        raise ProofError("تعذرت قراءة الصورة")

    out = io.BytesIO()
    if fmt == "PNG":
        if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
            img = img.convert("RGBA")
        img.save(out, format="PNG", optimize=True)  # no info/exif passed
    elif fmt == "WEBP":
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA" if "A" in img.mode else "RGB")
        img.save(out, format="WEBP", quality=88)
    else:
        img = img.convert("RGB")
        img.save(out, format="JPEG", quality=88, optimize=True)
    ext = ALLOWED_FORMATS[fmt]
    return ContentFile(out.getvalue(), name=f"proof.{ext}"), ext


# ---- Appointment time convention ----
# The existing AppointmentView/RegisterView store the clinic wall-clock time
# with timezone.make_aware(...) under TIME_ZONE="UTC", and the reminder
# autofill formats visit_date without conversion. To stay consistent with
# every other appointment (conflict checks + reminder text), bookings use
# the exact same convention: the Baghdad wall-clock time the secretary
# picks is stored as that same clock time.
def clinic_datetime(d, t):
    return timezone.make_aware(datetime.combine(d, t), timezone.get_default_timezone())


def clinic_wallclock(dt):
    """Inverse of clinic_datetime — the Baghdad clock time as entered."""
    if dt is None:
        return None
    return timezone.localtime(dt, timezone.get_default_timezone())


def appointment_window(start, minutes):
    return start - timedelta(minutes=minutes), start + timedelta(minutes=minutes)
