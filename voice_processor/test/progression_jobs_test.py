"""Tests for the plan review sweep (voice_processor/progression_jobs.py).
Repositories, Kafka and WhatsApp are mocks."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.plan_review.contract import TARGET_PROGRESSION_REVIEW
from voice_processor import progression_jobs as pj

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
PLAN = {"id": 5, "user_id": "u"}


@pytest.fixture
def deps():
    review_repo, plan_repo = MagicMock(), MagicMock()
    plan_repo.list_unfinished_plans.return_value = []
    plan_repo.list_recently_closed_plans.return_value = []
    plan_repo.feedback_rounds.return_value = {}
    review_repo.reviewed_source_plan_ids.return_value = set()
    review_repo.stale.return_value = []
    review_repo.due_deliveries.return_value = []
    review_repo.get_profile.return_value = {"whatsapp_number": "91999"}
    review_repo.reply_window_open.return_value = True
    review_repo.claim_delivery.return_value = True
    sender = MagicMock()
    return pj.Deps(review_repo, plan_repo, MagicMock(), lambda: "today", MagicMock(return_value=True), lambda: sender)


def ready(trigger="timeout"):
    return SimpleNamespace(ready=True, trigger=trigger)


def unfinished(deps, readiness):
    deps.plan_repo.list_unfinished_plans.return_value = [{"plan": PLAN, "sessions": [{"id": 1}, {"id": 2}]}]
    deps.plan_ready_to_progress.return_value = readiness


def test_ready_plan_is_queued_and_published(deps, monkeypatch):
    monkeypatch.delenv("PLAN_REVIEW_MODE", raising=False)
    unfinished(deps, ready("answers_done"))
    deps.review_repo.queue.return_value = {"id": 1}
    counts = pj.run(deps, now=NOW)
    deps.plan_repo.feedback_rounds.assert_called_once_with([1, 2])
    deps.plan_ready_to_progress.assert_called_once_with([{"id": 1}, {"id": 2}], {}, NOW, "today")
    deps.review_repo.queue.assert_called_once_with("u", 5, "answers_done", "shadow")
    deps.publish.assert_called_once_with(5, "u")
    assert counts == {"queued:queued": 1}


def test_not_ready_plan_is_left_alone(deps):
    unfinished(deps, SimpleNamespace(ready=False, trigger=None))
    pj.run(deps, now=NOW)
    deps.review_repo.queue.assert_not_called()


def test_already_queued_is_not_published_twice(deps):
    unfinished(deps, ready())
    deps.review_repo.queue.return_value = None
    assert pj.run(deps, now=NOW) == {"queued:already_queued": 1}
    deps.publish.assert_not_called()


def test_dry_run_changes_nothing(deps, capsys):
    unfinished(deps, ready())
    deps.review_repo.stale.return_value = [{"id": 3, "user_id": "u", "status": "queued", "source_plan_id": 9}]
    pj.run(deps, dry_run=True, now=NOW)
    deps.review_repo.queue.assert_not_called()
    deps.publish.assert_not_called()
    deps.review_repo.update.assert_not_called()
    assert "would queue" in capsys.readouterr().out


def test_user_id_is_passed_on(deps):
    pj.run(deps, user_id="u", now=NOW)
    deps.plan_repo.list_unfinished_plans.assert_called_once_with("u")
    deps.plan_repo.list_recently_closed_plans.assert_called_once_with(NOW - timedelta(hours=24), "u")


def test_closed_plan_without_review_gets_a_backfill(deps):
    deps.plan_repo.list_recently_closed_plans.return_value = [PLAN, {"id": 6, "user_id": "u"}]
    deps.review_repo.reviewed_source_plan_ids.return_value = {6}
    deps.review_repo.queue.return_value = {"id": 1}
    pj.run(deps, now=NOW)
    deps.review_repo.queue.assert_called_once_with("u", 5, "backfill", "shadow")
    deps.publish.assert_called_once_with(5, "u")


def test_failed_publish_leaves_row_for_the_stale_step(deps):
    unfinished(deps, ready())
    deps.review_repo.queue.return_value = {"id": 1}
    deps.publish.return_value = False
    assert pj.run(deps, now=NOW) == {"queued:publish_failed": 1}


def test_stale_reviews_are_republished_once(deps):
    deps.review_repo.stale.return_value = [{"id": 3, "user_id": "u", "status": "processing", "source_plan_id": 9}]
    pj.run(deps, now=NOW)
    deps.review_repo.stale.assert_called_once_with(NOW - timedelta(minutes=30))
    deps.publish.assert_called_once_with(9, "u")
    deps.review_repo.update.assert_called_once_with(3, {})


def due(**overrides):
    row = {"id": 4, "user_id": "u", "audio_url": "https://a/x.ogg",
           "deliver_after": (NOW - timedelta(hours=1)).isoformat(), "deliver_by": (NOW + timedelta(hours=5)).isoformat()}
    row.update(overrides)
    return row


def test_delivery_sends_when_window_open(deps):
    deps.review_repo.due_deliveries.return_value = [due()]
    assert pj.run(deps, now=NOW) == {"delivery:sent": 1}
    deps.get_sender().send_audio.assert_called_once_with("91999", "https://a/x.ogg")
    deps.review_repo.update.assert_called_once_with(4, {"delivery_status": "sent", "delivered_at": NOW.isoformat()})


def test_delivery_waits_for_deliver_after(deps):
    deps.review_repo.due_deliveries.return_value = [due(deliver_after=(NOW + timedelta(hours=1)).isoformat())]
    assert pj.run(deps, now=NOW) == {"delivery:not_yet": 1}
    deps.review_repo.claim_delivery.assert_not_called()


def test_closed_window_is_left_pending(deps):
    deps.review_repo.due_deliveries.return_value = [due()]
    deps.review_repo.reply_window_open.return_value = False
    assert pj.run(deps, now=NOW) == {"delivery:window_closed": 1}
    deps.review_repo.claim_delivery.assert_not_called()
    deps.review_repo.update.assert_not_called()


def test_no_whatsapp_number_is_left_pending(deps):
    deps.review_repo.due_deliveries.return_value = [due()]
    deps.review_repo.get_profile.return_value = {"whatsapp_number": None}
    assert pj.run(deps, now=NOW) == {"delivery:window_closed": 1}


def test_past_deliver_by_becomes_in_app(deps):
    deps.review_repo.due_deliveries.return_value = [due(deliver_by=(NOW - timedelta(minutes=1)).isoformat())]
    assert pj.run(deps, now=NOW) == {"delivery:in_app": 1}
    deps.review_repo.update.assert_called_once_with(4, {"delivery_status": "in_app"})
    deps.get_sender().send_audio.assert_not_called()


def test_lost_claim_sends_nothing(deps):
    deps.review_repo.due_deliveries.return_value = [due()]
    deps.review_repo.claim_delivery.return_value = False
    assert pj.run(deps, now=NOW) == {"delivery:already_claimed": 1}
    deps.get_sender().send_audio.assert_not_called()


def test_send_failure_is_recorded(deps):
    deps.review_repo.due_deliveries.return_value = [due()]
    deps.get_sender().send_audio.side_effect = RuntimeError("meta down")
    assert pj.run(deps, now=NOW) == {"delivery:failed": 1}
    deps.review_repo.update.assert_called_once_with(4, {"delivery_status": "failed", "error": "meta down"})


def test_one_failing_step_does_not_stop_the_others(deps):
    deps.plan_repo.list_unfinished_plans.side_effect = RuntimeError("db")
    deps.review_repo.due_deliveries.return_value = [due()]
    counts = pj.run(deps, now=NOW)
    assert counts["queue_ready_plans:failed"] == 1 and counts["delivery:sent"] == 1


def test_publisher_sends_the_contract_event(monkeypatch):
    producer = MagicMock()
    producer.send_user_conversation_event.return_value = True
    import backend.kafka_producer as kp
    monkeypatch.setattr(kp, "KafkaProducerClient", lambda: producer)
    assert pj.Publisher()(5, "u") is True
    producer.send_user_conversation_event.assert_called_once_with(
        TARGET_PROGRESSION_REVIEW, {"source_plan_id": 5}, key="u")


def test_sweep_with_real_readiness(deps):
    """Real plan_ready_to_progress: a plan whose last workout was completed
    11 hours ago is ready (timeout); one completed 2 hours ago with an open
    question round is not."""
    from backend.plan_review.readiness import plan_ready_to_progress
    deps.plan_ready_to_progress = plan_ready_to_progress
    deps.today = lambda: NOW.date()

    def plan(plan_id, completed_at):
        return {"plan": {"id": plan_id, "user_id": "u"},
                "sessions": [{"id": plan_id * 10, "day_number": 1, "scheduled_date": "2026-12-01",
                              "completed_at": completed_at, "kind": "strength"}]}

    deps.plan_repo.list_unfinished_plans.return_value = [
        plan(5, (NOW - timedelta(hours=11)).isoformat()),
        plan(6, (NOW - timedelta(hours=2)).isoformat()),
    ]
    deps.plan_repo.feedback_rounds.side_effect = lambda ids: (
        {60: [{"status": "open", "expires_at": (NOW + timedelta(hours=20)).isoformat()}]} if 60 in ids else {})
    deps.review_repo.queue.return_value = {"id": 1}
    assert pj.run(deps, now=NOW) == {"queued:queued": 1}
    deps.review_repo.queue.assert_called_once_with("u", 5, "timeout", "shadow")
    deps.publish.assert_called_once_with(5, "u")
