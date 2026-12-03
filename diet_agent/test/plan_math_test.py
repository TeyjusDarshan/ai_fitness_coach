"""diet_agent/plan_math.py: day checks and plan-shape rules."""
from diet_agent import plan_math

IDLI = {"id": 1, "name": "Idli", "meals": ["breakfast", "dinner"], "serving_unit": "piece", "serving_quantity": 2,
        "serving_grams": 80, "prep_bucket": "easy", "diet_type": "veg"}
OMELETTE = {"id": 2, "name": "Egg white omelette", "meals": ["breakfast", "dinner"], "serving_unit": "piece",
            "serving_quantity": 1, "serving_grams": 90, "prep_bucket": "easy", "diet_type": "egg"}
BHURJI = {"id": 3, "name": "Egg bhurji", "meals": ["breakfast", "dinner"], "serving_unit": "cup",
          "serving_quantity": 1, "serving_grams": 120, "prep_bucket": "easy", "diet_type": "egg"}
PORIYAL = {"id": 4, "name": "Beans poriyal", "meals": ["lunch", "dinner"], "serving_unit": "cup",
           "serving_quantity": 1, "serving_grams": 100, "prep_bucket": "easy", "diet_type": "veg"}
BIRYANI = {"id": 5, "name": "Chicken biryani", "meals": ["lunch"], "serving_unit": "plate", "serving_quantity": 1,
           "serving_grams": 300, "prep_bucket": "long", "diet_type": "non-veg"}
KOOTU = {"id": 6, "name": "Keerai kootu", "meals": ["lunch", "dinner"], "serving_unit": "cup", "serving_quantity": 1,
         "serving_grams": 150, "prep_bucket": "moderate", "diet_type": "veg"}
OPTIONS = {o["id"]: o for o in (IDLI, OMELETTE, BHURJI, PORIYAL, BIRYANI, KOOTU)}


def item(meal, option=None, grams=100, change="new", name=None):
    return {"meal": meal, "food_option_id": option["id"] if option else None,
            "name": name or (option["name"] if option else "dish"), "grams": grams, "change": change}


def test_the_dry_run_dinner_is_refused():
    # 3 idli at breakfast (her own), then a dinner of 6 idli, 2.5 cups poriyal and two egg dishes.
    items = [item("breakfast", name="Idli with sambar", change="same"),
             item("dinner", OMELETTE, 90), item("dinner", BHURJI, 120), item("dinner", IDLI, 240),
             item("dinner", PORIYAL, 250)]
    problems = plan_math.plan_problems(items, OPTIONS)
    text = " | ".join(problems)
    assert "dinner has 4 dishes" in text
    assert "6 pieces is too many" in text
    assert "Beans poriyal 250 g is over 2 servings" in text
    assert "Idli repeats Idli with sambar" in text
    assert "both egg dishes at dinner" in text


def test_a_sensible_plan_passes():
    items = [item("breakfast", name="Idli", change="same", grams=120), item("lunch", name="Rice", change="same"),
             item("lunch", PORIYAL, 150), item("dinner", name="Chapati", change="same"), item("dinner", OMELETTE, 90)]
    assert plan_math.plan_problems(items, OPTIONS, "full") == []


def test_at_most_one_added_dish_per_meal():
    her_day = [item("breakfast", name="Idli", change="same", grams=120), item("lunch", name="Rice", change="same"),
               item("dinner", name="Chapati", change="same")]
    piled = her_day + [item("dinner", OMELETTE, 90), item("dinner", PORIYAL, 150)]
    for kind in ("full", "partial", None):
        text = " | ".join(plan_math.plan_problems(piled, OPTIONS, kind))
        assert "2 dishes added to dinner (Egg white omelette, Beans poriyal)" in text
    # Two added snacks are piled too, even when she gave no snack.
    snacks = her_day + [item("snack", name="Sundal"), item("snack", name="Roasted gram")]
    assert "2 dishes added to snack" in " | ".join(plan_math.plan_problems(snacks, OPTIONS, "partial"))
    # Spread over her meals: fine.
    spread = her_day + [item("lunch", PORIYAL, 150), item("dinner", OMELETTE, 90), item("snack", name="Sundal")]
    assert plan_math.plan_problems(spread, OPTIONS, "full") == []


def test_a_meal_we_build_whole_may_have_several_dishes():
    # Partial plan: she gave breakfast and lunch, "night innum theriyala" -> we build dinner.
    items = [item("breakfast", name="Idli", change="same", grams=120), item("lunch", name="Rice", change="same"),
             item("dinner", OMELETTE, 90), item("dinner", PORIYAL, 150)]
    assert plan_math.plan_problems(items, OPTIONS, "partial") == []
    assert "2 dishes added to dinner" in " | ".join(plan_math.plan_problems(items, OPTIONS, "full"))
    scratch = [item("dinner", OMELETTE, 90), item("dinner", PORIYAL, 150)]
    assert plan_math.plan_problems(scratch, OPTIONS, "scratch") == []


def test_her_own_dishes_are_not_judged_and_removed_ones_ignored():
    items = [item("dinner", name="Chapati", change="same", grams=500), item("dinner", IDLI, 400, change="removed"),
             item("dinner", PORIYAL, 100)]
    assert plan_math.plan_problems(items, OPTIONS) == []


def test_meal_fit_and_prep_limits():
    items = [item("dinner", BIRYANI, 300), item("lunch", KOOTU, 150), item("dinner", KOOTU, 150, name="Kootu again")]
    text = " | ".join(plan_math.plan_problems(items, OPTIONS))
    assert "Chicken biryani doesn't suit dinner" in text
    assert "added dishes take over 15 minutes" in text


def test_check_day_bands():
    checks = plan_math.check_day({"kcal": 1500, "protein": 45, "carbs": 200, "fibre": 20, "fat": 50, "sat_fat": 20},
                                 plan_math.day_targets(None))
    failed = {c["nutrient"] for c in checks if not c["ok"]}
    assert failed == {"kcal", "sat_fat"}
