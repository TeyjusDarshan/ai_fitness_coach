from datetime import date

from diet_agent.contracts import COMPACT_AFTER_CHARS, COMPACT_AFTER_MESSAGES, RECENT_MESSAGES_KEEP
from diet_agent.memory.llm import Compaction, CompactionFact
from diet_agent.test.memory_fake_test import fake_claude, make_store


def _fill(store, n, text="sambar sadam"):
    ids = []
    for i in range(n):
        if i % 2:
            ids.append(store.record_outbound("u1", "text", f"ok {i}"))
        else:
            ids.append(store.record_inbound("u1", "text", f"{text} {i}", f"w{i}", None))
    return ids


def _result():
    return Compaction(summary="- Eats sambar rice at lunch (1 Dec)", facts=[
        CompactionFact(topic="dislike", fact="Doesn't eat curd", quote="THAYIR venaam", expires_on=None),
        CompactionFact(topic="health", fact="Has thyroid", quote="invented words", expires_on=None),
        CompactionFact(topic="event", fact="Wedding on 20 Dec", quote="kalyanam 20th",
                       expires_on="2099-12-20"),
    ])


def test_no_compaction_at_threshold():
    db, store = make_store(fake_claude(_result()))
    _fill(store, COMPACT_AFTER_MESSAGES)
    assert store.maybe_compact("u1") is False
    assert db.rows("conversation_summaries") == []
    store._client.beta.messages.parse.assert_not_called()


def test_compaction_over_threshold_writes_version_and_cutoff():
    db, store = make_store(fake_claude(_result()))
    ids = _fill(store, COMPACT_AFTER_MESSAGES)
    ids.append(store.record_inbound("u1", "text", "thayir venaam, kalyanam 20th", "wx", None))
    assert store.maybe_compact("u1") is True
    summaries = db.rows("conversation_summaries")
    assert len(summaries) == 1
    s = summaries[0]
    assert s["version"] == 1 and s["summary"].startswith("- Eats sambar")
    assert s["covers_until_message_id"] == ids[-RECENT_MESSAGES_KEEP - 1]
    facts = {f["fact"]: f for f in db.rows("client_facts")}
    assert set(facts) == {"Doesn't eat curd", "Wedding on 20 Dec"}
    assert facts["Doesn't eat curd"]["source"] == "compaction"
    assert facts["Wedding on 20 Dec"]["expires_on"] == "2099-12-20"
    kwargs = store._client.beta.messages.parse.call_args.kwargs
    assert kwargs["output_config"] == {"effort": "medium"} and "cache_control" not in str(kwargs)

    # Next compaction starts after the cut-off and bumps the version.
    ctx = store.build_context("u1", [], "live", date(2026, 12, 3))
    assert ctx.summary_version == 1
    assert len(ctx.message_ids) == RECENT_MESSAGES_KEEP
    assert store.maybe_compact("u1") is False
    _fill_more = [store.record_inbound("u1", "text", f"more {i}", f"m{i}", None)
                  for i in range(COMPACT_AFTER_MESSAGES)]
    assert store.maybe_compact("u1") is True
    latest = store.latest_summary("u1")
    assert latest["version"] == 2 and latest["covers_until_message_id"] == _fill_more[-RECENT_MESSAGES_KEEP - 1]
    # the same facts aren't added twice
    assert len([f for f in db.rows("client_facts") if f["fact"] == "Doesn't eat curd"]) == 1


def test_compaction_by_characters_and_shadow_left_out():
    db, store = make_store(fake_claude(Compaction(summary="sum", facts=[])))
    big = "x" * (COMPACT_AFTER_CHARS // 5)
    for i in range(5):
        store.record_inbound("u1", "text", f"{big}{i}", f"w{i}", None)
    store.record_outbound("u1", "text", "SHADOWTEXT", shadow=True)
    store.record_inbound("u1", "text", "tail" + "y" * 10, "wt", None)
    for i in range(RECENT_MESSAGES_KEEP - 1):
        store.record_inbound("u1", "text", f"r{i}", f"r{i}", None)
    assert store.maybe_compact("u1") is True
    sent = store._client.beta.messages.parse.call_args.kwargs["messages"][0]["content"]
    assert "SHADOWTEXT" not in sent


def test_compaction_never_raises():
    db, store = make_store()
    store._client.beta.messages.parse.side_effect = RuntimeError("boom")
    _fill(store, COMPACT_AFTER_MESSAGES + 5)
    assert store.maybe_compact("u1") is False
    assert db.rows("conversation_summaries") == []
