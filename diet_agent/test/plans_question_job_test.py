"""The 8 pm plan question job (diet_agent/plans/question_job.py)."""
from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from diet_agent.plans import question_job
from diet_agent.test.plans_service_test import FakeSupabase

IST = ZoneInfo("Asia/Kolkata")


def _tables(window_open=True):
    return {
        "user_profiles": [
            {"user_id": "u1", "name": "Priya", "whatsapp_number": "919800000001", "timezone": "Asia/Kolkata",
             "diet_enabled": True, "diet_setup": {"goal": "lose"}},
            {"user_id": "u2", "name": "No diet", "whatsapp_number": "919800000002", "timezone": "Asia/Kolkata",
             "diet_enabled": False, "diet_setup": {"goal": "lose"}},
            {"user_id": "u3", "name": "No setup", "whatsapp_number": "919800000003", "timezone": "Asia/Kolkata",
             "diet_enabled": True, "diet_setup": None},
        ],
        "whatsapp_reply_windows": [{"phone_number": "919800000001", "window_open": window_open}],
        "meal_plan_questions": [],
    }


def _at(hour, minute):
    return lambda tz: datetime(2026, 12, 3, hour, minute, tzinfo=IST)


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv(question_job.PLAN_QUESTION_ENV, "1")


def _run(db, mode, monkeypatch, when=(20, 5), **kwargs):
    monkeypatch.setenv("DIET_AGENT_MODE", mode)
    memory, sender = MagicMock(), MagicMock()
    counts = question_job.run(db, due=True, memory=memory, sender=sender, now_fn=_at(*when), **kwargs)
    return counts, memory, sender


@pytest.mark.parametrize("hour, minute, due", [(19, 59, False), (20, 0, True), (20, 44, True), (20, 45, False)])
def test_due_window(hour, minute, due):
    assert question_job.is_due(datetime(2026, 12, 3, hour, minute, tzinfo=IST)) is due


def test_flag_off_does_nothing(monkeypatch):
    monkeypatch.delenv(question_job.PLAN_QUESTION_ENV, raising=False)
    db = FakeSupabase(_tables())
    counts, memory, sender = _run(db, "live", monkeypatch)
    assert counts == {} and db.calls == []
    sender.assert_not_called()
    memory.record_outbound.assert_not_called()


def test_not_due_outside_8pm(enabled, monkeypatch):
    db = FakeSupabase(_tables())
    counts, memory, sender = _run(db, "live", monkeypatch, when=(18, 0))
    assert counts == {"not_due": 1} and db.tables["meal_plan_questions"] == []


def test_shadow_records_but_never_sends(enabled, monkeypatch):
    db = FakeSupabase(_tables(window_open=True))
    counts, memory, sender = _run(db, "shadow", monkeypatch)
    assert counts == {"shadow": 1}
    sender.assert_not_called()
    row = db.tables["meal_plan_questions"][0]
    assert row["status"] == "shadow" and row["plan_date"] == "2026-12-04" and row["user_id"] == "u1"
    memory.record_outbound.assert_called_once_with(
        "u1", "event", f"8 pm question: {question_job.QUESTION_TEXT} (plan for 2026-12-04)", shadow=True)


def test_live_window_open_sends(enabled, monkeypatch):
    db = FakeSupabase(_tables(window_open=True))
    counts, memory, sender = _run(db, "live", monkeypatch)
    assert counts == {"sent": 1}
    sender.assert_called_once_with("919800000001", question_job.QUESTION_TEXT)
    row = db.tables["meal_plan_questions"][0]
    assert row["status"] == "sent" and row["sent_at"]
    assert memory.record_outbound.call_args.kwargs["shadow"] is False


def test_live_window_closed_skips(enabled, monkeypatch):
    db = FakeSupabase(_tables(window_open=False))
    counts, memory, sender = _run(db, "live", monkeypatch)
    assert counts == {"skipped_window_closed": 1}
    sender.assert_not_called()
    memory.record_outbound.assert_not_called()
    assert db.tables["meal_plan_questions"][0]["status"] == "skipped_window_closed"


def test_live_send_failure(enabled, monkeypatch):
    db = FakeSupabase(_tables())
    monkeypatch.setenv("DIET_AGENT_MODE", "live")
    memory = MagicMock()
    counts = question_job.run(db, memory=memory, sender=MagicMock(side_effect=RuntimeError("down")), now_fn=_at(20, 5))
    assert counts == {"failed": 1}
    assert db.tables["meal_plan_questions"][0]["status"] == "failed"
    memory.record_outbound.assert_not_called()


def test_once_per_day(enabled, monkeypatch):
    db = FakeSupabase(_tables())
    _run(db, "live", monkeypatch)
    counts, memory, sender = _run(db, "live", monkeypatch, when=(20, 20))
    assert counts == {"already_handled": 1} and len(db.tables["meal_plan_questions"]) == 1
    sender.assert_not_called()


def test_dry_run_writes_and_sends_nothing(enabled, monkeypatch, capsys):
    db = FakeSupabase(_tables())
    counts, memory, sender = _run(db, "live", monkeypatch, dry_run=True)
    assert counts == {"sent": 1}
    assert db.tables["meal_plan_questions"] == []
    assert all(op == "select" for _, op in db.calls)
    sender.assert_not_called()
    memory.record_outbound.assert_not_called()
    assert "-> sent" in capsys.readouterr().out


def test_one_user(enabled, monkeypatch):
    db = FakeSupabase(_tables())
    counts, _, _ = _run(db, "shadow", monkeypatch, user_id="u2")
    assert counts == {}
