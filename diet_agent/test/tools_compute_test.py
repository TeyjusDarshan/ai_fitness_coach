"""Compute tools: estimate_dishes stores an estimate; evaluate_day totals and checks."""
import pytest

from diet import pipeline
from diet_agent.tools import build_toolset
from diet_agent.tools.testing import FakeDietRepo, FakeSupabase, make_ctx

PANEER = {"id": 3, "name": "Paneer bhurji", "active": True, "serving_unit": "cup", "serving_quantity": 1,
          "serving_grams": 150, "energy_kcal": 200, "protein_g": 12, "carbs_g": 6, "fibre_g": 1, "fat_g": 14,
          "saturated_fat_g": 8}
EGG = {"id": 4, "name": "Boiled egg", "active": True, "serving_unit": "piece", "serving_quantity": 1,
       "serving_grams": 50, "energy_kcal": 155, "protein_g": 13, "carbs_g": 1, "fibre_g": 0, "fat_g": 11,
       "saturated_fat_g": 3}
RICE = {"dish_name": "Rice", "meal": "lunch", "portion_grams": 200, "needs_review": False,
        "nutrients": {"energy_kcal": 260, "protein_g": 5, "carbs_g": 56, "fibre_g": 1, "fat_g": 0.6,
                      "saturated_fat_g": 0.2}}


def _ctx(**kwargs):
    supabase = FakeSupabase({"food_options": [PANEER, EGG], "agent_estimates": [
        {"id": 21, "user_id": "u1", "text": "rice", "dishes": [RICE], "skipped_meals": []}]})
    return make_ctx(supabase=supabase, **kwargs)


def test_evaluate_day_totals_option_plus_estimate_dish():
    content = build_toolset(_ctx()).call("evaluate_day", {"items": [
        {"food_option_id": 3, "grams": 152},                      # snapped to 150 g
        {"estimate_id": 21, "dish_index": 0, "grams": 100},       # half her portion
        {"food_option_id": 4, "grams": 90},                       # 2 eggs (whole pieces)
    ]}).content
    paneer, rice, egg = content["rows"]
    assert paneer["grams"] == 150 and paneer["household"] == "1 cup" and paneer["kcal"] == 300
    assert rice["kcal"] == 130
    assert egg["grams"] == 100 and egg["household"] == "2 pieces"
    assert content["totals"]["kcal"] == 300 + 130 + 155
    assert content["totals"]["protein"] == pytest.approx(18 + 2.5 + 13)
    # 585 kcal is far under the 1800 default target
    assert content["all_ok"] is False
    assert any("calories" in failure and "under" in failure for failure in content["failures"])
    assert {check.split()[0] for check in content["checks"]} == {"kcal", "protein", "carbs", "fibre", "fat",
                                                                  "sat_fat"}


def test_evaluate_day_passes_with_matching_targets_and_adds_logged():
    logs = [{"id": 1, "user_id": "u1", "logged_for": "2026-12-03", "status": "ready", "created_at": "x",
             "meal_log_items": [{"id": 9, "nutrients": {"energy_kcal": 100, "protein_g": 10}}]}]
    targets = {"energy_kcal": 360, "protein_g": 15, "carbs_g": 56, "fibre_g": 1, "fat_g": 0.6}
    content = build_toolset(_ctx(diet_repo=FakeDietRepo(logs), targets=targets)).call(
        "evaluate_day", {"items": [{"estimate_id": 21, "dish_index": 0}], "add_logged": "today"}).content
    assert content["already_logged"]["kcal"] == 100
    assert content["totals"]["kcal"] == 360
    assert content["all_ok"], content["failures"]


def test_evaluate_day_bad_items():
    toolset = build_toolset(_ctx())
    assert toolset.call("evaluate_day", {"items": [{"food_option_id": 99, "grams": 100}]}).is_error
    assert toolset.call("evaluate_day", {"items": [{"food_option_id": 3}]}).is_error
    assert toolset.call("evaluate_day", {"items": [{"estimate_id": 21, "dish_index": 5}]}).is_error
    assert toolset.call("evaluate_day", {"items": [{"grams": 5}]}).is_error
    other = FakeSupabase({"agent_estimates": [{"id": 21, "user_id": "u2", "dishes": [RICE]}]})
    assert build_toolset(make_ctx(supabase=other)).call(
        "evaluate_day", {"items": [{"estimate_id": 21, "dish_index": 0}]}).is_error


def test_estimate_dishes_stores_the_item_rows(monkeypatch):
    dish = {"dish_name": "Idli", "dish_name_ta": None, "meal": "breakfast", "quote": "2 idli", "quantity": 2,
            "unit": "piece", "portion_grams": 80, "assumed": False, "needs_review": False,
            "ingredients": [{"reference": {"id": 1, "name": "idli batter", "energy_kcal": 150, "protein_g": 4},
                             "grams": 80}]}
    seen = {}

    def fake_estimate(repo, text, user_id, **options):
        seen.update(text=text, user_id=user_id, **options)
        return [dish], ["lunch"]

    monkeypatch.setattr(pipeline, "estimate", fake_estimate)
    ctx = _ctx()
    content = build_toolset(ctx).call("estimate_dishes", {"text": "2 idli, lunch skip"}).content
    assert seen == {"text": "2 idli, lunch skip", "user_id": "u1", "model": "claude-haiku-5-5", "effort": "high", "what": "eaten",
                    "feature": "diet_agent_estimation"}
    [stored] = [row for row in ctx.supabase.tables["agent_estimates"] if row["id"] == content["estimate_id"]]
    assert stored["user_id"] == "u1" and stored["run_id"] == 7 and stored["skipped_meals"] == ["lunch"]
    assert stored["dishes"][0]["ingredients"] == [{"reference_id": 1, "ingredient_name": "idli batter", "grams": 80}]
    assert content["dishes"][0]["kcal"] == 120 and content["skipped_meals"] == ["lunch"]


def test_search_food_options_filters():
    supabase = FakeSupabase({"food_options": [
        {**PANEER, "meals": ["breakfast", "dinner"], "source_tags": ["protein", "fat"], "prep_bucket": "easy",
         "diet_type": "veg"},
        {**EGG, "meals": ["breakfast"], "source_tags": ["protein"], "prep_bucket": "easy", "diet_type": "egg"},
        {**EGG, "id": 5, "name": "Old dish", "active": False, "meals": ["breakfast"], "source_tags": ["protein"]},
    ]})
    toolset = build_toolset(make_ctx(supabase=supabase))
    names = [o["name"] for o in toolset.call("search_food_options", {"meal": "breakfast", "source": "protein"})
             .content["options"]]
    assert names == ["Boiled egg", "Paneer bhurji"]
    veg = toolset.call("search_food_options", {"diet_type": "veg", "limit": 1}).content["options"]
    assert [o["name"] for o in veg] == ["Paneer bhurji"] and veg[0]["serving"] == "1 cup = 150 g"


def test_the_planner_estimates_planned_food(monkeypatch):
    seen = {}

    def fake_estimate(repo, text, user_id, **options):
        seen.update(options)
        return [], []

    monkeypatch.setattr(pipeline, "estimate", fake_estimate)
    ctx = _ctx()
    ctx.agent = "planner"
    build_toolset(ctx).call("estimate_dishes", {"text": "naalaikku moonu idli"})
    assert seen["what"] == "planned"
