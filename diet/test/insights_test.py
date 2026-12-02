from datetime import date

import pytest

from diet import insights
from diet.insights import (ADDED_SUGAR, BELOW_BMR, CARBS, FIBRE, KCAL, OVER, PROTEIN, SAT_FAT, UNDER, Flag,
                           added_sugar_of, bmr_for, day_totals, flags_for, render_fact_sheet, week_facts)
from diet.nutrition import NUTRIENTS
from diet.repository import REFERENCE_TABLE

MONDAY = date(2026, 11, 16)
TARGETS = {"energy_kcal": 1800, "protein_g": 60, "fibre_g": 25, "carbs_g": 225, "fat_g": 60}

COCONUT = {"name": "Fresh coconut (grated)", "category": "coconut", "energy_kcal": 354, "protein_g": 3.3,
           "carbs_g": 15.2, "fibre_g": 9, "fat_g": 33.5, "saturated_fat_g": 29.7, "sugar_g": 6.2}
EGG = {"name": "Egg", "category": "egg", "energy_kcal": 143, "protein_g": 12.6, "fat_g": 9.5,
       "saturated_fat_g": 3.1, "sugar_g": 0.4}
JAGGERY = {"name": "Jaggery", "category": "sweetener", "energy_kcal": 383, "carbs_g": 98, "sugar_g": 97}
MILK = {"name": "Milk", "category": "dairy", "energy_kcal": 60, "protein_g": 3.2, "carbs_g": 4.8, "sugar_g": 4.8}
KETCHUP = {"name": "Tomato ketchup", "category": "condiment", "energy_kcal": 100, "carbs_g": 25, "sugar_g": 22}
RICE = {"name": "Raw white rice", "category": "carb", "energy_kcal": 350, "protein_g": 7, "carbs_g": 78,
        "fibre_g": 1, "sugar_g": 0}
CHICKEN = {"name": "Chicken", "category": "poultry_game", "energy_kcal": 165, "protein_g": 31,
           "saturated_fat_g": 1, "fat_g": 3.6}
OATS = {"name": "Oats", "category": "grain", "energy_kcal": 380, "protein_g": 13, "carbs_g": 67, "fibre_g": 10}


def item(dish, ingredients, meal="lunch", nutrients=None, **fields):
    """A logged dish as LOG_SELECT returns it; its nutrients are summed from the ingredients."""
    rows = [{"grams": grams, REFERENCE_TABLE: ref} for ref, grams in ingredients]
    totals = {key: 0.0 for key in NUTRIENTS}
    for ref, grams in ingredients:
        for key in NUTRIENTS:
            totals[key] += float(ref.get(key) or 0) * grams / 100
    return {"dish_name": dish, "meal": meal, "quantity": 1, "unit": "bowl", "needs_review": False,
            "nutrients": totals if nutrients is None else nutrients, "meal_log_item_ingredients": rows, **fields}


def log(day, *items, status="ready", skipped=(), created_at=None, **fields):
    return {"status": status, "logged_for": day.isoformat(), "skipped_meals": list(skipped),
            "created_at": created_at or f"{day.isoformat()}T05:00:00+00:00", "meal_log_items": list(items), **fields}


def flat(nutrient_totals):
    return {key: 0.0 for key in insights.DAY_KEYS} | nutrient_totals


def directions(flags):
    return [(f.nutrient, f.direction) for f in flags]


# --- added sugar ---------------------------------------------------------------------

def test_jaggery_counts_as_added_sugar_but_milk_does_not():
    tea = item("Tea", [(MILK, 100), (JAGGERY, 10)], meal="breakfast")
    assert added_sugar_of(tea) == pytest.approx(9.7)


def test_named_added_sugars_count_whatever_their_category_and_unknown_sugar_is_zero():
    assert added_sugar_of(item("Dosa with ketchup", [(KETCHUP, 20)])) == pytest.approx(4.4)
    assert added_sugar_of(item("Raw rice", [(RICE, 50)])) == 0
    assert added_sugar_of(item("Oats", [(OATS, 50)])) == 0          # sugar_g missing -> 0
    assert insights.ADDED_SUGAR_NAMES and "Jam" in insights.ADDED_SUGAR_NAMES


def test_added_sugar_reads_a_plain_reference_key_too():
    row = {"grams": 10, "reference": JAGGERY}
    assert added_sugar_of({"meal_log_item_ingredients": [row]}) == pytest.approx(9.7)


# --- bmr -------------------------------------------------------------------------------

def test_bmr_for_uses_the_given_weight_else_the_setup_weight():
    setup = {"height_cm": 160, "age": 30, "weight_kg": 70}
    assert bmr_for(setup, "female", None) == pytest.approx(10 * 70 + 6.25 * 160 - 5 * 30 - 161)
    assert bmr_for(setup, "female", 65) == pytest.approx(10 * 65 + 6.25 * 160 - 5 * 30 - 161)


def test_bmr_for_is_none_without_setup_or_height_or_age():
    assert bmr_for(None, "female", 60) is None
    assert bmr_for({"age": 30, "weight_kg": 60}, "female", None) is None
    assert bmr_for({"height_cm": 160, "weight_kg": 60}, "female", None) is None
    assert bmr_for({"height_cm": 160, "age": 30}, "female", None) is None


# --- flags -----------------------------------------------------------------------------

def test_maintain_flags_over_and_under_calories():
    over = flags_for(flat({KCAL: 2000, PROTEIN: 60, FIBRE: 25, CARBS: 225}), TARGETS, "maintain", None)
    assert directions(over) == [(KCAL, OVER)]
    assert over[0].limit == pytest.approx(1980) and over[0].target == 1800 and over[0].value == 2000
    under = flags_for(flat({KCAL: 1600, PROTEIN: 60, FIBRE: 25, CARBS: 225}), TARGETS, "maintain", None)
    assert directions(under) == [(KCAL, UNDER)] and under[0].limit == pytest.approx(1620)
    assert flags_for(flat({KCAL: 1800, PROTEIN: 60, FIBRE: 25, CARBS: 225}), TARGETS, "maintain", None) == []


def test_unknown_goal_is_judged_like_maintain():
    for goal in (None, "something"):
        assert directions(flags_for(flat({KCAL: 1500, PROTEIN: 60, FIBRE: 25, CARBS: 225}), TARGETS, goal, None)) == [(KCAL, UNDER)]


def test_lose_flags_over_and_below_bmr_but_not_just_under():
    ok = {PROTEIN: 60, FIBRE: 25, CARBS: 225}
    assert directions(flags_for(flat({KCAL: 2100, **ok}), TARGETS, "lose", 1300)) == [(KCAL, OVER)]
    assert flags_for(flat({KCAL: 1500, **ok}), TARGETS, "lose", 1300) == []      # under target is fine
    below = flags_for(flat({KCAL: 1200, **ok}), TARGETS, "lose", 1300)
    assert directions(below) == [(KCAL, BELOW_BMR)] and below[0].limit == 1300
    assert flags_for(flat({KCAL: 1200, **ok}), TARGETS, "lose", None) == []      # no BMR, no verdict


def test_gain_flags_only_under():
    ok = {PROTEIN: 60, FIBRE: 25, CARBS: 225}
    assert directions(flags_for(flat({KCAL: 1500, **ok}), TARGETS, "gain", 1300)) == [(KCAL, UNDER)]
    assert flags_for(flat({KCAL: 2600, **ok}), TARGETS, "gain", 1300) == []


def test_protein_fibre_flags_and_boundaries():
    base = {KCAL: 1800, CARBS: 225}
    flags = flags_for(flat({**base, PROTEIN: 40, FIBRE: 15}), TARGETS, "maintain", None)
    assert directions(flags) == [(PROTEIN, UNDER), (FIBRE, UNDER)]
    assert flags[0].limit == pytest.approx(54) and flags[1].limit == pytest.approx(20)
    assert directions(flags_for(flat({**base, PROTEIN: 95, FIBRE: 25}), TARGETS, "maintain", None)) == [(PROTEIN, OVER)]
    assert flags_for(flat({**base, PROTEIN: 54, FIBRE: 20}), TARGETS, "maintain", None) == []   # exactly at the line


def test_saturated_fat_share_of_calories_eaten():
    totals = flat({KCAL: 1800, PROTEIN: 60, FIBRE: 25, CARBS: 225, "saturated_fat_g": 25})
    (flag,) = flags_for(totals, TARGETS, "maintain", None)
    assert (flag.nutrient, flag.direction, flag.target) == (SAT_FAT, OVER, None)
    assert flag.limit == pytest.approx(0.10 * 1800 / 9)                  # 20 g
    totals["saturated_fat_g"] = 20
    assert flags_for(totals, TARGETS, "maintain", None) == []            # 180 kcal is exactly 10%
    assert SAT_FAT not in [f.nutrient for f in flags_for(flat({"saturated_fat_g": 10}), TARGETS, "gain", None)]  # no kcal


def test_carbs_under_is_not_flagged_when_calories_are_already_under():
    totals = flat({KCAL: 1400, PROTEIN: 60, FIBRE: 25, CARBS: 150})
    assert directions(flags_for(totals, TARGETS, "maintain", None)) == [(KCAL, UNDER)]
    assert directions(flags_for({**totals, KCAL: 1800}, TARGETS, "maintain", None)) == [(CARBS, UNDER)]
    below = flags_for({**totals, KCAL: 1200}, TARGETS, "lose", 1300)
    assert directions(below) == [(KCAL, BELOW_BMR)]


def test_added_sugar_share_and_priority_order():
    totals = flat({KCAL: 2200, PROTEIN: 30, FIBRE: 10, CARBS: 100, "saturated_fat_g": 40, ADDED_SUGAR: 70})
    flags = flags_for(totals, TARGETS, "maintain", None)
    assert [f.nutrient for f in flags] == [KCAL, PROTEIN, FIBRE, SAT_FAT, CARBS, ADDED_SUGAR]
    assert flags[-1].limit == pytest.approx(0.10 * 2200 / 4)
    assert flags_for(flat({KCAL: 0, ADDED_SUGAR: 5}), {}, "maintain", None) == []   # zero calories, no shares


def test_partial_day_keeps_over_and_drops_under():
    totals = flat({KCAL: 2300, PROTEIN: 20, FIBRE: 5, CARBS: 100, "saturated_fat_g": 40, ADDED_SUGAR: 70})
    assert [f.nutrient for f in flags_for(totals, TARGETS, "maintain", None, partial=True)] == [KCAL, SAT_FAT, ADDED_SUGAR]
    low = flat({KCAL: 900, PROTEIN: 20, FIBRE: 5})
    assert flags_for(low, TARGETS, "lose", 1300, partial=True) == []


def test_flag_as_dict_rounds():
    assert Flag(KCAL, OVER, 2013.6, 1980.04, 1800).as_dict() == {
        "nutrient": KCAL, "direction": OVER, "value": 2014, "limit": 1980, "target": 1800}
    assert Flag(SAT_FAT, OVER, 25.04, 19.96, None).as_dict() == {
        "nutrient": SAT_FAT, "direction": OVER, "value": 25.0, "limit": 20.0, "target": None}


# --- day totals ------------------------------------------------------------------------

def test_day_totals_sums_counted_logs_of_that_day_only():
    chutney = item("Coconut chutney", [(COCONUT, 20)], meal="breakfast")
    tea = item("Tea", [(MILK, 100), (JAGGERY, 10)], meal="breakfast")
    logs = [log(MONDAY, chutney), log(MONDAY, tea, status="confirmed"),
            log(MONDAY, item("x", [(EGG, 100)]), status="discarded"),
            log(MONDAY, item("y", [(EGG, 100)]), status="processing"),
            log(date(2026, 11, 17), item("z", [(EGG, 100)]))]
    day = day_totals(logs, MONDAY)
    assert day.totals["saturated_fat_g"] == pytest.approx(5.94)
    assert day.totals[ADDED_SUGAR] == pytest.approx(9.7)
    assert day.totals["energy_kcal"] == pytest.approx(70.8 + 60 + 38.3)
    assert [d["name"] for d in day.dishes] == ["Coconut chutney", "Tea"]
    assert day.meals_logged == ["breakfast"] and day.missing_meals == ["lunch", "dinner"] and not day.full


def test_full_day_counts_skipped_meals_and_snacks_dont_matter():
    day = day_totals([
        log(MONDAY, item("Idli", [(RICE, 50)], meal="breakfast")),
        log(MONDAY, item("Snack", [(EGG, 50)], meal="snack"), skipped=["lunch"]),
        log(MONDAY, item("Dinner", [(RICE, 50)], meal="dinner")),
    ], MONDAY)
    assert day.full and day.missing_meals == [] and day.meals_logged == ["breakfast", "lunch", "dinner", "snack"]


def test_dishes_without_a_meal_count_by_time_in_her_zone():
    # 04:00 UTC = 09:30 IST breakfast; 08:00 UTC = 13:30 lunch; 14:30 UTC = 20:00 dinner
    logs = [log(MONDAY, item("A", [(RICE, 50)], meal=None), created_at=f"{MONDAY}T04:00:00+00:00"),
            log(MONDAY, item("B", [(RICE, 50)], meal=None), created_at=f"{MONDAY}T08:00:00+00:00"),
            log(MONDAY, item("C", [(RICE, 50)], meal=None), created_at=f"{MONDAY}T14:30:00+00:00")]
    day = day_totals(logs, MONDAY, "Asia/Kolkata")
    assert day.full and [d["meal"] for d in day.dishes] == ["breakfast", "lunch", "dinner"]
    assert not day_totals(logs, MONDAY, "UTC").full      # in UTC the same logs are 04:00 / 08:00 / 14:30


def test_needs_review_dish_makes_the_day_unjudgeable():
    review = item("Mystery", [], meal="dinner", nutrients={}, needs_review=True)
    day = day_totals([log(MONDAY, item("A", [(RICE, 50)], meal="breakfast")),
                      log(MONDAY, item("B", [(RICE, 50)], meal="lunch"), review)], MONDAY)
    assert day.full and not day.judgeable


# --- week facts -------------------------------------------------------------------------

def full_day(day, kcal_rice=100, extra=()):
    return [log(day, item("Idli", [(RICE, kcal_rice), (COCONUT, 20)], meal="breakfast"),
                item("Egg curry", [(EGG, 100)], meal="lunch"),
                item("Rice meal", [(RICE, 100), (COCONUT, 10)], meal="dinner"), *extra)]


def week_of_full_days(count, **kw):
    logs = []
    for offset in range(count):
        logs += full_day(date(2026, 11, 16 + offset), **kw)
    return logs


def test_fewer_than_four_full_days_gives_no_flags():
    logs = week_of_full_days(3) + [log(date(2026, 11, 20), item("Tea", [(MILK, 100)], meal="breakfast"))]
    facts = week_facts(logs, MONDAY, TARGETS, "maintain", None)
    assert (facts.days_logged, facts.full_days, facts.enough_data) == (4, 3, False)
    assert facts.flags == [] and facts.contributors == {}
    assert facts.averages["energy_kcal"] > 0


def test_no_logs_gives_zero_averages():
    facts = week_facts([], MONDAY, TARGETS, "maintain", None)
    assert (facts.days_logged, facts.full_days, facts.enough_data, facts.usual_foods) == (0, 0, False, [])
    assert set(facts.averages) == set(insights.DAY_KEYS) and not any(facts.averages.values())


def test_averages_use_full_judgeable_days_only_and_week_bounds():
    review = item("Mystery", [], meal="dinner", nutrients={}, needs_review=True)
    logs = week_of_full_days(4)
    logs += [log(date(2026, 11, 20), item("Big", [(RICE, 900)], meal="lunch"))]            # partial day
    logs += full_day(date(2026, 11, 21), extra=(review,))                                    # unjudgeable
    logs += full_day(date(2026, 11, 23))                                                     # next Monday
    facts = week_facts(logs, MONDAY, TARGETS, "maintain", None)
    assert (facts.days_logged, facts.full_days, facts.enough_data) == (6, 4, True)
    one_day = day_totals(full_day(MONDAY), MONDAY).totals
    assert facts.averages["energy_kcal"] == pytest.approx(one_day["energy_kcal"])


def test_flags_and_contributors_for_saturated_fat():
    facts = week_facts(week_of_full_days(5), MONDAY, TARGETS, "maintain", None)
    sat = [c for c in facts.contributors[SAT_FAT]]
    assert SAT_FAT in {f.nutrient for f in facts.flags}
    assert [c.ingredient for c in sat] == ["Fresh coconut (grated)", "Egg"]
    coconut = sat[0]
    assert coconut.amount == pytest.approx(5 * (20 + 10) * 0.297)
    assert coconut.share == pytest.approx(5 * 8.91 / (5 * 8.91 + 5 * 3.1))
    assert coconut.dishes == {"Idli": 5, "Rice meal": 5}
    assert coconut.protein_share == pytest.approx(5 * 30 * 0.033 / (5 * (0.033 * 30 + 12.6 + 7 * 2)))
    assert sat[1].dishes == {"Egg curry": 5}


def test_contributors_for_calories_and_added_sugar_and_top_n():
    sweet = item("Sweet tea", [(MILK, 100), (JAGGERY, 60), (KETCHUP, 10)], meal="snack")
    facts = week_facts(week_of_full_days(4, extra=(sweet,)), MONDAY, TARGETS, "maintain", None)
    sugar = facts.contributors[ADDED_SUGAR]
    assert [c.ingredient for c in sugar] == ["Jaggery", "Tomato ketchup"]
    assert sugar[0].share == pytest.approx(58.2 / (58.2 + 2.2))
    assert all(c.ingredient != "Milk" for c in sugar)
    assert all(len(cs) <= insights.TOP_CONTRIBUTORS for cs in facts.contributors.values())


def test_contributors_skip_needs_review_dishes_and_zero_amounts_and_use_the_whole_week():
    review = item("Mystery", [(CHICKEN, 500)], meal="dinner", needs_review=True)
    logs = week_of_full_days(4, extra=(review,))
    logs += [log(date(2026, 11, 20), item("Extra coconut", [(COCONUT, 100)], meal="snack"))]   # partial day
    facts = week_facts(logs, MONDAY, TARGETS, "maintain", None)
    assert facts.full_days == 0                      # every full day carries the needs_review dish
    facts = week_facts(week_of_full_days(4) + logs[-1:], MONDAY, TARGETS, "maintain", None)
    sat = facts.contributors[SAT_FAT]
    assert sat[0].ingredient == "Fresh coconut (grated)"
    assert sat[0].amount == pytest.approx(4 * 8.91 + 29.7)            # includes the partial day
    assert all(c.amount > 0 for cs in facts.contributors.values() for c in cs)


def test_under_flag_still_lists_where_it_comes_from():
    facts = week_facts(week_of_full_days(4), MONDAY, TARGETS, "maintain", None)
    assert (FIBRE, UNDER) in directions(facts.flags)
    assert facts.contributors[FIBRE][0].ingredient == "Fresh coconut (grated)"


def test_usual_foods_top_eight_by_count_stripped():
    logs = []
    names = ["Idli", "Idli ", "Dosa", "Egg", "Egg", "Egg", "A", "B", "C", "D", "E"]
    for n, name in enumerate(names):
        logs.append(log(MONDAY, item(name, [(RICE, 10)])))
    facts = week_facts(logs, MONDAY, TARGETS, "maintain", None)
    assert facts.usual_foods[:2] == [{"name": "Egg", "times": 3}, {"name": "Idli", "times": 2}]
    assert len(facts.usual_foods) == 8


def test_uncounted_logs_are_ignored_by_the_week():
    facts = week_facts([log(MONDAY, item("Idli", [(RICE, 10)]), status="failed")], MONDAY, TARGETS, "maintain", None)
    assert facts.days_logged == 0 and facts.usual_foods == []


# --- fact sheet ---------------------------------------------------------------------------

CLIENT = {"name": "Priya", "gender": "female", "weight_goal": None, "profile": None,
          "diet_setup": {"goal": "lose", "height_cm": 160, "age": 30, "weight_kg": 70}}


def test_fact_sheet_has_the_key_lines():
    facts = week_facts(week_of_full_days(5), MONDAY, TARGETS, "lose", 1300)
    weight = {"outcome": "on_track", "avg_kg": 68.4, "previous_avg_kg": 68.9, "change_kg": -0.5, "readings": 6,
              "expected_kg": -0.25, "goal": "lose", "classification": None}
    text = render_fact_sheet(facts, weight, CLIENT)
    lines = text.splitlines()
    assert lines[0] == "client: Priya, goal lose, female"
    assert lines[1].startswith("eats: ") and "usual foods: Idli 5×" in lines[1]
    assert "(seen:" not in lines[1] or "egg" in lines[1].lower()
    assert lines[1].startswith("eats: egg (seen: egg)")
    assert lines[2].startswith("weight: on_track") and "68.4 kg" in lines[2] and "-0.5 kg" in lines[2]
    assert "6 readings" in lines[2]
    assert lines[3] == "food week: 5 full days of 5 logged"
    assert any(l.startswith("not flagged:") for l in lines)
    assert any(l.startswith("flag 1: ") for l in lines)
    assert any(l.startswith("  source: Fresh coconut (grated) ") and "Idli 5×" in l for l in lines)
    assert "{" not in text


def test_fact_sheet_goal_prefers_weight_goal_and_handles_missing_weight():
    facts = week_facts(week_of_full_days(5), MONDAY, TARGETS, "gain", None)
    text = render_fact_sheet(facts, None, {**CLIENT, "weight_goal": "maintain"})
    assert text.splitlines()[0] == "client: Priya, goal maintain, female"
    assert "weight: no weekly result" in text


def test_fact_sheet_not_enough_data():
    facts = week_facts(week_of_full_days(2), MONDAY, TARGETS, "maintain", None)
    text = render_fact_sheet(facts, None, CLIENT)
    assert "food: not enough full days (2 of 7; needs 4)" in text
    assert "flag 1" not in text and "not flagged:" not in text


def test_fact_sheet_nothing_flagged_and_on_target_values():
    rich = item("Big", [(OATS, 100), (RICE, 120), (EGG, 200)], meal="lunch",
                nutrients={"energy_kcal": 1800, "protein_g": 60, "fibre_g": 25, "carbs_g": 225, "fat_g": 60})
    logs = []
    for offset in range(4):
        day = date(2026, 11, 16 + offset)
        logs.append(log(day, rich, skipped=["breakfast", "dinner"]))
    facts = week_facts(logs, MONDAY, TARGETS, "maintain", None)
    assert facts.flags == [] and facts.enough_data
    text = render_fact_sheet(facts, None, CLIENT)
    assert "food: nothing flagged" in text
    assert "not flagged: calories 1800/1800 kcal, protein 60/60 g, fibre 25/25 g, carbs 225/225 g, fat 60/60 g" in text


def test_fact_sheet_eats_non_veg_and_veg():
    chicken = item("Chicken curry", [(CHICKEN, 100), (EGG, 50)], meal="lunch")
    facts = week_facts([log(MONDAY, chicken)], MONDAY, TARGETS, "maintain", None)
    assert render_fact_sheet(facts, None, CLIENT).splitlines()[1].startswith("eats: non-veg (seen: chicken, egg)")
    facts = week_facts([log(MONDAY, item("Idli", [(RICE, 100)]))], MONDAY, TARGETS, "maintain", None)
    assert render_fact_sheet(facts, None, CLIENT).splitlines()[1].startswith("eats: veg; usual foods: Idli 1×")


def test_fact_sheet_flag_line_shows_value_limit_and_target():
    facts = week_facts(week_of_full_days(5), MONDAY, TARGETS, "maintain", None)
    text = render_fact_sheet(facts, None, CLIENT)
    assert "flag 1: protein under: " in text or "flag 1: fibre under: " in text or "flag 1: calories under: " in text
    assert "(target " in text


def test_share_flags_need_a_real_day_of_food():
    """One coconut chutney on a near-empty day isn't "too much saturated fat"."""
    targets = {"energy_kcal": 1620, "protein_g": 72, "fibre_g": 25, "carbs_g": 232, "fat_g": 45}
    totals = {"energy_kcal": 214, "protein_g": 25, "carbs_g": 12, "fat_g": 8, "fibre_g": 1,
              "saturated_fat_g": 3, "added_sugar_g": 10}
    nutrients = {flag.nutrient for flag in insights.flags_for(totals, targets, "lose", 1300, partial=True)}
    assert insights.SAT_FAT not in nutrients and insights.ADDED_SUGAR not in nutrients
    totals["energy_kcal"] = insights.SHARE_FLAG_MIN_KCAL
    totals["saturated_fat_g"] = 10
    nutrients = {flag.nutrient for flag in insights.flags_for(totals, targets, "lose", 1300, partial=True)}
    assert insights.SAT_FAT in nutrients
