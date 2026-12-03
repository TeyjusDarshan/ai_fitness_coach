"""Write tools. Each is an ActionTool run by the toolset through the
idempotency ledger (base.find_action / claim_action / finish_action):

    prepare(ctx, input) -> (discriminator, state)   loads what the key needs
    check(ctx, input, state)                         refusals (after the duplicate lookup)
    act(ctx, input, state, action_id) -> result      the write, or its simulation in shadow

In shadow mode nothing here touches meal_logs, meal_log_items or weight_logs.
"""
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Dict, Optional, Tuple

from diet import pipeline
from diet import service as diet_service
from diet.nutrition import WEIGHT_UNITS
from diet.weight import messages as weight_messages
from diet.weight import rules as weight_rules
from diet.weight import service as weight_service
from diet_agent.contracts import ToolContext
from diet_agent.tools.base import (
    visible_logs,
    COUNTED_STATUSES, ToolError, is_shadow, load_estimate, now_iso, resolve_plan_date, short_hash,
)
from diet_agent.tools.compute import dish_summary

logger = logging.getLogger(__name__)

State = Dict[str, Any]


@dataclass
class ActionTool:
    prepare: Callable[[ToolContext, Dict[str, Any]], Tuple[str, State]]
    act: Callable[[ToolContext, Dict[str, Any], State, int], Dict[str, Any]]
    check: Optional[Callable[[ToolContext, Dict[str, Any], State], None]] = None
    on_duplicate: Optional[Callable[[ToolContext], None]] = None


def _day(ctx: ToolContext, text: str) -> date:
    return ctx.today - timedelta(days=1 if text == "yesterday" else 0)


def _day_totals(ctx: ToolContext, day: date) -> Dict[str, Any]:
    logs = visible_logs(ctx, day, day)
    summary = diet_service.day_summary([log for log in logs if log.get("status") in COUNTED_STATUSES],
                                       ctx.profile.nutrition_targets, day.isoformat())
    return {"totals": summary["totals"], "targets": summary["targets"]}


# --- log_meal ---------------------------------------------------------------

def _log_meal_prepare(ctx, inp):
    estimate = load_estimate(ctx, inp["estimate_id"])
    day = _day(ctx, inp["day"])
    dishes = estimate.get("dishes") or []
    skipped = list(estimate.get("skipped_meals") or [])
    if not dishes and not skipped:
        raise ToolError("This estimate has no dishes and no skipped meals: nothing to log.")
    override = inp.get("meal")
    meals = {override} if (override and dishes) else {dish.get("meal") or "unspecified" for dish in dishes}
    meals.update(skipped)
    return f"{day.isoformat()}:{','.join(sorted(meals))}", {"estimate": estimate, "date": day}


def _log_meal_act(ctx, inp, state, action_id):
    estimate, day = state["estimate"], state["date"]
    override = inp.get("meal")
    rows = [{**dish, "meal": override} if override else dict(dish) for dish in estimate.get("dishes") or []]
    skipped = list(estimate.get("skipped_meals") or [])
    summaries = [dish_summary(i, row) for i, row in enumerate(rows)]
    if is_shadow(ctx):
        return {"shadow": True, "meal_log_id": f"shadow-{action_id}", "date": day.isoformat(),
                "estimate_id": estimate["id"], "dishes": summaries, "skipped_meals": skipped}
    repo = ctx.diet_repo
    log = repo.create_meal_log(ctx.user_id, day, source="whatsapp")
    try:
        repo.update_meal_log(log["id"], {"transcript": estimate.get("text"), "skipped_meals": skipped})
        repo.replace_items(log["id"], rows)
        repo.finish_meal_log(log["id"], {"status": "ready", "error": None, "processed_at": now_iso(),
                                         "model": estimate.get("model") or pipeline.agent.MEAL_MODEL})
    except Exception:
        # Don't leave a half-written log counting or stuck `processing`.
        try:
            repo.finish_meal_log(log["id"], {"status": "failed", "error": pipeline.FAILED,
                                             "processed_at": now_iso()})
        except Exception:
            logger.exception("Couldn't mark meal_log_id=%s failed", log["id"])
        raise
    return {"meal_log_id": log["id"], "date": day.isoformat(), "estimate_id": estimate["id"],
            "dishes": summaries, "skipped_meals": skipped, **_day_totals(ctx, day)}


# --- edit_logged_dish -------------------------------------------------------

def _edit_prepare(ctx, inp):
    # Only the id: after a live remove the item is gone, and a retried turn
    # must still find the stored result.
    remove = inp.get("remove") is True
    if remove == ("quantity" in inp):
        raise ToolError("Give either quantity or remove: true (one of them).")
    return str(inp["item_id"]), {"remove": remove}


def _edit_check(ctx, inp, state):
    item = ctx.diet_repo.get_item(inp["item_id"])
    log = (item or {}).get("meal_logs") or {}
    if not item or log.get("user_id") != ctx.user_id or log.get("status") not in COUNTED_STATUSES:
        raise ToolError(f"No logged dish {inp['item_id']}.")
    state.update(item=item, date=date.fromisoformat(str(log["logged_for"])))
    if state["remove"]:
        return
    low, high = ((1, diet_service.MAX_INGREDIENT_GRAMS) if item["unit"] in WEIGHT_UNITS
                 else (diet_service.MIN_QUANTITY, diet_service.MAX_QUANTITY))
    if not low <= inp["quantity"] <= high:
        raise ToolError(f"Quantity must be between {low} and {high} {item['unit']}.")


def _edit_act(ctx, inp, state, action_id):
    item, day = state["item"], state["date"]
    base = {"item_id": item["id"], "dish_name": item.get("dish_name"), "date": day.isoformat()}
    if state["remove"]:
        base["removed"] = True
    else:
        base.update({"quantity": inp["quantity"], "unit": item.get("unit"),
                     "previous_quantity": float(item["quantity"])})
    if is_shadow(ctx):
        return {"shadow": True, **base}
    if state["remove"]:
        ctx.diet_repo.delete_item(item["id"])
    else:
        try:
            diet_service.change_quantity(ctx.diet_repo, item, inp["quantity"])
        except diet_service.EditError as error:
            raise ToolError(str(error))
    return {**base, **_day_totals(ctx, day)}


# --- log_skipped_meal -------------------------------------------------------

def _skip_prepare(ctx, inp):
    day = _day(ctx, inp["day"])
    return f"{inp['meal']}:{day.isoformat()}", {"date": day}


def _skip_act(ctx, inp, state, action_id):
    day = state["date"]
    result = {"meal": inp["meal"], "date": day.isoformat(), "skipped": True}
    if is_shadow(ctx):
        return {"shadow": True, "meal_log_id": f"shadow-{action_id}", **result}
    repo = ctx.diet_repo
    log = repo.create_meal_log(ctx.user_id, day, source="whatsapp")
    repo.update_meal_log(log["id"], {"skipped_meals": [inp["meal"]]})
    repo.finish_meal_log(log["id"], {"status": "ready", "error": None, "processed_at": now_iso()})
    return {"meal_log_id": log["id"], **result}


# --- save_meal_plan ---------------------------------------------------------

def _plan_prepare(ctx, inp):
    day = resolve_plan_date(ctx, inp["date"])
    for position, item in enumerate(inp["items"]):
        has_option = "food_option_id" in item
        has_estimate = "estimate_id" in item or "dish_index" in item
        if has_option == has_estimate:
            raise ToolError(f"items[{position}]: give a food_option_id, or estimate_id + dish_index.")
        if has_estimate and not ("estimate_id" in item and "dish_index" in item):
            raise ToolError(f"items[{position}]: an estimate dish needs both estimate_id and dish_index.")
    for estimate_id in {item["estimate_id"] for item in inp["items"] if "estimate_id" in item}:
        load_estimate(ctx, estimate_id)            # hers, or refused
    return f"{day.isoformat()}:{short_hash(inp['items'])}", {"date": day}


def _plan_act(ctx, inp, state, action_id):
    result = ctx.plans.save_plan(ctx.user_id, state["date"], inp["kind"], inp["items"], ctx.run_id,
                                 shadow=is_shadow(ctx))
    if not result or not result.get("ok"):
        raise ToolError((result or {}).get("error") or "The plan couldn't be saved.")
    return {**result, "date": state["date"].isoformat()}


# --- record_weight ----------------------------------------------------------

def _weight_prepare(ctx, inp):
    return "w", {"date": ctx.today}


def _reply_for(status: str, weight: Optional[float]) -> str:
    if status == weight_service.SAVED:
        return weight_messages.noted(weight)
    if status == weight_service.OUTLIER:
        return weight_messages.outlier(weight)
    return weight_messages.no_number()


def _weight_act(ctx, inp, state, action_id):
    repo = ctx.weight_repo
    if is_shadow(ctx):
        weight = weight_rules.validate_weight(inp["kg"])
        if weight is None:
            status = weight_service.INVALID
        else:
            recent = repo.list_readings(ctx.user_id, ctx.today - timedelta(days=weight_rules.OUTLIER_LOOKBACK_DAYS),
                                        ctx.today - timedelta(days=1))
            outlier = weight_rules.is_outlier(weight, [float(row["weight_kg"]) for row in recent])
            status = weight_service.OUTLIER if outlier else weight_service.SAVED
        row_id = None
    else:
        status, weight, row = weight_service.record_reading(repo, ctx.user_id, inp["kg"], "whatsapp_text", ctx.today,
                                                            raw=f"{inp['kg']}")
        row_id = row["id"] if row else None
    result = {"status": status, "weight_kg": weight, "saved": status == weight_service.SAVED,
              "date": ctx.today.isoformat(), "suggested_reply": _reply_for(status, weight)}
    if is_shadow(ctx):
        result["shadow"] = True
    else:
        result["weight_log_id"] = row_id
    return result


# --- remember_fact ----------------------------------------------------------

def _fact_prepare(ctx, inp):
    expires = None
    if inp.get("expires_on"):
        try:
            expires = date.fromisoformat(inp["expires_on"])
        except ValueError:
            raise ToolError("expires_on must be YYYY-MM-DD.")
    if "replaces_fact_id" in inp:
        facts = ctx.memory.active_facts(ctx.user_id, ctx.today) or []
        if inp["replaces_fact_id"] not in {fact.get("id") for fact in facts}:
            raise ToolError(f"No current fact {inp['replaces_fact_id']} to replace.")
    return short_hash(inp["fact"].strip().lower()), {"expires_on": expires}


def _fact_act(ctx, inp, state, action_id):
    result = ctx.memory.add_fact(ctx.user_id, inp["topic"], inp["fact"], inp["quote"], "agent",
                                 expires_on=state["expires_on"], replaces_fact_id=inp.get("replaces_fact_id"))
    if not result or not result.get("ok"):
        raise ToolError((result or {}).get("error") or "The fact wasn't saved.")
    return result


# --- flag_for_coach ---------------------------------------------------------

def _flag_prepare(ctx, inp):
    return short_hash(inp["reason"].strip()), {}


def _flag_act(ctx, inp, state, action_id):
    row = ctx.supabase.table("coach_flags").insert({
        "user_id": ctx.user_id, "run_id": ctx.run_id, "reason": inp["reason"].strip(), "shadow": is_shadow(ctx),
    }).execute().data[0]
    return {"flagged": True, "flag_id": row["id"]}


WRITE_ACTIONS = {
    "log_meal": ActionTool(_log_meal_prepare, _log_meal_act),
    "edit_logged_dish": ActionTool(_edit_prepare, _edit_act, _edit_check),
    "log_skipped_meal": ActionTool(_skip_prepare, _skip_act),
    "save_meal_plan": ActionTool(_plan_prepare, _plan_act),
    "record_weight": ActionTool(_weight_prepare, _weight_act),
    "remember_fact": ActionTool(_fact_prepare, _fact_act),
    "flag_for_coach": ActionTool(_flag_prepare, _flag_act),
}
