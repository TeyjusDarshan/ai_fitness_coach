"""Client facts: what counts as active, and add_fact's checks."""
import logging
from datetime import date
from typing import Any, Dict, List, Optional

from diet_agent.contracts import FACT_SOURCES, FACT_TOPICS, MAX_ACTIVE_FACTS
from diet_agent.memory.repository import MemoryRepository
from diet_agent.memory.timefmt import parse_date
from voice_processor.feedback_agent import quote_in_text

logger = logging.getLogger(__name__)

MAX_FACT_CHARS = 300
QUOTE_SEARCH_MESSAGES = 200   # her latest inbound messages a quote is looked for in


def is_active(fact: Dict[str, Any], today: date) -> bool:
    if fact.get("superseded_by") is not None or fact.get("removed_at") is not None:
        return False
    expires = parse_date(fact.get("expires_on"))
    return expires is None or expires >= today


def active_facts(repo: MemoryRepository, user_id: str, today: date) -> List[Dict[str, Any]]:
    facts = [f for f in repo.current_facts(user_id) if is_active(f, today)]
    return sorted(facts, key=lambda f: f["id"])


def _error(message: str) -> Dict[str, Any]:
    return {"ok": False, "error": message}


def add_fact(repo: MemoryRepository, user_id: str, today: date, topic: str, fact: str,
             quote: Optional[str], source: str, source_message_id: Optional[int] = None,
             expires_on: Optional[date] = None, replaces_fact_id: Optional[int] = None) -> Dict[str, Any]:
    if topic not in FACT_TOPICS:
        return _error(f"topic must be one of {', '.join(FACT_TOPICS)}")
    if source not in FACT_SOURCES:
        return _error(f"source must be one of {', '.join(FACT_SOURCES)}")
    fact = (fact or "").strip()
    if not fact:
        return _error("fact is empty")
    if len(fact) > MAX_FACT_CHARS:
        return _error(f"fact is longer than {MAX_FACT_CHARS} characters; shorten it")
    if expires_on is not None and not isinstance(expires_on, date):
        expires_on = parse_date(expires_on)
        if expires_on is None:
            return _error("expires_on must be a date (YYYY-MM-DD)")
    if expires_on is not None and expires_on < today:
        return _error("expires_on is already in the past")

    quote = (quote or "").strip() or None
    if source != "coach":
        if not quote:
            return _error("quote is required: her exact words from one of her messages")
        matched = next((m for m in repo.recent_inbound(user_id, QUOTE_SEARCH_MESSAGES)
                        if quote_in_text(quote, m.get("text") or "")), None)
        if matched is None:
            return _error("quote not found in her messages; copy her exact words")
        if source_message_id is None:
            source_message_id = matched["id"]

    active = active_facts(repo, user_id, today)
    if replaces_fact_id is not None:
        if not any(f["id"] == replaces_fact_id for f in active):
            return _error(f"fact {replaces_fact_id} is not one of her current facts")
    elif len(active) >= MAX_ACTIVE_FACTS:
        return _error(f"she already has {MAX_ACTIVE_FACTS} facts; replace or drop an old one "
                      "(replaces_fact_id) instead of adding")

    fact_id = repo.insert_fact({
        "user_id": user_id,
        "topic": topic,
        "fact": fact,
        "quote": quote,
        "source": source,
        "source_message_id": source_message_id,
        "expires_on": expires_on.isoformat() if expires_on else None,
    })
    if fact_id is None:
        return _error("could not save the fact")
    if replaces_fact_id is not None:
        repo.supersede_fact(user_id, replaces_fact_id, fact_id)
    return {"ok": True, "fact_id": fact_id}
