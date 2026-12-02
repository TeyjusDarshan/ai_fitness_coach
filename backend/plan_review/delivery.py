"""When the weekly voice note may be sent (pure).

A WhatsApp voice note at 2 a.m. is rude, so we only send between 08:00 and
20:00 in her own time zone. `deliver_after` is the earliest moment we may send;
`deliver_by` is when the window for that day ends (after that it is only shown in the app)."""
import logging
from datetime import datetime, timedelta, timezone
from typing import Tuple
from zoneinfo import ZoneInfo

from backend.plan_review.contract import DELIVERY_END, DELIVERY_START

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = "Asia/Kolkata"


def _zone(tz_name) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or DEFAULT_TIMEZONE)
    except Exception:  # unknown key, malformed name, missing tzdata
        logger.warning("Bad time zone %r; using %s", tz_name, DEFAULT_TIMEZONE)
        return ZoneInfo(DEFAULT_TIMEZONE)


def delivery_window(ready_at: datetime, tz_name) -> Tuple[datetime, datetime]:
    """(deliver_after, deliver_by) in UTC. `ready_at` must be timezone-aware."""
    zone = _zone(tz_name)
    local = ready_at.astimezone(zone)
    day = local.date()

    def at(date, clock):
        # Built from wall-clock parts in her zone so DST days stay correct.
        return datetime.combine(date, clock, tzinfo=zone).astimezone(timezone.utc)

    if local.time() < DELIVERY_START:
        after, by = at(day, DELIVERY_START), at(day, DELIVERY_END)
    elif local.time() < DELIVERY_END:
        after, by = ready_at.astimezone(timezone.utc), at(day, DELIVERY_END)
    else:
        tomorrow = day + timedelta(days=1)
        after, by = at(tomorrow, DELIVERY_START), at(tomorrow, DELIVERY_END)
    return after, by
