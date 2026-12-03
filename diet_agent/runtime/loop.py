"""One turn: a Haiku dispatcher picks the agents, then the meal logger
(Haiku) and/or the meal planner (Sonnet) each run a manual tool loop.

run_turn(turn, deps) loads her profile, opens the dispatcher's agent_runs
row, builds her context (diet_agent/memory) and asks the dispatcher; each
chosen agent then gets its own agent_runs row, its own tools
(diet_agent/tools, contracts.AGENT_TOOLS) and calls Claude up to
MAX_TOOL_STEPS times, feeding every tool_use back as a tool_result. It
never raises: any failure ends the run as `failed` with the error.

Everything external comes in through TurnDeps, so tests and the dry run
swap in fakes (and the dry run a read-only Supabase)."""
import copy
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from ai_usage import record_claude
from ai_usage.prices import claude_cost_usd
from diet_agent.contracts import (
    AGENT_MODELS, DISPATCH_MODEL, DISPATCHER, FEATURE_AGENT, LOGGER, MAX_TOOL_STEPS, PLANNER, SHADOW,
    WRITE_TOOLS, ToolContext, ToolResult, TurnInput, agent_mode, prompt_cache_on,
)
from diet_agent.runtime.dispatch import dispatch
from diet_agent.runtime.profile import load_profile, local_now, local_today
from diet_agent.runtime.prompts import DISPATCH_PROMPT, PROMPTS, dispatch_message, first_message

logger = logging.getLogger(__name__)

QUESTION_REPLY_ROUTE = "question_reply"

MAX_TOKENS = 4000
EFFORT = {LOGGER: "medium", PLANNER: "medium"}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# How many of her latest finished runs to look at for the last message handled
# (an event turn carries no message ids).
# (A turn writes up to three rows: dispatcher, logger, planner; only the
# dispatcher's carries message ids.)
CUTOFF_RUNS = 30
ACTION_SUMMARY_CHARS = 160


@dataclass
class TurnDeps:
    supabase: Any
    memory: Any                                   # contracts.MemoryStore
    plans: Any                                    # contracts.PlanService
    diet_repo: Any
    weight_repo: Any
    whatsapp: Any
    anthropic: Any                                # anthropic.Anthropic
    toolset_factory: Callable[[ToolContext], Any]  # tools.build_toolset


def default_deps(supabase: Any = None) -> TurnDeps:
    """The real thing. The other parts are imported here, not at module load."""
    import anthropic
    from supabase import create_client

    from diet.repository import DietRepository
    from diet.weight.repository import WeightRepository
    from diet_agent.memory import SupabaseMemoryStore
    from diet_agent.plans import SupabasePlanService
    from diet_agent.tools import build_toolset
    from whatsapp_client import WhatsAppClient

    supabase = supabase or create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    return TurnDeps(
        supabase=supabase, memory=SupabaseMemoryStore(supabase), plans=SupabasePlanService(supabase),
        diet_repo=DietRepository(supabase), weight_repo=WeightRepository(supabase), whatsapp=WhatsAppClient(),
        anthropic=anthropic.Anthropic(), toolset_factory=build_toolset,
    )


# --- shadow: what the live router already did ------------------------------

def router_meal_logs(supabase: Any, message_ids: List[int]) -> List[int]:
    """Meal logs the live router made from these conversation messages
    (conversation_messages.inbound_message_id -> inbound_messages.meal_log_id).
    Best-effort: [] on any failure."""
    if not message_ids:
        return []
    try:
        rows = (supabase.table("conversation_messages").select("inbound_message_id")
                .in_("id", message_ids).execute().data) or []
        inbound_ids = [row["inbound_message_id"] for row in rows if row.get("inbound_message_id")]
        if not inbound_ids:
            return []
        rows = (supabase.table("inbound_messages").select("meal_log_id")
                .in_("id", inbound_ids).execute().data) or []
        return [row["meal_log_id"] for row in rows if row.get("meal_log_id")]
    except Exception:
        logger.exception("Could not look up the router's meal logs for messages %s", message_ids)
        return []


PLAN_QUESTION_HOURS = 4


def plan_question_recent(supabase: Any, user_id: str) -> bool:
    """Whether the 8 pm question (an `event` in her conversation) went out in
    the last PLAN_QUESTION_HOURS. Best-effort: False on failure."""
    since = (datetime.now(timezone.utc) - timedelta(hours=PLAN_QUESTION_HOURS)).isoformat()
    try:
        rows = (supabase.table("conversation_messages").select("id").eq("user_id", user_id)
                .eq("kind", "event").gte("created_at", since).limit(1).execute().data) or []
    except Exception:
        logger.exception("Could not check for a recent plan question for user_id=%s", user_id)
        return False
    return bool(rows)


# --- which messages are new -------------------------------------------------

def last_handled_message_id(supabase: Any, user_id: str) -> Optional[int]:
    """The highest message id her latest finished (done / failed) runs took in."""
    rows = (
        supabase.table("agent_runs").select("id, input_message_ids").eq("user_id", user_id)
        .in_("status", ["done", "failed"]).order("id", desc=True).limit(CUTOFF_RUNS).execute().data
    ) or []
    ids = [int(i) for row in rows for i in (row.get("input_message_ids") or [])]
    return max(ids) if ids else None


def _question_reply_inbound_ids(supabase: Any, inbound_ids: List[int]) -> set:
    """Which of these inbound_messages the router sent to the workout reply
    flow. Best-effort: an empty set on failure."""
    if not inbound_ids:
        return set()
    try:
        rows = (supabase.table("inbound_messages").select("id, route").in_("id", inbound_ids)
                .execute().data) or []
    except Exception:
        logger.exception("Could not read the routes of inbound messages %s", inbound_ids)
        return set()
    return {row["id"] for row in rows if row.get("route") == QUESTION_REPLY_ROUTE}


def new_message_ids(supabase: Any, user_id: str) -> List[int]:
    """Her inbound conversation_messages after the last one a run handled,
    minus answers to workout questions (the workout flow handles those; they
    still show in the conversation history)."""
    query = (
        supabase.table("conversation_messages").select("id, inbound_message_id").eq("user_id", user_id)
        .eq("direction", "in")
    )
    cutoff = last_handled_message_id(supabase, user_id)
    if cutoff is not None:
        query = query.gt("id", cutoff)
    rows = query.order("id").execute().data or []
    workout = _question_reply_inbound_ids(
        supabase, [row["inbound_message_id"] for row in rows if row.get("inbound_message_id")])
    return [int(row["id"]) for row in rows if row.get("inbound_message_id") not in workout or
            row.get("inbound_message_id") is None]


def turn_for(supabase: Any, user_id: str) -> Optional[TurnInput]:
    """Her next turn, or None when there's nothing new."""
    ids = new_message_ids(supabase, user_id)
    if not ids:
        return None
    return TurnInput(user_id=user_id, trigger="messages", message_ids=ids, turn_key=f"m{max(ids)}")


def run_for_user(user_id: str, deps: TurnDeps) -> Optional[Dict[str, Any]]:
    """The worker's entry: run her turn if she has new messages."""
    turn = turn_for(deps.supabase, user_id)
    if turn is None:
        logger.info("Diet agent: no new messages for user_id=%s", user_id)
        return None
    return run_turn(turn, deps)


# --- the turn ----------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _block_type(block: Any) -> Optional[str]:
    return block.get("type") if isinstance(block, dict) else getattr(block, "type", None)


def _attr(block: Any, name: str) -> Any:
    return block.get(name) if isinstance(block, dict) else getattr(block, name, None)


def _tool_uses(content: List[Any]) -> List[Any]:
    """tool_use blocks to run: only those after the last `fallback` block (a
    server-side fallback marks where the fallback model took over)."""
    start = 0
    for index, block in enumerate(content):
        if _block_type(block) == "fallback":
            start = index + 1
    return [block for block in content[start:] if _block_type(block) == "tool_use"]


def _echo(content: List[Any]) -> List[Any]:
    """The assistant turn as sent back: unchanged, except that before the
    last `fallback` block, thinking and tool_use blocks are dropped (the
    declined model's; their tools are not run)."""
    last = max((i for i, block in enumerate(content) if _block_type(block) == "fallback"), default=-1)
    dropped = ("thinking", "redacted_thinking", "tool_use")
    return [block for i, block in enumerate(content) if i >= last or _block_type(block) not in dropped]


def _text(content: List[Any]) -> str:
    return "\n".join(_attr(block, "text") or "" for block in content if _block_type(block) == "text").strip()


def _usage(response: Any) -> Dict[str, int]:
    usage = getattr(response, "usage", None)

    def get(name: str) -> int:
        value = getattr(usage, name, None)
        return value if isinstance(value, int) else 0

    return {
        "input_tokens": get("input_tokens"), "output_tokens": get("output_tokens"),
        "cache_read_tokens": get("cache_read_input_tokens"),
        "cache_creation_tokens": get("cache_creation_input_tokens"),
    }


def _request(system: str, tools: List[Dict[str, Any]], cache: bool) -> Dict[str, Any]:
    """The fixed part of every call. With caching: a breakpoint on the system
    prompt (tools render before it, so both are cached; the same for every
    client) and automatic caching of the growing conversation, so each call
    of the tool loop re-reads the turn so far from the cache."""
    if not cache:
        return {"system": system, "tools": tools}
    return {"system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "tools": tools, "cache_control": {"type": "ephemeral"}}


def _call_tool(toolset: Any, name: str, tool_input: Dict[str, Any]) -> ToolResult:
    try:
        return toolset.call(name, tool_input)
    except Exception as exc:  # the contract says it never raises; guard anyway
        logger.exception("Diet agent tool %s raised", name)
        return ToolResult(content={"error": f"{type(exc).__name__}: {exc}"}, is_error=True)


def _action_line(name: str, tool_input: Dict[str, Any], result: ToolResult) -> str:
    """One short line for the conversation, so later turns see what was done."""
    if name == "send_text":
        summary = str(tool_input.get("text", ""))
    else:
        summary = json.dumps(tool_input, ensure_ascii=False, default=str)
        ids = {k: v for k, v in (result.content or {}).items() if k.endswith("_id") or k == "ok"}
        if ids:
            summary += " -> " + json.dumps(ids, ensure_ascii=False, default=str)
    if len(summary) > ACTION_SUMMARY_CHARS:
        summary = summary[:ACTION_SUMMARY_CHARS - 1] + "…"
    return f"{name}: {summary}"




def _skipped(reason: str) -> Dict[str, Any]:
    return {"run_id": None, "status": "skipped", "error": reason, "final_text": None, "steps": [],
            "usage": {}, "cost_usd": 0.0, "context_text": None, "agents": [], "runs": []}


def _zero_usage() -> Dict[str, int]:
    return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_creation_tokens": 0}


def snapshot(ctx: ToolContext) -> Dict[str, Any]:
    """Her day for the first message, from the read tools (so the agent
    needn't call them): profile and targets, today's food, and for the
    planner tomorrow's plan. Best-effort: a part that fails is left out."""
    from diet_agent.tools import read

    parts = [("client", lambda: read.get_client_context(ctx, {})),
             ("today_food", lambda: read.get_day_food(ctx, {"date": "today"}))]
    if ctx.agent == PLANNER:
        def plan() -> Dict[str, Any]:
            found = read.get_meal_plan(ctx, {"date": "tomorrow"})
            plan_row = found.get("plan")
            if not plan_row:
                return {"date": found["date"], "status": "none yet"}
            return {"date": found["date"], "status": plan_row.get("status"), "kind": plan_row.get("kind")}
        parts.append(("tomorrow_plan", plan))
    out: Dict[str, Any] = {}
    for key, build in parts:
        try:
            out[key] = build()
        except Exception:
            logger.exception("Diet agent: could not build %s for user_id=%s", key, ctx.user_id)
    return out


def _open_run(deps: TurnDeps, turn: TurnInput, mode: str, agent: str, model: str,
              message_ids: List[int]) -> int:
    return deps.supabase.table("agent_runs").insert({
        "user_id": turn.user_id, "trigger": turn.trigger, "mode": mode, "model": model, "agent": agent,
        "status": "running", "input_message_ids": message_ids,
    }).execute().data[0]["id"]


def _close_run(deps: TurnDeps, run_id: int, fields: Dict[str, Any]) -> None:
    try:
        deps.supabase.table("agent_runs").update({**fields, "finished_at": _now_iso()}).eq("id", run_id).execute()
    except Exception:
        logger.exception("Diet agent: failed to close agent_runs id=%s", run_id)


def _run_agent(agent: str, turn: TurnInput, deps: TurnDeps, profile: Any, mode: str, today: Any,
               hidden: List[int], sent_before: int) -> Dict[str, Any]:
    """One agent's tool loop, in its own agent_runs row (without message ids:
    the turn's dispatcher row carries them, closed after every agent). Never
    raises."""
    user_id = turn.user_id
    model = AGENT_MODELS[agent]
    feature = FEATURE_AGENT[agent]
    run_id: Optional[int] = None
    steps: List[Dict[str, Any]] = []
    usage = _zero_usage()
    cost = 0.0
    final_text: Optional[str] = None
    context_text: Optional[str] = None
    sent = sent_before
    status, error = "failed", None
    try:
        run_id = _open_run(deps, turn, mode, agent, model, [])
        # Rebuilt per agent: the planner sees what the logger just did.
        context = deps.memory.build_context(user_id, list(turn.message_ids), mode, today)
        ctx = ToolContext(
            user_id=user_id, profile=profile, mode=mode, run_id=run_id,
            # Per agent, so the two agents' keys never collide.
            turn_key=turn.turn_key, today=today, agent=agent, sent_count=sent_before,
            memory=deps.memory, plans=deps.plans, supabase=deps.supabase, diet_repo=deps.diet_repo,
            weight_repo=deps.weight_repo, whatsapp=deps.whatsapp, hidden_meal_log_ids=hidden,
        )
        first = first_message(context.text, profile, local_now(profile), snapshot(ctx), agent)
        context_text = first
        toolset = deps.toolset_factory(ctx)
        fixed = _request(PROMPTS[agent], toolset.schemas(), prompt_cache_on())
        # Server-side fallback isn't offered on Haiku.
        fallback = {} if model.startswith("claude-haiku") else {"betas": [FALLBACK_BETA], "fallbacks": "default"}
        messages: List[Dict[str, Any]] = [{"role": "user", "content": first}]

        error = "step limit"
        for _ in range(MAX_TOOL_STEPS):
            response = deps.anthropic.beta.messages.create(
                model=model, max_tokens=MAX_TOKENS, messages=messages, output_config={"effort": EFFORT[agent]},
                **fallback, **fixed,
            )
            # Billed even when it refuses, so recorded first.
            record_claude(response, feature, user_id)
            call_usage = _usage(response)
            for key, value in call_usage.items():
                usage[key] += value
            cost += claude_cost_usd(getattr(response, "model", None) or model, **call_usage) or 0.0

            stop = getattr(response, "stop_reason", None)
            if stop == "refusal":
                details = getattr(response, "stop_details", None)
                error = f"refusal (category: {getattr(details, 'category', None)})"
                break
            content = list(response.content or [])
            final_text = _text(content) or final_text
            if stop in ("max_tokens", "model_context_window_exceeded"):
                error = stop  # a tool_use may be cut off: don't run it
                break
            messages.append({"role": "assistant", "content": _echo(content)})
            if stop == "pause_turn":
                continue
            tool_uses = _tool_uses(content)
            if not tool_uses:
                status, error = "done", None
                break

            results = []
            for block in tool_uses:
                name, tool_input = _attr(block, "name"), _attr(block, "input") or {}
                result = _call_tool(toolset, name, tool_input)
                steps.append({"tool": name, "input": tool_input, "output": result.content,
                              "is_error": result.is_error, "shadow": result.shadow})
                results.append({
                    "type": "tool_result", "tool_use_id": _attr(block, "id"),
                    "content": json.dumps(result.content, ensure_ascii=False, default=str),
                    **({"is_error": True} if result.is_error else {}),
                })
                # Send tools store the message they sent themselves (tools/reply.py),
                # so only writes get an action line.
                if not result.is_error and name in WRITE_TOOLS:
                    deps.memory.record_outbound(user_id, "action", _action_line(name, tool_input, result),
                                                run_id, shadow=mode == SHADOW)
            messages.append({"role": "user", "content": results})
            sent = ctx.sent_count
            if ctx.ended:
                status, error = "done", None
                break
        sent = ctx.sent_count
    except Exception as exc:
        logger.exception("Diet agent %s failed for user_id=%s", agent, user_id)
        status, error = "failed", f"{type(exc).__name__}: {exc}"

    if run_id is not None:
        _close_run(deps, run_id, {"status": status, "error": error, "steps": steps, "final_text": final_text,
                                  **usage, "cost_usd": round(cost, 6)})
    logger.info("Diet agent %s run %s for user_id=%s: %s%s (%d steps, $%.4f)", agent, run_id, user_id, status,
                f" ({error})" if error else "", len(steps), cost)
    return {"agent": agent, "run_id": run_id, "status": status, "error": error, "final_text": final_text,
            "steps": steps, "usage": usage, "cost_usd": cost, "context_text": context_text, "sent": sent}


def run_turn(turn: TurnInput, deps: TurnDeps) -> Dict[str, Any]:
    """Run one turn: the dispatcher picks the agents, then each runs in turn
    (logger before planner). Returns {run_id (the dispatcher row), status,
    error, agents, runs, final_text, steps, usage, cost_usd, context_text};
    status is done, failed or skipped.

    The dispatcher row carries the turn's message ids and is closed last, so
    a worker that dies mid-turn leaves it `running`; the stale re-claim then
    redoes the turn, and the agent-scoped idempotency keys stop a write or
    send from happening twice."""
    user_id = turn.user_id
    if turn.trigger == "messages" and not turn.message_ids:
        return _skipped("no new messages")
    mode = agent_mode()
    run_id: Optional[int] = None
    agents: List[str] = []
    reason: Optional[str] = None
    call: Dict[str, Any] = {"usage": _zero_usage(), "cost_usd": 0.0}
    runs: List[Dict[str, Any]] = []
    context_text: Optional[str] = None
    status, error = "failed", None
    try:
        profile = load_profile(deps.supabase, user_id)
        if profile is None:
            return _skipped("no profile")
        if not profile.diet_enabled:
            return _skipped("diet tracking is off")
        today = local_today(profile)
        run_id = _open_run(deps, turn, mode, DISPATCHER, DISPATCH_MODEL, list(turn.message_ids))

        deps.memory.fill_english(user_id)
        context = deps.memory.build_context(user_id, list(turn.message_ids), mode, today)
        context_text = context.text
        fallback = [PLANNER] if plan_question_recent(deps.supabase, user_id) else [LOGGER]
        agents, reason, call = dispatch(deps.anthropic, DISPATCH_PROMPT,
                                        dispatch_message(context.text, local_now(profile)), user_id, fallback)
        hidden = router_meal_logs(deps.supabase, turn.message_ids) if mode == SHADOW else []
        sent = 0
        for agent in agents:
            result = _run_agent(agent, turn, deps, profile, mode, today, hidden, sent)
            sent = result["sent"]
            runs.append(result)
        failed = [run for run in runs if run["status"] != "done"]
        status = "failed" if failed else "done"
        error = "; ".join(f"{run['agent']}: {run['error']}" for run in failed) or call.get("error")
    except Exception as exc:
        logger.exception("Diet agent turn failed for user_id=%s", user_id)
        status, error = "failed", f"{type(exc).__name__}: {exc}"

    if run_id is None:
        return {**_skipped(error or "failed"), "status": "failed"}
    _close_run(deps, run_id, {
        "status": status, "error": error, "final_text": reason,
        "steps": [{"tool": "dispatch", "input": {}, "output": {"agents": agents, "reason": reason,
                                                               **({"error": call["error"]} if call.get("error") else {})},
                   "is_error": bool(call.get("error")), "shadow": False}],
        **call["usage"], "cost_usd": round(call["cost_usd"], 6),
    })
    usage = _zero_usage()
    for part in [call] + runs:
        for key in usage:
            usage[key] += part["usage"].get(key, 0)
    return {
        "run_id": run_id, "status": status, "error": error, "agents": agents, "reason": reason, "runs": runs,
        "final_text": "\n".join(run["final_text"] for run in runs if run.get("final_text")) or None,
        "steps": [{**step, "agent": run["agent"]} for run in runs for step in run["steps"]],
        "usage": usage, "cost_usd": call["cost_usd"] + sum(run["cost_usd"] for run in runs),
        "context_text": context_text,
    }
