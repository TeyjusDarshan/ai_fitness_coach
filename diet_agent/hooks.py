"""Where the existing WhatsApp code meets the diet agent. Every function here
is a no-op unless DIET_AGENT_ENABLED is on, and never raises, so the live
router, meal feedback, reminders and weight messages behave exactly as
before when the agent is off — and keep working if the agent's tables or
code fail.

- on_inbound: the router got one of her messages -> store it in her
  conversation and (unless it's a workout question reply) queue an agent
  turn after the quiet gap.
- record_sent: code sent her something (meal feedback, "Noted", a reminder,
  a weight reply) -> store it, so the agent knows what she was told.
- agent_handles: live mode only — the router leaves diet / weight / other
  messages to the agent instead of acting on them itself.
"""
import logging
from typing import Any, Optional

from diet_agent.contracts import ENQUEUE_ENV, LIVE, agent_mode, flag

logger = logging.getLogger(__name__)

# Router labels the agent takes over in live mode (question replies stay with
# the workout flow).
AGENT_ROUTES = ("diet_checkin", "weight_checkin", "other")

_memory = None


def enabled() -> bool:
    return flag(ENQUEUE_ENV)


def _memory_store(supabase: Any):
    global _memory
    if _memory is None:
        from diet_agent.memory import SupabaseMemoryStore
        _memory = SupabaseMemoryStore(supabase)
    return _memory


def agent_handles(route: str, diet_enabled: bool) -> bool:
    """True when the agent, not the router, should act on this message."""
    return enabled() and diet_enabled and agent_mode() == LIVE and route in AGENT_ROUTES


def on_inbound(supabase: Any, user_id: Optional[str], diet_enabled: bool, route: str, message_type: str,
               text: str, whatsapp_message_id: Optional[str], inbound_message_id: Optional[int]) -> bool:
    """True only when the message is stored and an agent turn is queued for
    it — the router hands a message over (live mode) only then, so a failure
    here falls back to the router instead of losing her message."""
    if not (enabled() and supabase is not None and user_id and diet_enabled and text):
        return False
    try:
        message_id = _memory_store(supabase).record_inbound(
            user_id, "voice" if message_type == "audio" else "text", text, whatsapp_message_id, inbound_message_id,
        )
        if message_id is None or route == "question_reply":
            return False
        from diet_agent.runtime.queue import enqueue
        return bool(enqueue(supabase, user_id))
    except Exception:
        logger.exception("Diet agent inbound hook failed for user_id=%s", user_id)
        return False


def record_sent(supabase: Any, user_id: Optional[str], kind: str, text: str) -> None:
    """kind: `template` for fixed-format messages (feedback, reminders,
    weight), `text` for anything else."""
    if not (enabled() and supabase is not None and user_id and text):
        return
    try:
        _memory_store(supabase).record_outbound(user_id, kind, text)
    except Exception:
        logger.exception("Diet agent outbound hook failed for user_id=%s", user_id)
