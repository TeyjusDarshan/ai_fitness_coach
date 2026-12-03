"""Pure day arithmetic for the diet agent: totals of a day's food, the checks
a day must pass, household amounts and whole-piece rounding. Ported from the
nightly-plan dry runs (vault: Nightly Meal Plan Check and Food Suggestions).

No I/O. Every number the client sees comes from here or diet/nutrition.py,
never from the model.
"""
from typing import Any, Dict, Iterable, List, Optional

from diet.nutrition import targets_for

# (key in totals, nutrient column, label, decimals)
CHECK_NUTRIENTS = [
    ("kcal", "energy_kcal", "calories", 0),
    ("protein", "protein_g", "protein g", 1),
    ("carbs", "carbs_g", "carbs g", 0),
    ("fibre", "fibre_g", "fibre g", 1),
    ("fat", "fat_g", "fat g", 1),
    ("sat_fat", "saturated_fat_g", "saturated fat g", 1),
]

# Allowed band around the daily target: (below, above) as fractions; None =
# no upper limit. Calories ±10%, protein ≥ 90%, carbs ±15%, fibre ≥ 80%,
# fat ±20%. Saturated fat: at most SAT_FAT_SHARE of the day's calories.
BANDS = {"kcal": (0.10, 0.10), "protein": (0.10, None), "carbs": (0.15, 0.15), "fibre": (0.20, None),
         "fat": (0.20, 0.20)}
SAT_FAT_SHARE = 0.10

PLURAL_UNITS = {"piece": "pieces", "handful": "handfuls", "cup": "cups", "tumbler": "tumblers",
                "bowl": "bowls", "plate": "plates", "slice": "slices", "karandi": "karandis"}


def nutrients_for_grams(per_100g: Dict[str, Any], grams: float) -> Dict[str, float]:
    """The CHECK_NUTRIENTS of `grams` of a food given per 100 g (null = 0)."""
    return {key: float(per_100g.get(column) or 0) * grams / 100 for key, column, _, _ in CHECK_NUTRIENTS}


def from_nutrients(nutrients: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """CHECK_NUTRIENTS out of a stored nutrients dict (meal_log_items.nutrients,
    keyed by column name, already for the whole portion)."""
    nutrients = nutrients or {}
    return {key: float(nutrients.get(column) or 0) for key, column, _, _ in CHECK_NUTRIENTS}


def sum_rows(rows: Iterable[Dict[str, float]]) -> Dict[str, float]:
    totals = {key: 0.0 for key, _, _, _ in CHECK_NUTRIENTS}
    for row in rows:
        for key in totals:
            totals[key] += float(row.get(key) or 0)
    return totals


def day_targets(stored: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """Her targets keyed like the totals (defaults for anything unset)."""
    t = targets_for(stored)
    return {"kcal": t["energy_kcal"], "protein": t["protein_g"], "carbs": t["carbs_g"], "fibre": t["fibre_g"],
            "fat": t["fat_g"]}


def check_day(totals: Dict[str, float], targets: Dict[str, float]) -> List[Dict[str, Any]]:
    """One entry per nutrient: {nutrient, value, target, min, max, ok, message}.
    `message` explains a failure in plain English (None when ok)."""
    out = []
    for key, _, label, dp in CHECK_NUTRIENTS:
        value = round(totals[key], dp)
        if key == "sat_fat":
            limit = SAT_FAT_SHARE * totals["kcal"] / 9
            ok = totals[key] <= limit
            out.append({"nutrient": key, "value": value, "target": None, "min": None, "max": round(limit, 1),
                        "ok": ok, "message": None if ok else
                        f"saturated fat {value:g} g is over its limit of {limit:.1f} g (10% of calories)"})
            continue
        target = targets[key]
        below, above = BANDS[key]
        low, high = target * (1 - below), (target * (1 + above) if above is not None else None)
        message = None
        if totals[key] < low:
            message = f"{label} {value:g} is under the minimum {low:.0f} (target {target:g})"
        elif high is not None and totals[key] > high:
            message = f"{label} {value:g} is over the maximum {high:.0f} (target {target:g})"
        out.append({"nutrient": key, "value": value, "target": target, "min": round(low),
                    "max": round(high) if high is not None else None, "ok": message is None, "message": message})
    return out


def failures(checks: List[Dict[str, Any]]) -> List[str]:
    return [c["message"] for c in checks if not c["ok"]]


def nice_qty(quantity: float) -> str:
    """Rounded to halves: 1, 1.5, 2."""
    q = max(0.5, round(quantity * 2) / 2)
    return str(int(q)) if q == int(q) else f"{q:g}"


def household(food_option: Dict[str, Any], grams: float) -> str:
    """'2 pieces', '1.5 cups' for `grams` of a food_options row, from its
    serving size (serving_quantity serving_unit = serving_grams)."""
    quantity = food_option["serving_quantity"] * grams / food_option["serving_grams"]
    unit = food_option["serving_unit"]
    if quantity > 1:
        unit = PLURAL_UNITS.get(unit, unit)
    return f"{nice_qty(quantity)} {unit}"


def snap_grams(food_option: Dict[str, Any], grams: float) -> float:
    """Countable dishes (serving_unit 'piece': idli, eggs, chapati, fruit) go
    to whole pieces, at least one; anything else is kept, rounded to 5 g."""
    if food_option.get("serving_unit") == "piece":
        per_piece = food_option["serving_grams"] / food_option["serving_quantity"]
        return max(1, round(grams / per_piece)) * per_piece
    return max(5.0, round(grams / 5) * 5)


# --- the shape of a plan (not its nutrients) --------------------------------

MAX_DISHES = {"breakfast": 3, "lunch": 4, "snack": 2, "dinner": 3}
MAX_SERVINGS = 2.0        # an added dish: at most twice its usual serving
MAX_PIECES = 4            # countable dishes (idli, chapati, eggs): at most 4 pieces instead
MAX_NON_EASY_ADDED = 1    # added dishes that take more than 15 minutes
MAX_ADDED_PER_MEAL = 1    # dishes we add to her own plan: spread over her meals, not piled into one


def _name_key(name: Optional[str]) -> str:
    words = "".join(ch.lower() if ch.isalnum() else " " for ch in (name or "")).split()
    return " ".join(word[:-1] if word.endswith("s") and len(word) > 3 else word for word in words)


def _same_dish(a: str, b: str) -> bool:
    """'Idli' vs 'Idli with sambar' -> True (one name's words inside the other's)."""
    if not a or not b:
        return False
    wa, wb = set(a.split()), set(b.split())
    return wa <= wb or wb <= wa


def plan_problems(items: List[Dict[str, Any]], options_by_id: Dict[int, Dict[str, Any]],
                  kind: Optional[str] = None) -> List[str]:
    """Plain-English problems with a plan's shape, [] when fine. `items` are
    resolved plan items ({meal, name, grams, change, food_option_id, ...});
    removed items are ignored. Only dishes we add (change `new`) are held to
    the portion, repeat, prep and meal-fit rules; her own dishes are hers.
    Changing her own plan adds at most one dish per meal (snack included),
    so additions are spread over her meals. Exempt: a `scratch` day (we build
    it whole) and, in a `partial` plan, a main meal she didn't give (we build
    that meal from our dishes)."""
    problems: List[str] = []
    kept = [item for item in items if item.get("change") != "removed"]
    her_meals = {item.get("meal") for item in items if item.get("change") != "new"}
    for meal, limit in MAX_DISHES.items():
        count = sum(1 for item in kept if item.get("meal") == meal)
        if count > limit:
            problems.append(f"{meal} has {count} dishes; at most {limit}")
        added = [item.get("name") or "a dish" for item in kept
                 if item.get("meal") == meal and item.get("change") == "new"]
        built_by_us = kind == "scratch" or (kind == "partial" and meal != "snack" and meal not in her_meals)
        if not built_by_us and len(added) > MAX_ADDED_PER_MEAL:
            problems.append(f"{len(added)} dishes added to {meal} ({', '.join(added)}); add at most "
                            f"{MAX_ADDED_PER_MEAL} per meal and spread the rest over her other meals")
    non_easy = 0
    for item in kept:
        if item.get("change") != "new":
            continue
        name = item.get("name") or "a dish"
        option = options_by_id.get(item.get("food_option_id")) if item.get("food_option_id") else None
        if option:
            if option.get("meals") and item.get("meal") not in option["meals"]:
                problems.append(f"{name} doesn't suit {item.get('meal')} (only {', '.join(option.get('meals') or [])})")
            servings = float(item.get("grams") or 0) / float(option["serving_grams"])
            if option.get("serving_unit") != "piece" and servings > MAX_SERVINGS:
                problems.append(f"{name} {float(item.get('grams') or 0):g} g is over {MAX_SERVINGS:g} servings; "
                                "use a smaller amount or another dish")
            if option.get("serving_unit") == "piece":
                pieces = float(item.get("grams") or 0) / (option["serving_grams"] / option["serving_quantity"])
                if pieces > MAX_PIECES + 0.01:
                    problems.append(f"{name}: {pieces:g} pieces is too many; at most {MAX_PIECES}")
            if option.get("prep_bucket") in ("moderate", "long"):
                non_easy += 1
        key = _name_key(item.get("name"))
        for other in kept:
            if other is item:
                continue
            if _same_dish(key, _name_key(other.get("name"))):
                problems.append(f"{name} repeats {other.get('name')} ({other.get('meal')}); pick a different dish")
                break
        if option and option.get("diet_type") == "egg":
            eggs = [other for other in kept if other is not item and other.get("meal") == item.get("meal")
                    and (options_by_id.get(other.get("food_option_id")) or {}).get("diet_type") == "egg"]
            if eggs:
                problems.append(f"{name} and {eggs[0].get('name')} are both egg dishes at {item.get('meal')}")
    if non_easy > MAX_NON_EASY_ADDED:
        problems.append(f"{non_easy} added dishes take over 15 minutes; at most {MAX_NON_EASY_ADDED}")
    # Each problem once (a pair can be found from both sides).
    return list(dict.fromkeys(problems))
