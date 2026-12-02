"""The coach's view of the diet texts and weekly voice notes sent to a
client (Monitor clients, "Weekly diet notes" card).

`GET /api/admin/users/<user_id>/diet-summaries?weeks=4` — the weekly notes
of the last `weeks` weeks and the daily texts of the last `weeks * 7` days,
newest first. `weeks` is clamped to 1-26.
"""
import logging
from datetime import date, timedelta

from flask import Blueprint, jsonify, request

from backend.auth import require_admin
from backend.controllers.admin_monitor_controller import plan_repo
from backend.repository.diet_summary_repository import DietSummaryRepository

logger = logging.getLogger(__name__)

admin_diet_summary_bp = Blueprint("admin_diet_summary", __name__)

summary_repo = DietSummaryRepository(plan_repo.client)

DEFAULT_WEEKS = 4
MAX_WEEKS = 26


def _weeks_param() -> int:
    try:
        weeks = int(request.args.get("weeks", DEFAULT_WEEKS))
    except (TypeError, ValueError):
        weeks = DEFAULT_WEEKS
    return max(1, min(MAX_WEEKS, weeks))


@admin_diet_summary_bp.get("/api/admin/users/<user_id>/diet-summaries")
@require_admin
def get_diet_summaries(user_id):
    weeks = _weeks_param()
    try:
        if not summary_repo.user_exists(user_id):
            return jsonify({"error": f"No client with id {user_id}."}), 404
        start = date.today() - timedelta(days=weeks * 7)
        return jsonify({
            "weekly": summary_repo.list_weekly_notes(user_id, weeks),
            "daily": summary_repo.list_daily_summaries(user_id, start),
        })
    except Exception:
        logger.exception("Failed to load the diet summaries for %s", user_id)
        return jsonify({"error": "Failed to load the diet summaries."}), 500
