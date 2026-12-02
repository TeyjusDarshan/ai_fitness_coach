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
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, List, Optional

# --- thresholds (fractions of her target, or of her calories eaten) ----------
KCAL_BAND = 0.10
PROTEIN_UNDER = 0.90
PROTEIN_OVER = 1.50
FIBRE_UNDER = 0.80
SAT_FAT_MAX_SHARE = 0.10
CARBS_UNDER = 0.85
ADDED_SUGAR_MAX_SHARE = 0.10
MIN_FULL_DAYS = 4          # a week with fewer full days gets no nutrition verdict
TOP_CONTRIBUTORS = 3       # ingredients listed per flagged nutrient in the fact sheet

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


@dataclass
class Flag:
    nutrient: str            # one of PRIORITY
    direction: str           # UNDER | OVER | BELOW_BMR
    value: float             # what she ate (day total or full-day weekly average)
    limit: float             # the line she crossed (target × share, BMR, or kcal × share)
    target: Optional[float]  # her target for that nutrient, when it has one

    def as_dict(self) -> Dict[str, Any]:
        raise NotImplementedError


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


def day_totals(logs: List[Dict[str, Any]], day: date, timezone_name: Optional[str] = None) -> DayTotals:
    """Totals of her counted (ready/confirmed) logs for one day."""
    raise NotImplementedError


def added_sugar_of(item: Dict[str, Any]) -> float:
    """Grams of added sugar in one logged dish, from its ingredient rows."""
    raise NotImplementedError


def bmr_for(diet_setup: Optional[Dict[str, Any]], gender: Optional[str], weight_kg: Optional[float]) -> Optional[float]:
    """Mifflin-St Jeor BMR (diet.setup.bmr_of) at `weight_kg`, else at her
    setup weight; None without a setup."""
    raise NotImplementedError


def flags_for(
    totals: Dict[str, float], targets: Dict[str, float], goal: Optional[str],
    bmr: Optional[float], partial: bool = False,
) -> List[Flag]:
    """The flags for one day's totals (or a week's full-day averages), in
    PRIORITY order. `partial` drops every UNDER / BELOW_BMR flag."""
    raise NotImplementedError


def week_facts(
    logs: List[Dict[str, Any]], week_start: date, targets: Dict[str, float], goal: Optional[str],
    bmr: Optional[float], timezone_name: Optional[str] = None,
) -> WeekFacts:
    """Everything the weekly note needs about her food over week_start..+6."""
    raise NotImplementedError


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
        on target: protein 73/72 g, …
        flag 1: <nutrient> <direction>: <value> vs <limit> (<target>)
          source: <ingredient> <share>% — <dish> <n>×, <dish> <n>×[, also <p>% of her protein]
        flag 2: …
        (or "food: not enough full days" / "food: nothing flagged")
    """
    raise NotImplementedError
