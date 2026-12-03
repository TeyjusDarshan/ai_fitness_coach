"""The dispatcher (diet_agent/runtime/dispatch.py) with a fake client."""
from types import SimpleNamespace

from diet_agent.runtime.dispatch import Dispatch, dispatch


def _client(parsed=None, error=None, stop="end_turn"):
    calls = []

    def parse(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return SimpleNamespace(model="claude-haiku-5-5", stop_reason=stop, parsed_output=parsed,
                               usage=SimpleNamespace(input_tokens=900, output_tokens=30, cache_read_input_tokens=0,
                                                     cache_creation_input_tokens=0))

    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse))), calls


def test_agents_come_back_in_order_once_each(_no_ai_usage_writes):
    client, calls = _client(Dispatch(agents=["planner", "logger", "planner"], reason="both"))
    agents, reason, call = dispatch(client, "SYS", "msgs", "u1")
    assert agents == ["logger", "planner"] and reason == "both" and "error" not in call
    assert calls[0]["model"] == "claude-haiku-5-5" and calls[0]["output_config"] == {"effort": "low"}
    assert "fallbacks" not in calls[0]
    assert call["usage"]["input_tokens"] == 900 and call["cost_usd"] > 0
    assert _no_ai_usage_writes.call_args.args[0]["feature"] == "diet_agent_dispatch"


def test_nothing_to_do():
    client, _ = _client(Dispatch(agents=[], reason="just thanks"))
    assert dispatch(client, "SYS", "msgs", "u1")[0] == []


def test_failure_falls_back_to_the_logger():
    client, _ = _client(error=RuntimeError("overloaded"))
    agents, _, call = dispatch(client, "SYS", "msgs", "u1")
    assert agents == ["logger"] and "overloaded" in call["error"]


def test_no_structured_output_falls_back_to_the_logger():
    client, _ = _client(parsed=None, stop="refusal")
    assert dispatch(client, "SYS", "msgs", "u1")[0] == ["logger"]


def test_failure_uses_the_given_fallback():
    client, _ = _client(error=RuntimeError("overloaded"))
    assert dispatch(client, "SYS", "msgs", "u1", ["planner"])[0] == ["planner"]
