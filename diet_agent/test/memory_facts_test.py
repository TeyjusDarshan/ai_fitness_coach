from datetime import date, timedelta

from diet_agent.contracts import MAX_ACTIVE_FACTS
from diet_agent.test.memory_fake_test import make_store

TODAY = date(2026, 12, 3)


def _store_with_message():
    db, store = make_store()
    mid = store.record_inbound("u1", "text", "Naan THAYIR saapda maatten, pidikkaadhu!!", "w1", None)
    return db, store, mid


def test_quote_matches_case_and_punctuation_insensitive():
    db, store, mid = _store_with_message()
    out = store.add_fact("u1", "dislike", "Doesn't eat curd", "thayir saapda maatten pidikkaadhu", "agent")
    assert out["ok"] is True
    fact = db.rows("client_facts")[0]
    assert fact["source_message_id"] == mid and fact["quote"] == "thayir saapda maatten pidikkaadhu"


def test_invented_quote_rejected():
    db, store, _ = _store_with_message()
    out = store.add_fact("u1", "dislike", "Doesn't eat fish", "meen saapda maatten", "agent")
    assert out["ok"] is False and "quote" in out["error"]
    assert store.add_fact("u1", "dislike", "x", None, "agent")["ok"] is False
    assert db.rows("client_facts") == []


def test_quote_only_from_her_inbound_messages():
    db, store, _ = _store_with_message()
    store.record_outbound("u1", "text", "Do you eat paneer daily?")
    assert store.add_fact("u1", "preference", "Eats paneer", "paneer daily", "agent")["ok"] is False


def test_coach_needs_no_quote_and_validation():
    _, store, _ = _store_with_message()
    assert store.add_fact("u1", "health", "Diabetic", None, "coach")["ok"] is True
    assert store.add_fact("u1", "mood", "x", None, "coach")["ok"] is False
    assert store.add_fact("u1", "health", "  ", None, "coach")["ok"] is False
    assert store.add_fact("u1", "health", "x" * 301, None, "coach")["ok"] is False


def test_replace_supersedes():
    db, store, _ = _store_with_message()
    old = store.add_fact("u1", "dislike", "Doesn't like curd", "thayir saapda maatten", "agent")["fact_id"]
    new = store.add_fact("u1", "dislike", "Never eats curd", "pidikkaadhu", "agent",
                         replaces_fact_id=old)["fact_id"]
    rows = {r["id"]: r for r in db.rows("client_facts")}
    assert rows[old]["superseded_by"] == new
    assert [f["id"] for f in store.active_facts("u1", TODAY)] == [new]
    # replacing a fact that's no longer active (or not hers) is refused
    assert store.add_fact("u1", "dislike", "x", None, "coach", replaces_fact_id=old)["ok"] is False
    db.rows("client_facts").append({"id": 500, "user_id": "u2", "topic": "other", "fact": "theirs",
                                    "superseded_by": None, "removed_at": None, "expires_on": None})
    assert store.add_fact("u1", "dislike", "x", None, "coach", replaces_fact_id=500)["ok"] is False


def test_expiry():
    db, store, _ = _store_with_message()
    store.add_fact("u1", "event", "Wedding this week", None, "coach", expires_on=date(2099, 12, 6))
    db.rows("client_facts").append({"id": 600, "user_id": "u1", "topic": "event", "fact": "Old trip",
                                    "superseded_by": None, "removed_at": None, "expires_on": "2026-12-02"})
    db.rows("client_facts").append({"id": 601, "user_id": "u1", "topic": "event", "fact": "Today trip",
                                    "superseded_by": None, "removed_at": None, "expires_on": "2026-12-03"})
    active = [f["fact"] for f in store.active_facts("u1", TODAY)]
    assert "Old trip" not in active and "Today trip" in active and "Wedding this week" in active
    ctx = store.build_context("u1", [], "live", TODAY)
    assert "(until 6 Dec)" in ctx.text and "Old trip" not in ctx.text
    assert store.add_fact("u1", "event", "Past", None, "coach",
                          expires_on=date(2000, 1, 1))["ok"] is False


def test_cap_unless_replacing():
    db, store, _ = _store_with_message()
    for i in range(MAX_ACTIVE_FACTS):
        assert store.add_fact("u1", "other", f"fact {i}", None, "coach")["ok"]
    out = store.add_fact("u1", "other", "one too many", None, "coach")
    assert out["ok"] is False and str(MAX_ACTIVE_FACTS) in out["error"]
    first = store.active_facts("u1", TODAY)[0]["id"]
    assert store.add_fact("u1", "other", "replacement", None, "coach", replaces_fact_id=first)["ok"]
    assert len(store.active_facts("u1", TODAY)) == MAX_ACTIVE_FACTS


def test_remove_fact_only_own():
    db, store, _ = _store_with_message()
    fid = store.add_fact("u1", "other", "x", None, "coach")["fact_id"]
    assert store.remove_fact("u2", fid) is False
    assert store.remove_fact("u1", fid) is True
    assert store.active_facts("u1", TODAY) == []
    assert store.remove_fact("u1", fid) is False
