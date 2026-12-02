"""When is a plan ready to be closed and progressed? Pure: no I/O.

A plan is resolved once every session is completed or missed. It is ready
once it is resolved and there is nothing left to wait for: the last session
was missed, or she has answered (or let lapse) the follow-up questions about
it, or the feedback wait is over.
"""
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Dict, List, Optional

from backend.plan_review.contract import (
    FEEDBACK_WAIT,
    NO_QUESTIONS_GRACE,
    TRIGGER_ANSWERS_DONE,
    TRIGGER_LAST_MISSED,
    TRIGGER_NO_QUESTIONS,
    TRIGGER_TIMEOUT,
)
from backend.repository.workout_plan_repository import is_session_missed

_FRACTION = re.compile(r"\.(\d+)")


@dataclass(frozen=True)
class Readiness:
    ready: bool
    trigger: Optional[str]          # a TRIGGER_* when ready
    resolved: bool                  # every session completed or missed
    due_at: Optional[datetime]      # completed case, not ready: completed_at + FEEDBACK_WAIT


def parse_ts(value: str) -> datetime:
    """A timestamptz string from PostgREST as an aware datetime: any
    fraction length (Python < 3.11 wants 3 or 6 digits; PostgREST may send 5),
    'Z' or an offset, a space instead of 'T'. No offset means UTC."""
    text = value.strip().replace(" ", "T", 1)
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    text = _FRACTION.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text, count=1)
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _round_open(round_: dict, now: datetime) -> bool:
    return round_.get("status") == "open" and parse_ts(round_["expires_at"]) > now


def plan_ready_to_progress(
    sessions: List[dict], rounds_by_session_id: Dict[int, List[dict]], now: datetime, today: date
) -> Readiness:
    if not sessions or not all(s.get("completed_at") or is_session_missed(s, today) for s in sessions):
        return Readiness(False, None, False, None)

    last = max(sessions, key=lambda s: (s["scheduled_date"], s["day_number"]))
    if not last.get("completed_at"):
        return Readiness(True, TRIGGER_LAST_MISSED, True, None)

    completed_at = parse_ts(last["completed_at"])
    if now >= completed_at + FEEDBACK_WAIT:
        return Readiness(True, TRIGGER_TIMEOUT, True, None)
    rounds = rounds_by_session_id.get(last["id"]) or []
    if rounds:
        if not any(_round_open(r, now) for r in rounds):
            return Readiness(True, TRIGGER_ANSWERS_DONE, True, None)
    elif now >= completed_at + NO_QUESTIONS_GRACE:
        return Readiness(True, TRIGGER_NO_QUESTIONS, True, None)
    return Readiness(False, None, True, completed_at + FEEDBACK_WAIT)
