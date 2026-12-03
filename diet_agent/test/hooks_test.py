"""diet_agent/hooks.py: off by default, never raises, live mode hands the
router's diet/weight/other messages to the agent."""
from unittest.mock import MagicMock

import pytest

from diet_agent import hooks


@pytest.fixture
def memory(monkeypatch):
    store = MagicMock()
    monkeypatch.setattr(hooks, "_memory", store)
    enqueue = MagicMock(return_value=True)
    import diet_agent.runtime.queue as queue
    monkeypatch.setattr(queue, "enqueue", enqueue)
    store.enqueue = enqueue
    return store


def test_off_by_default_does_nothing(monkeypatch, memory):
    monkeypatch.delenv("DIET_AGENT_ENABLED", raising=False)
    hooks.on_inbound(object(), "u1", True, "diet_checkin", "audio", "idli", "wamid.1", 5)
    hooks.record_sent(object(), "u1", "template", "Noted")
    memory.record_inbound.assert_not_called()
    memory.record_outbound.assert_not_called()
    memory.enqueue.assert_not_called()
    assert not hooks.agent_handles("diet_checkin", True)


def test_on_inbound_records_and_queues(monkeypatch, memory):
    monkeypatch.setenv("DIET_AGENT_ENABLED", "1")
    supabase = object()
    hooks.on_inbound(supabase, "u1", True, "diet_checkin", "audio", "2 idli", "wamid.1", 5)
    memory.record_inbound.assert_called_once_with("u1", "voice", "2 idli", "wamid.1", 5)
    memory.enqueue.assert_called_once_with(supabase, "u1")


def test_question_replies_are_recorded_but_not_queued(monkeypatch, memory):
    monkeypatch.setenv("DIET_AGENT_ENABLED", "1")
    hooks.on_inbound(object(), "u1", True, "question_reply", "text", "knee ok now", "wamid.2", 6)
    memory.record_inbound.assert_called_once()
    memory.enqueue.assert_not_called()


def test_diet_tracking_off_is_ignored(monkeypatch, memory):
    monkeypatch.setenv("DIET_AGENT_ENABLED", "1")
    hooks.on_inbound(object(), "u1", False, "other", "text", "hi", "wamid.3", 7)
    memory.record_inbound.assert_not_called()


def test_failures_never_raise(monkeypatch, memory):
    monkeypatch.setenv("DIET_AGENT_ENABLED", "1")
    memory.record_inbound.side_effect = RuntimeError("db down")
    memory.record_outbound.side_effect = RuntimeError("db down")
    hooks.on_inbound(object(), "u1", True, "diet_checkin", "text", "idli", "wamid.4", 8)
    hooks.record_sent(object(), "u1", "text", "Noted")


def test_agent_handles_only_in_live_mode(monkeypatch):
    monkeypatch.setenv("DIET_AGENT_ENABLED", "1")
    monkeypatch.setenv("DIET_AGENT_MODE", "shadow")
    assert not hooks.agent_handles("diet_checkin", True)
    monkeypatch.setenv("DIET_AGENT_MODE", "live")
    assert hooks.agent_handles("diet_checkin", True)
    assert hooks.agent_handles("weight_checkin", True)
    assert hooks.agent_handles("other", True)
    assert not hooks.agent_handles("question_reply", True)
    assert not hooks.agent_handles("diet_checkin", False)
