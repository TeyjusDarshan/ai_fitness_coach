"""The weekly diet voice note, with fake repos, Claude, TTS and WhatsApp."""
from datetime import date, datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from voice_processor import diet_weekly as dw
from voice_processor.diet_weekly_prompts import build_user_prompt

IST = ZoneInfo("Asia/Kolkata")
SUNDAY_8PM = datetime(2026, 11, 22, 20, 5, tzinfo=IST)
WEEK = date(2026, 11, 16)
SETUP = {"height_cm": 160, "weight_kg": 74.0, "age": 52, "goal": "lose", "completed_at": "2026-10-05T05:00:00+00:00"}
CLIENT = {"user_id": "u1", "name": "Priya", "gender": "female", "timezone": "Asia/Kolkata",
          "whatsapp_number": "919876543210", "diet_setup": SETUP, "nutrition_targets": {"energy_kcal": 1500},
          "weight_goal": None, "weight_goal_kg": None}


@pytest.fixture
def repo():
    repo = MagicMock()
    repo.get.return_value = None
    repo.create.return_value = {"id": 7}
    repo.get_weight_week.return_value = {"id": 40, "outcome": "wait", "avg_kg": 72.4}
    repo.latest_weight.return_value = 72.4
    return repo


@pytest.fixture
def diet_repo():
    diet_repo = MagicMock()
    diet_repo.list_meal_logs.return_value = []
    return diet_repo


@pytest.fixture
def fakes(monkeypatch):
    write = MagicMock(return_value=("Hi ma, script", "claude-sonnet-5-5"))
    speak = MagicMock(return_value="https://x/note.ogg")
    monkeypatch.setattr(dw, "write_script", write)
    monkeypatch.setattr(dw, "speak", speak)
    sender = MagicMock()
    return MagicMock(write=write, speak=speak, sender=sender)


def go(repo, diet_repo, fakes, now=SUNDAY_8PM, window=True, **kwargs):
    kwargs.setdefault("mode", dw.LIVE)
    return dw.handle(CLIENT, now, repo, diet_repo, lambda: fakes.sender, lambda phone: window, **kwargs)


def test_due_only_sunday_20_00_to_20_45_her_time():
    assert dw.due_week(SUNDAY_8PM) == WEEK
    assert dw.due_week(SUNDAY_8PM.replace(hour=19, minute=59)) is None
    assert dw.due_week(SUNDAY_8PM.replace(minute=45)) is None
    assert dw.due_week(datetime(2026, 11, 21, 20, 5, tzinfo=IST)) is None


def test_not_due_does_nothing(repo, diet_repo, fakes):
    assert go(repo, diet_repo, fakes, now=datetime(2026, 11, 21, 20, 5, tzinfo=IST)) == "not_due"
    repo.create.assert_not_called()


def test_window_closed_is_stored_and_nothing_is_generated(repo, diet_repo, fakes):
    assert go(repo, diet_repo, fakes, window=False) == "skipped_window_closed"
    assert repo.create.call_args.args[0]["status"] == "skipped_window_closed"
    fakes.write.assert_not_called()
    fakes.speak.assert_not_called()
    diet_repo.list_meal_logs.assert_not_called()


def test_already_handled(repo, diet_repo, fakes):
    repo.get.return_value = {"id": 1}
    assert go(repo, diet_repo, fakes) == "already_handled"
    fakes.write.assert_not_called()


def test_missing_weight_week_still_runs_food_only(repo, diet_repo, fakes):
    repo.get_weight_week.return_value = None
    assert go(repo, diet_repo, fakes) == "sent"
    sheet = fakes.write.call_args.args[0]
    assert "weight: no weekly result" in sheet
    assert repo.create.call_args.args[0]["weight_week_id"] is None


def test_shadow_stores_without_sending(repo, diet_repo, fakes):
    assert go(repo, diet_repo, fakes, mode=dw.SHADOW) == "shadow"
    fields = repo.update.call_args.args[1]
    assert (fields["status"], fields["script"], fields["audio_url"]) == ("shadow", "Hi ma, script", "https://x/note.ogg")
    fakes.sender.send_audio.assert_not_called()


def test_live_sends_the_audio(repo, diet_repo, fakes):
    assert go(repo, diet_repo, fakes) == "sent"
    fakes.sender.send_audio.assert_called_once_with("919876543210", "https://x/note.ogg")
    fields = repo.update.call_args.args[1]
    assert fields["status"] == "sent" and fields["sent_at"]
    first = repo.create.call_args.args[0]
    assert first["status"] == "pending" and first["fact_sheet"] and first["weight_week_id"] == 40


def test_failure_is_stored_and_keeps_the_script(repo, diet_repo, fakes):
    fakes.speak.side_effect = RuntimeError("tts down")
    assert go(repo, diet_repo, fakes) == "failed"
    fields = repo.update.call_args.args[1]
    assert fields["status"] == "failed" and "tts down" in fields["error"] and fields["script"] == "Hi ma, script"
    fakes.sender.send_audio.assert_not_called()


def test_dry_run_calls_nothing_and_stores_nothing(repo, diet_repo, fakes, capsys):
    assert go(repo, diet_repo, fakes, dry_run=True) == "dry_run"
    assert "client: Priya" in capsys.readouterr().out
    fakes.write.assert_not_called()
    fakes.speak.assert_not_called()
    repo.create.assert_not_called()
    repo.update.assert_not_called()


def test_dry_run_with_closed_window_stores_nothing(repo, diet_repo, fakes):
    assert go(repo, diet_repo, fakes, window=False, dry_run=True) == "skipped_window_closed"
    repo.create.assert_not_called()


def test_preview_calls_claude_only(repo, diet_repo, fakes, monkeypatch, capsys):
    prefix = MagicMock()
    monkeypatch.setattr(dw, "set_feature_prefix", prefix)
    now = datetime(2026, 11, 18, 12, 0, tzinfo=IST)   # not Sunday, window closed: ignored
    assert go(repo, diet_repo, fakes, now=now, window=False, preview=True) == "preview"
    fakes.write.assert_called_once()
    prefix.assert_called_once_with("dry_run_")
    assert "Hi ma, script" in capsys.readouterr().out
    fakes.speak.assert_not_called()
    fakes.sender.send_audio.assert_not_called()
    repo.create.assert_not_called()


def test_force_ignores_the_time(repo, diet_repo, fakes):
    now = datetime(2026, 11, 18, 12, 0, tzinfo=IST)
    assert go(repo, diet_repo, fakes, now=now, force=True) == "sent"
    assert repo.create.call_args.args[0]["week_start"] == "2026-11-16"


def test_prompt_passes_the_fact_sheet_through():
    sheet = "client: Priya, goal lose, female\nweight: wait, this week avg 72.4 kg"
    assert sheet in build_user_prompt(sheet)
