"""Times and dates in her own time zone, for the prompt lines."""
from datetime import date, datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from diet_agent.memory.repository import DEFAULT_TIMEZONE


def zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except Exception:  # unknown zone name
        return ZoneInfo(DEFAULT_TIMEZONE)


def parse_ts(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str) and value:
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def stamp(value: Any, tz: ZoneInfo) -> str:
    """`Tue 3 Dec 13:05` in her zone."""
    dt = parse_ts(value)
    if dt is None:
        return "?"
    dt = dt.astimezone(tz)
    return f"{dt:%a} {dt.day} {dt:%b %H:%M}"


def short_date(value: Any, tz: Optional[ZoneInfo] = None) -> str:
    """`14 Oct`. A plain date is taken as is; a timestamp is read in her zone."""
    d: Optional[date] = None
    if isinstance(value, date) and not isinstance(value, datetime):
        d = value
    elif isinstance(value, str) and len(value) == 10:
        d = parse_date(value)
    else:
        dt = parse_ts(value)
        if dt is not None:
            d = dt.astimezone(tz).date() if tz else dt.date()
    return f"{d.day} {d:%b}" if d else "?"


def today_in(tz: ZoneInfo) -> date:
    return datetime.now(tz).date()
