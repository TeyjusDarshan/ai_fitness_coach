"""Tests for the daily food text (voice_processor/diet_daily.py). The
repository and WhatsApp are mocked."""
from datetime import date, datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from diet.insights import day_totals, flags_for
from voice_processor import diet_daily as dd

DAY = date(2026, 11, 29)   # a Sunday
USER = "9876543210"
PHONE = "919876543210"
TARGETS = {"energy_kcal": 1620, "protein_g": 72, "carbs_g": 230, "fat_g": 50, "fibre_g": 25}


def _item(meal, kcal=0, protein=0, carbs=0, fat=0, fibre=0, sat=0, needs_review=False, sugar_g=0):
    ingredients = [{"grams": 100, "ingredient_nutrition_reference": {
        "name": "Sugar", "category": "sweetener", "sugar_g": sugar_g}}] if sugar_g else []
    return {"dish_name": meal.title(), "meal": meal, "needs_review": needs_review, "quantity": 1, "unit": "plate",
            "nutrients": {"energy_kcal": kcal, "protein_g": protein, "carbs_g": carbs, "fat_g": fat,
                          "fibre_g": fibre, "saturated_fat_g": sat},
            "meal_log_item_ingredients": ingredients}


def _log(*items, skipped=()):
    return {"id": 1, "status": "ready", "logged_for": DAY.isoformat(), "created_at": "2026-11-29T05:00:00+00:00",
            "skipped_meals": list(skipped), "meal_log_items": list(items)}


def _client(**extra):
    return {"user_id": USER, "name": "Priya", "whatsapp_number": PHONE, "timezone": "Asia/Kolkata",
            "gender": "female", "diet_setup": {"goal": "maintain"}, "nutrition_targets": TARGETS,
            "weight_goal": None, **extra}


def _text(client, logs, bmr_weight=None):
    totals = day_totals(logs, DAY, "Asia/Kolkata")
    flags = flags_for(totals.totals, TARGETS, "maintain", None, partial=not totals.full) if totals.judgeable else []
    return dd.build_text(client.get("name"), totals, TARGETS, flags)


FULL = [_log(_item("breakfast", 400, 18, 60, 10, 5), _item("lunch", 600, 22, 80, 15, 6),
             _item("dinner", 450, 20, 60, 15, 5))]


@pytest.fixture
def repo():
    repo = MagicMock()
    repo.list_clients.return_value = [_client()]
    repo.get_summary.return_value = None
    repo.list_logs.return_value = FULL
    repo.reply_window_open.return_value = True
    repo.latest_weight.return_value = 60.0
    repo.create_summary.return_value = {"id": 9}
    return repo


@pytest.fixture
def sender(monkeypatch):
    sender = MagicMock()
    monkeypatch.setattr(dd, "Sender", lambda: sender)
    monkeypatch.setattr(dd, "now_in", lambda tz=None: datetime(2026, 11, 29, 22, 5, tzinfo=ZoneInfo(tz or "Asia/Kolkata")))
    return sender


# --- when it is due ----------------------------------------------------------

@pytest.mark.parametrize("hour,minute,due", [(21, 59, False), (22, 0, True), (22, 44, True), (22, 45, False), (23, 30, False)])
def test_due_window(hour, minute, due):
    assert dd.is_due(datetime(2026, 11, 29, hour, minute, tzinfo=ZoneInfo("Asia/Kolkata"))) is due


def test_sunday_is_due_and_sent(repo, sender):
    assert DAY.weekday() == 6
    assert dd.run(repo=repo) == {"sent": 1}
    sender.send.assert_called_once()
    assert sender.send.call_args.args[0] == PHONE


def test_not_due_outside_the_window(repo, sender, monkeypatch):
    monkeypatch.setattr(dd, "now_in", lambda tz=None: datetime(2026, 11, 29, 12, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
    assert dd.run(repo=repo) == {"not_due": 1}
    assert dd.run(force=True, repo=repo) == {"sent": 1}


def test_due_by_each_clients_own_clock(repo, sender, monkeypatch):
    repo.list_clients.return_value = [_client(), _client(user_id="2", timezone="Asia/Dubai")]
    monkeypatch.setattr(dd, "now_in", lambda tz=None: datetime(2026, 11, 29, 22, 0, tzinfo=ZoneInfo(tz)) if tz == "Asia/Dubai"
                        else datetime(2026, 11, 29, 21, 0, tzinfo=ZoneInfo(tz)))
    assert dd.run(repo=repo) == {"not_due": 1, "sent": 1}


# --- outcomes ------------------------------------------------------------------

def test_once_per_day(repo, sender):
    repo.get_summary.return_value = {"id": 1}
    assert dd.run(repo=repo) == {"already_handled": 1}
    sender.send.assert_not_called()
    repo.create_summary.assert_not_called()


def test_no_logs_is_stored_and_not_sent(repo, sender):
    repo.list_logs.return_value = []
    assert dd.run(repo=repo) == {"skipped_no_logs": 1}
    assert repo.create_summary.call_args.args[0]["status"] == "skipped_no_logs"
    sender.send.assert_not_called()


def test_failed_logs_do_not_count(repo, sender):
    repo.list_logs.return_value = [{**FULL[0], "status": "failed"}]
    assert dd.run(repo=repo) == {"skipped_no_logs": 1}


@pytest.mark.parametrize("window,phone", [(False, PHONE), (True, None)])
def test_closed_window_or_no_number_is_skipped(repo, sender, window, phone):
    repo.list_clients.return_value = [_client(whatsapp_number=phone)]
    repo.reply_window_open.return_value = window
    assert dd.run(repo=repo) == {"skipped_window_closed": 1}
    assert repo.create_summary.call_args.args[0]["status"] == "skipped_window_closed"
    sender.send.assert_not_called()


def test_pending_row_is_saved_before_sending_then_marked_sent(repo, sender):
    order = []
    repo.create_summary.side_effect = lambda row: order.append(row["status"]) or {"id": 9}
    sender.send.side_effect = lambda *a: order.append("send")
    dd.run(repo=repo)
    assert order == ["pending", "send"]
    row = repo.create_summary.call_args.args[0]
    assert row["text"].startswith("Priya, inniki saapadu") and isinstance(row["flags"], list)
    fields = repo.update_summary.call_args.args[1]
    assert repo.update_summary.call_args.args[0] == 9 and fields["status"] == "sent" and "sent_at" in fields


def test_a_crash_after_pending_never_double_sends(repo, sender):
    sender.send.side_effect = RuntimeError("whatsapp down")
    assert dd.run(repo=repo) == {"failed": 1}
    assert repo.update_summary.call_args.args[1]["status"] == "failed"
    # the next 15-minute run finds the stored row and leaves it alone
    repo.get_summary.return_value = {"id": 9, "status": "failed"}
    sender.send.reset_mock()
    assert dd.run(repo=repo) == {"already_handled": 1}
    sender.send.assert_not_called()


def test_losing_the_insert_race_does_not_send(repo, sender):
    repo.create_summary.return_value = None
    assert dd.run(repo=repo) == {"already_handled": 1}
    sender.send.assert_not_called()


def test_dry_run_stores_and_sends_nothing(repo, sender, capsys):
    assert dd.run(dry_run=True, repo=repo) == {"sent": 1}
    repo.create_summary.assert_not_called()
    sender.send.assert_not_called()
    assert "Kcal 1450 / 1620" in capsys.readouterr().out


# --- the text -----------------------------------------------------------------

def test_full_day_unflagged_text_is_all_good():
    text = _text(_client(), [_log(_item("breakfast", 500, 25, 70, 12, 8), _item("lunch", 600, 25, 80, 15, 8),
                                  _item("dinner", 520, 20, 70, 15, 8))])
    assert "Kcal 1620 / 1620 ✅" in text and "Fat 42 / 50 g\n" in text
    assert text.endswith("Ellam correct-a irukku, keep it up 💪") and "Innum log" not in text


def test_full_day_flags_and_tips_in_priority_order():
    logs = [_log(_item("breakfast", 300, 10, 50, 10, 3), _item("lunch", 400, 10, 60, 10, 3), _item("dinner", 300, 10, 40, 10, 3))]
    text = _text(_client(), logs)
    assert "Protein 30 / 72 g 🔻" in text and "Fibre 9 / 25 g 🔻" in text
    assert text.index("Protein kammi") < text.index("Fibre kammi")
    assert "Ellam correct" not in text


def test_partial_day_hides_under_flags_but_keeps_over():
    logs = [_log(_item("breakfast", 1800, 5, 50, 10, 2, sat=30))]
    text = _text(_client(), logs)
    assert "Kcal 1800 / 1620 🔺" in text
    assert "Protein 5 / 72 g\n" in text and "🔻" not in text
    assert "Fibre 2 / 25 g\n" in text
    assert "Sat fat 30.0 g 🔺 (limit 20.0 g)" in text
    assert text.endswith("Innum log pannala: lunch, dinner")
    assert "Ellam correct" not in text


def test_partial_day_nothing_flagged_has_no_all_good_line():
    text = _text(_client(), [_log(_item("breakfast", 300, 15, 40, 8, 4))])
    assert "Ellam correct" not in text and "Innum log pannala: lunch, dinner" in text


def test_below_bmr_shows_down_arrow_and_its_tip():
    totals = day_totals(FULL, DAY, "Asia/Kolkata")
    flags = flags_for(totals.totals, TARGETS, "lose", 1500, partial=False)
    text = dd.build_text("Priya", totals, TARGETS, flags)
    assert "Kcal 1450 / 1620 🔻" in text and "Romba kammiya saapdreenga" in text


def test_sat_fat_and_added_sugar_lines_only_when_flagged():
    assert "Sat fat" not in _text(_client(), FULL) and "Added sugar" not in _text(_client(), FULL)
    logs = [_log(_item("breakfast", 400, 18, 60, 10, 5, sat=20, sugar_g=40), _item("lunch", 600, 22, 80, 15, 6),
                 _item("dinner", 450, 20, 60, 15, 5))]
    text = _text(_client(), logs)
    assert "Sat fat 20.0 g 🔺 (limit 16.1 g)" in text and "Added sugar 40.0 g 🔺 (limit 36.2 g)" in text
    assert "Sat fat adhigam" in text and "Sugar/vellam adhigam" in text


def test_needs_review_day_has_numbers_no_flags_and_a_fix_it_line():
    logs = [_log(_item("breakfast", 400, 18, 60, 10, 5), _item("lunch", 600, 22, 80, 15, 6),
                 _item("dinner", 0, needs_review=True))]
    text = _text(_client(), logs)
    assert "🔻" not in text and "🔺" not in text and "✅" not in text
    assert dd.REVIEW_LINE in text and "Ellam correct" not in text


def test_no_name_greeting():
    assert _text({}, FULL).startswith("Inniki saapadu 👇")
