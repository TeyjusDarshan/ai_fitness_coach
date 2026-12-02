"""The weekly diet voice note: Sunday 20:00 her time (after the weight week
closed at 19:00 in voice_processor/weight_jobs.py), up to 90 seconds of
Tanglish in the coach's cloned voice: her weight first, then her food flags
(diet/insights.py), written by Sonnet and spoken by ElevenLabs.

Only while her WhatsApp 24-hour window is open. A closed window is stored as
`skipped_window_closed` with nothing generated; a missed slot (the VM was
down past 20:45) is simply not sent.

DIET_WEEKLY_MODE=shadow (the default): script and audio are stored in
`diet_weekly_notes` (status `shadow`), nothing is sent. live: the voice note
is sent too. In live mode the weight job stores its weekly summary as
`in_weekly_note` instead of sending it (weight_jobs.close_week).

Options (via voice_processor.diet_summaries): dry_run prints the decision and
fact sheet only; preview builds the fact sheet and has Sonnet write the
script (printed, features recorded as dry_run_*), ignoring time and window,
with no voice, no storing and no sending.
"""
import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, Optional

from ai_usage import record_claude, set_feature_prefix
from diet import insights
from diet.dates import now_in
from diet.nutrition import targets_for
from diet.repository import DietRepository
from diet.weight import rules
from diet.weight.repository import WeightRepository
from pydantic import BaseModel
from voice_processor.diet_weekly_prompts import WEEKLY_SYSTEM_PROMPT, build_user_prompt
from voice_processor.diet_weekly_repository import DietWeeklyRepository

logger = logging.getLogger(__name__)

SEND_AT = time(20, 0)          # Sunday, her time
DUE_WINDOW_MINUTES = 45
DEFAULT_MODEL = "claude-sonnet-5-5"
TEXT_FEATURE, VOICE_FEATURE = "diet_weekly_summary", "diet_weekly_tts"

SHADOW, LIVE = "shadow", "live"
PENDING, SENT, FAILED, SKIPPED_WINDOW_CLOSED = "pending", "sent", "failed", "skipped_window_closed"


class WeeklyNoteRefusedError(Exception):
    """Claude's safety classifiers declined the request."""


class WeeklyScript(BaseModel):
    script: str


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def weekly_mode() -> str:
    return LIVE if os.getenv("DIET_WEEKLY_MODE", SHADOW).strip().lower() == LIVE else SHADOW


def model_name() -> str:
    return os.getenv("DIET_WEEKLY_MODEL") or DEFAULT_MODEL


def due_week(local_now: datetime) -> Optional[date]:
    """The Monday of the week to send now: only on her Sunday, from 20:00
    until 20:45; None otherwise."""
    if local_now.weekday() != 6:
        return None
    start = datetime.combine(local_now.date(), SEND_AT, tzinfo=local_now.tzinfo)
    if not start <= local_now < start + timedelta(minutes=DUE_WINDOW_MINUTES):
        return None
    return rules.week_start(local_now.date())


_claude = None


def _claude_client():
    global _claude
    if _claude is None:
        import anthropic
        _claude = anthropic.Anthropic(
            max_retries=0, timeout=float(os.getenv("DIET_WEEKLY_TIMEOUT_SECONDS", "60")))
    return _claude


def write_script(fact_sheet: str, user_id: Optional[str] = None) -> tuple:
    """(script, model that answered) from Sonnet; a refusal raises."""
    response = _claude_client().beta.messages.parse(
        model=model_name(),
        max_tokens=4000,
        system=WEEKLY_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": build_user_prompt(fact_sheet)}],
        output_format=WeeklyScript,
        output_config={"effort": "medium"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    record_claude(response, TEXT_FEATURE, user_id=user_id)  # billed even on a refusal
    if response.stop_reason == "refusal":
        category = response.stop_details.category if response.stop_details else None
        raise WeeklyNoteRefusedError(f"Claude declined the weekly note (category: {category})")
    if response.parsed_output is None or not response.parsed_output.script.strip():
        raise ValueError(f"No script (stop_reason={response.stop_reason})")
    return response.parsed_output.script.strip(), response.model


def speak(script: str, user_id: str, week: date) -> str:
    """The public URL of the script as a WhatsApp voice note."""
    from voice_processor.voice import generate_voice_note_at
    return generate_voice_note_at(
        script, f"diet_weekly/{user_id}/{week.isoformat()}.ogg",
        usage={"feature": VOICE_FEATURE, "user_id": user_id}, prefer_elevenlabs=True)


class Sender:
    """Built lazily, so a dry run never connects to WhatsApp."""

    def __init__(self):
        from whatsapp_client import WhatsAppClient
        self._whatsapp = WhatsAppClient()

    def send_audio(self, phone: str, audio_url: str) -> None:
        self._whatsapp.send_audio(phone, audio_url)


def build_fact_sheet(client: Dict[str, Any], week: date, repo: DietWeeklyRepository, diet_repo: DietRepository):
    """(fact sheet, WeekFacts, this week's weight_weeks row or None)."""
    user_id, tz = client["user_id"], client.get("timezone")
    setup = client.get("diet_setup") or {}
    goal = client.get("weight_goal") or setup.get("goal")
    targets = targets_for(client.get("nutrition_targets"))
    weight_week = repo.get_weight_week(user_id, week)
    weight = (weight_week or {}).get("avg_kg") or repo.latest_weight(user_id)
    bmr = insights.bmr_for(setup, client.get("gender"), float(weight) if weight else None)
    logs = diet_repo.list_meal_logs(user_id, week, week + timedelta(days=6))
    facts = insights.week_facts(logs, week, targets, goal, bmr, tz)
    return insights.render_fact_sheet(facts, weight_week, client), facts, weight_week


def handle(client: Dict[str, Any], local_now: datetime, repo: DietWeeklyRepository, diet_repo: DietRepository,
           get_sender, window_open, force: bool = False, dry_run: bool = False, preview: bool = False,
           mode: Optional[str] = None, week: Optional[date] = None) -> str:
    """One client's weekly note; returns what happened. `week` (a Monday)
    picks the week for a forced run or preview; otherwise the current one."""
    mode = mode or weekly_mode()
    user_id, phone = client["user_id"], client.get("whatsapp_number")
    if force or preview:
        week = rules.week_start(week or local_now.date())
    else:
        week = due_week(local_now)
        if week is None:
            return "not_due"
    if not preview and repo.get(user_id, week):
        return "already_handled"

    if not preview and not window_open(phone):
        if not dry_run:
            repo.create({"user_id": user_id, "week_start": week.isoformat(), "status": SKIPPED_WINDOW_CLOSED,
                         "mode": mode})
        else:
            print(f"{user_id} week {week}: window closed [{SKIPPED_WINDOW_CLOSED}]")
        return SKIPPED_WINDOW_CLOSED

    fact_sheet, facts, weight_week = build_fact_sheet(client, week, repo, diet_repo)
    if dry_run:
        print(f"{user_id} week {week}: full_days={facts.full_days} flags={[f.nutrient for f in facts.flags]} "
              f"weight_week={'yes' if weight_week else 'no'} [{mode}]")
        print("    " + fact_sheet.replace("\n", "\n    "))
        return "dry_run"
    if preview:
        set_feature_prefix("dry_run_")
        script, _ = write_script(fact_sheet, user_id)
        print(f"{user_id} week {week}:\n{script}\n({len(script.split())} words)")
        return "preview"

    row = repo.create({
        "user_id": user_id, "week_start": week.isoformat(), "status": PENDING, "mode": mode,
        "full_days": facts.full_days, "flags": [flag.as_dict() for flag in facts.flags],
        "fact_sheet": fact_sheet, "weight_week_id": (weight_week or {}).get("id"),
    })
    if row is None:
        return "already_handled"
    fields: Dict[str, Any] = {}
    try:
        script, model = write_script(fact_sheet, user_id)
        fields.update(script=script, model=model)
        fields["audio_url"] = speak(script, user_id, week)
        if mode == SHADOW:
            fields["status"] = SHADOW
        else:
            get_sender().send_audio(phone, fields["audio_url"])
            fields.update(status=SENT, sent_at=_now())
    except Exception as error:
        logger.exception("Weekly diet note failed for user_id=%s", user_id)
        fields.update(status=FAILED, error=str(error)[:500])
    repo.update(row["id"], fields)
    return fields["status"]


def run(force: bool = False, dry_run: bool = False, user_id: Optional[str] = None, preview: bool = False,
        repo: Optional[DietWeeklyRepository] = None, diet_repo: Optional[DietRepository] = None,
        weight_repo: Optional[WeightRepository] = None, sender=None, week: Optional[date] = None) -> Dict[str, int]:
    weight_repo = weight_repo or WeightRepository()
    repo = repo or DietWeeklyRepository(weight_repo.client)
    diet_repo = diet_repo or DietRepository(weight_repo.client)
    holder = {"sender": sender}

    def get_sender():
        if holder["sender"] is None:
            holder["sender"] = Sender()
        return holder["sender"]

    counts: Dict[str, int] = {}
    for client in weight_repo.list_tracked_profiles(user_id):
        try:
            key = handle(client, now_in(client.get("timezone")), repo, diet_repo, get_sender,
                         weight_repo.reply_window_open, force=force, dry_run=dry_run, preview=preview, week=week)
        except Exception:
            logger.exception("Weekly diet note failed for user_id=%s", client.get("user_id"))
            key = FAILED
        counts[key] = counts.get(key, 0) + 1
    logger.info("Weekly diet notes (%s): %s", weekly_mode(), counts)
    return counts
