"""The diet agent, as the coach sees it in the PWA's /admin "Monitor clients"
tab (all `X-Admin-Key`). Reads the agent's own tables directly (see
diet_agent/schema.sql); never runs the agent or calls a model.

`GET    /api/admin/users/<user_id>/diet-agent` — mode, client facts, the
        latest conversation summary, coach flags, recent turns, plans, 8 pm
        questions and the recent conversation.
`POST   /api/admin/users/<user_id>/client-facts` — a coach fact
        `{topic, fact, expires_on?}`.
`DELETE /api/admin/client-facts/<id>` — the coach removes a fact.
`POST   /api/admin/coach-flags/<id>/resolve`
`GET    /api/admin/meal-plans/<id>/pdf` — a short-lived link to the plan PDF.
"""
import logging
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, request

from ai_usage.prices import usd_inr_rate
from backend.auth import require_admin
from diet_agent.contracts import FACT_TOPICS, MAX_ACTIVE_FACTS, agent_mode

logger = logging.getLogger(__name__)

admin_diet_agent_bp = Blueprint("admin_diet_agent", __name__)

PLAN_BUCKET = "meal-plans"
PDF_URL_SECONDS = 600
MAX_FACT_CHARS = 500
INACTIVE_FACTS_DAYS = 30
INACTIVE_FACTS_LIMIT = 20
RUNS_LIMIT = 20
FLAGS_LIMIT = 20
PLANS_LIMIT = 10
QUESTIONS_LIMIT = 10
MESSAGES_LIMIT = 40

RUN_COLUMNS = ("id, started_at, finished_at, status, trigger, mode, model, agent, cost_usd, input_tokens, output_tokens, "
               "cache_read_tokens, cache_creation_tokens, final_text, error, steps")
PLAN_COLUMNS = ("id, plan_date, kind, status, shadow, checks, before_totals, after_totals, items, pdf_path, run_id, "
                "sent_at, created_at, updated_at")


def _db():
    """The supabase client, looked up per request (the shared repository's)."""
    from backend.controllers.admin_monitor_controller import plan_repo
    return plan_repo.client


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_time(value):
    if not value:
        return None
    try:
        from diet.dates import parse_timestamp
        return parse_timestamp(value)
    except ValueError:
        return None


def fact_status(fact, today: date) -> str:
    if fact.get("removed_at"):
        return "removed"
    if fact.get("superseded_by"):
        return "superseded"
    if fact.get("expires_on") and str(fact["expires_on"]) < today.isoformat():
        return "expired"
    return "active"


def _facts(db, user_id):
    rows = (db.table("client_facts").select("*").eq("user_id", user_id).order("created_at", desc=True)
            .limit(MAX_ACTIVE_FACTS + 200).execute().data)
    today = _now().date()
    cutoff = _now() - timedelta(days=INACTIVE_FACTS_DAYS)
    active, inactive = [], []
    for row in rows:
        status = fact_status(row, today)
        row = {**row, "status": status}
        if status == "active":
            active.append(row)
        else:
            when = _parse_time(row.get("removed_at")) or _parse_time(row.get("created_at"))
            if when is None or when >= cutoff:
                inactive.append(row)
    active.sort(key=lambda r: r.get("created_at") or "")
    return active + inactive[:INACTIVE_FACTS_LIMIT]


def _run(row):
    return {
        "id": row["id"], "started_at": row.get("started_at"), "finished_at": row.get("finished_at"),
        "status": row.get("status"), "agent": row.get("agent"), "trigger": row.get("trigger"), "mode": row.get("mode"),
        "model": row.get("model"), "cost_usd": float(row.get("cost_usd") or 0),
        "tokens": {"input": row.get("input_tokens") or 0, "output": row.get("output_tokens") or 0,
                   "cache_read": row.get("cache_read_tokens") or 0,
                   "cache_creation": row.get("cache_creation_tokens") or 0},
        "final_text": row.get("final_text"), "error": row.get("error"), "steps": row.get("steps") or [],
    }


def _latest(db, table, user_id, order, limit, columns="*"):
    return (db.table(table).select(columns).eq("user_id", user_id).order(order, desc=True).limit(limit)
            .execute().data)


@admin_diet_agent_bp.get("/api/admin/users/<user_id>/diet-agent")
@require_admin
def get_diet_agent(user_id):
    db = _db()
    try:
        summaries = _latest(db, "conversation_summaries", user_id, "version", 1)
        messages = _latest(db, "conversation_messages", user_id, "id", MESSAGES_LIMIT)
        runs = _latest(db, "agent_runs", user_id, "started_at", RUNS_LIMIT, RUN_COLUMNS)
        body = {
            # The worker runs on the VM, not here: its latest run says which
            # mode it is in (this server's env only as a fallback).
            "mode": runs[0].get("mode") if runs and runs[0].get("mode") else agent_mode(),
            "usd_inr_rate": usd_inr_rate(),
            "facts": _facts(db, user_id),
            "summary": summaries[0] if summaries else None,
            "flags": _latest(db, "coach_flags", user_id, "created_at", FLAGS_LIMIT),
            "runs": [_run(r) for r in runs],
            "plans": _latest(db, "meal_plans", user_id, "plan_date", PLANS_LIMIT, PLAN_COLUMNS),
            "questions": _latest(db, "meal_plan_questions", user_id, "plan_date", QUESTIONS_LIMIT),
            # Oldest first, the way a chat reads.
            "messages": list(reversed(messages)),
        }
    except Exception:
        logger.exception("Failed to load the diet agent view for %s", user_id)
        return jsonify({"error": "Failed to load the diet agent."}), 500
    return jsonify(body), 200


@admin_diet_agent_bp.post("/api/admin/users/<user_id>/client-facts")
@require_admin
def add_client_fact(user_id):
    body = request.get_json(silent=True) or {}
    topic = body.get("topic")
    fact = body.get("fact")
    if topic not in FACT_TOPICS:
        return jsonify({"error": f"'topic' must be one of: {', '.join(FACT_TOPICS)}."}), 400
    if not isinstance(fact, str) or not fact.strip():
        return jsonify({"error": "'fact' is required."}), 400
    fact = fact.strip()
    if len(fact) > MAX_FACT_CHARS:
        return jsonify({"error": f"'fact' must be at most {MAX_FACT_CHARS} characters."}), 400
    expires_on = body.get("expires_on")
    if expires_on in (None, ""):
        expires_on = None
    else:
        try:
            expires_on = date.fromisoformat(str(expires_on)).isoformat()
        except ValueError:
            return jsonify({"error": "'expires_on' must be a date (YYYY-MM-DD)."}), 400

    db = _db()
    if not db.table("user_profiles").select("user_id").eq("user_id", user_id).limit(1).execute().data:
        return jsonify({"error": f"Client {user_id} not found."}), 404
    today = _now().date()
    current = (db.table("client_facts").select("id, removed_at, superseded_by, expires_on").eq("user_id", user_id)
               .execute().data)
    if sum(1 for row in current if fact_status(row, today) == "active") >= MAX_ACTIVE_FACTS:
        return jsonify({"error": f"She already has {MAX_ACTIVE_FACTS} facts; remove one first."}), 409
    row = (db.table("client_facts").insert({"user_id": user_id, "topic": topic, "fact": fact, "quote": None,
                                            "source": "coach", "expires_on": expires_on}).execute().data[0])
    return jsonify({"fact": {**row, "status": fact_status(row, today)}}), 201


@admin_diet_agent_bp.delete("/api/admin/client-facts/<int:fact_id>")
@require_admin
def remove_client_fact(fact_id):
    db = _db()
    rows = db.table("client_facts").select("id, removed_at").eq("id", fact_id).limit(1).execute().data
    if not rows:
        return jsonify({"error": "Fact not found."}), 404
    removed_at = rows[0].get("removed_at") or _now().isoformat()
    if not rows[0].get("removed_at"):
        db.table("client_facts").update({"removed_at": removed_at}).eq("id", fact_id).execute()
    return jsonify({"id": fact_id, "removed_at": removed_at}), 200


@admin_diet_agent_bp.post("/api/admin/coach-flags/<int:flag_id>/resolve")
@require_admin
def resolve_coach_flag(flag_id):
    db = _db()
    rows = db.table("coach_flags").select("id, status, resolved_at").eq("id", flag_id).limit(1).execute().data
    if not rows:
        return jsonify({"error": "Flag not found."}), 404
    if rows[0].get("status") == "resolved":
        return jsonify({"id": flag_id, "status": "resolved", "resolved_at": rows[0].get("resolved_at")}), 200
    resolved_at = _now().isoformat()
    db.table("coach_flags").update({"status": "resolved", "resolved_at": resolved_at}).eq("id", flag_id).execute()
    return jsonify({"id": flag_id, "status": "resolved", "resolved_at": resolved_at}), 200


@admin_diet_agent_bp.get("/api/admin/meal-plans/<int:plan_id>/pdf")
@require_admin
def meal_plan_pdf(plan_id):
    db = _db()
    rows = db.table("meal_plans").select("id, pdf_path").eq("id", plan_id).limit(1).execute().data
    if not rows or not rows[0].get("pdf_path"):
        return jsonify({"error": "No PDF for this plan."}), 404
    signed = db.storage.from_(PLAN_BUCKET).create_signed_url(rows[0]["pdf_path"], PDF_URL_SECONDS)
    return jsonify({"url": signed["signedUrl"]}), 200
