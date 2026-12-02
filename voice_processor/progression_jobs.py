"""The weekly plan review's scheduled work, run every 15 minutes by a systemd
timer on the VM (voice_processor/deploy/progression-jobs.*):

    python -m voice_processor.progression_jobs --due

Each pass:
1. Every unfinished plan whose workouts are all done or missed and whose
   feedback wait is over (`plan_ready_to_progress`) gets a queued
   `plan_reviews` row, and a `progression_review` event is published for the
   consumer (voice_processor/plan_review.py). The row's unique source plan
   means a plan is queued once.
2. Plans closed in the last day by someone else (the dashboard's lazy close,
   the coach) that have no review row get one (`backfill`).
3. Queued / processing reviews nobody touched for 30 minutes (a lost event
   or a dead handler) are published again.
4. Voice notes of live, ready reviews: past `deliver_by` -> shown in the app
   only; from `deliver_after` on, while her 24-hour WhatsApp window is open
   (no templates), the note is sent. A closed window is retried next pass.

Options: --dry-run (print what would happen; store, publish and send
nothing), --user-id (one client only).
"""
import argparse
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from backend.plan_review.contract import (
    BACKFILL_WINDOW,
    DELIVERY_FAILED,
    DELIVERY_IN_APP,
    DELIVERY_SENT,
    STALE_AFTER,
    TARGET_PROGRESSION_REVIEW,
    TRIGGER_BACKFILL,
    review_mode,
)

logger = logging.getLogger(__name__)


class Sender:
    """Built lazily, so a dry run never connects to WhatsApp."""

    def __init__(self):
        from whatsapp_client import WhatsAppClient
        self._whatsapp = WhatsAppClient()

    def send_audio(self, phone: str, audio_url: str) -> None:
        self._whatsapp.send_audio(phone, audio_url)


class Publisher:
    """Publishes `progression_review` events; the Kafka producer is created
    on first use."""

    def __init__(self):
        self._producer = None

    def __call__(self, source_plan_id: int, user_id: str) -> bool:
        if self._producer is None:
            from backend.kafka_producer import KafkaProducerClient
            self._producer = KafkaProducerClient()
        return self._producer.send_user_conversation_event(
            TARGET_PROGRESSION_REVIEW, {"source_plan_id": source_plan_id}, key=user_id
        )


@dataclass
class Deps:
    review_repo: Any                              # PlanReviewRepository
    plan_repo: Any                                # WorkoutPlanRepository
    plan_ready_to_progress: Callable[..., Any]    # backend.plan_review.readiness
    today: Callable[[], Any]                      # app_today
    publish: Callable[[int, str], bool]
    get_sender: Callable[[], Any]


def default_deps() -> Deps:
    from backend.plan_review.readiness import plan_ready_to_progress
    from backend.plan_review.repository import PlanReviewRepository
    from backend.repository.workout_plan_repository import WorkoutPlanRepository, app_today

    plan_repo = WorkoutPlanRepository()
    sender: Optional[Sender] = None

    def get_sender() -> Sender:
        nonlocal sender
        if sender is None:
            sender = Sender()
        return sender

    return Deps(PlanReviewRepository(plan_repo.client), plan_repo, plan_ready_to_progress, app_today,
                Publisher(), get_sender)


def _parse(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


def _queue_and_publish(deps: Deps, plan: Dict[str, Any], trigger: str, dry_run: bool) -> str:
    user_id, plan_id = plan["user_id"], plan["id"]
    if dry_run:
        print(f"{user_id} plan {plan_id}: would queue a review ({trigger}, {review_mode()})")
        return "queued"
    review = deps.review_repo.queue(user_id, plan_id, trigger, review_mode())
    if review is None:
        return "already_queued"
    if not deps.publish(plan_id, user_id):
        # The row stays queued; step 3 republishes it once it is stale.
        logger.error("Could not publish the plan review for plan_id=%s", plan_id)
        return "publish_failed"
    return "queued"


def queue_ready_plans(deps: Deps, now: datetime, dry_run: bool, user_id: Optional[str], count) -> None:
    today = deps.today()
    for item in deps.plan_repo.list_unfinished_plans(user_id):
        plan, sessions = item["plan"], item["sessions"]
        rounds = deps.plan_repo.feedback_rounds([s["id"] for s in sessions])
        readiness = deps.plan_ready_to_progress(sessions, rounds, now, today)
        if readiness.ready:
            count("queued:" + _queue_and_publish(deps, plan, readiness.trigger, dry_run))


def backfill_closed_plans(deps: Deps, now: datetime, dry_run: bool, user_id: Optional[str], count) -> None:
    plans = deps.plan_repo.list_recently_closed_plans(now - BACKFILL_WINDOW, user_id)
    reviewed = deps.review_repo.reviewed_source_plan_ids(p["id"] for p in plans)
    for plan in plans:
        if plan["id"] not in reviewed:
            count("backfill:" + _queue_and_publish(deps, plan, TRIGGER_BACKFILL, dry_run))


def republish_stale(deps: Deps, now: datetime, dry_run: bool, user_id: Optional[str], count) -> None:
    for review in deps.review_repo.stale(now - STALE_AFTER):
        if user_id and review["user_id"] != user_id:
            continue
        if dry_run:
            print(f"{review['user_id']} review {review['id']}: stale ({review['status']}), would publish again")
            continue
        if deps.publish(review["source_plan_id"], review["user_id"]):
            deps.review_repo.update(review["id"], {})  # bumps updated_at: not stale again for 30 minutes
            count("stale:republished")
        else:
            count("stale:publish_failed")


def deliver_notes(deps: Deps, now: datetime, dry_run: bool, user_id: Optional[str], count) -> None:
    repo = deps.review_repo
    for review in repo.due_deliveries():
        if user_id and review["user_id"] != user_id:
            continue
        deliver_by, deliver_after = _parse(review.get("deliver_by")), _parse(review.get("deliver_after"))
        rid = review["id"]
        if deliver_by and now >= deliver_by:
            if not dry_run:
                repo.update(rid, {"delivery_status": DELIVERY_IN_APP})
            count("delivery:in_app")
            continue
        if deliver_after is None or now < deliver_after:
            count("delivery:not_yet")
            continue
        profile = repo.get_profile(review["user_id"]) or {}
        phone = profile.get("whatsapp_number")
        if not phone or not repo.reply_window_open(phone):
            count("delivery:window_closed")  # retried next pass until deliver_by
            continue
        if dry_run:
            print(f"{review['user_id']} review {rid}: would send the voice note")
            count("delivery:sent")
            continue
        if not repo.claim_delivery(rid):
            count("delivery:already_claimed")
            continue
        try:
            deps.get_sender().send_audio(phone, review["audio_url"])
        except Exception as error:
            logger.exception("Failed to send the plan review voice note, review_id=%s", rid)
            repo.update(rid, {"delivery_status": DELIVERY_FAILED, "error": str(error)[:500]})
            count("delivery:failed")
            continue
        repo.update(rid, {"delivery_status": DELIVERY_SENT, "delivered_at": now.isoformat()})
        count("delivery:sent")


def run(deps: Deps, dry_run: bool = False, user_id: Optional[str] = None,
        now: Optional[datetime] = None) -> Dict[str, int]:
    now = now or datetime.now(timezone.utc)
    counts: Dict[str, int] = {}

    def count(key: str) -> None:
        counts[key] = counts.get(key, 0) + 1

    for step in (queue_ready_plans, backfill_closed_plans, republish_stale, deliver_notes):
        try:
            step(deps, now, dry_run, user_id, count)
        except Exception:
            logger.exception("Plan review step %s failed", step.__name__)
            count(f"{step.__name__}:failed")
    logger.info("Progression jobs (%s): %s", review_mode(), counts)
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Queue weekly plan reviews and send their voice notes.")
    parser.add_argument("--due", action="store_true", help="what's due now (the timer)")
    parser.add_argument("--dry-run", action="store_true", help="print decisions; store, publish and send nothing")
    parser.add_argument("--user-id", help="only this client")
    args = parser.parse_args()
    run(default_deps(), dry_run=args.dry_run, user_id=args.user_id)


if __name__ == "__main__":
    main()
