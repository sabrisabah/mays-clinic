"""Fixed clinic rules for where certain foods go, enforced server-side after
validation (the prompt asks for the same thing, but the model is not always
reliable, so these rules are applied to the proposal itself):

1. سمك مسگوف is a lunch dish only. If it shows up in any other meal it is
   moved into that day's lunch (or dropped if that day has no lunch).
2. Every dinner includes لبن (زبادي). If a dinner has none, a portion from
   the food catalogue is added (skipped with a warning if the patient's
   recorded allergies cover it or the catalogue has no yogurt).

Quantities are later scaled per day by the validator's calorie correction,
so adding or moving items here does not break the calorie target.
"""

LUNCH = "غداء"
DINNER = "عشاء"
MASGOUF_TERMS = ("مسگوف", "مسكوف")
YOGURT_TERM = "زبادي"
YOGURT_DEFAULT_QTY = {"غم": 150, "مل": 150, "كوب": 1, "قطعة": 1, "ملعقة كبيرة": 6, "ملعقة صغيرة": 18}


def _item_name(item, foods_by_id):
    if item.get("food_id") is not None:
        food = foods_by_id.get(item["food_id"])
        return food.name if food else ""
    return item.get("custom_food_name") or ""


def _is_masgouf(name):
    return any(t in (name or "") for t in MASGOUF_TERMS)


def _find_yogurt(foods_by_id):
    exact = [f for f in foods_by_id.values() if (f.name or "").strip() == "لبن (زبادي)"]
    if exact:
        return exact[0]
    any_ = [f for f in foods_by_id.values() if YOGURT_TERM in (f.name or "")]
    return any_[0] if any_ else None


def apply_meal_rules(meals, foods_by_id, allergens, warnings, text_matches_any):
    """Mutates `meals` (validator's normalized_meals) in place."""
    lunch_by_day = {m["day_number"]: m for m in meals if m["meal_type"] == LUNCH}

    # Rule 1: masgouf only at lunch
    for meal in meals:
        if meal["meal_type"] == LUNCH:
            continue
        keep = []
        for it in meal["items"]:
            name = _item_name(it, foods_by_id)
            if not _is_masgouf(name):
                keep.append(it)
                continue
            lunch = lunch_by_day.get(meal["day_number"])
            if lunch is not None:
                already = any(_is_masgouf(_item_name(x, foods_by_id)) for x in lunch["items"])
                if not already:
                    moved = dict(it)
                    moved["order"] = len(lunch["items"])
                    lunch["items"].append(moved)
                warnings.append(f"اليوم {meal['day_number']}: نُقل \"{name}\" من {meal['meal_type']} إلى الغداء (قاعدة العيادة: المسگوف غداء فقط)")
            else:
                warnings.append(f"اليوم {meal['day_number']}: حُذف \"{name}\" من {meal['meal_type']} (قاعدة العيادة: المسگوف غداء فقط)")
        meal["items"] = keep
    meals[:] = [m for m in meals if m["items"]]

    # Rule 2: yogurt with every dinner
    yogurt = _find_yogurt(foods_by_id)
    blocked = yogurt is not None and text_matches_any(yogurt.name, allergens)
    for meal in meals:
        if meal["meal_type"] != DINNER:
            continue
        if any(YOGURT_TERM in _item_name(it, foods_by_id) for it in meal["items"]):
            continue
        if yogurt is None:
            warnings.append(f"اليوم {meal['day_number']}: العشاء بدون لبن (زبادي) لأن الصنف غير موجود في قائمة الأطعمة")
            continue
        if blocked:
            warnings.append(f"اليوم {meal['day_number']}: لم يُضف لبن (زبادي) للعشاء بسبب حساسية مسجّلة للمريض")
            continue
        meal["items"].append({
            "food_id": yogurt.id, "custom_food_name": "", "is_custom": False,
            "quantity": YOGURT_DEFAULT_QTY.get(yogurt.unit, 1), "unit": yogurt.unit,
            "food_state": "", "alternative_text": "", "instructions": "",
            "patient_visible": True, "order": len(meal["items"]),
        })
