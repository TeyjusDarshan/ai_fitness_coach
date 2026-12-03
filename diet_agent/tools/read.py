"""Read tools: nothing here writes."""
from datetime import timedelta
from typing import Any, Dict, List

from diet import service as diet_service
from diet.dates import now_in
from diet.nutrition import targets_for
from diet.weight import service as weight_service
from diet_agent import plan_math
from diet_agent.contracts import MEALS, ToolContext
from diet_agent.tools.base import (
    visible_logs,
    COUNTED_STATUSES, ToolError, is_shadow, load_estimate, meal_by_time, resolve_day, resolve_plan_date,
    shadow_actions, window_open,
)

FOOD_OPTION_COLUMNS = ("id, name, tamil_name, primary_source, source_tags, prep_bucket, prep_minutes, diet_type, "
                       "meals, serving_unit, serving_quantity, serving_grams, energy_kcal, protein_g, carbs_g, "
                       "fibre_g, fat_g, saturated_fat_g, active")
SHADOW_FOOD_TOOLS = ("log_meal", "edit_logged_dish", "log_skipped_meal")


def _num(value: Any, digits: int = 1):
    return round(float(value), digits) if value is not None else None


def get_client_context(ctx: ToolContext, _input: Dict[str, Any]) -> Dict[str, Any]:
    profile = ctx.profile
    weight_profile = ctx.weight_repo.get_profile(ctx.user_id) or {}
    setup = profile.diet_setup or weight_profile.get("diet_setup")
    goal = weight_service.plan_of({**weight_profile, "diet_setup": setup})["goal"] if setup else None
    now = now_in(profile.timezone)
    return {
        "name": profile.name,
        "goal": goal,
        "targets": targets_for(profile.nutrition_targets),
        "timezone": profile.timezone,
        "local_date": ctx.today.isoformat(),
        "local_time": now.strftime("%H:%M"),
        "weekday": ctx.today.strftime("%A"),
        "diet_setup_done": bool(setup),
        "whatsapp_window_open": window_open(ctx),
        "mode": ctx.mode,
    }


def _dish(item: Dict[str, Any]) -> Dict[str, Any]:
    totals = plan_math.from_nutrients(item.get("nutrients"))
    dish = {
        "item_id": item["id"],
        "dish_name": item.get("dish_name"),
        "quantity": _num(item.get("quantity"), 2),
        "unit": item.get("unit"),
        "portion_grams": _num(item.get("portion_grams")),
        "kcal": round(totals["kcal"]),
        "protein": round(totals["protein"], 1),
    }
    if item.get("needs_review"):
        dish["needs_review"] = True
    return dish


def shadow_logged(ctx: ToolContext, day_iso: str) -> List[Dict[str, Any]]:
    """Simulated food writes for this day (shadow mode)."""
    out = []
    for row in shadow_actions(ctx, SHADOW_FOOD_TOOLS):
        result = row["result"]
        if result.get("date") == day_iso:
            out.append({"action_id": row["id"], "tool": row["tool"], **result})
    return out


def get_day_food(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    day = resolve_day(ctx, tool_input["date"])
    logs = visible_logs(ctx, day, day)
    counted = [log for log in logs if log.get("status") in COUNTED_STATUSES]
    by_meal: Dict[str, List[Dict[str, Any]]] = {}
    skipped = set()
    for log in counted:
        skipped.update(log.get("skipped_meals") or [])
        for item in sorted(log.get("meal_log_items") or [], key=lambda row: row["id"]):
            meal = item.get("meal") or meal_by_time(log.get("created_at"), ctx.profile.timezone)
            by_meal.setdefault(meal, []).append({**_dish(item), "meal_log_id": log["id"]})
    summary = diet_service.day_summary(counted, ctx.profile.nutrition_targets, day.isoformat())
    content = {
        "date": day.isoformat(),
        "meals": {meal: by_meal[meal] for meal in MEALS if meal in by_meal},
        "skipped_meals": [meal for meal in MEALS if meal in skipped and meal not in by_meal],
        "totals": summary["totals"],
        "targets": summary["targets"],
        "still_processing": sum(1 for log in logs if diet_service.log_status(log) == "processing"),
    }
    if is_shadow(ctx):
        content["shadow_logged"] = shadow_logged(ctx, day.isoformat())
        content["shadow_note"] = ("Shadow mode: shadow_logged lists what you logged/edited/skipped this day "
                                  "in simulation; it is not in meals or totals.")
    return content


def get_recent_days(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    days = tool_input["days"]
    logs = visible_logs(ctx, ctx.today - timedelta(days=days - 1), ctx.today)
    return {"days": diet_service.recent_days(logs, ctx.today, days),
            "targets": targets_for(ctx.profile.nutrition_targets)}


def get_meal_plan(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    day = resolve_plan_date(ctx, tool_input["date"])
    return {"date": day.isoformat(), "plan": ctx.plans.get_plan(ctx.user_id, day, shadow=is_shadow(ctx))}


def _serving(row: Dict[str, Any]) -> str:
    if row.get("serving_quantity") is None or row.get("serving_grams") is None:
        return None
    return f"{float(row['serving_quantity']):g} {row.get('serving_unit')} = {float(row['serving_grams']):g} g"


def search_food_options(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    # ~50 rows: filtered here rather than with array operators.
    rows = (ctx.supabase.table("food_options").select(FOOD_OPTION_COLUMNS).eq("active", True)
            .order("name").execute().data)
    meal, source = tool_input.get("meal"), tool_input.get("source")
    prep, diet_type = tool_input.get("prep"), tool_input.get("diet_type")
    matches = [
        row for row in rows
        if (meal is None or meal in (row.get("meals") or []))
        and (source is None or source in (row.get("source_tags") or []) or row.get("primary_source") == source)
        and (prep is None or row.get("prep_bucket") == prep)
        and (diet_type is None or row.get("diet_type") == diet_type)
    ][: tool_input.get("limit", 10)]
    # One compact line per dish: these results are re-read on every later call.
    return {"per_100g_columns": "kcal protein carbs fibre fat sat_fat", "options": [{
        "id": row["id"], "name": row["name"], "meals": row.get("meals") or [],
        "prep": row.get("prep_bucket"), "diet": row.get("diet_type"), "serving": _serving(row),
        "per_100g": " ".join(f"{_num(row.get(column), 1) or 0:g}" for column in (
            "energy_kcal", "protein_g", "carbs_g", "fibre_g", "fat_g", "saturated_fat_g")),
    } for row in matches], "count": len(matches)}


def get_weight_status(ctx: ToolContext, _input: Dict[str, Any]) -> Dict[str, Any]:
    repo = ctx.weight_repo
    profile = repo.get_profile(ctx.user_id)
    if not profile or not profile.get("diet_setup"):
        return {"set_up": False, "note": "not set up: her diet setup isn't done, so weight isn't tracked yet."}
    weeks = 4
    start = weight_service.chart_range_start(ctx.today, weeks, repo.first_reading(ctx.user_id))
    readings = repo.list_readings(ctx.user_id, start, ctx.today)
    latest = repo.list_weeks(ctx.user_id, limit=1)
    view = weight_service.view(profile, readings, latest[0] if latest else None, repo.list_changes(ctx.user_id),
                               ctx.today, weeks)
    keys = ("goal", "start_weight_kg", "target_weight_kg", "band", "today", "this_week", "last_week",
            "change_vs_last_week_kg", "toward_goal", "status", "calorie_changes")
    return {"set_up": True, **{key: view[key] for key in keys},
            "recent_weekly_averages": view["chart"]["weeks"]}


def get_client_memory(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    # Her facts and the conversation summary are already in the first message;
    # only the search is new.
    matches = ctx.memory.search(ctx.user_id, tool_input["query"]) or []
    return {
        "matches": [{"date": match.get("created_at"), "direction": match.get("direction"),
                     "original": match.get("text"), "english": match.get("english_text")} for match in matches],
    }


def estimate_rows_for_day(ctx: ToolContext, day_iso: str) -> List[Dict[str, Any]]:
    """Shadow mode: the dishes simulated log_meal calls added to this day,
    as plan_math nutrient rows (so evaluate_day can count them)."""
    rows = []
    for row in shadow_actions(ctx, ("log_meal",)):
        result = row["result"]
        if result.get("date") != day_iso or not result.get("estimate_id"):
            continue
        try:
            estimate = load_estimate(ctx, result["estimate_id"])
        except ToolError:
            continue
        rows += [plan_math.from_nutrients(dish.get("nutrients")) for dish in estimate.get("dishes") or []]
    return rows


READ_TOOLS = {
    "get_client_context": get_client_context,
    "get_day_food": get_day_food,
    "get_recent_days": get_recent_days,
    "get_meal_plan": get_meal_plan,
    "search_food_options": search_food_options,
    "get_weight_status": get_weight_status,
    "get_client_memory": get_client_memory,
}
