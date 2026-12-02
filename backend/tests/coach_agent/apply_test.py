"""Tests for backend/coach_agent/apply.py: applying and undoing one AI Coach
suggestion. The repositories are mocks."""
from unittest.mock import MagicMock

import pytest

from backend.coach_agent.apply import ApplyError, ApplyWriteError, apply_suggestion, undo_suggestion

FUTURE = "2999-01-01"
PAST = "2000-01-01"
BEFORE = {"exercise_id": 10, "name": "Squat", "sets": 3, "reps": "10"}
SWAP = {"id": 30, "name": "Sit to stand", "min_reps": 8, "max_reps": 15, "movement_type": "squat",
        "orientation": None, "dominant": True, "is_time_based": False, "equipment": "bodyweight", "video_url": None}
ORIGINAL = {**SWAP, "id": 10, "name": "Squat"}


@pytest.fixture
def repos():
    plan_repo, coach_repo, exercise_repo = MagicMock(), MagicMock(), MagicMock()
    plan_repo.get_session_exercise_for_edit.return_value = _row()
    exercise_repo.get_exercise.return_value = SWAP
    return plan_repo, coach_repo, exercise_repo


def _row(**overrides):
    row = {"id": 1, "exercise_id": 10, "sets": 3, "reps": "10", "skipped": False,
           "session_exercise_set_logs": [],
           "sessions": {"id": 5, "scheduled_date": FUTURE, "completed_at": None,
                        "plans": {"user_id": "u", "completed": False}}}
    row.update(overrides)
    return row


def _suggestion(**overrides):
    row = {"id": 500, "session_exercise_id": 1, "action": "adjust", "status": "pending", "reason": "R",
           "proposed_sets": 3, "proposed_reps": "11", "proposed_exercise_id": None, "before": dict(BEFORE)}
    row.update(overrides)
    return row


def _apply(repos, suggestion, **kwargs):
    return apply_suggestion(*repos, suggestion, **kwargs)


def _undo(repos, suggestion):
    return undo_suggestion(*repos, suggestion)


# ---------- apply ----------

def test_apply_adjust(repos):
    plan_repo, coach_repo, _ = repos
    assert _apply(repos, _suggestion()) == {"id": 1, "sets": 3, "reps": "11"}
    plan_repo.update_session_exercise_prescription.assert_called_once_with(1, 3, "11")
    coach_repo.set_suggestion_status.assert_called_once_with(500, "accepted")


def test_apply_skip(repos):
    plan_repo, coach_repo, _ = repos
    assert _apply(repos, _suggestion(action="skip")) == {"id": 1, "skipped": True, "skip_reason": "R"}
    plan_repo.set_session_exercise_skipped.assert_called_once_with(1, True, "R")
    coach_repo.set_suggestion_status.assert_called_once_with(500, "accepted")


@pytest.mark.parametrize("action", ["progress", "regress"])
def test_apply_swap(repos, action):
    plan_repo, _, _ = repos
    result = _apply(repos, _suggestion(action=action, proposed_exercise_id=30, proposed_reps="12"))
    assert result["exercise"]["exercise_id"] == 30 and result["exercise"]["rep_range"] == "8-15"
    assert (result["sets"], result["reps"]) == (3, "12")
    plan_repo.update_session_exercise_prescription.assert_called_once_with(1, 3, "12", exercise=SWAP)


def test_apply_uses_the_given_status(repos):
    _, coach_repo, _ = repos
    _apply(repos, _suggestion(), status="auto_applied")
    coach_repo.set_suggestion_status.assert_called_once_with(500, "auto_applied")


@pytest.mark.parametrize("suggestion, row, why", [
    (_suggestion(status="rejected"), _row(), "already rejected"),
    (_suggestion(), None, "no longer exists"),
    (_suggestion(), _row(sessions={"id": 5, "scheduled_date": PAST, "completed_at": None,
                                   "plans": {"completed": False}}), "Only upcoming"),
    (_suggestion(), _row(session_exercise_set_logs=[{"set_number": 1}]), "already logged"),
    (_suggestion(), _row(sets=4), "changed after"),
    (_suggestion(), _row(reps="9"), "changed after"),
    (_suggestion(), _row(exercise_id=99), "changed after"),
    (_suggestion(), _row(skipped=True), "changed after"),
    (_suggestion(action="keep"), _row(), "makes no change"),
    (_suggestion(action="regress", proposed_exercise_id=30), "swap-gone", "suggested exercise no longer"),
])
def test_apply_refusals(repos, suggestion, row, why):
    plan_repo, coach_repo, exercise_repo = repos
    if row == "swap-gone":
        exercise_repo.get_exercise.return_value = None
    else:
        plan_repo.get_session_exercise_for_edit.return_value = row
    with pytest.raises(ApplyError) as info:
        _apply(repos, suggestion)
    assert why in info.value.message
    plan_repo.update_session_exercise_prescription.assert_not_called()
    plan_repo.set_session_exercise_skipped.assert_not_called()
    coach_repo.set_suggestion_status.assert_not_called()


def test_apply_reports_a_failed_write(repos):
    repos[0].update_session_exercise_prescription.side_effect = RuntimeError("db")
    with pytest.raises(ApplyWriteError) as info:
        _apply(repos, _suggestion())
    assert info.value.message == "Failed to apply the suggestion."


# ---------- undo ----------

def test_undo_adjust(repos):
    plan_repo, coach_repo, _ = repos
    plan_repo.get_session_exercise_for_edit.return_value = _row(reps="11")
    assert _undo(repos, _suggestion(status="auto_applied")) == {"id": 1, "sets": 3, "reps": "10"}
    plan_repo.update_session_exercise_prescription.assert_called_once_with(1, 3, "10")
    coach_repo.set_suggestion_status.assert_called_once_with(500, "undone")


def test_undo_skip(repos):
    plan_repo, coach_repo, _ = repos
    plan_repo.get_session_exercise_for_edit.return_value = _row(skipped=True)
    assert _undo(repos, _suggestion(action="skip", status="accepted")) == {"id": 1, "skipped": False, "skip_reason": None}
    plan_repo.set_session_exercise_skipped.assert_called_once_with(1, False)
    coach_repo.set_suggestion_status.assert_called_once_with(500, "undone")


@pytest.mark.parametrize("action", ["progress", "regress"])
def test_undo_swap_restores_the_original_exercise(repos, action):
    plan_repo, coach_repo, exercise_repo = repos
    exercise_repo.get_exercise.return_value = ORIGINAL
    plan_repo.get_session_exercise_for_edit.return_value = _row(exercise_id=30, reps="12")
    result = _undo(repos, _suggestion(action=action, status="auto_applied", proposed_exercise_id=30, proposed_reps="12"))
    assert result["exercise"]["exercise_id"] == 10 and (result["sets"], result["reps"]) == (3, "10")
    exercise_repo.get_exercise.assert_called_once_with(10)
    plan_repo.update_session_exercise_prescription.assert_called_once_with(1, 3, "10", exercise=ORIGINAL)
    coach_repo.set_suggestion_status.assert_called_once_with(500, "undone")


@pytest.mark.parametrize("suggestion, row, why", [
    (_suggestion(status="pending"), _row(reps="11"), "Only an applied"),
    (_suggestion(status="undone"), _row(reps="11"), "Only an applied"),
    (_suggestion(status="auto_applied"), None, "no longer exists"),
    (_suggestion(status="auto_applied"), _row(reps="11", sessions={
        "id": 5, "scheduled_date": PAST, "completed_at": None, "plans": {"completed": False}}), "Only upcoming"),
    (_suggestion(status="auto_applied"), _row(reps="11", session_exercise_set_logs=[{"set_number": 1}]), "already logged"),
    (_suggestion(status="auto_applied"), _row(reps="12"), "changed after"),
    (_suggestion(status="auto_applied"), _row(reps="11", sets=4), "changed after"),
    (_suggestion(status="auto_applied"), _row(reps="11", skipped=True), "changed after"),
    (_suggestion(action="skip", status="auto_applied"), _row(skipped=False), "changed after"),
    (_suggestion(action="regress", status="auto_applied", proposed_exercise_id=30), _row(reps="11"), "changed after"),
    (_suggestion(action="keep", status="auto_applied"), _row(), "no change"),
])
def test_undo_refusals(repos, suggestion, row, why):
    plan_repo, coach_repo, _ = repos
    plan_repo.get_session_exercise_for_edit.return_value = row
    with pytest.raises(ApplyError) as info:
        _undo(repos, suggestion)
    assert why in info.value.message
    plan_repo.update_session_exercise_prescription.assert_not_called()
    plan_repo.set_session_exercise_skipped.assert_not_called()
    coach_repo.set_suggestion_status.assert_not_called()


def test_undo_refuses_when_the_original_exercise_is_gone(repos):
    plan_repo, coach_repo, exercise_repo = repos
    exercise_repo.get_exercise.return_value = None
    plan_repo.get_session_exercise_for_edit.return_value = _row(exercise_id=30, reps="12")
    with pytest.raises(ApplyError):
        _undo(repos, _suggestion(action="regress", status="auto_applied", proposed_exercise_id=30, proposed_reps="12"))
    coach_repo.set_suggestion_status.assert_not_called()


def test_save_run_stores_plan_review_id_only_when_given():
    from backend.coach_agent.repository import CoachAgentRepository

    client = MagicMock()
    table = client.table.return_value
    table.select.return_value.eq.return_value.execute.return_value.data = []
    table.insert.return_value.execute.return_value.data = [{"id": 9}]
    repo = CoachAgentRepository(client)

    repo.save_run(1, "u", "o", "m", [])
    assert table.insert.call_args.args[0] == {"session_id": 1, "user_id": "u", "overview": "o", "model": "m"}
    repo.save_run(1, "u", "o", "m", [], plan_review_id=4)
    assert table.insert.call_args.args[0]["plan_review_id"] == 4
