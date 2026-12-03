"""The diet agent's tool loop (diet_agent/runtime/loop.py), with a fake
Supabase, memory, toolset and Anthropic client."""
import copy
import json
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from diet_agent.contracts import MAX_TOOL_STEPS, AgentContext, ToolResult, TurnInput
from diet_agent.runtime import loop
from diet_agent.runtime.loop import TurnDeps, new_message_ids, run_for_user, run_turn

USER = "u1"


# --- fakes -------------------------------------------------------------------

def _same(a, b):
    return a == b or str(a) == str(b)


class FakeQuery:
    def __init__(self, db: "FakeSupabase", table: str):
        self.db, self.table = db, table
        self.op, self.payload = "select", None
        self.filters: List = []
        self.orders: List = []
        self.limit_n = None

    def select(self, *args, **kwargs):
        return self

    def insert(self, payload, **kwargs):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload, **kwargs):
        self.op, self.payload = "update", payload
        return self

    def eq(self, column, value):
        self.filters.append(lambda r: _same(r.get(column), value))
        return self

    def in_(self, column, values):
        self.filters.append(lambda r: any(_same(r.get(column), v) for v in values))
        return self

    def gte(self, column, value):
        self.filters.append(lambda r: r.get(column) is not None and r.get(column) >= value)
        return self

    def gt(self, column, value):
        self.filters.append(lambda r: r.get(column) is not None and r.get(column) > value)
        return self

    def order(self, column, desc=False):
        self.orders.append((column, desc))
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "insert":
            row = {"id": self.db.next_id(), **self.payload}
            rows.append(row)
            self.db.log.append(("insert", self.table, copy.deepcopy(row)))
            return SimpleNamespace(data=[row], count=None)
        matched = [r for r in rows if all(f(r) for f in self.filters)]
        if self.op == "update":
            for r in matched:
                r.update(self.payload)
            self.db.log.append(("update", self.table, copy.deepcopy(self.payload)))
            return SimpleNamespace(data=matched, count=None)
        for column, desc in reversed(self.orders):
            matched.sort(key=lambda r: r.get(column), reverse=desc)
        if self.limit_n is not None:
            matched = matched[: self.limit_n]
        return SimpleNamespace(data=[dict(r) for r in matched], count=None)


class FakeSupabase:
    def __init__(self, tables: Dict[str, List[Dict[str, Any]]] = None, rpc_data: Dict[str, Any] = None):
        self.tables = copy.deepcopy(tables or {})
        self.rpc_data = rpc_data or {}
        self.rpcs: List = []
        self.log: List = []
        self._id = 1000

    def next_id(self):
        self._id += 1
        return self._id

    def table(self, name):
        return FakeQuery(self, name)

    def rpc(self, name, params=None):
        self.rpcs.append((name, params))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.rpc_data.get(name)))


class FakeMemory:
    def __init__(self):
        self.outbound: List = []
        self.compacted: List[str] = []
        self.context_calls: List = []

    def fill_english(self, user_id):
        return 0

    def build_context(self, user_id, new_message_ids, mode, today):
        self.context_calls.append((user_id, list(new_message_ids), mode, today))
        return AgentContext(text="FACTS\nNEW: 2 idli saapten", fact_ids=[], summary_version=None,
                            message_ids=list(new_message_ids))

    def record_outbound(self, user_id, kind, text, agent_run_id=None, shadow=False, meta=None):
        self.outbound.append({"kind": kind, "text": text, "run_id": agent_run_id, "shadow": shadow})
        return 1

    def maybe_compact(self, user_id):
        self.compacted.append(user_id)
        return False


SCHEMAS = [
    {"name": "estimate_dishes", "description": "d", "input_schema": {"type": "object"}},
    {"name": "no_reply", "description": "d", "input_schema": {"type": "object"}},
]


class FakeToolset:
    def __init__(self, ctx, handlers=None):
        self.ctx = ctx
        self.calls: List = []
        self.handlers = handlers or {}

    def schemas(self):
        return SCHEMAS

    def call(self, name, tool_input):
        self.calls.append((name, tool_input))
        if name in self.handlers:
            return self.handlers[name](self.ctx, tool_input)
        if name == "no_reply":
            self.ctx.ended = True
            return ToolResult(content={"ok": True})
        return ToolResult(content={"ok": True, "estimate_id": 7}, shadow=True)


def usage(i=100, o=20):
    return SimpleNamespace(input_tokens=i, output_tokens=o, cache_read_input_tokens=0, cache_creation_input_tokens=0)


def tool_use(name, tool_input=None, block_id="tu1"):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=tool_input or {})


def response(stop, content, i=100, o=20):
    return SimpleNamespace(id="msg", model="claude-sonnet-5-5", stop_reason=stop, stop_details=None,
                           content=content, usage=usage(i, o))


class FakeAnthropic:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: List[Dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append({**kwargs, "messages": copy.deepcopy(kwargs["messages"])})
        if len(self.responses) == 1:
            return self.responses[0]
        return self.responses.pop(0)


PROFILE = {"user_id": USER, "name": "Priya", "whatsapp_number": "919999999999", "timezone": "Asia/Kolkata",
           "diet_enabled": True, "diet_setup": {"goal": "lose"}, "nutrition_targets": None, "gender": "female"}


def make(responses, handlers=None, tables=None):
    db = FakeSupabase({"user_profiles": [PROFILE], **(tables or {})})
    memory = FakeMemory()
    client = FakeAnthropic(responses)
    toolsets: List[FakeToolset] = []

    def factory(ctx):
        toolsets.append(FakeToolset(ctx, handlers))
        return toolsets[-1]

    deps = TurnDeps(supabase=db, memory=memory, plans=object(), diet_repo=object(), weight_repo=object(),
                    whatsapp=object(), anthropic=client, toolset_factory=factory)
    return deps, db, memory, client, toolsets


TURN = TurnInput(user_id=USER, trigger="messages", message_ids=[11, 12], turn_key="m12")
DISPATCHED: Dict[str, Any] = {}


@pytest.fixture(autouse=True)
def _fake_dispatch_and_snapshot(monkeypatch):
    """The dispatcher picks the logger unless a test says otherwise; her day
    snapshot is left out (the fake repos have no data)."""
    DISPATCHED.clear()
    DISPATCHED["agents"] = ["logger"]

    def fake_dispatch(anthropic, system, message, user_id, fallback=None):
        DISPATCHED["message"] = message
        DISPATCHED["fallback"] = fallback
        return list(DISPATCHED["agents"]), "test", {"usage": {"input_tokens": 50, "output_tokens": 5},
                                                    "cost_usd": 0.00001}

    monkeypatch.setattr(loop, "dispatch", fake_dispatch)
    monkeypatch.setattr(loop, "snapshot", lambda ctx: {})


def turn_row(db):
    return db.tables["agent_runs"][0]


def run_row(db, agent="logger"):
    return next(row for row in db.tables["agent_runs"] if row.get("agent") == agent)


# --- the loop ------------------------------------------------------------------

def test_tool_use_then_end_turn(monkeypatch, _no_ai_usage_writes):
    monkeypatch.setenv("DIET_AGENT_MODE", "shadow")
    deps, db, memory, client, toolsets = make([
        response("tool_use", [SimpleNamespace(type="text", text="checking"),
                              tool_use("log_meal", {"estimate_id": 7, "day": "today"})], 1000, 50),
        response("end_turn", [SimpleNamespace(type="text", text="all done")], 1200, 30),
    ])
    result = run_turn(TURN, deps)

    assert result["status"] == "done" and result["error"] is None
    assert len(client.requests) == 2
    first = client.requests[0]
    assert first["model"] == "claude-haiku-5-5" and first["output_config"] == {"effort": "medium"}
    assert "fallbacks" not in first and "betas" not in first      # not offered on Haiku
    assert "NEW: 2 idli saapten" in first["messages"][0]["content"]
    assert first["system"][0]["text"] == loop.PROMPTS["logger"]   # cached by default

    # The assistant content goes back unchanged, then the tool result.
    second = client.requests[1]["messages"]
    assert second[1]["role"] == "assistant" and second[1]["content"][1].name == "log_meal"
    tool_result = second[2]["content"][0]
    assert tool_result["type"] == "tool_result" and tool_result["tool_use_id"] == "tu1"
    assert json.loads(tool_result["content"]) == {"ok": True, "estimate_id": 7}
    assert "is_error" not in tool_result

    row = run_row(db)
    assert row["status"] == "done" and row["mode"] == "shadow" and row["input_message_ids"] == []
    assert row["input_tokens"] == 2200 and row["output_tokens"] == 80
    assert row["cost_usd"] == pytest.approx((2200 * 2.0 + 80 * 10.0) / 1e6)   # priced by the answering model
    # The dispatcher row carries the message ids and is closed after the agents.
    turn = turn_row(db)
    assert turn["agent"] == "dispatcher" and turn["input_message_ids"] == [11, 12] and turn["status"] == "done"
    assert turn["steps"][0]["output"]["agents"] == ["logger"]
    assert [entry[0] for entry in db.log if entry[1] == "agent_runs"][-1] == "update"
    assert db.log[-1][2]["status"] == "done" and "agents" in json.dumps(db.log[-1][2]["steps"])
    assert row["steps"] == [{"tool": "log_meal", "input": {"estimate_id": 7, "day": "today"},
                             "output": {"ok": True, "estimate_id": 7}, "is_error": False, "shadow": True}]
    assert row["final_text"] == "all done" and row["finished_at"]

    ctx = toolsets[0].ctx
    assert ctx.user_id == USER and ctx.run_id == row["id"] and ctx.turn_key == "m12" and ctx.mode == "shadow"
    assert ctx.agent == "logger"
    assert memory.context_calls[0][1] == [11, 12]
    # One action line for the write tool, shadow in shadow mode.
    assert memory.outbound == [{"kind": "action", "text": memory.outbound[0]["text"], "run_id": row["id"],
                                "shadow": True}]
    assert memory.outbound[0]["text"].startswith("log_meal: ")
    # Each call recorded in ai_usage.
    features = [c.args[0]["feature"] for c in _no_ai_usage_writes.call_args_list]
    assert features == ["diet_logger_turn", "diet_logger_turn"]


def test_refusal_fails_the_run():
    deps, db, memory, client, toolsets = make([response("refusal", [])])
    result = run_turn(TURN, deps)
    assert result["status"] == "failed" and "refusal" in result["error"]
    assert run_row(db)["status"] == "failed" and toolsets[0].calls == []
    assert run_row(db)["input_tokens"] == 100 and turn_row(db)["status"] == "failed"


def test_step_limit_fails_the_run():
    deps, db, memory, client, toolsets = make([response("tool_use", [tool_use("estimate_dishes")])])
    result = run_turn(TURN, deps)
    assert len(client.requests) == MAX_TOOL_STEPS
    assert result["status"] == "failed" and result["error"] == "logger: step limit"
    assert run_row(db)["error"] == "step limit" and len(run_row(db)["steps"]) == MAX_TOOL_STEPS


def test_ending_tool_stops_the_loop():
    deps, db, memory, client, toolsets = make([response("tool_use", [tool_use("no_reply")])])
    result = run_turn(TURN, deps)
    assert result["status"] == "done" and len(client.requests) == 1
    assert memory.outbound == []   # no_reply is not a write or send


def test_tool_exception_becomes_error_result():
    def boom(ctx, tool_input):
        raise ValueError("bad id")

    deps, db, memory, client, toolsets = make([
        response("tool_use", [tool_use("log_meal", {"estimate_id": 1})]),
        response("end_turn", [SimpleNamespace(type="text", text="ok")]),
    ], handlers={"log_meal": boom})
    result = run_turn(TURN, deps)
    assert result["status"] == "done"
    tool_result = client.requests[1]["messages"][2]["content"][0]
    assert tool_result["is_error"] is True and "bad id" in tool_result["content"]
    assert run_row(db)["steps"][0]["is_error"] is True
    assert memory.outbound == []   # a failed write isn't recorded as done


def test_max_tokens_does_not_run_a_cut_off_tool():
    deps, db, memory, client, toolsets = make([response("max_tokens", [tool_use("log_meal")])])
    result = run_turn(TURN, deps)
    assert result["status"] == "failed" and result["error"] == "logger: max_tokens" and toolsets[0].calls == []


def test_only_tool_uses_after_a_fallback_block_run():
    content = [tool_use("log_meal", block_id="old"), SimpleNamespace(type="fallback"),
               tool_use("no_reply", block_id="new")]
    deps, db, memory, client, toolsets = make([response("tool_use", content)], handlers={
        "no_reply": lambda ctx, i: ToolResult(content={"ok": True})})   # doesn't end, so a second call follows
    client.responses.append(response("end_turn", []))
    run_turn(TURN, deps)
    assert [c[0] for c in toolsets[0].calls] == ["no_reply"]
    echoed = client.requests[1]["messages"][1]["content"]
    assert [getattr(b, "id", b.type) for b in echoed] == ["fallback", "new"]


def test_exception_marks_run_failed():
    deps, db, memory, client, toolsets = make([])

    def broken(**kwargs):
        raise RuntimeError("network down")

    client.beta.messages.create = broken
    result = run_turn(TURN, deps)
    assert result["status"] == "failed" and "network down" in result["error"]
    assert run_row(db)["status"] == "failed" and turn_row(db)["status"] == "failed"


def test_prompt_cache_marks_the_system_prompt_and_the_conversation(monkeypatch):
    monkeypatch.delenv("DIET_AGENT_PROMPT_CACHE", raising=False)     # on by default
    deps, db, memory, client, toolsets = make([response("tool_use", [tool_use("no_reply")])])
    run_turn(TURN, deps)
    request = client.requests[0]
    assert request["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert request["cache_control"] == {"type": "ephemeral"}          # automatic: the growing tail
    assert "cache_control" not in json.dumps(request["tools"])


def test_prompt_cache_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("DIET_AGENT_PROMPT_CACHE", "0")
    deps, db, memory, client, toolsets = make([response("tool_use", [tool_use("no_reply")])])
    run_turn(TURN, deps)
    request = client.requests[0]
    assert isinstance(request["system"], str) and "cache_control" not in request


def test_planner_runs_after_the_logger_on_sonnet_with_its_own_row():
    DISPATCHED["agents"] = ["logger", "planner"]
    deps, db, memory, client, toolsets = make([response("tool_use", [tool_use("no_reply")])])
    result = run_turn(TURN, deps)
    assert result["status"] == "done" and result["agents"] == ["logger", "planner"]
    assert [request["model"] for request in client.requests] == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    planner = client.requests[1]
    assert planner["fallbacks"] == "default" and planner["system"][0]["text"] == loop.PROMPTS["planner"]
    assert [ts.ctx.agent for ts in toolsets] == ["logger", "planner"]
    # Context rebuilt for each agent (the planner sees what the logger did).
    assert len(memory.context_calls) == 3
    assert [row["agent"] for row in db.tables["agent_runs"]] == ["dispatcher", "logger", "planner"]


def test_the_send_count_is_shared_across_the_agents():
    DISPATCHED["agents"] = ["logger", "planner"]

    def send(ctx, tool_input):
        ctx.sent_count += 1
        ctx.ended = True
        return ToolResult(content={"ok": True})

    deps, db, memory, client, toolsets = make([response("tool_use", [tool_use("send_text", {"text": "x"})])],
                                               handlers={"send_text": send})
    run_turn(TURN, deps)
    assert [ts.ctx.sent_count for ts in toolsets] == [1, 2]


def test_nothing_to_do_runs_no_agent():
    DISPATCHED["agents"] = []
    deps, db, memory, client, toolsets = make([])
    result = run_turn(TURN, deps)
    assert result["status"] == "done" and client.requests == [] and toolsets == []
    assert [row["agent"] for row in db.tables["agent_runs"]] == ["dispatcher"]
    assert turn_row(db)["input_message_ids"] == [11, 12]


def test_live_mode_and_no_action_line_for_sends(monkeypatch):
    monkeypatch.setenv("DIET_AGENT_MODE", "live")
    deps, db, memory, client, toolsets = make([
        response("tool_use", [tool_use("send_text", {"text": "Super ma!"})]),
        response("end_turn", []),
    ])
    run_turn(TURN, deps)
    assert memory.outbound == []   # the send tool records the message itself
    assert run_row(db)["mode"] == "live" and toolsets[0].ctx.mode == "live"


def test_diet_off_is_skipped_without_a_run():
    deps, db, *_ = make([])
    db.tables["user_profiles"][0]["diet_enabled"] = False
    assert run_turn(TURN, deps)["status"] == "skipped"
    assert "agent_runs" not in db.tables


# --- which messages are new ------------------------------------------------------

def _messages():
    return [
        {"id": 1, "user_id": USER, "direction": "in"},
        {"id": 2, "user_id": USER, "direction": "in"},
        {"id": 3, "user_id": USER, "direction": "out"},
        {"id": 4, "user_id": USER, "direction": "in"},
        {"id": 5, "user_id": "other", "direction": "in"},
        {"id": 6, "user_id": USER, "direction": "in"},
    ]


def test_new_messages_after_last_finished_run():
    db = FakeSupabase({"conversation_messages": _messages(), "agent_runs": [
        {"id": 1, "user_id": USER, "status": "done", "input_message_ids": [1, 2]},
        {"id": 2, "user_id": USER, "status": "done", "input_message_ids": []},       # an event turn
        {"id": 3, "user_id": USER, "status": "running", "input_message_ids": [4]},   # not finished
    ]})
    assert new_message_ids(db, USER) == [4, 6]


def test_new_messages_without_runs_are_all_of_hers():
    db = FakeSupabase({"conversation_messages": _messages()})
    assert new_message_ids(db, USER) == [1, 2, 4, 6]


def test_failed_runs_count_as_handled():
    db = FakeSupabase({"conversation_messages": _messages(), "agent_runs": [
        {"id": 1, "user_id": USER, "status": "failed", "input_message_ids": [1, 2, 4]},
    ]})
    assert new_message_ids(db, USER) == [6]


def test_run_for_user_skips_when_nothing_new():
    deps, db, memory, client, toolsets = make([], tables={"conversation_messages": _messages(), "agent_runs": [
        {"id": 1, "user_id": USER, "status": "done", "input_message_ids": [6]},
    ]})
    assert run_for_user(USER, deps) is None
    assert len(db.tables["agent_runs"]) == 1 and client.requests == []


def test_run_for_user_runs_the_new_messages():
    deps, db, memory, client, toolsets = make([response("tool_use", [tool_use("no_reply")])],
                                               tables={"conversation_messages": _messages()})
    result = run_for_user(USER, deps)
    assert result["status"] == "done"
    assert toolsets[0].ctx.turn_key == "m6" and turn_row(db)["input_message_ids"] == [1, 2, 4, 6]


def test_fallback_is_the_planner_right_after_the_8_pm_question():
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    deps, db, *_ = make([response("tool_use", [tool_use("no_reply")])], tables={"conversation_messages": [
        {"id": 1, "user_id": USER, "direction": "out", "kind": "event", "created_at": now}]})
    run_turn(TURN, deps)
    assert DISPATCHED["fallback"] == ["planner"]


def test_fallback_is_the_logger_otherwise():
    deps, db, *_ = make([response("tool_use", [tool_use("no_reply")])], tables={"conversation_messages": [
        {"id": 1, "user_id": USER, "direction": "out", "kind": "event", "created_at": "2026-01-01T20:00:00+00:00"}]})
    run_turn(TURN, deps)
    assert DISPATCHED["fallback"] == ["logger"]
