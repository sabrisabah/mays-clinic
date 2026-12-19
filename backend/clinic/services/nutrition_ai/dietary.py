"""Dietary-restriction helpers for the AI nutrition feature.

GLUTEN_TERMS is a best-effort keyword list (Arabic + common Iraqi dishes)
matched as substrings against food names. It is used twice: (1) to hide
gluten-containing foods from the catalogue sent to the AI, and (2) as extra
"allergy" terms so validate_proposal() rejects any proposal that still
contains one. It cannot know a dish's hidden ingredients (sauces, stock,
cross-contamination), so the physician must still review every plan.
"""

GLUTEN_TERMS = [
    "خبز", "صمون", "توست", "رقاق", "تنور", "قمح", "شعير", "شعرية", "برغل",
    "كسكس", "معكرون", "باستا", "سباغيتي", "شوفان", "سميد", "فريكة", "فريك",
    "كليجة", "فتة", "فتّة", "كبة", "تشريب", "باچة", "باجة", "مسگوف بالخبز", "دقيق", "بسكويت", "كيك", "معجنات", "سمون",
    "مناقيش", "بيتزا", "بقلاوة", "كورن فليكس", "حبوب الإفطار", "نودلز",
]


def is_gluten_food_name(name):
    name = (name or "").lower()
    return any(term in name for term in GLUTEN_TERMS)


def gluten_terms_as_allergy_text():
    return "، ".join(GLUTEN_TERMS)


# Common IBS / bloating triggers (low-FODMAP approach), as name keywords.
# Same limits as GLUTEN_TERMS: best-effort, the physician reviews the plan.
IBS_TERMS = [
    "عدس", "حمص", "بزاليا", "مجدرة", "فاصوليا", "فاصولياء", "باقلاء", "باقلا", "باجلا", "لوبيا", "بازلاء", "ماش",
    "بصل", "ثوم", "ملفوف", "لهانة", "قرنابيط", "زهرة", "بروكلي", "فطر",
    "تفاح", "كمثرى", "عرموط", "بطيخ", "رقي", "عنجاص", "مانجو", "مشمش", "خوخ", "عسل",
]


def is_ibs_trigger_food_name(name):
    name = (name or "").lower()
    return any(term in name for term in IBS_TERMS)


def ibs_terms_as_allergy_text():
    return "، ".join(IBS_TERMS)
