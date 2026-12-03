"""Shared pieces of the diet agent's tools: the error a tool raises for the
model, date parsing in her own calendar, the WhatsApp window check, and the
idempotency ledger (agent_actions)."""
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from diet.dates import parse_timestamp, zone
from diet_agent.contracts import SHADOW, ToolContext

# How far back a day may be read; how far a plan date may be from today.
PAST_DAYS = 30
PLAN_FUTURE_DAYS = 7
COUNTED_STATUSES = ("ready", "confirmed")


class ToolError(Exception):
    """A refusal or a bad input, shown to the model as {"error": message}."""


def is_shadow(ctx: ToolContext) -> bool:
    return ctx.mode == SHADOW


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def short_hash(value: Any, length: int = 12) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def jsonable(value: Any) -> Any:
    """Dates and other objects as strings, so a result can be stored and sent."""
    return json.loads(json.dumps(value, default=str))


def _parse_iso(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ToolError(f"'{text}' is not a date (use YYYY-MM-DD).")


def resolve_day(ctx: ToolContext, text: str) -> date:
    """today | yesterday | YYYY-MM-DD within the last PAST_DAYS days (her calendar)."""
    if text == "today":
        return ctx.today
    if text == "yesterday":
        return ctx.today - timedelta(days=1)
    day = _parse_iso(text)
    if day > ctx.today:
        raise ToolError("That date is in the future.")
    if day < ctx.today - timedelta(days=PAST_DAYS):
        raise ToolError(f"Only the last {PAST_DAYS} days can be read.")
    return day


def resolve_plan_date(ctx: ToolContext, text: str) -> date:
    """today | tomorrow | YYYY-MM-DD from PAST_DAYS ago to PLAN_FUTURE_DAYS ahead."""
    if text == "today":
        return ctx.today
    if text == "tomorrow":
        return ctx.today + timedelta(days=1)
    day = _parse_iso(text)
    if not ctx.today - timedelta(days=PAST_DAYS) <= day <= ctx.today + timedelta(days=PLAN_FUTURE_DAYS):
        raise ToolError(f"A plan date must be within {PAST_DAYS} days back and {PLAN_FUTURE_DAYS} days ahead.")
    return day


def window_open(ctx: ToolContext) -> bool:
    """Her WhatsApp reply window (whatsapp_reply_windows); no number = closed."""
    phone = ctx.profile.phone_number
    return bool(phone) and bool(ctx.weight_repo.reply_window_open(phone))


def require_window(ctx: ToolContext) -> None:
    if not window_open(ctx):
        raise ToolError("WhatsApp window closed")


def meal_by_time(created_at: Any, timezone_name: Optional[str]) -> str:
    """The meal an untagged dish counts as, by when it was logged in her zone
    (same cut-offs as voice_processor/meal_reminders.meal_by_time)."""
    try:
        hour = parse_timestamp(str(created_at)).astimezone(zone(timezone_name)).hour
    except (TypeError, ValueError):
        return "snack"
    if hour < 11:
        return "breakfast"
    if hour < 16:
        return "lunch"
    if hour < 19:
        return "snack"
    return "dinner"


def load_estimate(ctx: ToolContext, estimate_id: int) -> Dict[str, Any]:
    """Her agent_estimates row, or ToolError (another client's id reads as missing)."""
    rows = (ctx.supabase.table("agent_estimates").select("*").eq("id", estimate_id)
            .eq("user_id", ctx.user_id).limit(1).execute().data)
    if not rows:
        raise ToolError(f"No estimate {estimate_id}.")
    return rows[0]


def estimate_dish(estimate: Dict[str, Any], index: int) -> Dict[str, Any]:
    dishes = estimate.get("dishes") or []
    if not 0 <= index < len(dishes):
        raise ToolError(f"Estimate {estimate['id']} has no dish {index} (it has {len(dishes)}).")
    return dishes[index]


# --- the idempotency ledger (agent_actions) --------------------------------

def _is_duplicate(error: Exception) -> bool:
    return "duplicate key" in str(error) or "23505" in str(error)


def find_action(ctx: ToolContext, key: str) -> Optional[Dict[str, Any]]:
    rows = (ctx.supabase.table("agent_actions").select("*").eq("idempotency_key", key)
            .eq("user_id", ctx.user_id).limit(1).execute().data)
    return rows[0] if rows else None


def replay(row: Dict[str, Any]) -> Dict[str, Any]:
    """The stored result of an action already taken under this key."""
    if row.get("result") is None:
        raise ToolError("An earlier attempt at this exact action didn't finish (it may or may not have "
                        "happened), so it isn't repeated. Check with a read tool, or flag_for_coach.")
    return {**row["result"], "duplicate": True}


def claim_action(ctx: ToolContext, tool: str, key: str, stored_input: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Insert the action row; None when another attempt claimed the key first."""
    try:
        return ctx.supabase.table("agent_actions").insert({
            "user_id": ctx.user_id, "run_id": ctx.run_id, "tool": tool, "idempotency_key": key,
            "shadow": is_shadow(ctx), "input": jsonable(stored_input),
        }).execute().data[0]
    except Exception as error:
        if _is_duplicate(error):
            return None
        raise


def finish_action(ctx: ToolContext, action_id: int, result: Dict[str, Any]) -> None:
    ctx.supabase.table("agent_actions").update({"result": jsonable(result)}).eq("id", action_id).execute()


def release_action(ctx: ToolContext, action_id: int) -> None:
    """The action failed: drop its claim so a retry can try again."""
    ctx.supabase.table("agent_actions").delete().eq("id", action_id).execute()


def shadow_actions(ctx: ToolContext, tools, limit: int = 200):
    """Her recent simulated writes (shadow=true), oldest first."""
    rows = (ctx.supabase.table("agent_actions").select("*").eq("user_id", ctx.user_id).eq("shadow", True)
            .in_("tool", list(tools)).order("id", desc=True).limit(limit).execute().data)
    return [row for row in reversed(rows) if row.get("result")]


def visible_logs(ctx: ToolContext, start, end) -> List[Dict[str, Any]]:
    """Her meal logs for start..end, minus the ones the live router already
    made from this turn's messages (shadow mode; see
    ToolContext.hidden_meal_log_ids)."""
    hidden = set(ctx.hidden_meal_log_ids or [])
    return [log for log in ctx.diet_repo.list_meal_logs(ctx.user_id, start, end) if log.get("id") not in hidden]
