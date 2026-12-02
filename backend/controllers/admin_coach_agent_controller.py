"""AI Coach suggestions for the PWA's /admin "Monitor clients" tab.

The coach asks for suggestions on one scheduled strength workout; the AI
Coach agent (backend/coach_agent) reads her latest client summary, the last
7 days in detail and this training day's previous two weeks, and proposes,
per exercise, to keep it, adjust its sets/reps, move it to its
progression or regression, or skip it for that workout — each with a reason
and evidence quoted word for word from that input. Without a summary that
reaches into the last 7 days it refuses (409, needs_summary) and the coach
summarizes the client first. The coach accepts or rejects each suggestion; accepting
applies it the same way the coach's own prescription edit does.
"""
import logging
from typing import Any, Dict, List

from flask import Blueprint, jsonify

from backend.auth import require_admin
from backend.client_summary.repository import ClientSummaryRepository
from backend.coach_agent.apply import ApplyError, ApplyWriteError, apply_suggestion, session_status
from backend.coach_agent.context import SummaryNeededError, build_context
from backend.coach_agent.repository import CoachAgentRepository
from backend.coach_agent.validate import validate_suggestions
from backend.controllers.admin_monitor_controller import exercise_repo, plan_repo


class _LazyAgent:
    """backend.coach_agent.agent, imported on first use: it pulls in the
    Anthropic SDK (~0.5 s), which no request but "Get AI suggestions" needs,
    so serverless cold starts skip it."""

    def __getattr__(self, name: str) -> Any:
        from backend.coach_agent import agent as module
        return getattr(module, name)


agent = _LazyAgent()

logger = logging.getLogger(__name__)

admin_coach_agent_bp = Blueprint("admin_coach_agent", __name__)

coach_repo = CoachAgentRepository(plan_repo.client)
summary_repo = ClientSummaryRepository(plan_repo.client)


def _range(exercise: Dict[str, Any]) -> Any:
    low, high = exercise.get("min_reps"), exercise.get("max_reps")
    return f"{low}-{high}" if low is not None and high is not None else None


def _shape(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """exercise_suggestions rows -> what the admin screen shows: current vs
    proposed (with exercise names and rep ranges), reason, evidence."""
    exercises = coach_repo.get_exercises(
        [row["before"]["exercise_id"] for row in rows]
        + [row["proposed_exercise_id"] for row in rows if row.get("proposed_exercise_id")]
    )
    shaped = []
    for row in rows:
        before = row["before"]
        current = exercises.get(before["exercise_id"], {})
        proposed_exercise = exercises.get(row.get("proposed_exercise_id")) or current
        shaped.append({
            "id": row["id"],
            "session_exercise_id": row["session_exercise_id"],
            "action": row["action"],
            "status": row["status"],
            "reason": row["reason"],
            "evidence": row.get("evidence") or [],
            "current": {
                "exercise_id": before["exercise_id"],
                "name": before.get("name") or current.get("name"),
                "sets": before.get("sets"),
                "reps": before.get("reps"),
                "rep_range": _range(current),
                "is_time_based": bool(current.get("is_time_based")),
            },
            "proposed": None if row["action"] in ("keep", "skip") else {
                "exercise_id": proposed_exercise.get("id"),
                "name": proposed_exercise.get("name"),
                "sets": row.get("proposed_sets"),
                "reps": row.get("proposed_reps"),
                "rep_range": _range(proposed_exercise),
                "is_time_based": bool(proposed_exercise.get("is_time_based")),
            },
        })
    return shaped


def _run_payload(run: Dict[str, Any]) -> Dict[str, Any]:
    rows = sorted(run.get("exercise_suggestions") or [], key=lambda row: row["id"])
    return {
        "run": {"id": run["id"], "overview": run.get("overview"), "model": run.get("model"),
                "created_at": run.get("created_at")},
        "suggestions": _shape(rows),
    }


@admin_coach_agent_bp.post("/api/admin/sessions/<int:session_id>/suggestions")
@require_admin
def create_suggestions(session_id):
    """Run the AI Coach on a scheduled strength workout and store its
    suggestions (replacing any still pending from an earlier run)."""
    session = coach_repo.get_session(session_id)
    if session is None:
        return jsonify({"error": f"Workout {session_id} not found."}), 404
    if session.get("kind") == "cardio":
        return jsonify({"error": "The AI coach only reviews strength workouts."}), 409
    status = session_status(session)
    if status != "scheduled":
        return jsonify({"error": f"Only upcoming workouts can be reviewed (this one is {status})."}), 409

    try:
        context, facts = build_context(coach_repo, summary_repo, plan_repo, session)
    except SummaryNeededError as exc:
        # The agent reads her summary for everything older than 7 days.
        return jsonify({"error": exc.message, "needs_summary": True}), 409
    except Exception:
        logger.exception("Failed to build AI coach context for session_id=%s", session_id)
        return jsonify({"error": "Failed to load this workout's details."}), 500
    if not any(ex["actionable"] for ex in facts["exercises"].values()):
        return jsonify({"error": "Nothing in this workout can be changed."}), 409

    try:
        result = agent.suggest(context, user_id=facts["user_id"], session_id=session_id)
    except Exception:
        logger.exception("AI coach failed for session_id=%s", session_id)
        return jsonify({"error": "The AI coach couldn't finish. Try again."}), 502

    rows = validate_suggestions(result.exercises, facts)
    try:
        run = coach_repo.save_run(session_id, facts["user_id"], result.overview.strip(), agent.MODEL, rows)
    except Exception:
        logger.exception("Failed to store AI coach suggestions for session_id=%s", session_id)
        return jsonify({"error": "Failed to save the suggestions."}), 500
    return jsonify(_run_payload(run)), 200


@admin_coach_agent_bp.get("/api/admin/sessions/<int:session_id>/suggestions")
@require_admin
def latest_suggestions(session_id):
    try:
        run = coach_repo.get_latest_run(session_id)
    except Exception:
        logger.exception("Failed to load AI coach suggestions for session_id=%s", session_id)
        return jsonify({"error": "Failed to load the suggestions."}), 500
    if run is None:
        return jsonify({"run": None, "suggestions": []}), 200
    return jsonify(_run_payload(run)), 200


@admin_coach_agent_bp.post("/api/admin/exercise-suggestions/<int:suggestion_id>/accept")
@require_admin
def accept_suggestion(suggestion_id):
    """Apply one pending suggestion — re-checked against the workout as it
    is now — and return the exercise's new fields for the admin card."""
    suggestion = coach_repo.get_suggestion(suggestion_id)
    if suggestion is None:
        return jsonify({"error": f"Suggestion {suggestion_id} not found."}), 404
    if suggestion["status"] != "pending":
        return jsonify({"error": f"This suggestion is already {suggestion['status']}."}), 409

    try:
        exercise_update = apply_suggestion(plan_repo, coach_repo, exercise_repo, suggestion)
    except ApplyWriteError as exc:
        return jsonify({"error": exc.message}), 500
    except ApplyError as exc:
        return jsonify({"error": exc.message}), 409
    return jsonify({"id": suggestion_id, "status": "accepted", "exercise": exercise_update}), 200


@admin_coach_agent_bp.post("/api/admin/exercise-suggestions/<int:suggestion_id>/reject")
@require_admin
def reject_suggestion(suggestion_id):
    suggestion = coach_repo.get_suggestion(suggestion_id)
    if suggestion is None:
        return jsonify({"error": f"Suggestion {suggestion_id} not found."}), 404
    if suggestion["status"] != "pending":
        return jsonify({"error": f"This suggestion is already {suggestion['status']}."}), 409
    try:
        coach_repo.set_suggestion_status(suggestion_id, "rejected")
    except Exception:
        logger.exception("Failed to reject suggestion_id=%s", suggestion_id)
        return jsonify({"error": "Failed to reject the suggestion."}), 500
    return jsonify({"id": suggestion_id, "status": "rejected"}), 200
