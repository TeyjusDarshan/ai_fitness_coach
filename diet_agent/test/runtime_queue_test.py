"""The debounce queue wrappers (diet_agent/runtime/queue.py)."""
from diet_agent.contracts import DEBOUNCE_MAX_SECONDS, DEBOUNCE_SECONDS, STALE_RUN_SECONDS
from diet_agent.runtime import queue
from diet_agent.test.runtime_loop_test import FakeSupabase


def test_enqueue_calls_agent_enqueue():
    db = FakeSupabase()
    assert queue.enqueue(db, "u1") is True
    assert db.rpcs == [("agent_enqueue", {"p_user_id": "u1", "p_delay_s": DEBOUNCE_SECONDS,
                                          "p_max_s": DEBOUNCE_MAX_SECONDS})]


def test_enqueue_never_raises():
    class Broken:
        def rpc(self, *args):
            raise RuntimeError("down")

    assert queue.enqueue(Broken(), "u1") is False


def test_claim_reads_scalars_and_rows():
    db = FakeSupabase(rpc_data={"agent_claim": ["u1", {"agent_claim": "u2"}]})
    assert queue.claim(db, 3) == ["u1", "u2"]
    assert db.rpcs == [("agent_claim", {"p_limit": 3, "p_stale_s": STALE_RUN_SECONDS})]
    assert queue.claim(FakeSupabase(), 3) == []


def test_finish_calls_agent_finish():
    db = FakeSupabase()
    queue.finish(db, "u1")
    assert db.rpcs == [("agent_finish", {"p_user_id": "u1", "p_delay_s": DEBOUNCE_SECONDS})]
