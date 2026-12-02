"""The client's side of the weekly plan review (backend/plan_review).

When her week ends, the plan is progressed, the AI Coach's changes are
applied and she is sent a short voice note. In the app she sees the same
note and the exercises that changed, once, on her dashboard.
"""
import logging
from typing import Any, Dict, List, Optional

from flask import Blueprint, g, jsonify

from backend.auth import require_auth
from backend.coach_agent.repository import CoachAgentRepository
from backend.controllers.admin_monitor_controller import plan_repo
from backend.plan_review.contract import MODE_LIVE, STATUS_READY, SUGGESTION_AUTO_APPLIED

logger = logging.getLogger(__name__)

plan_review_bp = Blueprint("plan_review", __name__)

_review_repo = None


def review_repo():
    """PlanReviewRepository, imported on first use."""
    global _review_repo
    if _review_repo is None:
        from backend.plan_review.repository import PlanReviewRepository
        _review_repo = PlanReviewRepository(plan_repo.client)
    return _review_repo


def coach_repo() -> CoachAgentRepository:
    return CoachAgentRepository(plan_repo.client)


def _view(side: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not side:
        return None
    return {key: side.get(key) for key in ("name", "sets", "reps", "skipped")}


def client_change(change: Dict[str, Any], suggestion_status: Optional[str]) -> Dict[str, Any]:
    """One changed strength entry, reduced to what she may see. An AI change
    that is no longer applied (undone, or never applied) shows what the engine
    alone chose."""
    ai = change.get("ai")
    status = suggestion_status or (ai or {}).get("status")
    # "keep" is the AI agreeing with the engine; a suggestion that was never
    # applied (it failed) or was undone leaves what the engine chose.
    applied = bool(ai) and ai.get("action") != "keep" and status in (SUGGESTION_AUTO_APPLIED, "accepted")
    after = change["after"] if applied or not ai else change["engine"]
    return {
        "session_exercise_id": change["session_exercise_id"],
        "day_number": change.get("day_number"),
        "before": _view(change.get("before")),
        "after": _view(after),
        "reason": (change.get("engine") or {}).get("reason"),
        "ai": {"action": ai["action"], "reason": ai.get("reason")} if applied else None,
    }


def _client_changes(changes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    shown = [c for c in changes if c.get("kind") == "strength" and c.get("changed")]
    ids = [c["ai"]["suggestion_id"] for c in shown if c.get("ai")]
    statuses = coach_repo().get_suggestion_statuses(ids) if ids else {}
    entries = [
        client_change(c, statuses.get(c["ai"]["suggestion_id"]) if c.get("ai") else None) for c in shown
    ]
    # An undone change that the engine left as it was is no change at all.
    return [e for e in entries if e["before"] != e["after"] or e["ai"] is not None]


@plan_review_bp.get("/api/users/<user_id>/plan-review")
@require_auth
def get_plan_review(user_id):
    """The live, ready review of the plan she is on now, or `review: null`."""
    if user_id != g.user_id:
        return jsonify({"error": "You don't have access to this user's review."}), 403
    try:
        current = plan_repo.get_unfinished_plan(user_id)
        review = review_repo().latest_for_plan(current["id"]) if current else None
        if review is None or review.get("mode") != MODE_LIVE or review.get("status") != STATUS_READY:
            return jsonify({"review": None}), 200
        return jsonify({"review": {
            "id": review["id"],
            "new_plan_id": review["new_plan_id"],
            "note_text": review.get("note_text"),
            "audio_url": review.get("audio_url"),
            "seen_at": review.get("seen_at"),
            "changes": _client_changes(review.get("changes") or []),
        }}), 200
    except Exception:
        logger.exception("Failed to load the plan review for user_id=%s", user_id)
        return jsonify({"error": "Failed to load your plan review."}), 500


@plan_review_bp.post("/api/plan-reviews/<int:review_id>/seen")
@require_auth
def mark_seen(review_id):
    try:
        review = review_repo().get(review_id)
        if review is None or review["user_id"] != g.user_id:
            return jsonify({"error": f"Review {review_id} not found."}), 404
        updated = review_repo().mark_seen(review_id)
    except Exception:
        logger.exception("Failed to mark plan review %s seen", review_id)
        return jsonify({"error": "Failed to save that."}), 500
    return jsonify({"id": review_id, "seen_at": updated.get("seen_at")}), 200
