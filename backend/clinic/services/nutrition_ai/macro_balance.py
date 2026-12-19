"""Server-side macro balancing for AI proposals.

The model picks good foods but is poor at arithmetic: real proposals came
back with fat +59% and carbs -28% even though calories were on target. Here
each day's catalogue-item quantities are adjusted so protein / carbs / fat
move toward the physician's targets: an item rich in a macro that is over
target is reduced, one rich in a macro that is under target is increased.
Every item stays within 0.4x-2.5x of what the model chose, so the meal still
looks like the model's meal. The validator's per-day calorie scaling runs
afterwards and lands calories exactly on target.
"""

MIN_FACTOR, MAX_FACTOR = 0.4, 2.5
PIECE_UNITS = {"قطعة", "كوب", "ملعقة كبيرة", "ملعقة صغيرة"}


def round_quantity(qty, unit):
    """Practical amounts: grams/ml to the nearest 5, pieces/cups/spoons to 0.5."""
    if unit in PIECE_UNITS:
        return max(0.5, round(qty * 2) / 2)
    return max(5, round(qty / 5) * 5)


def balance_day(items, foods_by_id, targets, iterations=80):
    tp, tc, tf = targets.get("protein") or 0, targets.get("carbs") or 0, targets.get("fat") or 0
    if not (tp and tc and tf):
        return
    real = [it for it in items if not it["is_custom"]]
    if not real:
        return
    base = [it["quantity"] for it in real]
    per_unit = [(foods_by_id[it["food_id"]].protein_per_unit or 0,
                 foods_by_id[it["food_id"]].carbs_per_unit or 0,
                 foods_by_id[it["food_id"]].fat_per_unit or 0) for it in real]
    factors = [1.0] * len(real)
    for _ in range(iterations):
        P = sum(f * q * p for f, q, (p, c, fa) in zip(factors, base, per_unit))
        C = sum(f * q * c for f, q, (p, c, fa) in zip(factors, base, per_unit))
        F = sum(f * q * fa for f, q, (p, c, fa) in zip(factors, base, per_unit))
        if min(P, C, F) <= 0:
            return
        rp, rc, rf = tp / P, tc / C, tf / F
        if max(abs(rp - 1), abs(rc - 1), abs(rf - 1)) < 0.03:
            break
        for i, (p, c, fa) in enumerate(per_unit):
            ep, ec, ef = 4 * p, 4 * c, 9 * fa
            tot = ep + ec + ef
            if tot <= 0:
                continue
            ratio = (rp ** (ep / tot) * rc ** (ec / tot) * rf ** (ef / tot)) ** 0.5
            factors[i] = min(MAX_FACTOR, max(MIN_FACTOR, factors[i] * ratio))
    for it, f, q in zip(real, factors, base):
        it["quantity"] = q * f


def balance_macros(meals, foods_by_id, targets):
    by_day = {}
    for meal in meals:
        by_day.setdefault(meal["day_number"], []).extend(meal["items"])
    for items in by_day.values():
        balance_day(items, foods_by_id, targets)
