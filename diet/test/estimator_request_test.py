"""The request diet.agent.estimate_meal sends: model, planned mode and the
cached ingredient list."""
import json
from types import SimpleNamespace

import pytest

from diet import agent


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def parse(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(model=kwargs["model"], stop_reason="end_turn", stop_details=None,
                               parsed_output=SimpleNamespace(dishes=[], skipped_meals=[]),
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0,
                                                     cache_creation_input_tokens=0))

    monkeypatch.setattr(agent, "client", SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse))))
    return seen


def test_default_is_sonnet_with_fallback_and_no_cache(calls):
    agent.estimate_meal("rendu idli", ["Urad dal", "Raw white rice"])
    request = calls[0]
    assert request["model"] == "claude-sonnet-5-5" and request["fallbacks"] == "default"
    names, said = request["messages"][0]["content"]
    assert "cache_control" not in names and "cache_control" not in said
    assert json.loads(names["text"]) == {"ingredients": ["Raw white rice", "Urad dal"]}
    assert json.loads(said["text"]) == {"transcript": "rendu idli"}


def test_haiku_has_no_fallback_and_planned_food_is_marked(calls):
    agent.estimate_meal("naalaikku idli", ["Urad dal"], model="claude-haiku-5-5", what="planned")
    request = calls[0]
    assert request["model"] == "claude-haiku-5-5" and "fallbacks" not in request and "betas" not in request
    assert json.loads(request["messages"][0]["content"][1]["text"]) == {"transcript": "naalaikku idli",
                                                                         "what": "planned"}


def test_cache_marks_the_ingredient_list_only(calls):
    agent.estimate_meal("rendu idli", ["Urad dal"], cache=True)
    names, said = calls[0]["messages"][0]["content"]
    assert names["cache_control"] == {"type": "ephemeral"} and "cache_control" not in said


def test_effort_is_sent_only_when_given(calls):
    agent.estimate_meal("idli", ["Urad dal"], model="claude-haiku-5-5", effort="high")
    agent.estimate_meal("idli", ["Urad dal"])
    assert calls[0]["output_config"] == {"effort": "high"} and "output_config" not in calls[1]
