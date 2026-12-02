"""The weekly voice note's text: one Claude call (Sonnet 5.5, structured
output {text}), one shortening pass when it runs over MAX_NOTE_WORDS, and a
fixed Tanglish fallback for when Claude is unavailable.

Mirrors backend/client_summary/agent.py. It runs in the voice_processor
consumer, so no retries here: the pipeline records the error and falls back."""
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import anthropic
from ai_usage import record_claude
from dotenv import load_dotenv
from pydantic import BaseModel

from backend.plan_review.contract import MAX_NOTE_WORDS
from backend.plan_review.prompts import (
    PLAN_REVIEW_NOTE_SYSTEM_PROMPT,
    SHORTEN_SYSTEM_PROMPT,
    render_note_input,
)

load_dotenv()

logger = logging.getLogger(__name__)

MODEL = os.getenv("PLAN_REVIEW_NOTE_MODEL", "claude-sonnet-5-5")
EFFORT = "medium"
FEATURE = "plan_review_note"

client = anthropic.Anthropic(
    max_retries=0,
    timeout=float(os.getenv("PLAN_REVIEW_NOTE_TIMEOUT_SECONDS", "55")),
)


class PlanReviewNote(BaseModel):
    text: str


class PlanReviewNoteRefusedError(RuntimeError):
    """Claude declined (and no fallback model took the request)."""


def word_count(text: str) -> int:
    return len(text.split())


def _call(system: str, content: str, user_id: Optional[str], feature: str) -> Tuple[str, str]:
    response = client.beta.messages.parse(
        model=MODEL,
        max_tokens=2000,
        system=system,
        messages=[{"role": "user", "content": content}],
        output_format=PlanReviewNote,
        output_config={"effort": EFFORT},
        # On a policy decline, the API re-runs the request on Anthropic's
        # recommended fallback model within the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    # Billed even when it refuses, so recorded first.
    record_claude(response, feature, user_id=user_id)
    if response.stop_reason == "refusal":
        category = response.stop_details.category if response.stop_details else None
        raise PlanReviewNoteRefusedError(f"Claude declined (category: {category})")
    if response.parsed_output is None:
        raise ValueError(f"No structured output (stop_reason={response.stop_reason})")
    return response.parsed_output.text.strip(), response.model


def write_note(
    highlights: List[Dict[str, Any]],
    client_name: Optional[str],
    gender: Optional[str],
    user_id: Optional[str] = None,
) -> Tuple[str, str]:
    """(note text, model that answered). `client_name` is accepted for the
    caller's convenience but not sent: the note never uses her name, so Claude
    has no need of it. Over MAX_NOTE_WORDS → one shortening pass; the shorter
    of the two is kept."""
    text, model = _call(PLAN_REVIEW_NOTE_SYSTEM_PROMPT, render_note_input(highlights, gender), user_id, FEATURE)
    if word_count(text) <= MAX_NOTE_WORDS:
        return text, model
    logger.info("Plan review note for %s ran to %d words; shortening", user_id, word_count(text))
    draft = f"Word count: {word_count(text)} (limit {MAX_NOTE_WORDS}).\n\n{text}"
    shorter, _ = _call(SHORTEN_SYSTEM_PROMPT, draft, user_id, f"{FEATURE}_shorten")
    if word_count(shorter) > MAX_NOTE_WORDS:
        logger.warning("Plan review note for %s still %d words after shortening", user_id, word_count(shorter))
    return (shorter if word_count(shorter) < word_count(text) else text), model


def _greeting(gender: Optional[str]) -> str:
    return {"female": "Hi ma", "male": "Hi pa"}.get(gender or "", "Hi")


def _fallback_line(highlight: Dict[str, Any]) -> str:
    kind = highlight.get("kind")
    name = highlight.get("exercise_name")
    joint = highlight.get("joint")
    if kind == "quiet_week":
        return "உங்க புது week ready. இந்த தடவை சின்ன சின்ன steps தான், பயப்படாம பண்ணலாம்."
    if kind == "pain_no_change":
        return f"உங்க {joint} வலி எனக்கு ஞாபகம் இருக்கு. அதுக்காக மாத்தல, ஆனா தொந்தரவு பண்ணுச்சுன்னா சொல்லுங்க."
    if kind == "ai_skip":
        return f"{name} இந்த week skip பண்ணலாம். {highlight.get('reason_en') or 'உங்க நலனுக்காக'}."
    if kind == "injury":
        return f"{joint} வலி இருந்ததால {name} இந்த week உங்களுக்கு சுலபமா மாத்தியிருக்கேன்."
    if kind == "ai_swap":
        before = highlight.get("before_exercise_name")
        return f"{before} பதிலா இந்த week {name} பண்ணுங்க." if before else f"இந்த week {name} பண்ணுங்க."
    return f"{name} இந்த week கொஞ்சம் மாத்தியிருக்கேன்."


def fallback_note(highlights: List[Dict[str, Any]], gender: Optional[str]) -> str:
    """Fixed Tanglish text, used when Claude fails. Short enough for MAX_NOTE_WORDS."""
    lines = [f"{_greeting(gender)}!"] + [_fallback_line(h) for h in highlights]
    return " ".join(lines)
