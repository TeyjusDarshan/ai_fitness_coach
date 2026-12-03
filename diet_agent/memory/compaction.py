"""Fold older messages into a new conversation_summaries version and pick
out lasting facts (each checked through add_fact)."""
import logging
import re
from typing import Any, Callable, Dict, List

from diet_agent.contracts import (
    COMPACT_AFTER_CHARS, COMPACT_AFTER_MESSAGES, COMPACTION_MODEL, RECENT_MESSAGES_KEEP,
)
from diet_agent.memory import llm
from diet_agent.memory.context import fact_line, message_line
from diet_agent.memory.repository import MemoryRepository
from diet_agent.memory.timefmt import parse_date, today_in, zone

logger = logging.getLogger(__name__)

MAX_FETCH = 2000   # messages past the cut-off read in one compaction


def needs_compaction(rows: List[Dict[str, Any]]) -> bool:
    chars = sum(len(r.get("text") or "") for r in rows)
    return len(rows) > COMPACT_AFTER_MESSAGES or chars > COMPACT_AFTER_CHARS


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", (text or "").casefold()).strip()


def render_input(previous: str, facts: List[Dict[str, Any]], lines: List[str], today: str) -> str:
    return "\n".join([
        f"Today (her date): {today}",
        "",
        "## Previous summary",
        previous or "None yet.",
        "",
        "## Facts we already hold",
        *([fact_line(f) for f in facts] or ["None yet."]),
        "",
        "## Older messages to fold in (oldest first)",
        *lines,
    ])


def maybe_compact(repo: MemoryRepository, client: Any, user_id: str,
                  active_facts: Callable, add_fact: Callable) -> bool:
    summary = repo.latest_summary(user_id)
    cutoff = summary.get("covers_until_message_id") if summary else None
    rows = repo.messages_after(user_id, cutoff, MAX_FETCH, newest_first=False)
    if not needs_compaction(rows):
        return False
    to_fold = rows[:-RECENT_MESSAGES_KEEP] if RECENT_MESSAGES_KEEP else rows
    if not to_fold:
        return False

    tz = zone(repo.timezone(user_id))
    today = today_in(tz)
    previous = (summary.get("summary") or "") if summary else ""
    # Shadow messages were never sent: the summary is read in live mode too,
    # so they're left out (the cut-off still moves past them).
    lines = [message_line(m, tz) for m in to_fold if not m.get("shadow")]
    facts = active_facts(user_id, today)
    result = None
    if lines:
        result = llm.compact(client, render_input(previous, facts, lines, today.isoformat()), user_id)
    new_summary = (result.summary.strip() if result else "") or previous or "No earlier conversation."

    repo.insert_summary({
        "user_id": user_id,
        "version": (summary.get("version") or 0) + 1 if summary else 1,
        "summary": new_summary,
        "covers_until_message_id": to_fold[-1]["id"],
        "model": COMPACTION_MODEL if result else None,
    })

    known = {_norm(f.get("fact")) for f in facts}
    for item in (result.facts if result else []):
        if _norm(item.fact) in known:
            continue
        expires = parse_date(item.expires_on) if item.expires_on else None
        outcome: Dict[str, Any] = add_fact(user_id, item.topic, item.fact, item.quote, "compaction",
                                           expires_on=expires)
        if outcome.get("ok"):
            known.add(_norm(item.fact))
        else:
            logger.info("compaction fact for %s rejected (%s): %s", user_id, outcome.get("error"), item.fact)
    return True
