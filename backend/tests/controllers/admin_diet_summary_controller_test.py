"""Tests for the coach's diet-summaries endpoint."""
from datetime import date, timedelta
from unittest.mock import MagicMock

import pytest

ADMIN = {"X-Admin-Key": "test-admin-key"}
WEEKLY = {"id": 1, "week_start": "2026-11-23", "status": "shadow", "mode": "shadow", "full_days": 5,
          "flags": [{"nutrient": "protein_g", "direction": "under", "value": 40, "limit": 50, "target": 60}],
          "fact_sheet": "facts", "script": "script", "audio_url": None}
DAILY = {"id": 2, "summary_date": "2026-11-30", "status": "sent", "text": "Nalla", "flags": [], "error": None,
         "sent_at": None}


@pytest.fixture
def ctl(app_module, monkeypatch):
    import backend.controllers.admin_diet_summary_controller as controller

    repo = MagicMock()
    repo.user_exists.return_value = True
    repo.list_weekly_notes.return_value = [WEEKLY]
    repo.list_daily_summaries.return_value = [DAILY]
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")
    monkeypatch.setattr(controller, "summary_repo", repo)
    controller.repo = repo
    return controller


def test_needs_the_admin_key(ctl, app_module):
    assert app_module.app.test_client().get("/api/admin/users/usr_1/diet-summaries").status_code == 401


def test_returns_weekly_and_daily(ctl, app_module):
    body = app_module.app.test_client().get("/api/admin/users/usr_1/diet-summaries", headers=ADMIN).get_json()
    assert body == {"weekly": [WEEKLY], "daily": [DAILY]}
    ctl.repo.list_weekly_notes.assert_called_once_with("usr_1", 4)
    assert ctl.repo.list_daily_summaries.call_args.args == ("usr_1", date.today() - timedelta(days=28))


@pytest.mark.parametrize("asked,used", [("0", 1), ("8", 8), ("500", 26), ("lots", 4), ("-3", 1)])
def test_weeks_are_clamped(ctl, app_module, asked, used):
    app_module.app.test_client().get(f"/api/admin/users/usr_1/diet-summaries?weeks={asked}", headers=ADMIN)
    ctl.repo.list_weekly_notes.assert_called_once_with("usr_1", used)
    assert ctl.repo.list_daily_summaries.call_args.args[1] == date.today() - timedelta(days=used * 7)


def test_unknown_client_is_404(ctl, app_module):
    ctl.repo.user_exists.return_value = False
    assert app_module.app.test_client().get("/api/admin/users/nope/diet-summaries", headers=ADMIN).status_code == 404
