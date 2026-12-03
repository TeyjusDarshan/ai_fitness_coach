"""The coach's diet agent endpoints (backend/controllers/
admin_diet_agent_controller.py), over an in-memory fake supabase client."""
import pytest

from diet_agent.test.plans_service_test import FakeSupabase

ADMIN = {"X-Admin-Key": "test-admin-key"}


def _tables():
    return {
        "user_profiles": [{"user_id": "u1", "name": "Priya"}],
        "client_facts": [
            {"id": 1, "user_id": "u1", "topic": "dislike", "fact": "No brinjal", "quote": "brinjal pidikathu",
             "source": "agent", "created_at": "2026-12-01T10:00:00+00:00"},
            {"id": 2, "user_id": "u1", "topic": "health", "fact": "Old fact", "source": "agent",
             "removed_at": "2026-12-02T10:00:00+00:00", "created_at": "2026-12-01T09:00:00+00:00"},
            {"id": 3, "user_id": "u1", "topic": "routine", "fact": "Ancient", "source": "agent",
             "superseded_by": 1, "created_at": "2025-01-01T09:00:00+00:00"},
            {"id": 4, "user_id": "u2", "topic": "other", "fact": "Not hers", "source": "agent",
             "created_at": "2026-12-01T09:00:00+00:00"},
        ],
        "conversation_summaries": [{"id": 1, "user_id": "u1", "version": 1, "summary": "S"}],
        "coach_flags": [{"id": 5, "user_id": "u1", "reason": "knee pain", "status": "open", "shadow": True}],
        "agent_runs": [{"id": 6, "user_id": "u1", "status": "done", "trigger": "messages", "mode": "shadow",
                        "cost_usd": "0.012", "input_tokens": 900, "output_tokens": 100,
                        "steps": [{"tool": "no_reply", "input": {}, "output": {}}], "final_text": "ok"}],
        "meal_plans": [{"id": 7, "user_id": "u1", "plan_date": "2026-12-04", "kind": "full", "status": "draft",
                        "shadow": True, "items": [], "checks": [], "pdf_path": "u1/2026-12-04-shadow.pdf"},
                       {"id": 8, "user_id": "u1", "plan_date": "2026-12-05", "kind": "full", "status": "draft",
                        "shadow": True, "items": [], "checks": [], "pdf_path": None}],
        "meal_plan_questions": [{"id": 9, "user_id": "u1", "plan_date": "2026-12-04", "status": "shadow"}],
        "conversation_messages": [{"id": 20, "user_id": "u1", "direction": "in", "text": "hi"},
                                  {"id": 21, "user_id": "u1", "direction": "out", "text": "hello", "shadow": True}],
    }


@pytest.fixture
def ctl(app_module, monkeypatch):
    import backend.controllers.admin_diet_agent_controller as controller

    db = FakeSupabase(_tables())
    monkeypatch.setattr(controller, "_db", lambda: db)
    monkeypatch.setenv("ADMIN_API_KEY", "test-admin-key")
    return app_module.app.test_client(), db


def test_endpoints_require_the_admin_key(ctl):
    client, _ = ctl
    assert client.get("/api/admin/users/u1/diet-agent").status_code == 401
    assert client.post("/api/admin/users/u1/client-facts", json={}).status_code == 401
    assert client.delete("/api/admin/client-facts/1").status_code == 401
    assert client.post("/api/admin/coach-flags/5/resolve").status_code == 401
    assert client.get("/api/admin/meal-plans/7/pdf").status_code == 401


def test_get_view(ctl, monkeypatch):
    client, _ = ctl
    monkeypatch.delenv("DIET_AGENT_MODE", raising=False)
    body = client.get("/api/admin/users/u1/diet-agent", headers=ADMIN).get_json()
    assert body["mode"] == "shadow" and body["usd_inr_rate"] > 0
    facts = {f["id"]: f["status"] for f in body["facts"]}
    assert facts == {1: "active", 2: "removed"}          # old superseded one and u2's left out
    assert body["summary"]["summary"] == "S"
    assert body["flags"][0]["reason"] == "knee pain"
    run = body["runs"][0]
    assert run["cost_usd"] == pytest.approx(0.012) and run["tokens"]["input"] == 900 and run["steps"][0]["tool"]
    assert [p["id"] for p in body["plans"]] == [7, 8]
    assert body["questions"][0]["status"] == "shadow"
    assert [m["id"] for m in body["messages"]] == [21, 20]   # fake doesn't order; reversed for display


def test_mode_comes_from_the_workers_latest_run(ctl, monkeypatch):
    # The worker runs on the VM; this server's env may say otherwise.
    client, db = ctl
    monkeypatch.setenv("DIET_AGENT_MODE", "live")
    assert db.tables["agent_runs"][0]["mode"] == "shadow"
    assert client.get("/api/admin/users/u1/diet-agent", headers=ADMIN).get_json()["mode"] == "shadow"


def test_mode_falls_back_to_env_with_no_runs(ctl, monkeypatch):
    client, db = ctl
    db.tables["agent_runs"] = []
    monkeypatch.setenv("DIET_AGENT_MODE", "live")
    assert client.get("/api/admin/users/u1/diet-agent", headers=ADMIN).get_json()["mode"] == "live"


def test_add_fact(ctl):
    client, db = ctl
    response = client.post("/api/admin/users/u1/client-facts", headers=ADMIN,
                           json={"topic": "event", "fact": "  Wedding on Sunday  ", "expires_on": "2026-12-07"})
    assert response.status_code == 201
    row = db.tables["client_facts"][-1]
    assert row["source"] == "coach" and row["fact"] == "Wedding on Sunday" and row["expires_on"] == "2026-12-07"
    assert response.get_json()["fact"]["status"] == "active"


@pytest.mark.parametrize("body", [
    {"topic": "gossip", "fact": "x"},
    {"topic": "health", "fact": "   "},
    {"topic": "health", "fact": "x" * 501},
    {"topic": "health", "fact": "x", "expires_on": "next week"},
])
def test_add_fact_validation(ctl, body):
    client, db = ctl
    assert client.post("/api/admin/users/u1/client-facts", headers=ADMIN, json=body).status_code == 400
    assert len(db.tables["client_facts"]) == 4


def test_add_fact_unknown_client(ctl):
    client, _ = ctl
    response = client.post("/api/admin/users/nobody/client-facts", headers=ADMIN, json={"topic": "health", "fact": "x"})
    assert response.status_code == 404


def test_remove_fact(ctl):
    client, db = ctl
    assert client.delete("/api/admin/client-facts/1", headers=ADMIN).status_code == 200
    assert db.tables["client_facts"][0]["removed_at"]
    assert client.delete("/api/admin/client-facts/999", headers=ADMIN).status_code == 404


def test_resolve_flag(ctl):
    client, db = ctl
    body = client.post("/api/admin/coach-flags/5/resolve", headers=ADMIN).get_json()
    assert body["status"] == "resolved" and db.tables["coach_flags"][0]["resolved_at"]
    assert client.post("/api/admin/coach-flags/999/resolve", headers=ADMIN).status_code == 404


def test_plan_pdf(ctl):
    client, db = ctl
    body = client.get("/api/admin/meal-plans/7/pdf", headers=ADMIN).get_json()
    assert body["url"] == "https://signed/link"
    db.bucket.create_signed_url.assert_called_once_with("u1/2026-12-04-shadow.pdf", 600)
    assert client.get("/api/admin/meal-plans/8/pdf", headers=ADMIN).status_code == 404
    assert client.get("/api/admin/meal-plans/999/pdf", headers=ADMIN).status_code == 404
