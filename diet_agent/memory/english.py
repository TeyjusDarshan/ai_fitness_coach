"""English copies of her conversation, for search (english_text)."""
import logging
from typing import Any, Dict, List

from diet_agent.memory import llm
from diet_agent.memory.repository import MemoryRepository

logger = logging.getLogger(__name__)

ENGLISH_KINDS = ["text", "voice", "template", "pdf", "event"]   # `action` lines are ours, already English
BATCH = 20
OVERFETCH = 100   # rows with blank text are skipped in code


def render_input(rows: List[Dict[str, Any]]) -> str:
    lines = ["Messages (id, who, text):"]
    for row in rows:
        who = "client" if row.get("direction") == "in" else "coach"
        text = " ".join((row.get("text") or "").split())
        lines.append(f"id {row['id']} ({who}): {text}")
    return "\n".join(lines)


def fill_english(repo: MemoryRepository, client: Any, user_id: str) -> int:
    rows = repo.messages_missing_english(user_id, ENGLISH_KINDS, OVERFETCH)
    rows = [r for r in rows if (r.get("text") or "").strip()][:BATCH]
    if not rows:
        return 0
    rows.reverse()   # oldest first reads better
    batch = llm.english_copies(client, render_input(rows), user_id)
    sent = {r["id"] for r in rows}
    filled = 0
    for item in batch.items:
        english = (item.english or "").strip()
        if item.id not in sent or not english:
            if item.id not in sent:
                logger.warning("fill_english: ignoring id %s that was not sent", item.id)
            continue
        sent.discard(item.id)   # one copy per message
        repo.set_english(user_id, item.id, english)
        filled += 1
    return filled
