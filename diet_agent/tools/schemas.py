"""Anthropic tool definitions for the diet agent (one per contracts.TOOL_NAMES).

Every schema is a flat JSON Schema object with additionalProperties false.
No tool takes a user id: the client is bound by code (ToolContext.user_id).
Combinations a flat schema can't say (e.g. quantity xor remove) are checked
in code."""
from typing import Any, Dict, List

from diet_agent.contracts import FACT_TOPICS, MAX_TEXT_CHARS, MEALS, PLAN_KINDS

SOURCES = ("protein", "carb", "fibre", "fat")
PREP_BUCKETS = ("easy", "moderate", "long")
DIET_TYPES = ("veg", "egg", "non-veg")
CHANGES = ("same", "more", "less", "new", "removed")
DAY_RE = r"^(today|yesterday|\d{4}-\d{2}-\d{2})$"
PLAN_DATE_RE = r"^(today|tomorrow|\d{4}-\d{2}-\d{2})$"


def _obj(properties: Dict[str, Any], required: List[str] = ()) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _tool(name: str, description: str, properties: Dict[str, Any] = None, required: List[str] = ()) -> Dict[str, Any]:
    return {"name": name, "description": description, "input_schema": _obj(properties or {}, required)}


_DAY = {"type": "string", "enum": ["today", "yesterday"],
        "description": "Her day the food belongs to, in her own time zone."}
_PLAN_DATE = {"type": "string", "pattern": PLAN_DATE_RE,
              "description": "'today', 'tomorrow' or YYYY-MM-DD (her local date)."}
_MEAL = {"type": "string", "enum": list(MEALS)}

_EVAL_ITEM = _obj({
    "food_option_id": {"type": "integer", "description": "A food_options dish (from search_food_options)."},
    "estimate_id": {"type": "integer", "description": "An estimate from estimate_dishes."},
    "dish_index": {"type": "integer", "minimum": 0, "description": "The dish's index within that estimate."},
    "grams": {"type": "number", "minimum": 1, "maximum": 3000,
              "description": "Grams of the dish. Required for a food option; for an estimate dish defaults to "
                             "her portion."},
})

_PLAN_ITEM = _obj({
    "meal": _MEAL,
    "food_option_id": {"type": "integer"},
    "estimate_id": {"type": "integer"},
    "dish_index": {"type": "integer", "minimum": 0},
    "grams": {"type": "number", "minimum": 0, "maximum": 3000},
    "change": {"type": "string", "enum": list(CHANGES)},
    "original_grams": {"type": "number", "minimum": 0, "maximum": 3000},
    "alternative_food_option_id": {"type": "integer"},
    "alternative_grams": {"type": "number", "minimum": 0, "maximum": 3000},
}, ["meal", "grams", "change"])

SCHEMAS: List[Dict[str, Any]] = [
    # --- read ---
    _tool("get_client_context",
          "Who she is right now: name, weight goal, daily nutrition targets, time zone, her local date and time, "
          "whether diet setup is done and whether the WhatsApp reply window is open. Call it first when you "
          "need any of these."),
    _tool("get_day_food",
          "What she has logged for one day, by meal (each dish with its item_id, amount, kcal and protein), meals "
          "she said she skipped, and the day's totals against her targets. Use it before logging or editing food, "
          "or to answer questions about a day.",
          {"date": {"type": "string", "pattern": DAY_RE,
                    "description": "'today', 'yesterday' or YYYY-MM-DD within the last 30 days."}},
          ["date"]),
    _tool("get_recent_days",
          "Daily calorie, protein, fibre, carb and fat totals (and dish counts) for her last few days, newest "
          "first. Use it to talk about patterns across days.",
          {"days": {"type": "integer", "minimum": 1, "maximum": 14}}, ["days"]),
    _tool("get_meal_plan",
          "The meal plan saved for a date (usually tomorrow), with its items, totals and checks, or null if "
          "there is none.",
          {"date": _PLAN_DATE}, ["date"]),
    _tool("search_food_options",
          "Search our own list of home dishes (food_options) to suggest or add to a plan. Filter by meal, main "
          "nutrient source, prep time and diet type; returns ids, serving sizes and per-100 g nutrients.",
          {"meal": _MEAL,
           "source": {"type": "string", "enum": list(SOURCES)},
           "prep": {"type": "string", "enum": list(PREP_BUCKETS)},
           "diet_type": {"type": "string", "enum": list(DIET_TYPES)},
           "limit": {"type": "integer", "minimum": 1, "maximum": 15}}),
    _tool("get_weight_status",
          "Her weight tracking: today's reading, this week's average vs last week, her goal and target, and the "
          "last weekly outcome. Says 'not set up' when her diet setup isn't done."),
    _tool("get_client_memory",
          "Search her past messages (in English) for something said earlier. Her saved facts and the "
          "conversation summary are already in the first message; use this when she refers to something older.",
          {"query": {"type": "string", "minLength": 1, "maxLength": 200}}, ["query"]),
    # --- compute ---
    _tool("estimate_dishes",
          "Work out the dishes, portions, ingredients and nutrients in what she said (food she ate for the meal "
          "logger, food she plans to eat for the meal planner). `text` must be her exact words "
          "copied from her message (or its transcript), not a paraphrase: the estimator only keeps dishes whose "
          "quote appears in this text. Put all her words about one meal into one call. Returns an estimate_id for "
          "log_meal, evaluate_day or save_meal_plan.",
          {"text": {"type": "string", "minLength": 1, "maxLength": 4000}}, ["text"]),
    _tool("evaluate_day",
          "Total a set of dishes (food options and/or estimate dishes, optionally plus what she already logged "
          "that day) and check the day against her targets. Use it to test a plan or a suggestion before "
          "proposing it; all numbers come from here.",
          {"items": {"type": "array", "items": _EVAL_ITEM, "maxItems": 30,
                     "description": "Each item is {food_option_id, grams} or {estimate_id, dish_index, grams?}."},
           "add_logged": {"type": ["string", "null"], "enum": ["today", "yesterday", None],
                          "description": "Also count what she has logged on that day."}},
          ["items"]),
    # --- write ---
    _tool("log_meal",
          "Log an estimate (from estimate_dishes) as her food for today or yesterday. Use only for food she says "
          "she has eaten, and call it once per meal per turn (a second call for the same day and meals is treated "
          "as a repeat). Optionally put every dish under one meal.",
          {"estimate_id": {"type": "integer"}, "day": _DAY,
           "meal": {**_MEAL, "description": "Override the meal of every dish in the estimate."}},
          ["estimate_id", "day"]),
    _tool("edit_logged_dish",
          "Change the amount of a dish she already logged (quantity in its own unit), or remove it "
          "(remove: true). Use item_id from get_day_food.",
          {"item_id": {"type": "integer"},
           "quantity": {"type": "number", "minimum": 0.25, "maximum": 2000},
           "remove": {"type": "boolean"}},
          ["item_id"]),
    _tool("log_skipped_meal",
          "Record that she skipped a meal (she said she didn't eat it).",
          {"meal": _MEAL, "day": _DAY}, ["meal", "day"]),
    _tool("save_meal_plan",
          "Save the meal plan for a date: kind full (her whole day), partial (some meals) or scratch (built from "
          "our dishes). Each item names a meal, a food_option_id or an estimate dish, grams and how it changed "
          "from what she planned. Returns the plan's checks; fix failures before sending it.",
          {"date": _PLAN_DATE, "kind": {"type": "string", "enum": list(PLAN_KINDS)},
           "items": {"type": "array", "items": _PLAN_ITEM, "minItems": 1, "maxItems": 30}},
          ["date", "kind", "items"]),
    _tool("record_weight",
          "Save today's weight reading she sent (kg). A number far from her recent readings is not saved; the "
          "result says what to tell her.",
          {"kg": {"type": "number"}}, ["kg"]),
    _tool("remember_fact",
          "Save a lasting fact about her (health, dislikes, routine, an upcoming event…). `quote` must be her "
          "exact words from a message. Use replaces_fact_id to update a fact that changed.",
          {"topic": {"type": "string", "enum": list(FACT_TOPICS)},
           "fact": {"type": "string", "minLength": 3, "maxLength": 300},
           "quote": {"type": "string", "minLength": 1, "maxLength": 500},
           "expires_on": {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
           "replaces_fact_id": {"type": "integer"}},
          ["topic", "fact", "quote"]),
    # --- reply ---
    _tool("send_text",
          f"Send her a WhatsApp text (1–{MAX_TEXT_CHARS} characters, at most 2 per turn). Only works while her "
          "reply window is open.",
          {"body": {"type": "string", "minLength": 1, "maxLength": MAX_TEXT_CHARS}}, ["body"]),
    _tool("send_meal_feedback",
          "Send the fixed-format numbers reply (each meal vs its share of her targets) for a meal log of today, "
          "right after log_meal. Use the meal_log_id log_meal returned.",
          {"meal_log_id": {"type": ["integer", "string"]}}, ["meal_log_id"]),
    _tool("send_plan_pdf",
          "Send the saved meal plan for a date to her as a PDF on WhatsApp. Save it with save_meal_plan first. "
          "The PDF is the whole reply: it ends your turn, so send no text before or after it.",
          {"date": _PLAN_DATE}, ["date"]),
    # --- control ---
    _tool("flag_for_coach",
          "Hand something to her human coach: pain or injury, medical questions, distress, or anything you "
          "shouldn't answer yourself.",
          {"reason": {"type": "string", "minLength": 3, "maxLength": 1000}}, ["reason"]),
    _tool("no_reply",
          "End the turn NOW: nothing runs after it. Call it only when you have finished and will send nothing "
          "(more), e.g. she said only 'ok' or 'thanks', or your reply was already sent. Never as a placeholder.",
          {"reason": {"type": "string", "maxLength": 300}}),
]

SCHEMAS_BY_NAME = {schema["name"]: schema for schema in SCHEMAS}
