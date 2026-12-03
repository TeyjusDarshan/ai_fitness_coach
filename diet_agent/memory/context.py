"""The per-turn context block (contracts.AgentContext) and the line format
shared with compaction."""
from datetime import date
from typing import Any, Dict, List, Optional

from zoneinfo import ZoneInfo

from diet_agent.contracts import SHADOW, AgentContext
from diet_agent.memory.repository import MemoryRepository
from diet_agent.memory.timefmt import short_date, stamp, zone

RECENT_CAP = 60   # recent messages shown word for word


def fact_line(fact: Dict[str, Any], tz: Optional[ZoneInfo] = None) -> str:
    """`[fact 12] (dislike, since 14 Oct) Doesn't like whey protein (until 6 Dec)`"""
    line = f"[fact {fact['id']}] ({fact.get('topic')}, since {short_date(fact.get('created_at'), tz)}) {fact.get('fact')}"
    if fact.get("expires_on"):
        line += f" (until {short_date(fact['expires_on'])})"
    return line


def message_line(message: Dict[str, Any], tz: ZoneInfo) -> str:
    """`[Tue 3 Dec 13:05] Her (voice): ...` / `Us (text)` / `Action` / `Event`."""
    kind = message.get("kind")
    text = " ".join((message.get("text") or "").split())   # one line per message
    if kind == "event":
        who = "Event"
    elif kind == "action":
        who = "Action"
    elif message.get("direction") == "in":
        who = f"Her ({kind})"
    else:
        who = f"Us ({kind})"
    if message.get("shadow"):
        who += " (shadow, not really sent)"
    english = " ".join((message.get("english_text") or "").split())
    if message.get("direction") == "in" and english and english.casefold() != text.casefold():
        text += f" [English: {english}]"
    return f"[{stamp(message.get('created_at'), tz)}] {who}: {text}"


def visible(message: Dict[str, Any], mode: str) -> bool:
    """Shadow (never really sent) messages only show in shadow mode."""
    return mode == SHADOW or not message.get("shadow")


def code_reply_to_turn(message: Dict[str, Any], first_new_id: Optional[int], mode: str) -> bool:
    """Shadow mode: something code (the live router) sent after this turn's
    first new message — its reply to those very messages. Hidden, so the
    agent decides as it would live instead of seeing them already handled."""
    return (mode == SHADOW and first_new_id is not None and message.get("direction") == "out"
            and message.get("agent_run_id") is None and int(message["id"]) > first_new_id)


def build_context(repo: MemoryRepository, facts: List[Dict[str, Any]], user_id: str,
                  new_message_ids: List[int], mode: str, today: date) -> AgentContext:
    tz = zone(repo.timezone(user_id))
    summary = repo.latest_summary(user_id)
    cutoff = summary.get("covers_until_message_id") if summary else None
    new_ids = {int(i) for i in new_message_ids or []}

    recent_rows = repo.messages_after(user_id, cutoff, RECENT_CAP + len(new_ids), newest_first=True,
                                      exclude_shadow=mode != SHADOW)
    first_new = min(new_ids) if new_ids else None
    recent = [m for m in recent_rows if m["id"] not in new_ids and visible(m, mode)
              and not code_reply_to_turn(m, first_new, mode)][:RECENT_CAP]
    recent.reverse()
    new = [m for m in repo.messages_by_ids(user_id, sorted(new_ids)) if visible(m, mode)]

    parts = ["## What we know about her (client facts)"]
    parts += [fact_line(f, tz) for f in facts] or ["None yet."]
    parts += ["", "## Earlier conversation (summary)",
              (summary.get("summary") or "").strip() if summary else "No earlier conversation."]
    parts += ["", "## Recent messages"]
    parts += [message_line(m, tz) for m in recent] or ["No recent messages."]
    parts += ["", "## New messages (this turn)"]
    parts += [message_line(m, tz) for m in new] or ["No new messages."]

    return AgentContext(
        text="\n".join(parts),
        fact_ids=[f["id"] for f in facts],
        summary_version=summary.get("version") if summary else None,
        message_ids=[m["id"] for m in recent] + [m["id"] for m in new],
    )
