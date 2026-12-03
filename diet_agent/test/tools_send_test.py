"""Send tools: window, caps, shadow, duplicates."""
from datetime import datetime, timezone

from diet_agent.contracts import LIVE, MAX_TEXT_CHARS, SEND_CAP_PER_HOUR, SHADOW
from diet_agent.tools import build_toolset
from diet_agent.tools.testing import FakeSupabase, FakeWeightRepo, FakeWhatsApp, make_ctx


def test_send_text_live_sends_and_records():
    whatsapp = FakeWhatsApp()
    ctx = make_ctx(LIVE, whatsapp=whatsapp)
    result = build_toolset(ctx).call("send_text", {"body": "Super!"})
    assert result.content["sent"] and whatsapp.texts == [("919000000001", "Super!")]
    assert ctx.memory.outbound[0]["kind"] == "text" and ctx.memory.outbound[0]["agent_run_id"] == 7
    assert ctx.sent_count == 1


def test_send_text_shadow_never_calls_whatsapp():
    whatsapp = FakeWhatsApp()
    ctx = make_ctx(SHADOW, whatsapp=whatsapp)
    result = build_toolset(ctx).call("send_text", {"body": "Super!"})
    assert result.shadow and whatsapp.texts == [] and ctx.memory.outbound[0]["shadow"] is True


def test_send_text_refuses_closed_window():
    whatsapp = FakeWhatsApp()
    ctx = make_ctx(LIVE, whatsapp=whatsapp, weight_repo=FakeWeightRepo(window_open=False))
    result = build_toolset(ctx).call("send_text", {"body": "hi"})
    assert result.is_error and result.content["error"] == "WhatsApp window closed" and whatsapp.texts == []
    no_phone = make_ctx(LIVE, phone=None)
    assert build_toolset(no_phone).call("send_text", {"body": "hi"}).is_error


def test_send_text_refuses_too_long():
    ctx = make_ctx(LIVE)
    assert build_toolset(ctx).call("send_text", {"body": "x" * (MAX_TEXT_CHARS + 1)}).is_error
    assert ctx.whatsapp.texts == []


def test_send_text_at_most_two_per_turn():
    ctx = make_ctx(LIVE)
    toolset = build_toolset(ctx)
    assert not toolset.call("send_text", {"body": "one"}).is_error
    assert not toolset.call("send_text", {"body": "two"}).is_error
    third = toolset.call("send_text", {"body": "three"})
    assert third.is_error and len(ctx.whatsapp.texts) == 2


def test_send_text_hourly_cap():
    now = datetime.now(timezone.utc).isoformat()
    rows = [{"id": i, "user_id": "u1", "direction": "out", "agent_run_id": 1, "shadow": False, "created_at": now}
            for i in range(SEND_CAP_PER_HOUR)]
    rows.append({"id": 99, "user_id": "u1", "direction": "out", "agent_run_id": None, "shadow": False,
                 "created_at": now})
    ctx = make_ctx(LIVE, supabase=FakeSupabase({"conversation_messages": rows}))
    result = build_toolset(ctx).call("send_text", {"body": "hi"})
    assert result.is_error and "cap" in result.content["error"] and ctx.whatsapp.texts == []
    # one fewer agent message -> allowed
    ctx2 = make_ctx(LIVE, supabase=FakeSupabase({"conversation_messages": rows[1:]}))
    assert not build_toolset(ctx2).call("send_text", {"body": "hi"}).is_error


def test_send_text_retry_of_the_turn_does_not_send_twice():
    supabase, whatsapp = FakeSupabase(), FakeWhatsApp()
    first = make_ctx(LIVE, supabase=supabase, whatsapp=whatsapp)
    build_toolset(first).call("send_text", {"body": "one"})
    build_toolset(first).call("send_text", {"body": "two"})
    retry = make_ctx(LIVE, supabase=supabase, whatsapp=whatsapp)        # same turn_key, sent_count back to 0
    toolset = build_toolset(retry)
    assert toolset.call("send_text", {"body": "one"}).content["duplicate"]
    assert toolset.call("send_text", {"body": "two"}).content["duplicate"]
    assert len(whatsapp.texts) == 2 and retry.sent_count == 2


def test_send_plan_pdf_live_and_shadow():
    live = make_ctx(LIVE)
    result = build_toolset(live).call("send_plan_pdf", {"date": "tomorrow"})
    assert result.content["ok"] and live.whatsapp.documents[0][0] == "919000000001"
    assert live.memory.outbound[0]["kind"] == "pdf"
    assert live.ended   # the PDF is the whole reply: the turn ends here
    shadow = make_ctx(SHADOW)
    result = build_toolset(shadow).call("send_plan_pdf", {"date": "tomorrow"})
    assert result.content["ok"] and shadow.whatsapp.documents == [] and shadow.plans.sent[0][2] is True
    assert shadow.memory.outbound[0]["shadow"] is True and shadow.ended


def test_send_meal_feedback_shadow_for_a_simulated_log():
    supabase = FakeSupabase({"agent_estimates": [{"id": 11, "user_id": "u1", "text": "3 idli", "skipped_meals": [],
                                                  "dishes": [{"dish_name": "Idli", "meal": "breakfast", "quantity": 3,
                                                              "unit": "piece", "portion_grams": 120,
                                                              "nutrients": {"energy_kcal": 450, "protein_g": 12}}]}]})
    ctx = make_ctx(SHADOW, supabase=supabase)
    toolset = build_toolset(ctx)
    log_id = toolset.call("log_meal", {"estimate_id": 11, "day": "today"}).content["meal_log_id"]
    result = toolset.call("send_meal_feedback", {"meal_log_id": log_id})
    assert not result.is_error, result.content
    assert "Kcal 450 / 450" in result.content["text"] and ctx.whatsapp.texts == []
    assert ctx.memory.outbound[-1]["kind"] == "template" and ctx.memory.outbound[-1]["shadow"] is True
    # a shadow id is refused in live mode, and another client's action can't be used
    assert build_toolset(make_ctx(LIVE, supabase=supabase)).call("send_meal_feedback", {"meal_log_id": log_id}).is_error
    assert build_toolset(make_ctx(SHADOW, supabase=supabase, user_id="u2")).call(
        "send_meal_feedback", {"meal_log_id": log_id}).is_error


def test_send_meal_feedback_live_sends_the_fixed_text():
    from diet_agent.tools.testing import FakeDietRepo
    log = {"id": 5, "user_id": "u1", "logged_for": "2026-12-03", "status": "ready",
           "created_at": "2026-12-03T03:00:00+00:00", "skipped_meals": [],
           "meal_log_items": [{"id": 1, "dish_name": "Idli", "meal": "breakfast", "quantity": 3, "unit": "piece",
                               "nutrients": {"energy_kcal": 450, "protein_g": 12}}]}
    repo = FakeDietRepo([log])
    ctx = make_ctx(LIVE, diet_repo=repo)
    result = build_toolset(ctx).call("send_meal_feedback", {"meal_log_id": 5})
    assert not result.is_error, result.content
    assert len(ctx.whatsapp.texts) == 1 and "Breakfast" in ctx.whatsapp.texts[0][1]
    assert ctx.memory.outbound[0]["kind"] == "template" and ctx.memory.outbound[0]["shadow"] is False
    # another client's log, or one from another day, is refused
    other = FakeDietRepo([{**log, "user_id": "u2"}])
    assert build_toolset(make_ctx(LIVE, diet_repo=other)).call("send_meal_feedback", {"meal_log_id": 5}).is_error
    old = FakeDietRepo([{**log, "logged_for": "2026-12-02"}])
    assert build_toolset(make_ctx(LIVE, diet_repo=old)).call("send_meal_feedback", {"meal_log_id": 5}).is_error


def test_a_quoted_meal_log_id_is_accepted():
    from diet_agent.tools.reply import _parse_log_id
    assert _parse_log_id('"shadow-12"') == (None, 12) and _parse_log_id("'34'") == (34, None)
