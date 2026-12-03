"""Shadow-mode and hand-off behaviour added at integration: the router's own
replies and meal logs are hidden from a shadow turn, workout replies never
start a diet turn, and live mode only hands a message over once it is queued."""
from datetime import date
from unittest.mock import MagicMock

from diet_agent import hooks
from diet_agent.contracts import LIVE, SHADOW
from diet_agent.runtime.loop import new_message_ids, router_meal_logs
from diet_agent.test.memory_fake_test import make_store
from diet_agent.test.runtime_loop_test import FakeSupabase


def test_shadow_context_hides_the_routers_reply_to_this_turn():
    _, store = make_store()
    old = store.record_inbound("u1", "voice", "kaalaila 2 dosa", "w1", None)
    old_reply = store.record_outbound("u1", "template", "Breakfast noted ✅")
    new = store.record_inbound("u1", "voice", "lunch sambar sadam", "w2", None)
    router_reply = store.record_outbound("u1", "template", "Lunch noted ✅ 520 kcal")
    shadow = store.build_context("u1", [new], SHADOW, date(2026, 12, 3))
    assert "Breakfast noted" in shadow.text            # code's reply to an earlier message stays
    assert "Lunch noted" not in shadow.text            # code's reply to this turn's message is hidden
    assert router_reply not in shadow.message_ids and old_reply in shadow.message_ids
    live = store.build_context("u1", [new], LIVE, date(2026, 12, 3))
    assert "Lunch noted" in live.text                  # live mode shows everything real
    assert old in live.message_ids


def test_workout_replies_never_start_a_diet_turn():
    db = FakeSupabase({
        "conversation_messages": [
            {"id": 1, "user_id": "u1", "direction": "in", "inbound_message_id": 10},
            {"id": 2, "user_id": "u1", "direction": "in", "inbound_message_id": 11},
            {"id": 3, "user_id": "u1", "direction": "in", "inbound_message_id": None},
        ],
        "inbound_messages": [{"id": 10, "route": "question_reply"}, {"id": 11, "route": "diet_checkin"}],
    })
    assert new_message_ids(db, "u1") == [2, 3]


def test_router_meal_logs_follow_the_inbound_link():
    db = FakeSupabase({
        "conversation_messages": [{"id": 5, "inbound_message_id": 10}, {"id": 6, "inbound_message_id": None},
                                  {"id": 7, "inbound_message_id": 11}],
        "inbound_messages": [{"id": 10, "meal_log_id": 501}, {"id": 11, "meal_log_id": None}],
    })
    assert router_meal_logs(db, [5, 6, 7]) == [501]
    assert router_meal_logs(db, []) == []


def test_router_meal_logs_never_raises():
    db = MagicMock()
    db.table.side_effect = RuntimeError("db down")
    assert router_meal_logs(db, [5]) == []


def _memory(monkeypatch, message_id=42, queued=True):
    store = MagicMock()
    store.record_inbound.return_value = message_id
    monkeypatch.setattr(hooks, "_memory", store)
    import diet_agent.runtime.queue as queue
    monkeypatch.setattr(queue, "enqueue", MagicMock(return_value=queued))
    monkeypatch.setenv("DIET_AGENT_ENABLED", "1")


def test_on_inbound_says_whether_the_agent_has_the_message(monkeypatch):
    _memory(monkeypatch)
    assert hooks.on_inbound(object(), "u1", True, "diet_checkin", "text", "idli", "w1", 1) is True
    assert hooks.on_inbound(object(), "u1", True, "question_reply", "text", "knee ok", "w2", 2) is False
    _memory(monkeypatch, message_id=None)
    assert hooks.on_inbound(object(), "u1", True, "diet_checkin", "text", "idli", "w3", 3) is False
    _memory(monkeypatch, queued=False)
    assert hooks.on_inbound(object(), "u1", True, "diet_checkin", "text", "idli", "w4", 4) is False
    monkeypatch.setenv("DIET_AGENT_ENABLED", "0")
    assert hooks.on_inbound(object(), "u1", True, "diet_checkin", "text", "idli", "w5", 5) is False
