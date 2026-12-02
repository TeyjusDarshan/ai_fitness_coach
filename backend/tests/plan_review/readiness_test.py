from datetime import date, datetime, timedelta, timezone

import pytest

from backend.plan_review.contract import (
    FEEDBACK_WAIT, NO_QUESTIONS_GRACE, TRIGGER_ANSWERS_DONE, TRIGGER_LAST_MISSED,
    TRIGGER_NO_QUESTIONS, TRIGGER_TIMEOUT,
)
from backend.plan_review.readiness import parse_ts, plan_ready_to_progress

TODAY = date(2026, 10, 16)
DONE = "2026-10-12T10:30:00+00:00"


def _session(sid, day, scheduled, completed_at=None):
    return {"id": sid, "day_number": day, "scheduled_date": scheduled, "completed_at": completed_at}


def _at(completed_at, **delta):
    return parse_ts(completed_at) + timedelta(**delta)


def test_no_sessions_is_not_ready_or_resolved():
    r = plan_ready_to_progress([], {}, datetime.now(timezone.utc), TODAY)
    assert (r.ready, r.resolved, r.trigger, r.due_at) == (False, False, None, None)


def test_a_session_still_to_come_is_unresolved():
    sessions = [_session(1, 1, "2026-10-12", DONE), _session(2, 3, "2026-10-16")]  # day 3 is today
    r = plan_ready_to_progress(sessions, {}, datetime.now(timezone.utc), TODAY)
    assert (r.ready, r.resolved) == (False, False)


def test_last_session_missed_is_ready_at_once():
    sessions = [_session(1, 1, "2026-10-12", DONE), _session(2, 3, "2026-10-14")]
    r = plan_ready_to_progress(sessions, {}, datetime.now(timezone.utc), TODAY)
    assert (r.ready, r.trigger, r.resolved) == (True, TRIGGER_LAST_MISSED, True)


def test_last_is_the_latest_date_then_day_number():
    # An earlier day missed, the last one completed: judged by the completed one.
    sessions = [_session(1, 1, "2026-10-12"), _session(2, 3, "2026-10-14", DONE)]
    now = _at(DONE, minutes=5)
    r = plan_ready_to_progress(sessions, {}, now, TODAY)
    assert (r.ready, r.resolved) == (False, True)


def test_timeout_after_the_feedback_wait():
    sessions = [_session(1, 1, "2026-10-12", DONE)]
    open_round = {1: [{"status": "open", "expires_at": "2999-01-01T00:00:00+00:00"}]}
    r = plan_ready_to_progress(sessions, open_round, _at(DONE) + FEEDBACK_WAIT, TODAY)
    assert (r.ready, r.trigger) == (True, TRIGGER_TIMEOUT)


def test_open_round_waits_with_due_at():
    sessions = [_session(1, 1, "2026-10-12", DONE)]
    now = _at(DONE, hours=2)
    rounds = {1: [{"status": "open", "expires_at": (now + timedelta(hours=5)).isoformat()}]}
    r = plan_ready_to_progress(sessions, rounds, now, TODAY)
    assert (r.ready, r.resolved, r.trigger) == (False, True, None)
    assert r.due_at == _at(DONE) + FEEDBACK_WAIT


def test_answered_rounds_are_ready():
    sessions = [_session(1, 1, "2026-10-12", DONE)]
    rounds = {1: [{"status": "answered", "expires_at": "2026-10-13T10:30:00+00:00"}]}
    r = plan_ready_to_progress(sessions, rounds, _at(DONE, hours=2), TODAY)
    assert (r.ready, r.trigger) == (True, TRIGGER_ANSWERS_DONE)


def test_an_expired_round_still_marked_open_counts_as_done():
    sessions = [_session(1, 1, "2026-10-12", DONE)]
    now = _at(DONE, hours=3)
    rounds = {1: [{"status": "open", "expires_at": (now - timedelta(seconds=1)).isoformat()}]}
    assert plan_ready_to_progress(sessions, rounds, now, TODAY).trigger == TRIGGER_ANSWERS_DONE


def test_superseded_round_one_with_open_round_two_waits():
    sessions = [_session(1, 1, "2026-10-12", DONE)]
    now = _at(DONE, hours=3)
    rounds = {1: [
        {"status": "superseded", "expires_at": (now + timedelta(hours=1)).isoformat()},
        {"status": "open", "expires_at": (now + timedelta(hours=1)).isoformat()},
    ]}
    assert plan_ready_to_progress(sessions, rounds, now, TODAY).ready is False


def test_superseded_round_one_and_answered_round_two_is_ready():
    sessions = [_session(1, 1, "2026-10-12", DONE)]
    now = _at(DONE, hours=3)
    rounds = {1: [{"status": "superseded", "expires_at": DONE}, {"status": "answered", "expires_at": DONE}]}
    assert plan_ready_to_progress(sessions, rounds, now, TODAY).trigger == TRIGGER_ANSWERS_DONE


def test_only_the_last_sessions_rounds_count():
    sessions = [_session(1, 1, "2026-10-12", DONE), _session(2, 3, "2026-10-14", DONE)]
    now = _at(DONE, minutes=30)
    rounds = {1: [{"status": "answered", "expires_at": DONE}]}
    r = plan_ready_to_progress(sessions, rounds, now, TODAY)
    assert (r.ready, r.due_at) == (False, _at(DONE) + FEEDBACK_WAIT)  # none on the last: still in the grace


def test_no_questions_before_and_after_the_grace():
    sessions = [_session(1, 1, "2026-10-12", DONE)]
    before = plan_ready_to_progress(sessions, {}, _at(DONE) + NO_QUESTIONS_GRACE - timedelta(seconds=1), TODAY)
    assert (before.ready, before.resolved, before.due_at) == (False, True, _at(DONE) + FEEDBACK_WAIT)
    after = plan_ready_to_progress(sessions, {}, _at(DONE) + NO_QUESTIONS_GRACE, TODAY)
    assert (after.ready, after.trigger) == (True, TRIGGER_NO_QUESTIONS)


@pytest.mark.parametrize("text", [
    "2026-10-12T10:30:00+00:00", "2026-10-12T10:30:00Z", "2026-10-12T10:30:00.24048+00:00",
    "2026-10-12 10:30:00.2404+05:30", "2026-10-12T10:30:00.123456789+00:00", "2026-10-12T10:30:00",
])
def test_parse_ts_accepts_postgrest_shapes(text):
    assert parse_ts(text).tzinfo is not None


def test_five_digit_fractions_and_offsets_work_end_to_end():
    done = "2026-10-12T10:30:00.24048+00:00"
    sessions = [_session(1, 1, "2026-10-12", done)]
    rounds = {1: [{"status": "open", "expires_at": "2026-10-12T20:00:00.5+00:00"}]}
    now = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)
    assert plan_ready_to_progress(sessions, rounds, now, TODAY).ready is False
    assert plan_ready_to_progress(sessions, rounds, now + timedelta(hours=9), TODAY).trigger == TRIGGER_TIMEOUT
