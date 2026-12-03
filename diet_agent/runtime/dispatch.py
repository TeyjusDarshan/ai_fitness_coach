"""The dispatcher: one cheap Haiku call per turn that picks the agents her
new messages need (none, the logger, the planner, or both, logger first).

Code acts on the label, like the WhatsApp router. On any failure it falls
back to `fallback`: the logger, or the planner (which never logs food) when
the 8 pm question went out in the last few hours — the logger, given a
list of dishes then, can log tomorrow's plan as eaten (seen in dry runs)."""
import logging
from typing import Any, Dict, List, Literal, Tuple

from pydantic import BaseModel

from ai_usage import record_claude
from ai_usage.prices import claude_cost_usd
from diet_agent.contracts import AGENTS, DISPATCH_MODEL, FEATURE_DISPATCH, LOGGER

logger = logging.getLogger(__name__)

FALLBACK = [LOGGER]
MAX_TOKENS = 1000


class Dispatch(BaseModel):
    agents: List[Literal["logger", "planner"]]
    reason: str


def _ordered(agents: List[str]) -> List[str]:
    """Known agents once each, in the fixed order (logger before planner)."""
    return [agent for agent in AGENTS if agent in agents]


def dispatch(anthropic: Any, system: str, message: str, user_id: str,
             fallback: List[str] = FALLBACK) -> Tuple[List[str], str, Dict[str, Any]]:
    """(agents, reason, call) — `call` has the usage and cost of the call,
    and `error` when it fell back."""
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_creation_tokens": 0}
    try:
        response = anthropic.beta.messages.parse(
            model=DISPATCH_MODEL, max_tokens=MAX_TOKENS, system=system,
            messages=[{"role": "user", "content": message}],
            output_config={"effort": "low"}, output_format=Dispatch,
        )
        record_claude(response, FEATURE_DISPATCH, user_id)
        raw = getattr(response, "usage", None)
        for key, name in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                          ("cache_read_tokens", "cache_read_input_tokens"),
                          ("cache_creation_tokens", "cache_creation_input_tokens")):
            value = getattr(raw, name, None)
            usage[key] = value if isinstance(value, int) else 0
        cost = claude_cost_usd(getattr(response, "model", None) or DISPATCH_MODEL, **usage) or 0.0
        parsed = response.parsed_output
        if getattr(response, "stop_reason", None) == "refusal" or parsed is None:
            return list(fallback), "dispatcher gave no answer", {"usage": usage, "cost_usd": cost,
                                                           "error": "no structured output"}
        return _ordered(parsed.agents), parsed.reason, {"usage": usage, "cost_usd": cost}
    except Exception as exc:
        logger.exception("Diet agent dispatcher failed for user_id=%s", user_id)
        return list(fallback), "dispatcher failed", {"usage": usage, "cost_usd": 0.0,
                                               "error": f"{type(exc).__name__}: {exc}"}
