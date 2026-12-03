"""The diet agent's tools: build_toolset(ctx) -> Toolset (see contracts.py).

- schemas.py     Anthropic tool definitions (one per contracts.TOOL_NAMES)
- validation.py  input checks against those schemas
- base.py        dates, window check, the idempotency ledger (agent_actions)
- read.py        get_* / search tools
- compute.py     estimate_dishes, evaluate_day
- write.py       log_meal, edit_logged_dish, log_skipped_meal, save_meal_plan,
                 record_weight, remember_fact, flag_for_coach
- reply.py       send_text, send_meal_feedback, send_plan_pdf

Every write and send runs as: validate -> prepare (load what the key needs)
-> look the idempotency key up (a hit returns the stored result with
"duplicate": true) -> checks -> claim the key -> act -> store the result. An
action that raises drops its claim so a retry can try again; a claim with no
stored result (a crash mid-action) is never repeated.
"""
import logging
from typing import Any, Dict, List

from diet_agent.contracts import AGENT_TOOLS, SEND_TOOLS, TOOL_NAMES, WRITE_TOOLS, ToolContext, ToolResult
from diet_agent.tools import base, validation
from diet_agent.tools.base import ToolError, is_shadow, jsonable
from diet_agent.tools.compute import COMPUTE_TOOLS
from diet_agent.tools.read import READ_TOOLS
from diet_agent.tools.reply import SEND_ACTIONS
from diet_agent.tools.schemas import SCHEMAS, SCHEMAS_BY_NAME
from diet_agent.tools.write import WRITE_ACTIONS, ActionTool

logger = logging.getLogger(__name__)

ACTIONS: Dict[str, ActionTool] = {**WRITE_ACTIONS, **SEND_ACTIONS}


def no_reply(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    ctx.ended = True
    return {"ended": True}


PLAIN_TOOLS = {**READ_TOOLS, **COMPUTE_TOOLS, "no_reply": no_reply}

assert set(PLAIN_TOOLS) | set(ACTIONS) == set(TOOL_NAMES) == set(SCHEMAS_BY_NAME)
assert set(ACTIONS) == set(WRITE_TOOLS) | set(SEND_TOOLS)


class DietToolset:
    """The tools of one agent (contracts.AGENT_TOOLS[ctx.agent]), in a fixed
    order, so the request prefix is byte-identical call to call (caching)."""

    def __init__(self, ctx: ToolContext):
        self.ctx = ctx
        allowed = AGENT_TOOLS.get(ctx.agent, TOOL_NAMES)
        self.names = [schema["name"] for schema in SCHEMAS if schema["name"] in allowed]

    def schemas(self) -> List[Dict[str, Any]]:
        return [dict(SCHEMAS_BY_NAME[name]) for name in self.names]

    def call(self, name: str, tool_input: Dict[str, Any]) -> ToolResult:
        try:
            if name not in self.names:
                return ToolResult({"error": f"Unknown tool '{name}'."}, is_error=True)
            tool_input = {} if tool_input is None else tool_input
            problems = validation.errors(SCHEMAS_BY_NAME[name]["input_schema"], tool_input)
            if problems:
                return ToolResult({"error": "Invalid input: " + "; ".join(problems)}, is_error=True)
            if name in ACTIONS:
                content = self._run_action(name, ACTIONS[name], tool_input)
                return ToolResult(jsonable(content), shadow=is_shadow(self.ctx))
            return ToolResult(jsonable(PLAIN_TOOLS[name](self.ctx, tool_input)))
        except ToolError as error:
            return ToolResult({"error": str(error)}, is_error=True)
        except Exception as error:
            logger.exception("Tool %s failed for user_id=%s", name, self.ctx.user_id)
            return ToolResult({"error": f"{name} failed: {type(error).__name__}: {error}"}, is_error=True)

    def _run_action(self, name: str, tool: ActionTool, tool_input: Dict[str, Any]) -> Dict[str, Any]:
        ctx = self.ctx
        discriminator, state = tool.prepare(ctx, tool_input)
        # The agent is part of the key: the logger's and the planner's sends in
        # the same turn are different actions.
        key = f"{ctx.turn_key}:{ctx.agent}:{name}:{discriminator}"
        existing = base.find_action(ctx, key)
        if existing is None:
            if tool.check:
                tool.check(ctx, tool_input, state)
            stored_input = {**tool_input}
            if state.get("date") is not None:
                stored_input["resolved_date"] = state["date"]
            row = base.claim_action(ctx, name, key, stored_input)
            if row is not None:
                try:
                    result = tool.act(ctx, tool_input, state, row["id"])
                except Exception:
                    try:
                        base.release_action(ctx, row["id"])
                    except Exception:
                        logger.exception("Couldn't release agent_actions id=%s", row["id"])
                    raise
                try:
                    base.finish_action(ctx, row["id"], result)
                except Exception:   # it happened; a retry will see an unfinished claim and not repeat it
                    logger.exception("Couldn't store the result of agent_actions id=%s", row["id"])
                return result
            existing = base.find_action(ctx, key)     # another attempt claimed it first
            if existing is None:
                raise ToolError("Couldn't record this action; try again.")
        content = base.replay(existing)
        if tool.on_duplicate:
            tool.on_duplicate(ctx)
        return content


def build_toolset(ctx: ToolContext) -> DietToolset:
    return DietToolset(ctx)


__all__ = ["build_toolset", "DietToolset", "ToolError"]
