"""The debounce queue (agent_pending, SQL functions in diet_agent/schema.sql).

Her messages push a client's turn back by DEBOUNCE_SECONDS (never past
DEBOUNCE_MAX_SECONDS after the first); the worker claims due clients, runs
one turn each, then finishes them. Stdlib + contracts only: diet_agent/hooks.py
imports this inside the live router."""
import logging
from typing import Any, List

from diet_agent.contracts import DEBOUNCE_MAX_SECONDS, DEBOUNCE_SECONDS, STALE_RUN_SECONDS

logger = logging.getLogger(__name__)


def enqueue(supabase: Any, user_id: str) -> bool:
    """Queue (or push back) a turn for her. Never raises; True if stored."""
    try:
        supabase.rpc("agent_enqueue", {
            "p_user_id": user_id, "p_delay_s": DEBOUNCE_SECONDS, "p_max_s": DEBOUNCE_MAX_SECONDS,
        }).execute()
        return True
    except Exception:
        logger.exception("Diet agent enqueue failed for user_id=%s", user_id)
        return False


def claim(supabase: Any, limit: int) -> List[str]:
    """Due clients (and turns stuck running for STALE_RUN_SECONDS), each
    claimed by this worker only."""
    data = supabase.rpc("agent_claim", {"p_limit": limit, "p_stale_s": STALE_RUN_SECONDS}).execute().data or []
    user_ids = []
    for item in data:
        # PostgREST returns a setof-scalar as plain values; accept rows too.
        if isinstance(item, dict):
            item = item.get("agent_claim", next(iter(item.values()), None))
        if item:
            user_ids.append(str(item))
    return user_ids


def finish(supabase: Any, user_id: str) -> None:
    """Her turn is over: messages that came meanwhile start the next wait."""
    supabase.rpc("agent_finish", {"p_user_id": user_id, "p_delay_s": DEBOUNCE_SECONDS}).execute()
