"""SupabaseMemoryStore: contracts.MemoryStore on Supabase."""
import logging
from datetime import date
from typing import Any, Dict, List, Optional

from diet_agent.contracts import DIRECTIONS, KINDS, AgentContext
from diet_agent.memory import compaction, context, english, facts
from diet_agent.memory.llm import default_client
from diet_agent.memory.repository import MemoryRepository
from diet_agent.memory.timefmt import today_in, zone

logger = logging.getLogger(__name__)


class SupabaseMemoryStore:
    """The supabase client is passed in (a dry run swaps in a read-only one);
    the Anthropic client too, or one is made on first use."""

    def __init__(self, supabase: Any, anthropic_client: Any = None):
        self.repo = MemoryRepository(supabase)
        self._client = anthropic_client

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = default_client()
        return self._client

    # --- messages ------------------------------------------------------------

    def record_inbound(self, user_id: str, kind: str, text: str, whatsapp_message_id: Optional[str],
                       inbound_message_id: Optional[int]) -> Optional[int]:
        try:
            if kind not in KINDS:
                raise ValueError(f"unknown kind {kind!r}")
            if whatsapp_message_id:
                existing = self.repo.message_by_whatsapp_id(whatsapp_message_id)
                if existing:
                    return existing["id"]
            row = {"user_id": user_id, "direction": "in", "kind": kind, "text": text,
                   "whatsapp_message_id": whatsapp_message_id or None,
                   "inbound_message_id": inbound_message_id, "shadow": False}
            try:
                return self.repo.insert_message(row)
            except Exception:
                # A racing redelivery inserted it first (unique whatsapp_message_id).
                if whatsapp_message_id:
                    existing = self.repo.message_by_whatsapp_id(whatsapp_message_id)
                    if existing:
                        return existing["id"]
                raise
        except Exception:
            logger.exception("record_inbound failed for %s", user_id)
            return None

    def record_outbound(self, user_id: str, kind: str, text: str, agent_run_id: Optional[int] = None,
                        shadow: bool = False, meta: Optional[Dict[str, Any]] = None) -> Optional[int]:
        try:
            if kind not in KINDS:
                raise ValueError(f"unknown kind {kind!r}")
            return self.repo.insert_message({
                "user_id": user_id, "direction": DIRECTIONS[1], "kind": kind, "text": text,
                "agent_run_id": agent_run_id, "shadow": bool(shadow), "meta": meta,
            })
        except Exception:
            logger.exception("record_outbound failed for %s", user_id)
            return None

    def fill_english(self, user_id: str) -> int:
        try:
            return english.fill_english(self.repo, self.client, user_id)
        except Exception:
            logger.exception("fill_english failed for %s", user_id)
            return 0

    # --- context and compaction ---------------------------------------------

    def build_context(self, user_id: str, new_message_ids: List[int], mode: str,
                      today: date) -> AgentContext:
        return context.build_context(self.repo, self.active_facts(user_id, today), user_id,
                                     new_message_ids, mode, today)

    def maybe_compact(self, user_id: str) -> bool:
        try:
            return compaction.maybe_compact(self.repo, self.client, user_id, self.active_facts, self.add_fact)
        except Exception:
            logger.exception("maybe_compact failed for %s", user_id)
            return False

    def latest_summary(self, user_id: str) -> Optional[Dict[str, Any]]:
        return self.repo.latest_summary(user_id)

    # --- facts -----------------------------------------------------------------

    def active_facts(self, user_id: str, today: date) -> List[Dict[str, Any]]:
        return facts.active_facts(self.repo, user_id, today)

    def add_fact(self, user_id: str, topic: str, fact: str, quote: Optional[str], source: str,
                 source_message_id: Optional[int] = None, expires_on: Optional[date] = None,
                 replaces_fact_id: Optional[int] = None) -> Dict[str, Any]:
        try:
            today = today_in(zone(self.repo.timezone(user_id)))
            return facts.add_fact(self.repo, user_id, today, topic, fact, quote, source,
                                  source_message_id, expires_on, replaces_fact_id)
        except Exception as exc:
            logger.exception("add_fact failed for %s", user_id)
            return {"ok": False, "error": f"could not save the fact ({type(exc).__name__})"}

    def remove_fact(self, user_id: str, fact_id: int) -> bool:
        try:
            return self.repo.remove_fact(user_id, fact_id)
        except Exception:
            logger.exception("remove_fact failed for %s", user_id)
            return False

    # --- search ------------------------------------------------------------------

    def search(self, user_id: str, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        if not (query or "").strip():
            return []
        try:
            return self.repo.search(user_id, query.strip(), limit)
        except Exception:
            logger.exception("search failed for %s", user_id)
            return []
