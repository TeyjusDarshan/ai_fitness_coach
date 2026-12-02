"""Tests for the weekly plan review endpoints (plan_review_controller.py,
admin_plan_review_controller.py). The review repository is mocked; the
blueprints are registered on a small app of their own."""
import sys
from unittest.mock import MagicMock

import pytest
from flask import Flask

from backend.coach_agent.apply import ApplyError, ApplyWriteError

ADMIN = {"X-Admin-Key": "test-admin-key"}


def _change(**overrides):
    change = {
        "kind": "strength", "session_id": 1, "day_number": 1, "session_exercise_id": 10,
        "before": {"exercise_id": 3, "name": "Squat", "sets": 3, "reps": "10"},
        "engine": {"exercise_id": 3, "name": "Squat", "sets": 3, "reps": "12", "reason": "easy"},
        "after": {"exercise_id": 4, "name": "Box squat", "sets": 3, "reps": "12", "skipped": False},
        "ai": {"suggestion_id": 7, "action": "regress", "reason": "knee hurts", "evidence": [],
               "status": "auto_applied"},
        "loaded_joints": ["knee"], "changed": True,
    }
    change.update(overrides)
    return change


UNCHANGED = _change(session_exercise_id=11, ai=None, changed=False)
CARDIO = {"kind": "cardio", "session_id": 2, "day_number": 2, "before": {"rounds": 1, "work_seconds": 30},
          "after": {"rounds": 1, "work_seconds": 40}, "changed": True}


def _review(**overrides):
    review = {"id": 5, "user_id": "usr_1", "new_plan_id": 20, "mode": "live", "status": "ready",
              "note_text": "Hi ma", "audio_url": "https://a/x.ogg", "seen_at": None,
              "changes": [_change(), UNCHANGED, CARDIO]}
    review.update(overrides)
    return review


@pytest.fixture
def ctl(app_module, monkeypatch, sign_in):
    for name in ("backend.controllers.plan_review_controller", "backend.controllers.admin_plan_review_controller"):
        sys.modules.pop(name, None)
    import backend.controllers.admin_plan_review_controller as admin_ctl
    import backend.controllers.plan_review_controller as ctl_module

    reviews = MagicMock()
    coach = MagicMock()
    coach.get_suggestion_statuses.return_value = {7: "auto_applied"}
    monkeypatch.setattr(ctl_module, "review_repo", lambda: reviews)
    monkeypatch.setattr(ctl_module, "coach_repo", lambda: coach)
    monkeypatch.setattr(admin_ctl, "review_repo", lambda: reviews)
    monkeypatch.setattr(admin_ctl, "coach_repo", lambda: coach)
    monkeypatch.setattr(ctl_module.plan_repo, "get_unfinished_plan", MagicMock(return_value={"id": 20}))
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")

    app = Flask(__name__)
    app.register_blueprint(ctl_module.plan_review_bp)
    app.register_blueprint(admin_ctl.admin_plan_review_bp)
    sign_in("usr_1")  # stubs the session lookup; the cookie is set below
    import backend.auth as auth
    from backend.tests.conftest import TEST_SESSION_TOKEN

    client = app.test_client()
    client.set_cookie(auth.SESSION_COOKIE, TEST_SESSION_TOKEN, path="/api")
    return client, reviews, coach, admin_ctl, ctl_module


def test_her_review_lists_only_changed_strength_entries(ctl):
    client, reviews, _, _, _ = ctl
    reviews.latest_for_plan.return_value = _review()
    body = client.get("/api/users/usr_1/plan-review").get_json()["review"]
    reviews.latest_for_plan.assert_called_once_with(20)
    assert body["id"] == 5 and body["audio_url"] == "https://a/x.ogg" and body["seen_at"] is None
    assert len(body["changes"]) == 1
    change = body["changes"][0]
    assert change["before"]["name"] == "Squat" and change["after"]["name"] == "Box squat"
    assert change["reason"] == "easy" and change["ai"] == {"action": "regress", "reason": "knee hurts"}
    assert "evidence" not in str(change)


def test_an_undone_ai_change_shows_what_the_engine_chose(ctl):
    client, reviews, coach, _, _ = ctl
    coach.get_suggestion_statuses.return_value = {7: "undone"}
    reviews.latest_for_plan.return_value = _review()
    change = client.get("/api/users/usr_1/plan-review").get_json()["review"]["changes"][0]
    assert change["after"]["name"] == "Squat" and change["after"]["reps"] == "12" and change["ai"] is None


def test_no_review_when_none_or_not_live_ready(ctl):
    client, reviews, _, _, _ = ctl
    reviews.latest_for_plan.return_value = None
    assert client.get("/api/users/usr_1/plan-review").get_json() == {"review": None}
    reviews.latest_for_plan.return_value = _review(mode="shadow")
    assert client.get("/api/users/usr_1/plan-review").get_json() == {"review": None}


def test_her_review_is_her_own_and_needs_sign_in(ctl, monkeypatch):
    client, _, _, _, ctl_module = ctl
    assert client.get("/api/users/usr_2/plan-review").status_code == 403
    assert client.post("/api/plan-reviews/5/seen").status_code != 401
    anonymous = client.application.test_client()
    assert anonymous.get("/api/users/usr_1/plan-review").status_code == 401


def test_mark_seen_is_own_only(ctl):
    client, reviews, _, _, _ = ctl
    reviews.get.return_value = _review()
    reviews.mark_seen.return_value = {"id": 5, "seen_at": "2026-12-02T05:00:00+00:00"}
    assert client.post("/api/plan-reviews/5/seen").get_json() == {"id": 5, "seen_at": "2026-12-02T05:00:00+00:00"}
    reviews.get.return_value = _review(user_id="usr_2")
    assert client.post("/api/plan-reviews/5/seen").status_code == 404
    reviews.get.return_value = None
    assert client.post("/api/plan-reviews/5/seen").status_code == 404


def test_admin_list_overlays_current_suggestion_status(ctl):
    client, reviews, coach, _, _ = ctl
    coach.get_suggestion_statuses.return_value = {7: "undone"}
    reviews.list_for_user.return_value = [_review()]
    assert client.get("/api/admin/users/usr_1/plan-reviews").status_code == 401
    body = client.get("/api/admin/users/usr_1/plan-reviews?limit=2", headers=ADMIN).get_json()
    reviews.list_for_user.assert_called_once_with("usr_1", limit=2)
    assert body["reviews"][0]["changes"][0]["ai"]["status"] == "undone"
    assert client.get("/api/admin/users/usr_1/plan-reviews?limit=x", headers=ADMIN).status_code == 400


def test_undo_maps_results_and_errors(ctl, monkeypatch):
    client, _, coach, admin_ctl, _ = ctl
    url = "/api/admin/exercise-suggestions/7/undo"
    assert client.post(url).status_code == 401
    coach.get_suggestion.return_value = None
    assert client.post(url, headers=ADMIN).status_code == 404
    coach.get_suggestion.return_value = {"id": 7}
    undo = MagicMock(return_value={"id": 10, "sets": 3, "reps": "10"})
    monkeypatch.setattr(admin_ctl, "undo_suggestion", undo)
    response = client.post(url, headers=ADMIN)
    assert response.get_json() == {"id": 7, "status": "undone", "exercise": {"id": 10, "sets": 3, "reps": "10"}}
    undo.side_effect = ApplyError("She has already logged sets for this exercise.")
    response = client.post(url, headers=ADMIN)
    assert response.status_code == 409 and "logged sets" in response.get_json()["error"]
    undo.side_effect = ApplyWriteError("Failed to undo the suggestion.")
    assert client.post(url, headers=ADMIN).status_code == 500
