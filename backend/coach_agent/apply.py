"""Apply (and undo) one AI Coach suggestion on an upcoming workout.

Shared by the coach's Accept / Undo buttons and the weekly plan review's
automatic apply. Pure of Flask: callers pass the repositories. Every refusal
is an ApplyError whose message is shown to the coach (HTTP 409).
"""
import logging
from typing import Any, Dict

from backend.plan_review.contract import SUGGESTION_AUTO_APPLIED, SUGGESTION_UNDONE
from backend.repository.workout_plan_repository import app_today, workout_status

logger = logging.getLogger(__name__)


class ApplyError(Exception):
    """The suggestion can't be applied / undone; `message` is for the coach."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ApplyWriteError(ApplyError):
    """A database write failed unexpectedly (HTTP 500, not 409)."""


def swapped_exercise(exercise: Dict[str, Any]) -> Dict[str, Any]:
    """The display fields of a swapped-in exercise, shaped like the
    monitor's exercise entries so the PWA can update the card in place."""
    low, high = exercise.get("min_reps"), exercise.get("max_reps")
    return {
        "exercise_id": exercise["id"],
        "name": exercise["name"],
        "movement_type": exercise["movement_type"],
        "orientation": exercise["orientation"] or None,
        "dominant": exercise["dominant"],
        "is_time_based": exercise["is_time_based"],
        "equipment": exercise["equipment"],
        "video_url": exercise["video_url"] or None,
        "rep_range": f"{low}-{high}" if low is not None and high is not None else None,
    }


def session_status(session: Dict[str, Any]) -> str:
    plan = session.get("plans") or {}
    status, _ = workout_status(session, app_today(), plan_closed=bool(plan.get("completed")))
    return status


def apply_suggestion(plan_repo, coach_repo, exercise_repo, suggestion: Dict[str, Any], status: str = "accepted") -> Dict[str, Any]:
    """Apply one pending suggestion — re-checked against the workout as it
    is now — mark it `status`, and return the exercise's new fields."""
    if suggestion["status"] != "pending":
        raise ApplyError(f"This suggestion is already {suggestion['status']}.")

    row = plan_repo.get_session_exercise_for_edit(suggestion["session_exercise_id"])
    if row is None:
        raise ApplyError("That exercise no longer exists.")
    current = session_status(row.get("sessions") or {})
    if current != "scheduled":
        raise ApplyError(f"Only upcoming workouts can be changed (this one is {current}).")
    if row.get("session_exercise_set_logs"):
        raise ApplyError("She has already logged sets for this exercise.")
    before = suggestion["before"]
    if (
        row.get("skipped")
        or row.get("exercise_id") != before.get("exercise_id")
        or row.get("sets") != before.get("sets")
        or str(row.get("reps")) != str(before.get("reps"))
    ):
        raise ApplyError("This exercise was changed after the suggestion was made. Ask the AI coach again.")

    action = suggestion["action"]
    session_exercise_id = suggestion["session_exercise_id"]
    exercise_update: Dict[str, Any] = {"id": session_exercise_id}
    try:
        if action == "skip":
            plan_repo.set_session_exercise_skipped(session_exercise_id, True, suggestion["reason"])
            exercise_update.update({"skipped": True, "skip_reason": suggestion["reason"]})
        elif action == "adjust":
            plan_repo.update_session_exercise_prescription(
                session_exercise_id, suggestion["proposed_sets"], suggestion["proposed_reps"]
            )
            exercise_update.update({"sets": suggestion["proposed_sets"], "reps": suggestion["proposed_reps"]})
        elif action in ("progress", "regress"):
            swap = exercise_repo.get_exercise(suggestion["proposed_exercise_id"])
            if swap is None:
                raise ApplyError("The suggested exercise no longer exists.")
            plan_repo.update_session_exercise_prescription(
                session_exercise_id, suggestion["proposed_sets"], suggestion["proposed_reps"], exercise=swap
            )
            exercise_update.update({
                "sets": suggestion["proposed_sets"],
                "reps": suggestion["proposed_reps"],
                "exercise": swapped_exercise(swap),
            })
        else:
            raise ApplyError("This suggestion makes no change.")
        coach_repo.set_suggestion_status(suggestion["id"], status)
    except ApplyError:
        raise
    except Exception as exc:
        logger.exception("Failed to apply suggestion_id=%s", suggestion.get("id"))
        raise ApplyWriteError("Failed to apply the suggestion.") from exc
    return exercise_update


def undo_suggestion(plan_repo, coach_repo, exercise_repo, suggestion: Dict[str, Any]) -> Dict[str, Any]:
    """Put back what an applied (auto_applied / accepted) suggestion changed,
    if the exercise still shows exactly what it applied, and mark it undone."""
    if suggestion["status"] not in (SUGGESTION_AUTO_APPLIED, "accepted"):
        raise ApplyError(f"Only an applied suggestion can be undone (this one is {suggestion['status']}).")

    row = plan_repo.get_session_exercise_for_edit(suggestion["session_exercise_id"])
    if row is None:
        raise ApplyError("That exercise no longer exists.")
    current = session_status(row.get("sessions") or {})
    if current != "scheduled":
        raise ApplyError(f"Only upcoming workouts can be changed (this one is {current}).")
    if row.get("session_exercise_set_logs"):
        raise ApplyError("She has already logged sets for this exercise.")

    action = suggestion["action"]
    before = suggestion["before"]
    if action == "skip":
        unchanged = bool(row.get("skipped"))
    elif action in ("adjust", "progress", "regress"):
        applied_exercise_id = (
            suggestion.get("proposed_exercise_id") if action in ("progress", "regress") else before.get("exercise_id")
        )
        unchanged = (
            not row.get("skipped")
            and row.get("exercise_id") == applied_exercise_id
            and row.get("sets") == suggestion.get("proposed_sets")
            and str(row.get("reps")) == str(suggestion.get("proposed_reps"))
        )
    else:
        raise ApplyError("This suggestion made no change.")
    if not unchanged:
        raise ApplyError("This exercise was changed after the suggestion was applied, so it can't be undone.")

    session_exercise_id = suggestion["session_exercise_id"]
    exercise_update: Dict[str, Any] = {"id": session_exercise_id}
    try:
        if action == "skip":
            plan_repo.set_session_exercise_skipped(session_exercise_id, False)
            exercise_update.update({"skipped": False, "skip_reason": None})
        elif action == "adjust":
            plan_repo.update_session_exercise_prescription(session_exercise_id, before["sets"], before["reps"])
            exercise_update.update({"sets": before["sets"], "reps": before["reps"]})
        else:
            original = exercise_repo.get_exercise(before["exercise_id"])
            if original is None:
                raise ApplyError("The original exercise no longer exists.")
            plan_repo.update_session_exercise_prescription(
                session_exercise_id, before["sets"], before["reps"], exercise=original
            )
            exercise_update.update({
                "sets": before["sets"],
                "reps": before["reps"],
                "exercise": swapped_exercise(original),
            })
        coach_repo.set_suggestion_status(suggestion["id"], SUGGESTION_UNDONE)
    except ApplyError:
        raise
    except Exception as exc:
        logger.exception("Failed to undo suggestion_id=%s", suggestion.get("id"))
        raise ApplyWriteError("Failed to undo the suggestion.") from exc
    return exercise_update
