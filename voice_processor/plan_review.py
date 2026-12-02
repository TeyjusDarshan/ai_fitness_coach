"""The weekly plan review: one `progression_review` event ({source_plan_id})
turns a finished plan into next week's plan and a short voice note.

Steps (backend/plan_review/CONTRACT.md, "Pipeline"):
1. Close the plan (`mark_plan_completed` also runs the progression engine;
   a plan someone else already closed is fine).
2. Refresh the client summary, then run the AI Coach on every new strength
   session and store its suggestions.
3. Live mode applies each non-keep suggestion (shadow mode only records
   them), so the coach can undo them one by one.
4. Build the change list, pick what matters, write the note and, live only,
   speak it and set the delivery window. The progression_jobs sweep sends it.

Every collaborator comes in through `Deps`, resolved lazily by
`default_deps()`, so tests inject fakes and importing this module loads
neither the Anthropic SDK nor the TTS stack. A failure of one session's AI
run or of the summary doesn't stop the review: the engine's plan stays and
the problem is recorded in `plan_reviews.error`.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from backend.coach_agent.apply import ApplyError
from backend.plan_review.changes import build_changes
from backend.plan_review.contract import (
    DELIVERY_IN_APP,
    DELIVERY_PENDING,
    DELIVERY_SKIPPED_SHADOW,
    MODE_LIVE,
    STATUS_FAILED,
    STATUS_PROCESSING,
    STATUS_READY,
    SUGGESTION_AUTO_APPLIED,
    TRIGGER_BACKFILL,
    review_mode,
)

logger = logging.getLogger(__name__)

KIND_CARDIO = "cardio"


@dataclass
class Deps:
    """Everything the handler talks to. See default_deps for the real ones."""
    review_repo: Any          # PlanReviewRepository
    plan_repo: Any            # WorkoutPlanRepository
    coach_repo: Any           # CoachAgentRepository
    summary_repo: Any         # ClientSummaryRepository
    exercise_repo: Any        # WorkoutRepository
    summarize_client: Callable[..., Any]     # (summary_repo, plan_repo, user_id, summarize)
    summarize: Callable[..., Any]            # client_summary.agent.summarize
    build_context: Callable[..., Any]
    suggest: Callable[..., Any]              # coach_agent.agent.suggest
    suggest_model: str
    validate_suggestions: Callable[..., Any]
    apply_suggestion: Callable[..., Any]
    select_highlights: Callable[..., Any]
    write_note: Callable[..., Any]           # -> (text, model)
    fallback_note: Callable[..., str]
    delivery_window: Callable[..., Any]      # -> (deliver_after, deliver_by)
    generate_voice_note_at: Callable[..., str]


def default_deps() -> Deps:
    """The real collaborators, imported here so nothing heavy loads (and
    nothing connects) until an event is actually handled."""
    from backend.client_summary import agent as summary_agent
    from backend.client_summary.repository import ClientSummaryRepository
    from backend.client_summary.service import summarize_client
    from backend.coach_agent import agent as coach_agent
    from backend.coach_agent.apply import apply_suggestion
    from backend.coach_agent.context import build_context
    from backend.coach_agent.repository import CoachAgentRepository
    from backend.coach_agent.validate import validate_suggestions
    from backend.plan_review.delivery import delivery_window
    from backend.plan_review.highlights import select_highlights
    from backend.plan_review.note import fallback_note, write_note
    from backend.plan_review.repository import PlanReviewRepository
    from backend.repository.workout_plan_repository import WorkoutPlanRepository
    from backend.repository.workout_repository import WorkoutRepository
    from voice_processor.voice import generate_voice_note_at

    plan_repo = WorkoutPlanRepository()
    return Deps(
        review_repo=PlanReviewRepository(plan_repo.client), plan_repo=plan_repo,
        coach_repo=CoachAgentRepository(plan_repo.client), summary_repo=ClientSummaryRepository(plan_repo.client),
        exercise_repo=WorkoutRepository(), summarize_client=summarize_client, summarize=summary_agent.summarize,
        build_context=build_context, suggest=coach_agent.suggest, suggest_model=coach_agent.MODEL,
        validate_suggestions=validate_suggestions, apply_suggestion=apply_suggestion,
        select_highlights=select_highlights, write_note=write_note, fallback_note=fallback_note,
        delivery_window=delivery_window, generate_voice_note_at=generate_voice_note_at,
    )


def _review_session(deps: Deps, review: Dict[str, Any], session_id: int, errors: List[str]) -> List[Dict[str, Any]]:
    """Run the AI Coach on one new strength session, store the run and, in
    live mode, apply its non-keep suggestions. Returns the suggestion rows
    (with their status as it now stands)."""
    session = deps.coach_repo.get_session(session_id)
    if session is None:
        return []
    context, facts = deps.build_context(deps.coach_repo, deps.summary_repo, deps.plan_repo, session)
    if not any(ex["actionable"] for ex in facts["exercises"].values()):
        return []
    result = deps.suggest(context, user_id=facts["user_id"], session_id=session_id)
    rows = deps.validate_suggestions(result.exercises, facts)
    run = deps.coach_repo.save_run(
        session_id, facts["user_id"], result.overview.strip(), deps.suggest_model, rows, plan_review_id=review["id"]
    )
    saved = run["exercise_suggestions"]
    if review["mode"] != MODE_LIVE:
        return saved

    applied = []
    for suggestion in saved:
        if suggestion["action"] == "keep":
            applied.append(suggestion)
            continue
        try:
            deps.apply_suggestion(deps.plan_repo, deps.coach_repo, deps.exercise_repo, suggestion,
                                  status=SUGGESTION_AUTO_APPLIED)
            applied.append({**suggestion, "status": SUGGESTION_AUTO_APPLIED})
        except ApplyError as error:
            errors.append(f"session {session_id}: could not apply suggestion {suggestion['id']}: {error.message}")
            applied.append(suggestion)
    return applied


def _speak(deps: Deps, review: Dict[str, Any], new_plan_id: int, text: str, errors: List[str]) -> Optional[str]:
    try:
        return deps.generate_voice_note_at(
            text, f"plan_{new_plan_id}/plan_review.ogg",
            usage={"feature": "plan_review_tts", "user_id": review["user_id"]}, prefer_elevenlabs=True,
        )
    except Exception as error:
        logger.exception("Plan review voice note failed for review_id=%s", review["id"])
        errors.append(f"voice note failed: {error}")
        return None


def handle_plan_review(deps: Deps, payload: Dict[str, Any], now: Optional[datetime] = None) -> None:
    """Process one `progression_review` event. A review that is already
    ready is skipped, so a republished or redelivered event does no harm."""
    now = now or datetime.now(timezone.utc)
    source_plan_id = payload["source_plan_id"]
    repo = deps.review_repo
    review = repo.get_by_source(source_plan_id)
    if review and review["status"] == STATUS_READY:
        return
    if review is None:
        plan = repo.get_plan(source_plan_id)
        if plan is None:
            logger.error("Plan review for unknown plan_id=%s; skipping", source_plan_id)
            return
        review = repo.queue(plan["user_id"], source_plan_id, TRIGGER_BACKFILL, review_mode()) \
            or repo.get_by_source(source_plan_id)
    repo.update(review["id"], {"status": STATUS_PROCESSING})

    try:
        _run(deps, review, now)
    except Exception as error:
        logger.exception("Plan review failed for review_id=%s", review["id"])
        repo.update(review["id"], {"status": STATUS_FAILED, "error": str(error)[:500]})


def _run(deps: Deps, review: Dict[str, Any], now: datetime) -> None:
    repo, user_id, source_id = deps.review_repo, review["user_id"], review["source_plan_id"]
    live = review["mode"] == MODE_LIVE
    errors: List[str] = []

    deps.plan_repo.mark_plan_completed(source_id)  # None: someone closed it already
    new_plan = repo.unfinished_child_plan(source_id)
    if new_plan is None:
        repo.update(review["id"], {"status": STATUS_FAILED, "error": "no_new_plan"})
        return
    repo.update(review["id"], {"new_plan_id": new_plan["id"]})

    try:
        deps.summarize_client(deps.summary_repo, deps.plan_repo, user_id, deps.summarize)
    except Exception as error:
        logger.exception("Client summary refresh failed for user_id=%s", user_id)
        errors.append(f"summary refresh failed: {error}")

    # The engine's plan, before the AI changes anything: the "engine" half of the change list.
    engine_sessions = repo.load_plan_sessions(new_plan["id"])
    suggestions: List[Dict[str, Any]] = []
    for session in engine_sessions:
        if session.get("kind") == KIND_CARDIO:
            continue
        try:
            suggestions += _review_session(deps, review, session["id"], errors)
        except Exception as error:
            logger.exception("AI Coach failed for session_id=%s", session["id"])
            errors.append(f"session {session['id']}: AI Coach failed: {error}")

    swapped_ids = [s["proposed_exercise_id"] for s in suggestions if s.get("proposed_exercise_id")]
    changes = build_changes(
        repo.load_plan_sessions(source_id), engine_sessions, suggestions, review["mode"],
        repo.exercise_names(swapped_ids),
    )
    profile = repo.get_profile(user_id) or {}
    highlights = deps.select_highlights(changes, repo.painful_joints(user_id, source_id))
    try:
        note_text, _model = deps.write_note(highlights, profile.get("name"), profile.get("gender"), user_id)
    except Exception as error:
        logger.exception("Plan review note failed for review_id=%s", review["id"])
        errors.append(f"note writer failed, used the fixed note: {error}")
        note_text = deps.fallback_note(highlights, profile.get("gender"))

    fields: Dict[str, Any] = {
        "status": STATUS_READY, "changes": changes, "highlights": highlights, "note_text": note_text,
    }
    if live:
        audio_url = _speak(deps, review, new_plan["id"], note_text, errors)
        fields["audio_url"] = audio_url
        if audio_url:
            after, by = deps.delivery_window(now, profile.get("timezone"))
            fields.update(delivery_status=DELIVERY_PENDING, deliver_after=after.isoformat(), deliver_by=by.isoformat())
        else:
            fields["delivery_status"] = DELIVERY_IN_APP  # nothing to send; the app still shows the note
    else:
        fields["delivery_status"] = DELIVERY_SKIPPED_SHADOW
    fields["error"] = "; ".join(errors)[:1000] or None
    repo.update(review["id"], fields)
    logger.info("Plan review %s ready (%s, %d changes)", review["id"], review["mode"], len(changes))
