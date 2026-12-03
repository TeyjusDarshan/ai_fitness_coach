"""Plain supabase-py reads and writes for the memory tables. Every method is
scoped to one user_id; nothing here calls Claude."""
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

DEFAULT_TIMEZONE = "Asia/Kolkata"

MESSAGE_COLUMNS = ("id, user_id, direction, kind, text, english_text, whatsapp_message_id, "
                   "inbound_message_id, agent_run_id, shadow, meta, created_at")
FACT_COLUMNS = ("id, user_id, topic, fact, quote, source_message_id, source, expires_on, "
                "superseded_by, removed_at, created_at")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class MemoryRepository:
    def __init__(self, supabase: Any):
        self.supabase = supabase

    def _table(self, name: str):
        return self.supabase.table(name)

    # --- profile ---------------------------------------------------------

    def timezone(self, user_id: str) -> str:
        rows = (self._table("user_profiles").select("timezone").eq("user_id", user_id).limit(1)
                .execute().data or [])
        return (rows[0].get("timezone") if rows else None) or DEFAULT_TIMEZONE

    # --- conversation_messages -------------------------------------------

    def message_by_whatsapp_id(self, whatsapp_message_id: str) -> Optional[Dict[str, Any]]:
        rows = (self._table("conversation_messages").select("id, user_id")
                .eq("whatsapp_message_id", whatsapp_message_id).limit(1).execute().data or [])
        return rows[0] if rows else None

    def insert_message(self, row: Dict[str, Any]) -> Optional[int]:
        rows = self._table("conversation_messages").insert(row).execute().data or []
        return rows[0]["id"] if rows else None

    def messages_after(self, user_id: str, after_id: Optional[int], limit: int,
                       newest_first: bool = True, exclude_shadow: bool = False) -> List[Dict[str, Any]]:
        query = self._table("conversation_messages").select(MESSAGE_COLUMNS).eq("user_id", user_id)
        if exclude_shadow:
            query = query.eq("shadow", False)
        if after_id is not None:
            query = query.gt("id", after_id)
        return query.order("id", desc=newest_first).limit(limit).execute().data or []

    def messages_by_ids(self, user_id: str, ids: List[int]) -> List[Dict[str, Any]]:
        if not ids:
            return []
        return (self._table("conversation_messages").select(MESSAGE_COLUMNS).eq("user_id", user_id)
                .in_("id", list(ids)).order("id").execute().data or [])

    def messages_missing_english(self, user_id: str, kinds: List[str], limit: int) -> List[Dict[str, Any]]:
        return (self._table("conversation_messages").select("id, direction, kind, text")
                .eq("user_id", user_id).is_("english_text", "null").in_("kind", kinds)
                .order("id", desc=True).limit(limit).execute().data or [])

    def set_english(self, user_id: str, message_id: int, english: str) -> None:
        (self._table("conversation_messages").update({"english_text": english})
         .eq("id", message_id).eq("user_id", user_id).execute())

    def recent_inbound(self, user_id: str, limit: int) -> List[Dict[str, Any]]:
        return (self._table("conversation_messages").select("id, text").eq("user_id", user_id)
                .eq("direction", "in").order("id", desc=True).limit(limit).execute().data or [])

    # --- conversation_summaries -------------------------------------------

    def latest_summary(self, user_id: str) -> Optional[Dict[str, Any]]:
        rows = (self._table("conversation_summaries")
                .select("id, user_id, version, summary, covers_until_message_id, model, created_at")
                .eq("user_id", user_id).order("version", desc=True).limit(1).execute().data or [])
        return rows[0] if rows else None

    def insert_summary(self, row: Dict[str, Any]) -> Optional[int]:
        rows = self._table("conversation_summaries").insert(row).execute().data or []
        return rows[0]["id"] if rows else None

    # --- client_facts ------------------------------------------------------

    def current_facts(self, user_id: str) -> List[Dict[str, Any]]:
        """Not superseded, not removed (expiry is checked by the caller)."""
        return (self._table("client_facts").select(FACT_COLUMNS).eq("user_id", user_id)
                .is_("superseded_by", "null").is_("removed_at", "null").order("id")
                .execute().data or [])

    def insert_fact(self, row: Dict[str, Any]) -> Optional[int]:
        rows = self._table("client_facts").insert(row).execute().data or []
        return rows[0]["id"] if rows else None

    def supersede_fact(self, user_id: str, fact_id: int, new_id: int) -> None:
        (self._table("client_facts").update({"superseded_by": new_id})
         .eq("id", fact_id).eq("user_id", user_id).execute())

    def remove_fact(self, user_id: str, fact_id: int) -> bool:
        rows = (self._table("client_facts").update({"removed_at": now_iso()})
                .eq("id", fact_id).eq("user_id", user_id).is_("removed_at", "null").execute().data or [])
        return bool(rows)

    # --- search --------------------------------------------------------------

    def search(self, user_id: str, query: str, limit: int) -> List[Dict[str, Any]]:
        return self.supabase.rpc("search_conversation", {
            "p_user_id": user_id, "p_query": query, "p_limit": limit,
        }).execute().data or []
