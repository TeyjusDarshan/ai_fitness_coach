"""Tests for backend/plan_review/repository.py with a mocked Supabase client:
the query builder is a chain mock, so each test checks the filters used."""
from datetime import datetime, timezone
from unittest.mock import MagicMock

from backend.plan_review.repository import PlanReviewRepository


def make(data):
    """(repo, chain): every builder method returns the chain; execute() gives `data`."""
    chain = MagicMock()
    for name in ("select", "insert", "upsert", "update", "eq", "in_", "lt", "is_", "order", "limit"):
        getattr(chain, name).return_value = chain
    chain.execute.return_value.data = data
    client = MagicMock()
    client.table.return_value = chain
    return PlanReviewRepository(client), chain, client


def test_queue_inserts_and_ignores_duplicates():
    repo, chain, client = make([{"id": 1}])
    assert repo.queue("u", 5, "timeout", "shadow") == {"id": 1}
    client.table.assert_called_with("plan_reviews")
    values = chain.upsert.call_args.args[0]
    assert values == {"user_id": "u", "source_plan_id": 5, "trigger": "timeout", "mode": "shadow", "status": "queued"}
    assert chain.upsert.call_args.kwargs == {"on_conflict": "source_plan_id", "ignore_duplicates": True}
    repo, _, _ = make([])  # conflict: nothing returned
    assert repo.queue("u", 5, "timeout", "shadow") is None


def test_get_and_get_by_source():
    repo, chain, _ = make([{"id": 3}])
    assert repo.get(3) == {"id": 3}
    chain.eq.assert_called_with("id", 3)
    assert repo.get_by_source(9) == {"id": 3}
    chain.eq.assert_called_with("source_plan_id", 9)
    assert make([])[0].get(1) is None


def test_update_stamps_updated_at():
    repo, chain, _ = make([])
    repo.update(4, {"status": "ready"})
    fields = chain.update.call_args.args[0]
    assert fields["status"] == "ready" and "updated_at" in fields
    chain.eq.assert_called_with("id", 4)


def test_claim_delivery_is_conditional():
    repo, chain, _ = make([{"id": 4}])
    assert repo.claim_delivery(4) is True
    assert chain.update.call_args.args[0]["delivery_status"] == "sending"
    chain.eq.assert_any_call("delivery_status", "pending")
    assert make([])[0].claim_delivery(4) is False


def test_stale_filters_status_and_age():
    repo, chain, _ = make([{"id": 1}])
    before = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert repo.stale(before) == [{"id": 1}]
    chain.in_.assert_called_with("status", ["queued", "processing"])
    chain.lt.assert_called_with("updated_at", before.isoformat())


def test_due_deliveries_and_latest_for_plan():
    repo, chain, _ = make([{"id": 1}])
    repo.due_deliveries()
    chain.eq.assert_any_call("status", "ready")
    chain.eq.assert_any_call("mode", "live")
    chain.eq.assert_any_call("delivery_status", "pending")
    assert repo.latest_for_plan(8) == {"id": 1}
    chain.eq.assert_any_call("new_plan_id", 8)
    assert make([])[0].latest_for_plan(8) is None


def test_list_for_user_newest_first():
    repo, chain, _ = make([{"id": 2}, {"id": 1}])
    assert repo.list_for_user("u", limit=2) == [{"id": 2}, {"id": 1}]
    chain.order.assert_called_with("created_at", desc=True)
    chain.limit.assert_called_with(2)


def test_mark_seen_only_when_null_then_returns_row():
    repo, chain, _ = make([{"id": 6, "seen_at": "x"}])
    assert repo.mark_seen(6)["seen_at"] == "x"
    chain.is_.assert_called_with("seen_at", "null")


def test_reviewed_source_plan_ids():
    repo, chain, _ = make([{"source_plan_id": 2}])
    assert repo.reviewed_source_plan_ids([2, 3]) == {2}
    assert make([])[0].reviewed_source_plan_ids([]) == set()


def test_painful_joints_merges_profile_pain_and_comments():
    client = MagicMock()
    answers = {
        "user_joint_pain": [{"joints": {"name": "knee"}}],
        "sessions": [{"id": 1}],
        "workout_comments": [{"joints": {"name": "shoulder"}}, {"joints": {"name": "knee"}}, {"joints": None}],
    }

    def table(name):
        chain = MagicMock()
        for method in ("select", "eq", "in_"):
            getattr(chain, method).return_value = chain
        chain.execute.return_value.data = answers[name]
        return chain

    client.table.side_effect = table
    assert PlanReviewRepository(client).painful_joints("u", 5) == ["knee", "shoulder"]


def test_reply_window_open():
    assert make([{"window_open": True}])[0].reply_window_open("91") is True
    assert make([{"window_open": False}])[0].reply_window_open("91") is False
    assert make([])[0].reply_window_open("91") is False
    assert make([])[0].reply_window_open(None) is False
