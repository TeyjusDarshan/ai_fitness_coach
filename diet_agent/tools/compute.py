"""Compute tools: estimate_dishes (stores an agent_estimates row, the agent's
own memory) and evaluate_day (pure arithmetic over stored rows). Neither
touches her logged food."""
from datetime import timedelta
from typing import Any, Dict, List

from diet import pipeline
from diet_agent import plan_math
from diet_agent.contracts import ESTIMATOR_EFFORT, ESTIMATOR_MODEL, FEATURE_ESTIMATE, LOGGER, PLANNER, ToolContext
from diet_agent.tools.base import (
    visible_logs,
    COUNTED_STATUSES, ToolError, estimate_dish, is_shadow, load_estimate,
)
from diet_agent.tools.read import estimate_rows_for_day


def _rounded(totals: Dict[str, float]) -> Dict[str, float]:
    return {key: round(totals[key], dp) for key, _, _, dp in plan_math.CHECK_NUTRIENTS}


def dish_summary(index: int, dish: Dict[str, Any]) -> Dict[str, Any]:
    """Kept short: every field here is re-read on each later call of the turn."""
    totals = plan_math.from_nutrients(dish.get("nutrients"))
    summary = {
        "index": index, "dish_name": dish.get("dish_name"), "meal": dish.get("meal"),
        "quantity": dish.get("quantity"), "unit": dish.get("unit"), "portion_grams": dish.get("portion_grams"),
        "kcal": round(totals["kcal"]), "protein": round(totals["protein"], 1),
    }
    if dish.get("needs_review"):
        summary["needs_review"] = True
    return summary


def _short(nutrients: Dict[str, float]) -> Dict[str, Any]:
    """A row's kcal and protein (the day's totals carry the rest)."""
    return {"kcal": round(nutrients["kcal"]), "protein": round(nutrients["protein"], 1)}


def _check_line(check: Dict[str, Any]) -> str:
    """'protein 61.2 (min 65) ✗' — one short line per check."""
    bounds = []
    if check.get("min") is not None:
        bounds.append(f"min {check['min']:g}")
    if check.get("max") is not None:
        bounds.append(f"max {check['max']:g}")
    return f"{check['nutrient']} {check['value']:g} ({', '.join(bounds)}) {'ok' if check['ok'] else 'FAIL'}"


def estimate_dishes(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    text = tool_input["text"].strip()
    if not text:
        raise ToolError("text is empty.")
    # The meal planner estimates food she plans to eat; the logger, food she ate.
    what = pipeline.agent.PLANNED if ctx.agent == PLANNER else pipeline.agent.EATEN
    dishes, skipped = pipeline.estimate(ctx.diet_repo, text, ctx.user_id, model=ESTIMATOR_MODEL, what=what,
                                        feature=FEATURE_ESTIMATE.get(ctx.agent, FEATURE_ESTIMATE[LOGGER]), effort=ESTIMATOR_EFFORT)
    # Not cached: most turns make one estimate, so the cache write (1.25x on
    # ~11k tokens, ₹2.7 on Sonnet) was rarely read back.
    rows = pipeline.build_item_rows(dishes)
    stored = ctx.supabase.table("agent_estimates").insert({
        "user_id": ctx.user_id, "run_id": ctx.run_id, "text": text, "dishes": rows,
        "skipped_meals": list(skipped), "model": ESTIMATOR_MODEL,
    }).execute().data[0]
    content = {"estimate_id": stored["id"], "dishes": [dish_summary(i, row) for i, row in enumerate(rows)],
               "skipped_meals": list(skipped)}
    if not rows and not skipped:
        content["note"] = "No food or skipped meal found in this text (was it her exact words?)."
    elif any(row.get("needs_review") for row in rows):
        content["note"] = "Dishes with needs_review couldn't be worked out: they count as 0 nutrients."
    return content


def _food_options(ctx: ToolContext, ids: List[int]) -> Dict[int, Dict[str, Any]]:
    if not ids:
        return {}
    rows = ctx.supabase.table("food_options").select("*").in_("id", sorted(set(ids))).execute().data
    return {row["id"]: row for row in rows if row.get("active", True)}


def evaluate_day(ctx: ToolContext, tool_input: Dict[str, Any]) -> Dict[str, Any]:
    items = tool_input["items"]
    options = _food_options(ctx, [item["food_option_id"] for item in items if "food_option_id" in item])
    estimates: Dict[int, Dict[str, Any]] = {}
    rows, nutrient_rows, warnings = [], [], []
    for position, item in enumerate(items):
        if "food_option_id" in item:
            if "estimate_id" in item or "dish_index" in item:
                raise ToolError(f"items[{position}]: give a food_option_id or an estimate dish, not both.")
            option = options.get(item["food_option_id"])
            if option is None:
                raise ToolError(f"items[{position}]: no active food option {item['food_option_id']}.")
            if "grams" not in item:
                raise ToolError(f"items[{position}]: grams is required for a food option.")
            grams = plan_math.snap_grams(option, item["grams"])
            nutrients = plan_math.nutrients_for_grams(option, grams)
            rows.append({"food_option_id": option["id"], "name": option["name"], "grams": round(grams, 1),
                         "household": plan_math.household(option, grams), **_short(nutrients)})
        elif "estimate_id" in item and "dish_index" in item:
            estimate_id = item["estimate_id"]
            if estimate_id not in estimates:
                estimates[estimate_id] = load_estimate(ctx, estimate_id)
            dish = estimate_dish(estimates[estimate_id], item["dish_index"])
            portion = float(dish.get("portion_grams") or 0)
            full = plan_math.from_nutrients(dish.get("nutrients"))
            if "grams" in item:
                if portion <= 0:
                    raise ToolError(f"items[{position}]: this dish has no portion weight, so grams can't be scaled.")
                grams, factor = float(item["grams"]), float(item["grams"]) / portion
            else:
                grams, factor = portion, 1.0
            nutrients = {key: value * factor for key, value in full.items()}
            row = {"estimate_id": estimate_id, "dish_index": item["dish_index"], "name": dish.get("dish_name"),
                   "grams": round(grams, 1), **_short(nutrients)}
            if dish.get("needs_review"):
                row["needs_review"] = True
                warnings.append(f"{dish.get('dish_name')} couldn't be worked out and counts as 0.")
            rows.append(row)
        else:
            raise ToolError(f"items[{position}]: give food_option_id + grams, or estimate_id + dish_index.")
        nutrient_rows.append(nutrients)

    logged = None
    add_logged = tool_input.get("add_logged")
    if add_logged:
        day = ctx.today - timedelta(days=1 if add_logged == "yesterday" else 0)
        logs = visible_logs(ctx, day, day)
        logged_rows = [plan_math.from_nutrients(item.get("nutrients"))
                       for log in logs if log.get("status") in COUNTED_STATUSES
                       for item in log.get("meal_log_items") or []]
        if is_shadow(ctx):
            logged_rows += estimate_rows_for_day(ctx, day.isoformat())
        logged = plan_math.sum_rows(logged_rows)
        nutrient_rows.append(logged)

    totals = plan_math.sum_rows(nutrient_rows)
    checks = plan_math.check_day(totals, plan_math.day_targets(ctx.profile.nutrition_targets))
    failures = plan_math.failures(checks)
    content = {"rows": rows, "totals": _rounded(totals), "checks": [_check_line(c) for c in checks],
               "failures": failures, "all_ok": not failures}
    if logged is not None:
        content["already_logged"] = _rounded(logged)
    if warnings:
        content["warnings"] = warnings
    return content


COMPUTE_TOOLS = {"estimate_dishes": estimate_dishes, "evaluate_day": evaluate_day}
