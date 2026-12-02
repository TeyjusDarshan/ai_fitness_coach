"""What her food says about her day and her week (pure, no I/O): the flag
rules shared by the daily 22:00 text (voice_processor/diet_daily.py) and the
weekly Sunday 20:00 voice note (voice_processor/diet_weekly.py).

Flags, in priority order (the coach's list):
1. calories — maintain: over or under; lose: over, or below her BMR;
   gain: under. Band: KCAL_BAND of her target.
2. protein — under PROTEIN_UNDER or over PROTEIN_OVER of target.
3. fibre — under FIBRE_UNDER of target.
4. saturated fat — over SAT_FAT_MAX_SHARE of her calories eaten.
5. carbs — under CARBS_UNDER of target (not when calories are already
   flagged under: same root cause).
6. added sugar — over ADDED_SUGAR_MAX_SHARE of her calories eaten.
Total fat and carbs-over are deliberately not flagged.

A **full day** has breakfast, lunch and dinner each logged or said skipped
(meal_reminders.logged_meals). A day with a `needs_review` dish (no
nutrients) can't be judged. A **partial** day (the 22:00 text with a meal
missing) keeps the "over" flags and drops the "under" ones.

Added sugar = sugar_g of ingredients whose reference `category` is in
ADDED_SUGAR_CATEGORIES, or whose name is in ADDED_SUGAR_NAMES (compared with
diet.nutrition.name_key). Jaggery counts; fruit and milk sugar don't.

Inputs are meal logs as diet.repository.DietRepository.list_meal_logs returns
them (LOG_SELECT: items with `nutrients`, ingredient rows with `grams` and the
joined reference row incl. `name`, `category`, `sugar_g`).
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from diet.nutrition import MEALS, name_key
from diet.repository import REFERENCE_TABLE
from diet.service import COUNTED_STATUSES
from diet.setup import bmr_of
from voice_processor.meal_reminders import logged_meals, meal_by_time

# --- thresholds (fractions of her target, or of her calories eaten) ----------
KCAL_BAND = 0.10
PROTEIN_UNDER = 0.90
PROTEIN_OVER = 1.50
FIBRE_UNDER = 0.80
SAT_FAT_MAX_SHARE = 0.10
CARBS_UNDER = 0.85
ADDED_SUGAR_MAX_SHARE = 0.10
# Saturated fat and added sugar are judged as a share of what she ate, which
# is noise on a near-empty day (one chutney = "over"): judged from this much.
SHARE_FLAG_MIN_KCAL = 400
MIN_FULL_DAYS = 4          # a week with fewer full days gets no nutrition verdict
TOP_CONTRIBUTORS = 3       # ingredients listed per flagged nutrient in the fact sheet
PROTEIN_HINT_SHARE = 0.10  # a source this big a share of her protein gets the "also N% of her protein" hint

ADDED_SUGAR_CATEGORIES = ("sweetener", "sweetener_alt")
ADDED_SUGAR_NAMES = (
    "Condensed milk", "Jam", "Chocolate", "Chocolate spread", "Tomato ketchup",
    "Malt powder (Horlicks/Boost, dry)", "Coconut sugar",
)

# --- flag ids (also the jsonb stored on diet_daily_summaries / diet_weekly_notes)
KCAL, PROTEIN, FIBRE, SAT_FAT, CARBS, ADDED_SUGAR = (
    "energy_kcal", "protein_g", "fibre_g", "saturated_fat_g", "carbs_g", "added_sugar_g",
)
PRIORITY = (KCAL, PROTEIN, FIBRE, SAT_FAT, CARBS, ADDED_SUGAR)
UNDER, OVER, BELOW_BMR = "under", "over", "below_bmr"

# The totals a day carries: the five Food-screen macros + the two extras.
DAY_KEYS = ("energy_kcal", "protein_g", "carbs_g", "fat_g", "fibre_g", "saturated_fat_g", "added_sugar_g")


FULL_DAY_MEALS = ("breakfast", "lunch", "dinner")
USUAL_FOODS = 8            # dishes listed under "usual foods"
# Reference categories that say what kind of eater she is (everything else is veg).
NON_VEG_CATEGORIES = ("meat", "poultry_game", "seafood_extra", "dried_fish", "organ_bone")
EGG_CATEGORIES = ("egg",)
_ADDED_SUGAR_NAME_KEYS = frozenset(name_key(name) for name in ADDED_SUGAR_NAMES)
_FLAG_KEYS = ("energy_kcal", "protein_g", "carbs_g", "fibre_g", "saturated_fat_g")
_ON_TARGET_KEYS = ("energy_kcal", "protein_g", "fibre_g", "carbs_g", "fat_g")
_LABELS = {KCAL: "calories", PROTEIN: "protein", FIBRE: "fibre", SAT_FAT: "saturated fat", CARBS: "carbs",
           ADDED_SUGAR: "added sugar", "fat_g": "fat"}
_UNITS = {KCAL: "kcal"}


@dataclass
class Flag:
    nutrient: str            # one of PRIORITY
    direction: str           # UNDER | OVER | BELOW_BMR
    value: float             # what she ate (day total or full-day weekly average)
    limit: float             # the line she crossed (target × share, BMR, or kcal × share)
    target: Optional[float]  # her target for that nutrient, when it has one

    def as_dict(self) -> Dict[str, Any]:
        digits = 0 if self.nutrient == KCAL else 1
        return {
            "nutrient": self.nutrient, "direction": self.direction,
            "value": round(float(self.value), digits), "limit": round(float(self.limit), digits),
            "target": None if self.target is None else round(float(self.target), digits),
        }


@dataclass
class DayTotals:
    day: date
    totals: Dict[str, float]          # DAY_KEYS
    meals_logged: List[str]           # incl. meals said skipped
    missing_meals: List[str]          # breakfast/lunch/dinner not covered
    full: bool                        # breakfast, lunch, dinner all covered
    judgeable: bool                   # False when a dish needs_review
    dishes: List[Dict[str, Any]] = field(default_factory=list)  # [{name, meal, quantity, unit}]


@dataclass
class Contributor:
    ingredient: str
    amount: float            # of the nutrient, summed over the week
    share: float             # of the week's total of that nutrient (0..1)
    dishes: Dict[str, int]   # raw dish name -> times it carried this ingredient
    protein_share: float     # this ingredient's share of her week's protein (trade-off hint)


@dataclass
class WeekFacts:
    week_start: date
    days_logged: int
    full_days: int
    enough_data: bool                       # full_days >= MIN_FULL_DAYS
    averages: Dict[str, float]              # DAY_KEYS, over full judgeable days
    targets: Dict[str, float]               # diet.nutrition.targets_for(...)
    flags: List[Flag]                       # in PRIORITY order; empty when not enough_data
    contributors: Dict[str, List[Contributor]]  # flagged nutrient -> top ingredients
    usual_foods: List[Dict[str, Any]]       # [{name, times}] her most-logged dishes
    # Animal foods seen this week ({"non-veg": [names], "egg": [names]}); lets
    # render_fact_sheet say what she eats without re-reading the logs.
    animal_foods: Dict[str, List[str]] = field(default_factory=dict)


def _counted(logs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [log for log in logs if log.get("status") in COUNTED_STATUSES]


def _logged_for(log: Dict[str, Any]) -> str:
    return str(log.get("logged_for") or "")[:10]


def _reference_of(row: Dict[str, Any]) -> Dict[str, Any]:
    """The reference row joined onto an ingredient row (PostgREST names it
    after the table; a plain `reference` key is accepted too)."""
    return row.get(REFERENCE_TABLE) or row.get("reference") or {}


def _is_added_sugar(reference: Dict[str, Any]) -> bool:
    return (reference.get("category") in ADDED_SUGAR_CATEGORIES
            or name_key(reference.get("name") or "") in _ADDED_SUGAR_NAME_KEYS)


def _per_100(row: Dict[str, Any], column: str) -> float:
    """Grams (or kcal) of `column` in this ingredient row; unknown counts 0."""
    return float(row.get("grams") or 0) * float(_reference_of(row).get(column) or 0) / 100


def day_totals(logs: List[Dict[str, Any]], day: date, timezone_name: Optional[str] = None) -> DayTotals:
    """Totals of her counted (ready/confirmed) logs for one day."""
    todays = [log for log in _counted(logs) if _logged_for(log) == day.isoformat()]
    totals = {key: 0.0 for key in DAY_KEYS}
    dishes: List[Dict[str, Any]] = []
    judgeable = True
    for log in todays:
        for item in log.get("meal_log_items") or []:
            judgeable = judgeable and not item.get("needs_review")
            for key in DAY_KEYS[:-1]:
                totals[key] += float((item.get("nutrients") or {}).get(key) or 0)
            totals[ADDED_SUGAR] += added_sugar_of(item)
            dishes.append({
                "name": (item.get("dish_name") or "").strip(),
                "meal": item.get("meal") or meal_by_time(log["created_at"], timezone_name),
                "quantity": item.get("quantity"), "unit": item.get("unit"),
            })
    covered = logged_meals(todays, timezone_name)
    missing = [meal for meal in FULL_DAY_MEALS if meal not in covered]
    return DayTotals(
        day=day, totals=totals, meals_logged=[meal for meal in MEALS if meal in covered],
        missing_meals=missing, full=not missing, judgeable=judgeable, dishes=dishes,
    )


def added_sugar_of(item: Dict[str, Any]) -> float:
    """Grams of added sugar in one logged dish, from its ingredient rows."""
    return sum(
        _per_100(row, "sugar_g") for row in item.get("meal_log_item_ingredients") or []
        if _is_added_sugar(_reference_of(row))
    )


def bmr_for(diet_setup: Optional[Dict[str, Any]], gender: Optional[str], weight_kg: Optional[float]) -> Optional[float]:
    """Mifflin-St Jeor BMR (diet.setup.bmr_of) at `weight_kg`, else at her
    setup weight; None without a setup."""
    setup = diet_setup or {}
    weight = weight_kg or setup.get("weight_kg")
    if not (setup.get("height_cm") and setup.get("age") and weight):
        return None
    return bmr_of(setup["height_cm"], weight, setup["age"], gender)


def flags_for(
    totals: Dict[str, float], targets: Dict[str, float], goal: Optional[str],
    bmr: Optional[float], partial: bool = False,
) -> List[Flag]:
    """The flags for one day's totals (or a week's full-day averages), in
    PRIORITY order. `partial` drops every UNDER / BELOW_BMR flag."""
    flags: List[Flag] = []
    kcal = totals.get(KCAL, 0.0)

    def add(nutrient: str, direction: str, limit: float, target: Optional[float]) -> None:
        flags.append(Flag(nutrient, direction, totals.get(nutrient, 0.0), limit, target))

    kcal_target = targets.get(KCAL)
    kcal_flag = None
    if kcal_target:
        # An unknown goal is judged like maintain.
        if goal != "gain" and kcal > kcal_target * (1 + KCAL_BAND):
            kcal_flag = (OVER, kcal_target * (1 + KCAL_BAND))
        elif goal == "lose":
            if bmr and kcal < bmr:
                kcal_flag = (BELOW_BMR, bmr)
        elif kcal < kcal_target * (1 - KCAL_BAND):
            kcal_flag = (UNDER, kcal_target * (1 - KCAL_BAND))
    if kcal_flag:
        add(KCAL, kcal_flag[0], kcal_flag[1], kcal_target)

    protein_target = targets.get(PROTEIN)
    if protein_target:
        if totals.get(PROTEIN, 0.0) < protein_target * PROTEIN_UNDER:
            add(PROTEIN, UNDER, protein_target * PROTEIN_UNDER, protein_target)
        elif totals.get(PROTEIN, 0.0) > protein_target * PROTEIN_OVER:
            add(PROTEIN, OVER, protein_target * PROTEIN_OVER, protein_target)

    fibre_target = targets.get(FIBRE)
    if fibre_target and totals.get(FIBRE, 0.0) < fibre_target * FIBRE_UNDER:
        add(FIBRE, UNDER, fibre_target * FIBRE_UNDER, fibre_target)

    # Fat-based limits are shares of the calories she actually ate.
    if kcal >= SHARE_FLAG_MIN_KCAL and totals.get(SAT_FAT, 0.0) * 9 > SAT_FAT_MAX_SHARE * kcal:
        add(SAT_FAT, OVER, SAT_FAT_MAX_SHARE * kcal / 9, None)

    carbs_target = targets.get(CARBS)
    low_calories = kcal_flag is not None and kcal_flag[0] in (UNDER, BELOW_BMR)
    if carbs_target and not low_calories and totals.get(CARBS, 0.0) < carbs_target * CARBS_UNDER:
        add(CARBS, UNDER, carbs_target * CARBS_UNDER, carbs_target)

    if kcal >= SHARE_FLAG_MIN_KCAL and totals.get(ADDED_SUGAR, 0.0) * 4 > ADDED_SUGAR_MAX_SHARE * kcal:
        add(ADDED_SUGAR, OVER, ADDED_SUGAR_MAX_SHARE * kcal / 4, None)

    if partial:
        flags = [flag for flag in flags if flag.direction == OVER]
    return flags


def _contributors(items: List[Dict[str, Any]], nutrient: str) -> List[Contributor]:
    """Where `nutrient` came from over these dishes: the top ingredients by
    amount. Added sugar counts only added-sugar ingredients."""
    column = "sugar_g" if nutrient == ADDED_SUGAR else nutrient
    amounts: Dict[str, float] = {}
    protein: Dict[str, float] = {}
    dishes: Dict[str, Counter] = {}
    protein_total = 0.0
    for item in items:
        dish = (item.get("dish_name") or "").strip()
        seen = set()
        for row in item.get("meal_log_item_ingredients") or []:
            reference = _reference_of(row)
            name = reference.get("name") or row.get("ingredient_name")
            if not name:
                continue
            protein_total += _per_100(row, PROTEIN)
            if nutrient == ADDED_SUGAR and not _is_added_sugar(reference):
                continue
            amount = _per_100(row, column)
            amounts[name] = amounts.get(name, 0.0) + amount
            protein[name] = protein.get(name, 0.0) + _per_100(row, PROTEIN)
            if amount > 0 and name not in seen:
                seen.add(name)
                dishes.setdefault(name, Counter())[dish] += 1
    total = sum(amount for amount in amounts.values() if amount > 0)
    ranked = sorted((name for name, amount in amounts.items() if amount > 0), key=lambda n: -amounts[n])
    return [
        Contributor(
            ingredient=name, amount=amounts[name], share=amounts[name] / total,
            dishes=dict(dishes[name].most_common()),
            protein_share=protein[name] / protein_total if protein_total else 0.0,
        )
        for name in ranked[:TOP_CONTRIBUTORS]
    ]


def _animal_foods(items: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    seen: Dict[str, List[str]] = {}
    for item in items:
        for row in item.get("meal_log_item_ingredients") or []:
            reference = _reference_of(row)
            kind = ("non-veg" if reference.get("category") in NON_VEG_CATEGORIES
                    else "egg" if reference.get("category") in EGG_CATEGORIES else None)
            name = reference.get("name")
            if kind and name and name not in seen.setdefault(kind, []):
                seen[kind].append(name)
    return {kind: names for kind, names in seen.items() if names}


def week_facts(
    logs: List[Dict[str, Any]], week_start: date, targets: Dict[str, float], goal: Optional[str],
    bmr: Optional[float], timezone_name: Optional[str] = None,
) -> WeekFacts:
    """Everything the weekly note needs about her food over week_start..+6."""
    days = [week_start + timedelta(days=offset) for offset in range(7)]
    wanted = {day.isoformat() for day in days}
    counted = [log for log in _counted(logs) if _logged_for(log) in wanted]
    by_day: Dict[str, List[Dict[str, Any]]] = {}
    for log in counted:
        by_day.setdefault(_logged_for(log), []).append(log)

    full = [
        totals for totals in (day_totals(by_day[day.isoformat()], day, timezone_name)
                              for day in days if day.isoformat() in by_day)
        if totals.full and totals.judgeable
    ]
    averages = {key: sum(day.totals[key] for day in full) / len(full) if full else 0.0 for key in DAY_KEYS}
    enough = len(full) >= MIN_FULL_DAYS
    flags = flags_for(averages, targets, goal, bmr) if enough else []

    # Contributors look at the whole week, not just the full days.
    items = [item for log in counted for item in log.get("meal_log_items") or [] if not item.get("needs_review")]
    contributors = {flag.nutrient: _contributors(items, flag.nutrient) for flag in flags}
    dish_counts = Counter(
        (item.get("dish_name") or "").strip() for log in counted for item in log.get("meal_log_items") or []
    )
    dish_counts.pop("", None)
    return WeekFacts(
        week_start=week_start, days_logged=len(by_day), full_days=len(full), enough_data=enough,
        averages=averages, targets=targets, flags=flags, contributors=contributors,
        usual_foods=[{"name": name, "times": times} for name, times in dish_counts.most_common(USUAL_FOODS)],
        animal_foods=_animal_foods(items),
    )


def _num(value: float, digits: int = 1) -> str:
    text = f"{round(float(value), digits):.{digits}f}"
    return text.rstrip("0").rstrip(".") if digits else text


def _amount(nutrient: str, value: float) -> str:
    return f"{_num(value, 0)} kcal" if nutrient == KCAL else f"{_num(value)} g"


def _eats_line(facts: WeekFacts) -> str:
    non_veg, egg = facts.animal_foods.get("non-veg", []), facts.animal_foods.get("egg", [])
    if non_veg:
        kind, seen = "non-veg", non_veg + egg
    elif egg:
        kind, seen = "egg", egg
    else:
        kind, seen = "veg", []
    text = f"eats: {kind}" + (f" (seen: {', '.join(name.lower() for name in seen[:5])})" if seen else "")
    if facts.usual_foods:
        text += "; usual foods: " + ", ".join(f"{food['name']} {food['times']}×" for food in facts.usual_foods)
    return text


def _weight_line(weight_week: Optional[Dict[str, Any]]) -> str:
    if not weight_week:
        return "weight: no weekly result"
    parts = [str(weight_week.get("outcome") or "no outcome")]
    if weight_week.get("classification"):
        parts[0] += f" ({weight_week['classification']})"
    if weight_week.get("avg_kg") is not None:
        parts.append(f"this week avg {_num(weight_week['avg_kg'])} kg")
    if weight_week.get("previous_avg_kg") is not None:
        parts.append(f"last week {_num(weight_week['previous_avg_kg'])} kg")
    if weight_week.get("change_kg") is not None:
        text = f"change {float(weight_week['change_kg']):+.1f} kg"
        if weight_week.get("expected_kg") is not None:
            text += f" (expected {float(weight_week['expected_kg']):+.1f})"
        parts.append(text)
    if weight_week.get("readings") is not None:
        parts.append(f"{weight_week['readings']} readings")
    return "weight: " + ", ".join(parts)


def _flag_lines(number: int, flag: Flag, contributors: List[Contributor]) -> List[str]:
    label = _LABELS[flag.nutrient]
    direction = "below her BMR" if flag.direction == BELOW_BMR else flag.direction
    line = f"flag {number}: {label} {direction}: {_amount(flag.nutrient, flag.value)} vs {_amount(flag.nutrient, flag.limit)}"
    if flag.target is not None:
        line += f" (target {_amount(flag.nutrient, flag.target)})"
    lines = [line]
    for contributor in contributors:
        dishes = ", ".join(f"{dish} {times}×" for dish, times in contributor.dishes.items())
        source = f"  source: {contributor.ingredient} {round(contributor.share * 100)}% — {dishes}"
        if flag.nutrient != PROTEIN and contributor.protein_share >= PROTEIN_HINT_SHARE:
            source += f", also {round(contributor.protein_share * 100)}% of her protein"
        lines.append(source)
    return lines


def render_fact_sheet(
    facts: WeekFacts, weight_week: Optional[Dict[str, Any]], client: Dict[str, Any],
) -> str:
    """The plain-text input to the weekly Sonnet call (English, one fact per
    line, no JSON). Sections, in order:

        client: <name>, goal <goal>, <gender>
        eats: <veg / egg / non-veg as seen in her logs>; usual foods: idli 8×, egg 10×, …
        weight: <weight_weeks outcome, this week's avg, last week's, change, readings>
                (or "weight: no weekly result")
        food week: <full_days> full days of <days_logged> logged
        not flagged: protein 73/72 g, … (within the rules, not necessarily exactly on target)
        flag 1: <nutrient> <direction>: <value> vs <limit> (<target>)
          source: <ingredient> <share>% — <dish> <n>×, <dish> <n>×[, also <p>% of her protein]
        flag 2: …
        (or "food: not enough full days" / "food: nothing flagged")
    """
    setup = client.get("diet_setup") or {}
    goal = client.get("weight_goal") or setup.get("goal") or "unknown"
    lines = [
        f"client: {client.get('name') or 'unknown'}, goal {goal}, {client.get('gender') or 'gender unknown'}",
        _eats_line(facts),
        _weight_line(weight_week),
        f"food week: {facts.full_days} full days of {facts.days_logged} logged",
    ]
    if not facts.enough_data:
        lines.append(f"food: not enough full days ({facts.full_days} of 7; needs {MIN_FULL_DAYS})")
        return "\n".join(lines)
    flagged = {flag.nutrient for flag in facts.flags}
    on_target = [
        f"{_LABELS[key]} {_num(facts.averages[key], 0 if key == KCAL else 1)}"
        f"/{_num(facts.targets[key], 0 if key == KCAL else 1)} {_UNITS.get(key, 'g')}"
        for key in _ON_TARGET_KEYS if key not in flagged and facts.targets.get(key)
    ]
    if on_target:
        lines.append("not flagged: " + ", ".join(on_target))
    if not facts.flags:
        lines.append("food: nothing flagged")
    for number, flag in enumerate(facts.flags, 1):
        lines.extend(_flag_lines(number, flag, facts.contributors.get(flag.nutrient, [])))
    return "\n".join(lines)
