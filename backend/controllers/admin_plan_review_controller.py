"""The weekly plan review in the PWA's /admin "Monitor clients" tab.

The coach sees every review of a client (also shadow-mode ones that were
never applied or sent) with each change the engine and the AI Coach made,
and can undo any AI change that was applied.
"""
import logging

from flask import Blueprint, jsonify, request

from backend.auth import require_admin
from backend.coach_agent.apply import ApplyError, ApplyWriteError, undo_suggestion
from backend.controllers.admin_monitor_controller import exercise_repo, plan_repo
from backend.controllers.plan_review_controller import coach_repo, review_repo
from backend.plan_review.contract import SUGGESTION_UNDONE

logger = logging.getLogger(__name__)

admin_plan_review_bp = Blueprint("admin_plan_review", __name__)

MAX_LIMIT = 20


@admin_plan_review_bp.get("/api/admin/users/<user_id>/plan-reviews")
@require_admin
def list_plan_reviews(user_id):
    """Her reviews, newest first (`?limit=`, default 5), with each AI change's
    status as it is now (it may have been undone since the review was made)."""
    try:
        limit = max(1, min(MAX_LIMIT, int(request.args.get("limit", 5))))
    except ValueError:
        return jsonify({"error": "'limit' must be a number."}), 400
    try:
        reviews = review_repo().list_for_user(user_id, limit=limit)
        ids = [
            c["ai"]["suggestion_id"]
            for review in reviews for c in (review.get("changes") or []) if c.get("ai")
        ]
        statuses = coach_repo().get_suggestion_statuses(ids) if ids else {}
    except Exception:
        logger.exception("Failed to load plan reviews for user_id=%s", user_id)
        return jsonify({"error": "Failed to load the weekly reviews."}), 500
    for review in reviews:
        for change in review.get("changes") or []:
            ai = change.get("ai")
            if ai and ai["suggestion_id"] in statuses:
                ai["status"] = statuses[ai["suggestion_id"]]
    return jsonify({"reviews": reviews}), 200


@admin_plan_review_bp.post("/api/admin/exercise-suggestions/<int:suggestion_id>/undo")
@require_admin
def undo(suggestion_id):
    suggestion = coach_repo().get_suggestion(suggestion_id)
    if suggestion is None:
        return jsonify({"error": f"Suggestion {suggestion_id} not found."}), 404
    try:
        exercise_update = undo_suggestion(plan_repo, coach_repo(), exercise_repo, suggestion)
    except ApplyWriteError as exc:
        return jsonify({"error": exc.message}), 500
    except ApplyError as exc:
        return jsonify({"error": exc.message}), 409
    return jsonify({"id": suggestion_id, "status": SUGGESTION_UNDONE, "exercise": exercise_update}), 200
