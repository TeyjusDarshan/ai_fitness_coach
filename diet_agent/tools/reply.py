"""Reply tools (WhatsApp sends), run through the idempotency ledger like the
write tools. In shadow mode ctx.whatsapp is never called: the message is
recorded as a shadow conversation row instead."""
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from diet_agent.contracts import MAX_TEXT_CHARS, SEND_CAP_PER_HOUR, ToolContext
from diet_agent.tools.base import (
    visible_logs,
    COUNTED_STATUSES, ToolError, is_shadow, load_estimate, now_iso, require_window, resolve_plan_date,
)
from diet_agent.tools.write import ActionTool

MAX_TEXTS_PER_TURN = 2
SHADOW_PREFIX = "shadow-"


def _agent_sends_last_hour(ctx: ToolContext) -> int:
    """Agent messages to her in the last hour (real ones live; simulated ones
    in shadow, so the simulation hits the cap the same way)."""
    since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    rows = (ctx.supabase.table("conversation_messages").select("id").eq("user_id", ctx.user_id)
            .eq("direction", "out").not_.is_("agent_run_id", "null").eq("shadow", is_shadow(ctx))
            .gte("created_at", since).execute().data)
    return len(rows)


def _require_send_budget(ctx: ToolContext) -> None:
    require_window(ctx)
    if _agent_sends_last_hour(ctx) >= SEND_CAP_PER_HOUR:
        raise ToolError(f"Send cap reached ({SEND_CAP_PER_HOUR} messages in the last hour); don't send more now.")


# --- send_text --------------------------------------------------------------

def _text_prepare(ctx, inp):
    return str(ctx.sent_count), {}


def _text_check(ctx, inp, state):
    body = inp["body"]
    if not body.strip() or len(body) > MAX_TEXT_CHARS:
        raise ToolError(f"body must be 1–{MAX_TEXT_CHARS} characters.")
    if ctx.sent_count >= MAX_TEXTS_PER_TURN:
        raise ToolError(f"At most {MAX_TEXTS_PER_TURN} send_text per turn.")
    _require_send_budget(ctx)


def _text_act(ctx, inp, state, action_id):
    body = inp["body"]
    if is_shadow(ctx):
        message_id = ctx.memory.record_outbound(ctx.user_id, "text", body, ctx.run_id, shadow=True)
        result = {"sent": False, "shadow": True, "message_id": message_id}
    else:
        ctx.whatsapp.send_text(ctx.profile.phone_number, body)
        message_id = ctx.memory.record_outbound(ctx.user_id, "text", body, ctx.run_id)
        result = {"sent": True, "message_id": message_id}
    ctx.sent_count += 1
    return result


def _count_send(ctx):
    ctx.sent_count += 1


# --- send_meal_feedback -----------------------------------------------------

def _parse_log_id(value: Any):
    """An int id, or "shadow-<action id>" from a simulated log_meal."""
    if isinstance(value, int):
        return value, None
    # Models sometimes pass the id still in its JSON quotes: '"shadow-12"'.
    text = str(value).strip().strip('"\'').strip()
    if text.isdigit():
        return int(text), None
    if text.startswith(SHADOW_PREFIX) and text[len(SHADOW_PREFIX):].isdigit():
        return None, int(text[len(SHADOW_PREFIX):])
    raise ToolError(f"'{value}' is not a meal_log_id.")


def _feedback_prepare(ctx, inp):
    log_id, action_id = _parse_log_id(inp["meal_log_id"])
    state: Dict[str, Any] = {"log_id": log_id, "shadow_action_id": action_id}
    if action_id is not None:
        if not is_shadow(ctx):
            raise ToolError("That is a simulated (shadow) log; there is nothing real to give feedback on.")
        rows = (ctx.supabase.table("agent_actions").select("*").eq("id", action_id).eq("user_id", ctx.user_id)
                .eq("tool", "log_meal").eq("shadow", True).limit(1).execute().data)
        if not rows or not rows[0].get("result"):
            raise ToolError(f"No meal log {inp['meal_log_id']}.")
        state["shadow_action"] = rows[0]
        return f"{SHADOW_PREFIX}{action_id}", state
    log = ctx.diet_repo.get_meal_log_detail(log_id)
    if not log or log.get("user_id") != ctx.user_id:
        raise ToolError(f"No meal log {log_id}.")
    state["log"] = log
    return str(log_id), state


def _feedback_check(ctx, inp, state):
    log = state.get("log")
    if log is not None:
        if log.get("status") not in COUNTED_STATUSES:
            raise ToolError("That meal log isn't ready (still processing, failed or removed).")
        if str(log.get("logged_for")) != ctx.today.isoformat():
            raise ToolError("Meal feedback is only for today's food; for other days just say it's noted.")
    _require_send_budget(ctx)


def _goal_and_name(ctx: ToolContext):
    basics = ctx.diet_repo.get_profile_basics(ctx.user_id) or {}
    return (basics.get("diet_setup") or {}).get("goal"), basics.get("name")


def _shadow_feedback_text(ctx: ToolContext, state: Dict[str, Any]) -> Optional[str]:
    """What the feedback would have said (no send)."""
    from voice_processor import meal_feedback   # lazy: pulls in voice_processor.repository

    day = ctx.today
    day_logs: List[Dict[str, Any]] = visible_logs(ctx, day, day)
    if state.get("log") is not None:
        log = state["log"]
    else:
        result = state["shadow_action"]["result"]
        estimate = load_estimate(ctx, result["estimate_id"])
        override = (state["shadow_action"].get("input") or {}).get("meal")
        items = [{**dish, "id": -index - 1, "meal": override or dish.get("meal")}
                 for index, dish in enumerate(estimate.get("dishes") or [])]
        log = {"id": result["meal_log_id"], "status": "ready", "created_at": now_iso(),
               "logged_for": result.get("date"), "skipped_meals": result.get("skipped_meals") or [],
               "meal_log_items": items}
        if result.get("date") != day.isoformat():
            raise ToolError("Meal feedback is only for today's food; for other days just say it's noted.")
        day_logs = day_logs + [log]
    goal, name = _goal_and_name(ctx)
    feedback = meal_feedback.build_feedback(log, day_logs, ctx.profile.nutrition_targets, goal,
                                            ctx.profile.timezone, name=name)
    return feedback["text"]


def _feedback_act(ctx, inp, state, action_id):
    if is_shadow(ctx):
        text = _shadow_feedback_text(ctx, state)
        message_id = ctx.memory.record_outbound(ctx.user_id, "template", text, ctx.run_id, shadow=True,
                                                meta={"meal_log_id": str(inp["meal_log_id"])})
        return {"sent": False, "shadow": True, "text": text, "message_id": message_id}
    from voice_processor import meal_feedback   # lazy: pulls in voice_processor.repository

    feedback = meal_feedback.send_feedback(ctx.diet_repo, ctx.whatsapp, state["log_id"], ctx.user_id,
                                           ctx.profile.phone_number, ctx.profile.timezone,
                                           record=False)  # recorded below, with the run id
    message_id = ctx.memory.record_outbound(ctx.user_id, "template", feedback["text"], ctx.run_id,
                                            meta={"meal_log_id": state["log_id"]})
    return {"sent": True, "text": feedback["text"], "message_id": message_id}


# --- send_plan_pdf ----------------------------------------------------------

def _pdf_prepare(ctx, inp):
    day = resolve_plan_date(ctx, inp["date"])
    return day.isoformat(), {"date": day}


def _pdf_check(ctx, inp, state):
    _require_send_budget(ctx)


def _no_send(link, filename, caption):
    raise RuntimeError("send_document must not be called in shadow mode")


def _pdf_act(ctx, inp, state, action_id):
    day: date = state["date"]
    sent: Dict[str, Any] = {}
    if is_shadow(ctx):
        send_document = _no_send
    else:
        def send_document(link, filename, caption):
            ctx.whatsapp.send_document(ctx.profile.phone_number, link, filename, caption)
            sent.update(filename=filename, caption=caption)
    result = ctx.plans.send_plan(ctx.user_id, day, shadow=is_shadow(ctx), send_document=send_document)
    if not result or not result.get("ok"):
        raise ToolError((result or {}).get("error") or "The plan PDF couldn't be sent.")
    # The PDF is the whole reply: nothing is sent after it (the turn ends here).
    ctx.ended = True
    text = sent.get("caption") or f"Meal plan for {day.isoformat()} (PDF)"
    meta = {"date": day.isoformat(), "pdf_path": result.get("pdf_path"), "filename": sent.get("filename")}
    message_id = ctx.memory.record_outbound(ctx.user_id, "pdf", text, ctx.run_id, shadow=is_shadow(ctx), meta=meta)
    return {**result, "date": day.isoformat(), "message_id": message_id,
            **({"shadow": True, "sent": False} if is_shadow(ctx) else {})}


SEND_ACTIONS = {
    "send_text": ActionTool(_text_prepare, _text_act, _text_check, on_duplicate=_count_send),
    "send_meal_feedback": ActionTool(_feedback_prepare, _feedback_act, _feedback_check),
    "send_plan_pdf": ActionTool(_pdf_prepare, _pdf_act, _pdf_check),
}
