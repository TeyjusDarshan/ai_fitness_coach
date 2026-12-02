"""The daily food text: once a day at 22:00 in each client's own time zone
(user_profiles.timezone), one WhatsApp text with the whole day's food against
her targets. Replaces the per-meal feedback after each check-in.

Run by the diet summaries timer (voice_processor/diet_summaries.py, every 15
minutes). A client is due while her local time is between 22:00 and
DUE_WINDOW_MINUTES after it (every day, Sundays too); a run missed for longer
is skipped rather than sent late. `force` makes everyone due now.

For each client with diet tracking on and the diet setup done, on her local
date:
1. A `diet_daily_summaries` row exists -> `already_handled`.
2. No counted (ready/confirmed) logs today -> `skipped_no_logs` (stored).
3. No WhatsApp number, or her 24-hour window closed -> `skipped_window_closed`.
4. Otherwise the row is saved first (`pending`, so a crash can't lead to a
   second send), the text is sent -> `sent`, or `failed` with the error.

The numbers and flags come from diet/insights.py (shared with the weekly
voice note). Fixed Tanglish templates: no AI call, no voice note.
"""
import logging
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional

from diet.dates import now_in
from diet.insights import (
    ADDED_SUGAR, BELOW_BMR, CARBS, FIBRE, KCAL, OVER, PROTEIN, SAT_FAT, UNDER, DayTotals, Flag,
    bmr_for, day_totals, flags_for,
)
from diet.nutrition import targets_for
from voice_processor.diet_daily_repository import DietDailyRepository
from voice_processor.meal_reminders import Sender

logger = logging.getLogger(__name__)

SEND_AT = time(22, 0)
DUE_WINDOW_MINUTES = 45

SENT, FAILED, PENDING = "sent", "failed", "pending"
SKIPPED_NO_LOGS, SKIPPED_WINDOW_CLOSED = "skipped_no_logs", "skipped_window_closed"

UP, DOWN = "🔺", "🔻"
OK = "✅"
MEAL_WORDS = {"breakfast": "breakfast", "lunch": "lunch", "dinner": "dinner"}

TIPS = {
    (KCAL, OVER): "Kalori konjam adhigam — adutha meal-la portion korainga, fried items kammi pannunga.",
    (KCAL, UNDER): "Kalori kammi — konjam adhigama saapdunga, nalla meal add pannunga.",
    (KCAL, BELOW_BMR): "Romba kammiya saapdreenga — body-ku thevaiyaana alavu kooda illa. Konjam adhigama saapdunga 🙏",
    (PROTEIN, UNDER): "Protein kammi — dal, muttai, sundal, paneer maadhiri edhavadhu add pannunga.",
    (PROTEIN, OVER): "Protein romba adhigam — konjam korachchu, veggies, dhaniyam adhigam saapdunga.",
    (FIBRE, UNDER): "Fibre kammi — veggies, keerai, pazham, dhaaniyam adhigam saapdunga.",
    (SAT_FAT, OVER): "Sat fat adhigam — thengai, nei, butter konjam korainga.",
    (CARBS, UNDER): "Carbs kammi — rice, chapati, ragi maadhiri edhavadhu konjam add pannunga.",
    (ADDED_SUGAR, OVER): "Sugar/vellam adhigam — tea, coffee, sweets-la sugar korainga.",
}
ALL_GOOD = "Ellam correct-a irukku, keep it up 💪"
REVIEW_LINE = "Oru dish-a correct-a kanakku panna mudiyala. App-la Diet section-la adha sari pannunga."
NOT_LOGGED = "Innum log pannala: {meals}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_due(local_now: datetime) -> bool:
    start = local_now.replace(hour=SEND_AT.hour, minute=SEND_AT.minute, second=0, microsecond=0)
    return start <= local_now < start + timedelta(minutes=DUE_WINDOW_MINUTES)


def _n(value: float) -> str:
    return str(int(round(float(value))))


def _marker(flags: Dict[str, Flag], nutrient: str, value: float, target: float, partial: bool) -> str:
    """The emoji for one of kcal / protein / carbs / fibre."""
    flag = flags.get(nutrient)
    if flag:
        return UP if flag.direction == OVER else DOWN
    if partial and value < target:
        return ""    # may still fill up before the day ends
    return OK


def build_text(
    name: Optional[str], day: DayTotals, targets: Dict[str, float], flags: List[Flag],
) -> str:
    """The Tanglish text for one day. `flags` is empty for a day that can't be judged."""
    by_nutrient = {flag.nutrient: flag for flag in flags}
    partial = not day.full
    judged = day.judgeable
    totals = day.totals
    greeting = f"{name.strip()}, inniki saapadu 👇" if name and name.strip() else "Inniki saapadu 👇"
    lines = [greeting]

    def row(label: str, key: str, unit: str, flagged: bool = True) -> None:
        marker = _marker(by_nutrient, key, totals[key], targets[key], partial) if judged and flagged else ""
        lines.append(f"{label} {_n(totals[key])} / {_n(targets[key])}{unit}{' ' + marker if marker else ''}")

    row("Kcal", KCAL, "")
    row("Protein", PROTEIN, " g")
    row("Carbs", CARBS, " g")
    row("Fat", "fat_g", " g", flagged=False)
    row("Fibre", FIBRE, " g")
    if SAT_FAT in by_nutrient:
        lines.append(f"Sat fat {totals[SAT_FAT]:.1f} g {UP} (limit {by_nutrient[SAT_FAT].limit:.1f} g)")
    if ADDED_SUGAR in by_nutrient:
        lines.append(f"Added sugar {totals[ADDED_SUGAR]:.1f} g {UP} (limit {by_nutrient[ADDED_SUGAR].limit:.1f} g)")

    lines.append("")
    if not judged:
        lines.append(REVIEW_LINE)
    elif flags:
        lines.extend(TIPS[(flag.nutrient, flag.direction)] for flag in flags)
    elif day.full:
        lines.append(ALL_GOOD)
    if day.missing_meals:
        lines.append(NOT_LOGGED.format(meals=", ".join(MEAL_WORDS[meal] for meal in day.missing_meals)))
    return "\n".join(lines).strip("\n")


def summarize_client(
    repo: DietDailyRepository, client: Dict[str, Any], day: date, get_sender, dry_run: bool = False,
) -> str:
    """Handle one client for her local date `day`; returns what happened."""
    user_id = client["user_id"]
    if repo.get_summary(user_id, day):
        return "already_handled"

    timezone_name = client.get("timezone")
    logs = repo.list_logs(user_id, day)
    totals = day_totals(logs, day, timezone_name)
    phone = client.get("whatsapp_number")
    counted = any(log.get("status") in ("ready", "confirmed") and str(log.get("logged_for"))[:10] == day.isoformat()
                  for log in logs)

    text: Optional[str] = None
    flags: List[Flag] = []
    window_open = False
    if not counted:
        status = SKIPPED_NO_LOGS
    else:
        window_open = bool(phone) and repo.reply_window_open(phone)
        if not window_open:
            status = SKIPPED_WINDOW_CLOSED
        else:
            status = SENT
            setup = client.get("diet_setup") or {}
            goal = client.get("weight_goal") or setup.get("goal")
            targets = targets_for(client.get("nutrition_targets"))
            if totals.judgeable:
                bmr = bmr_for(setup, client.get("gender"), repo.latest_weight(user_id))
                flags = flags_for(totals.totals, targets, goal, bmr, partial=not totals.full)
            text = build_text(client.get("name"), totals, targets, flags)

    if dry_run:
        print(f"{user_id} ({timezone_name}, {day}): logs={'yes' if counted else 'no'} "
              f"window_open={window_open} -> {status}")
        if text:
            print("    " + text.replace("\n", "\n    "))
        return status

    base = {"user_id": user_id, "summary_date": day.isoformat()}
    if status != SENT:
        repo.create_summary({**base, "status": status, "error": None if phone or not counted else "no WhatsApp number"})
        return status

    row = repo.create_summary({**base, "status": PENDING, "text": text, "flags": [flag.as_dict() for flag in flags]})
    if row is None:
        return "already_handled"
    try:
        get_sender().send(phone, text)
    except Exception as error:
        logger.exception("Failed to send the daily food text to user_id=%s", user_id)
        repo.update_summary(row["id"], {"status": FAILED, "error": str(error)[:500]})
        return FAILED
    repo.update_summary(row["id"], {"status": SENT, "sent_at": _now()})
    logger.info("Sent the daily food text to user_id=%s (flags %s)", user_id, [f.nutrient for f in flags])
    return SENT


def run(force: bool = False, dry_run: bool = False, user_id: Optional[str] = None,
        repo: Optional[DietDailyRepository] = None) -> Dict[str, int]:
    """One run for every tracked client; returns a count per outcome. With
    `force`, everyone is due now."""
    repo = repo or DietDailyRepository()
    sender: Optional[Sender] = None

    def get_sender() -> Sender:
        nonlocal sender
        if sender is None:
            sender = Sender()
        return sender

    counts: Dict[str, int] = {}
    for client in repo.list_clients(user_id):
        try:
            local_now = now_in(client.get("timezone"))
            if not force and not is_due(local_now):
                outcome = "not_due"
                if dry_run:
                    print(f"{client['user_id']} ({client.get('timezone')}, {local_now:%H:%M}): not due")
            else:
                outcome = summarize_client(repo, client, local_now.date(), get_sender, dry_run)
        except Exception:
            logger.exception("Daily food text failed for user_id=%s", client.get("user_id"))
            outcome = FAILED
        counts[outcome] = counts.get(outcome, 0) + 1
    logger.info("Daily food texts: %s", counts)
    return counts
