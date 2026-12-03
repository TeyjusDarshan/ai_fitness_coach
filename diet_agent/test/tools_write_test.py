"""Write tools: shadow vs live, idempotency, ownership."""
from diet_agent.contracts import LIVE, SHADOW
from diet_agent.tools import build_toolset
from diet_agent.tools.testing import FakeDietRepo, FakeSupabase, FakeWeightRepo, FakeWhatsApp, make_ctx

IDLI = {"dish_name": "Idli", "dish_name_ta": None, "meal": "breakfast", "quote": "3 idli", "quantity": 3,
        "unit": "piece", "portion_grams": 120, "assumed": False, "needs_review": False,
        "nutrients": {"energy_kcal": 180, "protein_g": 6, "carbs_g": 36, "fibre_g": 2, "fat_g": 1},
        "ingredients": [{"reference_id": 1, "ingredient_name": "idli rice", "grams": 80}]}


def _supabase(user_id="u1"):
    return FakeSupabase({"agent_estimates": [
        {"id": 11, "user_id": user_id, "text": "3 idli", "dishes": [IDLI], "skipped_meals": [], "model": "m"},
    ]})


def test_shadow_log_meal_never_touches_meal_logs_or_whatsapp():
    repo, whatsapp, supabase = FakeDietRepo(), FakeWhatsApp(), _supabase()
    ctx = make_ctx(SHADOW, supabase=supabase, diet_repo=repo, whatsapp=whatsapp)
    result = build_toolset(ctx).call("log_meal", {"estimate_id": 11, "day": "today"})
    assert not result.is_error and result.shadow
    assert result.content["shadow"] is True
    assert result.content["meal_log_id"].startswith("shadow-")
    assert repo.calls == [] and repo.logs == []
    assert whatsapp.texts == []
    [action] = supabase.tables["agent_actions"]
    assert action["shadow"] is True and action["idempotency_key"] == "m1:all:log_meal:2026-12-03:breakfast"
    assert action["result"]["date"] == "2026-12-03"

    # get_day_food shows it under shadow_logged
    day = build_toolset(ctx).call("get_day_food", {"date": "today"}).content
    assert day["meals"] == {}
    assert [entry["tool"] for entry in day["shadow_logged"]] == ["log_meal"]
    # ...and evaluate_day counts it with add_logged
    totals = build_toolset(ctx).call("evaluate_day", {"items": [], "add_logged": "today"}).content["totals"]
    assert totals["kcal"] == 180


def test_live_log_meal_writes_once_and_a_retry_is_a_duplicate():
    repo, supabase = FakeDietRepo(), _supabase()
    ctx = make_ctx(LIVE, supabase=supabase, diet_repo=repo)
    first = build_toolset(ctx).call("log_meal", {"estimate_id": 11, "day": "today"})
    assert not first.is_error, first.content
    [log] = repo.logs
    assert log["status"] == "ready" and log["source"] == "whatsapp" and log["logged_for"] == "2026-12-03"
    assert log["transcript"] == "3 idli" and log["meal_log_items"][0]["dish_name"] == "Idli"
    assert first.content["meal_log_id"] == log["id"] and first.content["totals"]["energy_kcal"] == 180

    retry_ctx = make_ctx(LIVE, supabase=supabase, diet_repo=repo)       # same turn_key, new ctx
    second = build_toolset(retry_ctx).call("log_meal", {"estimate_id": 11, "day": "today"})
    assert second.content["duplicate"] is True and second.content["meal_log_id"] == log["id"]
    assert len(repo.logs) == 1


def test_log_meal_meal_override_and_yesterday():
    repo, supabase = FakeDietRepo(), _supabase()
    ctx = make_ctx(LIVE, supabase=supabase, diet_repo=repo)
    result = build_toolset(ctx).call("log_meal", {"estimate_id": 11, "day": "yesterday", "meal": "dinner"})
    assert not result.is_error
    assert repo.logs[0]["logged_for"] == "2026-12-02"
    assert repo.logs[0]["meal_log_items"][0]["meal"] == "dinner"
    assert supabase.tables["agent_actions"][0]["idempotency_key"] == "m1:all:log_meal:2026-12-02:dinner"


def test_log_meal_refuses_another_clients_estimate():
    ctx = make_ctx(LIVE, supabase=_supabase(user_id="someone_else"))
    result = build_toolset(ctx).call("log_meal", {"estimate_id": 11, "day": "today"})
    assert result.is_error and "No estimate" in result.content["error"]


def test_failed_action_releases_its_claim():
    repo, supabase = FakeDietRepo(), _supabase()

    def boom(*args):
        raise RuntimeError("insert failed")

    repo.replace_items = boom
    ctx = make_ctx(LIVE, supabase=supabase, diet_repo=repo)
    result = build_toolset(ctx).call("log_meal", {"estimate_id": 11, "day": "today"})
    assert result.is_error
    assert supabase.tables["agent_actions"] == []
    assert repo.logs[0]["status"] == "failed"         # not left counting / processing


def test_unfinished_claim_is_not_repeated():
    supabase = _supabase()
    supabase.tables["agent_actions"] = [{"id": 1, "user_id": "u1", "tool": "log_meal", "shadow": False,
                                         "idempotency_key": "m1:all:log_meal:2026-12-03:breakfast", "result": None}]
    repo = FakeDietRepo()
    result = build_toolset(make_ctx(LIVE, supabase=supabase, diet_repo=repo)).call(
        "log_meal", {"estimate_id": 11, "day": "today"})
    assert result.is_error and repo.logs == []


def _logged(user_id):
    return [{"id": 1, "user_id": user_id, "logged_for": "2026-12-03", "status": "ready",
             "created_at": "2026-12-03T03:00:00+00:00", "skipped_meals": [],
             "meal_log_items": [{"id": 77, "dish_name": "Dosa", "meal": "breakfast", "quantity": 2, "unit": "piece",
                                 "portion_grams": 200, "nutrients": {"energy_kcal": 300, "protein_g": 8},
                                 "meal_log_item_ingredients": []}]}]


def test_edit_logged_dish_refuses_another_clients_item():
    repo = FakeDietRepo(_logged("someone_else"))
    for mode in (LIVE, SHADOW):
        result = build_toolset(make_ctx(mode, diet_repo=repo)).call("edit_logged_dish", {"item_id": 77, "remove": True})
        assert result.is_error and "No logged dish" in result.content["error"]
    assert repo.calls == []


def test_edit_logged_dish_live_and_shadow():
    repo = FakeDietRepo(_logged("u1"))
    shadow = build_toolset(make_ctx(SHADOW, diet_repo=repo)).call("edit_logged_dish", {"item_id": 77, "quantity": 3})
    assert shadow.content["shadow"] and repo.calls == []
    assert build_toolset(make_ctx(SHADOW, diet_repo=repo)).call(
        "edit_logged_dish", {"item_id": 77, "quantity": 3, "remove": True}).is_error
    assert build_toolset(make_ctx(LIVE, diet_repo=repo, turn_key="m2")).call(
        "edit_logged_dish", {"item_id": 77, "quantity": 50}).is_error      # 0.25–20 pieces
    live = build_toolset(make_ctx(LIVE, diet_repo=repo, turn_key="m3")).call(
        "edit_logged_dish", {"item_id": 77, "remove": True})
    assert live.content["removed"] and ("delete_item", 77) in repo.calls


def test_log_skipped_meal_live():
    repo = FakeDietRepo()
    result = build_toolset(make_ctx(LIVE, diet_repo=repo)).call("log_skipped_meal", {"meal": "lunch", "day": "today"})
    assert not result.is_error
    assert repo.logs[0]["skipped_meals"] == ["lunch"] and repo.logs[0]["status"] == "ready"


def test_record_weight_shadow_validates_without_writing():
    weight = FakeWeightRepo(readings=[{"measured_on": "2026-12-01", "weight_kg": 70}])
    toolset = build_toolset(make_ctx(SHADOW, weight_repo=weight))
    result = toolset.call("record_weight", {"kg": 75})
    assert result.content["status"] == "outlier" and weight.upserts == []
    bad = build_toolset(make_ctx(SHADOW, weight_repo=weight, turn_key="m2")).call("record_weight", {"kg": 300})
    assert bad.content["status"] == "invalid"


def test_record_weight_live_saves():
    weight = FakeWeightRepo()
    result = build_toolset(make_ctx(LIVE, weight_repo=weight)).call("record_weight", {"kg": 70.44})
    assert result.content["status"] == "saved" and result.content["weight_kg"] == 70.4
    assert weight.upserts[0]["source"] == "whatsapp_text"


def test_remember_fact_checks_replaced_fact_is_hers():
    ctx = make_ctx(SHADOW)
    toolset = build_toolset(ctx)
    assert toolset.call("remember_fact", {"topic": "dislike", "fact": "Dislikes oats", "quote": "oats venam",
                                          "replaces_fact_id": 5}).is_error
    ok = toolset.call("remember_fact", {"topic": "dislike", "fact": "Dislikes oats", "quote": "oats venam"})
    assert ok.content["ok"] is True


def test_flag_for_coach_and_save_plan_shadow_rows():
    supabase = _supabase()
    ctx = make_ctx(SHADOW, supabase=supabase)
    toolset = build_toolset(ctx)
    assert toolset.call("flag_for_coach", {"reason": "knee pain while walking"}).content["flagged"]
    assert supabase.tables["coach_flags"][0]["shadow"] is True
    plan = toolset.call("save_meal_plan", {"date": "tomorrow", "kind": "partial", "items": [
        {"meal": "breakfast", "estimate_id": 11, "dish_index": 0, "grams": 120, "change": "same"}]})
    assert plan.content["ok"] and ctx.plans.saved[0][1].isoformat() == "2026-12-04" and ctx.plans.saved[0][5] is True
    bad = toolset.call("save_meal_plan", {"date": "tomorrow", "kind": "partial", "items": [
        {"meal": "breakfast", "food_option_id": 3, "estimate_id": 11, "dish_index": 0, "grams": 1, "change": "new"}]})
    assert bad.is_error


def test_retried_remove_returns_the_stored_result():
    repo, supabase = FakeDietRepo(_logged("u1")), FakeSupabase()
    first = build_toolset(make_ctx(LIVE, diet_repo=repo, supabase=supabase)).call(
        "edit_logged_dish", {"item_id": 77, "remove": True})
    assert first.content["removed"]
    retry = build_toolset(make_ctx(LIVE, diet_repo=repo, supabase=supabase)).call(
        "edit_logged_dish", {"item_id": 77, "remove": True})
    assert not retry.is_error and retry.content["duplicate"] is True
    assert [call for call in repo.calls if call[0] == "delete_item"] == [("delete_item", 77)]
