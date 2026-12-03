"""Tool schemas and dispatch: names, schema shape, bad input, unknown tools."""
from diet_agent.contracts import TOOL_NAMES
from diet_agent.tools import build_toolset
from diet_agent.tools.testing import make_ctx
from diet_agent.tools.validation import errors

ALLOWED_KEYS = {"type", "properties", "required", "additionalProperties", "items", "enum", "description",
                "minimum", "maximum", "minLength", "maxLength", "pattern", "minItems", "maxItems"}


def _walk(schema, path):
    assert set(schema) <= ALLOWED_KEYS, (path, set(schema) - ALLOWED_KEYS)
    if schema.get("type") == "object":
        assert schema.get("additionalProperties") is False, path
        assert set(schema.get("required", [])) <= set(schema["properties"]), path
        for key, sub in schema["properties"].items():
            assert key != "user_id", path
            _walk(sub, f"{path}.{key}")
    if "items" in schema:
        _walk(schema["items"], f"{path}[]")


def test_schemas_are_exactly_the_tool_names_and_well_formed():
    schemas = build_toolset(make_ctx()).schemas()
    assert [s["name"] for s in schemas] == list(TOOL_NAMES)
    for schema in schemas:
        assert set(schema) == {"name", "description", "input_schema"}
        assert 20 <= len(schema["description"]) <= 500
        assert schema["input_schema"]["type"] == "object"
        _walk(schema["input_schema"], schema["name"])


def test_unknown_tool_is_an_error_not_a_raise():
    result = build_toolset(make_ctx()).call("drop_tables", {})
    assert result.is_error and "Unknown tool" in result.content["error"]


def test_bad_input_is_an_error_not_a_raise():
    toolset = build_toolset(make_ctx())
    for name, tool_input in [
        ("get_day_food", {}),                               # missing
        ("get_day_food", {"date": "last week"}),            # pattern
        ("get_recent_days", {"days": 40}),                  # maximum
        ("get_recent_days", {"days": "3"}),                 # type
        ("log_meal", {"estimate_id": 1, "day": "today", "user_id": "u2"}),   # extra key
        ("send_text", {"body": ""}),                        # minLength
        ("log_skipped_meal", {"meal": "brunch", "day": "today"}),            # enum
        ("get_day_food", None),
    ]:
        result = toolset.call(name, tool_input)
        assert result.is_error, (name, tool_input)
        assert "error" in result.content


def test_old_or_future_dates_are_refused():
    toolset = build_toolset(make_ctx())
    assert toolset.call("get_day_food", {"date": "2026-10-01"}).is_error
    assert toolset.call("get_day_food", {"date": "2026-12-04"}).is_error
    assert not toolset.call("get_day_food", {"date": "2026-11-20"}).is_error


def test_a_crashing_dependency_comes_back_as_an_error():
    ctx = make_ctx()

    class Broken:
        def list_meal_logs(self, *args):
            raise RuntimeError("db down")

    ctx.diet_repo = Broken()
    result = build_toolset(ctx).call("get_day_food", {"date": "today"})
    assert result.is_error and "db down" in result.content["error"]


def test_validator_basics():
    schema = {"type": "object", "properties": {"a": {"type": ["integer", "string"]}}, "required": ["a"],
              "additionalProperties": False}
    assert errors(schema, {"a": 1}) == []
    assert errors(schema, {"a": "x"}) == []
    assert errors(schema, {"a": True})
    assert errors(schema, {"a": 1, "b": 2})


def test_no_reply_ends_the_turn():
    ctx = make_ctx()
    result = build_toolset(ctx).call("no_reply", {"reason": "she said thanks"})
    assert result.content == {"ended": True} and ctx.ended
