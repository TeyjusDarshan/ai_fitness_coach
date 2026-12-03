"""The memory's Claude calls: English copies (Haiku) and compaction (Sonnet).
Same patterns as voice_processor/router_agent.py (Haiku: effort low, no
server-side fallback) and backend/client_summary/agent.py (Sonnet: effort
medium, server-side refusal fallback). No prompt caching."""
import logging
import os
from typing import Any, List, Literal, Optional

from ai_usage import record_claude
from pydantic import BaseModel

from diet_agent.contracts import (
    COMPACTION_MODEL, FACT_TOPICS, FEATURE_COMPACTION, FEATURE_ENGLISH, HELPER_MODEL,
)
from diet_agent.memory.prompts import COMPACTION_SYSTEM_PROMPT, ENGLISH_SYSTEM_PROMPT

logger = logging.getLogger(__name__)


class MemoryRefusedError(RuntimeError):
    """Claude declined the request."""


class EnglishItem(BaseModel):
    id: int
    english: str


class EnglishBatch(BaseModel):
    items: List[EnglishItem]


class CompactionFact(BaseModel):
    topic: Literal[FACT_TOPICS]
    fact: str
    quote: str
    expires_on: Optional[str]


class Compaction(BaseModel):
    summary: str
    facts: List[CompactionFact]


def default_client() -> Any:
    import anthropic
    from dotenv import load_dotenv

    load_dotenv()
    return anthropic.Anthropic(timeout=float(os.getenv("DIET_AGENT_MEMORY_TIMEOUT_SECONDS", "120")))


def _checked(response: Any, feature: str, user_id: Optional[str]) -> Any:
    # Billed even when it refuses, so recorded first.
    record_claude(response, feature, user_id=user_id)
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = details.category if details else None
        raise MemoryRefusedError(f"Claude declined ({feature}, category: {category})")
    if response.parsed_output is None:
        raise ValueError(f"No structured output for {feature} (stop_reason={response.stop_reason})")
    return response.parsed_output


def english_copies(client: Any, user_content: str, user_id: Optional[str]) -> EnglishBatch:
    response = client.beta.messages.parse(
        model=HELPER_MODEL,
        max_tokens=4000,
        system=ENGLISH_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
        output_format=EnglishBatch,
        output_config={"effort": "low"},
    )
    return _checked(response, FEATURE_ENGLISH, user_id)


def compact(client: Any, user_content: str, user_id: Optional[str]) -> Compaction:
    response = client.beta.messages.parse(
        model=COMPACTION_MODEL,
        max_tokens=8000,
        system=COMPACTION_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
        output_format=Compaction,
        output_config={"effort": "medium"},
        # On a policy decline, the API re-runs the request on Anthropic's
        # recommended fallback model within the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    return _checked(response, FEATURE_COMPACTION, user_id)
