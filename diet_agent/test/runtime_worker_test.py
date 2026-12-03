"""The worker (diet_agent/runtime/worker.py): claimed clients get a turn,
compaction and always a finish."""
from types import SimpleNamespace

from diet_agent.runtime import loop, worker
from diet_agent.test.runtime_loop_test import FakeMemory, FakeSupabase


def _deps(claimed):
    return SimpleNamespace(supabase=FakeSupabase(rpc_data={"agent_claim": claimed}), memory=FakeMemory())


def test_claimed_users_run_and_always_finish(monkeypatch):
    ran = []

    def fake_run(user_id, deps):
        ran.append(user_id)
        if user_id == "bad":
            raise RuntimeError("boom")
        return {"status": "done"}

    monkeypatch.setattr(loop, "run_for_user", fake_run)
    deps = _deps(["u1", "bad"])
    w = worker.Worker(deps, max_workers=3)
    assert w.tick() == ["u1", "bad"]
    w.drain()
    w.executor.shutdown()

    assert sorted(ran) == ["bad", "u1"]
    assert sorted(deps.memory.compacted) == ["bad", "u1"]
    finished = sorted(p["p_user_id"] for name, p in deps.supabase.rpcs if name == "agent_finish")
    assert finished == ["bad", "u1"]
    assert deps.supabase.rpcs[0] == ("agent_claim", {"p_limit": 3, "p_stale_s": 600})


def test_finish_even_when_compaction_fails(monkeypatch):
    monkeypatch.setattr(loop, "run_for_user", lambda user_id, deps: None)
    deps = _deps([])

    def broken(user_id):
        raise RuntimeError("compaction down")

    deps.memory.maybe_compact = broken
    worker.process_user("u1", deps)
    assert ("agent_finish", {"p_user_id": "u1", "p_delay_s": 90}) in deps.supabase.rpcs


def test_manual_run_does_not_finish(monkeypatch):
    monkeypatch.setattr(loop, "run_for_user", lambda user_id, deps: None)
    deps = _deps([])
    worker.process_user("u1", deps, hold_claim=False)
    assert deps.supabase.rpcs == []


def test_claims_only_free_threads(monkeypatch):
    deps = _deps([])
    w = worker.Worker(deps, max_workers=3)
    w.running = {"busy": SimpleNamespace(done=lambda: False)}
    w.tick()
    w.running = {}
    w.executor.shutdown()
    assert deps.supabase.rpcs[0][1]["p_limit"] == 2


def test_exits_when_disabled(monkeypatch):
    monkeypatch.delenv("DIET_AGENT_ENABLED", raising=False)
    assert worker.main(["--once"]) == worker.DISABLED_EXIT_CODE
