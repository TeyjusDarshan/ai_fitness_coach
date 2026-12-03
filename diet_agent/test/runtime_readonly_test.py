"""ReadOnlySupabase (diet_agent/runtime/readonly.py): reads pass through,
writes are captured and answered with fake rows that later reads see."""
from types import SimpleNamespace

from diet_agent.runtime.readonly import FAKE_ID_START, ReadOnlySupabase
from diet_agent.test.runtime_loop_test import FakeSupabase


def _real():
    db = FakeSupabase({"agent_estimates": [{"id": 5, "user_id": "u1", "text": "real"}],
                       "conversation_messages": [{"id": 1, "user_id": "u1", "direction": "in"}]},
                      rpc_data={"search_conversation": [{"id": 1}]})
    return db


def test_reads_pass_through():
    proxy = ReadOnlySupabase(_real())
    rows = proxy.table("agent_estimates").select("*").eq("user_id", "u1").execute().data
    assert rows == [{"id": 5, "user_id": "u1", "text": "real"}]


def test_writes_are_captured_not_sent():
    real = _real()
    proxy = ReadOnlySupabase(real)
    row = proxy.table("agent_estimates").insert({"user_id": "u1", "text": "fake"}).execute().data[0]
    assert row["id"] >= FAKE_ID_START and row["text"] == "fake" and row["created_at"]
    updated = proxy.table("agent_runs").update({"status": "done"}).eq("id", 42).execute().data
    assert updated == [{"id": 42, "status": "done"}]
    proxy.table("meal_logs").delete().eq("id", 1).execute()
    proxy.table("meal_plans").upsert({"user_id": "u1", "plan_date": "2026-12-04"},
                                     on_conflict="user_id,plan_date").execute()
    assert [(w["table"], w["op"]) for w in proxy.writes] == [
        ("agent_estimates", "insert"), ("agent_runs", "update"), ("meal_logs", "delete"), ("meal_plans", "upsert")]
    assert real.log == []   # nothing reached the real client


def test_reads_see_fake_rows():
    proxy = ReadOnlySupabase(_real())
    fake = proxy.table("agent_estimates").insert({"user_id": "u1", "text": "fake"}).execute().data[0]
    one = proxy.table("agent_estimates").select("*").eq("id", fake["id"]).maybe_single().execute()
    assert one.data["text"] == "fake"
    proxy.table("agent_estimates").update({"text": "changed"}).eq("id", fake["id"]).execute()
    rows = proxy.table("agent_estimates").select("*").eq("user_id", "u1").order("id", desc=True).limit(1).execute().data
    assert rows[0]["text"] == "changed"
    assert proxy.table("agent_estimates").select("*").eq("id", -1).maybe_single().execute() is None
    newer = proxy.table("conversation_messages").insert({"user_id": "u1", "direction": "in"}).execute().data[0]
    ids = [r["id"] for r in proxy.table("conversation_messages").select("id").eq("user_id", "u1")
           .gt("id", 0).order("id").execute().data]
    assert ids == [1, newer["id"]]


def test_upsert_replaces_a_fake_row():
    proxy = ReadOnlySupabase(_real())
    first = proxy.table("meal_plans").upsert({"user_id": "u1", "plan_date": "d", "kind": "full"},
                                             on_conflict="user_id,plan_date").execute().data[0]
    second = proxy.table("meal_plans").upsert({"user_id": "u1", "plan_date": "d", "kind": "partial"},
                                              on_conflict="user_id,plan_date").execute().data[0]
    assert first["id"] == second["id"] and second["kind"] == "partial"


def test_rpc_reads_pass_and_writes_are_captured():
    real = _real()
    proxy = ReadOnlySupabase(real)
    assert proxy.rpc("search_conversation", {"p_user_id": "u1", "p_query": "idli"}).execute().data == [{"id": 1}]
    assert proxy.rpc("agent_enqueue", {"p_user_id": "u1"}).execute().data is None
    assert [name for name, _ in real.rpcs] == ["search_conversation"]
    assert proxy.writes[0]["table"] == "rpc:agent_enqueue"


def test_storage_uploads_are_captured():
    downloads = []
    real = _real()
    real.storage = SimpleNamespace(from_=lambda bucket: SimpleNamespace(download=lambda p: downloads.append(p) or b"x"))
    proxy = ReadOnlySupabase(real)
    bucket = proxy.storage.from_("meal-plans")
    bucket.upload(path="u1/plan.pdf", file=b"%PDF", file_options={"content-type": "application/pdf"})
    url = bucket.create_signed_url("u1/plan.pdf", 3600)["signedURL"]
    assert url.startswith("https://dry-run.invalid/")
    assert bucket.download("a.ogg") == b"x" and downloads == ["a.ogg"]
    assert [w["op"] for w in proxy.writes] == ["upload", "create_signed_url"]
