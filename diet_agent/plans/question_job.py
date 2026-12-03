"""The 8 pm question: "what will you eat tomorrow?", once a day, to each
diet-tracking client at 20:00 in her own time zone (user_profiles.timezone).
Her answer comes back through the router to the diet agent, which builds
tomorrow's plan from it.

A systemd timer on the VM (voice_processor/deploy/diet-plan-question.*) runs
this every 15 minutes:

    python -m diet_agent.plans.question_job --due

Off unless DIET_AGENT_PLAN_QUESTION_ENABLED is on (the run logs a line and
exits). Without --due, every client is asked now (manual runs). Options:
--dry-run (print each decision; nothing stored, sent or recorded),
--user-id (one client only).

For each client with diet tracking on and the diet setup done:
1. Not 20:00–20:45 her time (with --due) -> `not_due`.
2. plan_date = her tomorrow. A meal_plan_questions row for it already
   exists -> `already_handled` (one question per client per day).
3. Shadow mode (DIET_AGENT_MODE) -> row `shadow`, nothing sent.
   Live and her WhatsApp reply window open -> the row is saved `pending`
   first (so a crash can't send twice), the text is sent -> `sent`, or
   `failed`. Live and the window closed (or no number) ->
   `skipped_window_closed` (only paid templates could be sent then).
4. `sent` and `shadow` questions are recorded in her conversation
   (memory.record_outbound, kind `event`) so the agent knows it asked.
"""
import argparse
import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from diet.dates import now_in
from diet_agent.contracts import LIVE, PLAN_QUESTION_ENV, SHADOW, agent_mode, flag

logger = logging.getLogger(__name__)

QUESTION_TEXT = "Naalaikku enna saapida plan pannirukeenga? Voice note-la sollunga 🙂"
QUESTION_TIME = time(20, 0)
DUE_WINDOW_MINUTES = 45

PENDING, SENT, SHADOW_STATUS, SKIPPED_WINDOW_CLOSED, FAILED = (
    "pending", "sent", "shadow", "skipped_window_closed", "failed",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def is_due(local_now: datetime) -> bool:
    start = local_now.replace(hour=QUESTION_TIME.hour, minute=QUESTION_TIME.minute, second=0, microsecond=0)
    return start <= local_now < start + timedelta(minutes=DUE_WINDOW_MINUTES)


def event_text(plan_date: date) -> str:
    return f"8 pm question: {QUESTION_TEXT} (plan for {plan_date.isoformat()})"


class QuestionRepository:
    """The few queries the job needs, over an injected supabase client."""

    def __init__(self, supabase: Any):
        self.client = supabase

    def recipients(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        query = (self.client.table("user_profiles").select("user_id, name, whatsapp_number, timezone")
                 .eq("diet_enabled", True).not_.is_("diet_setup", "null"))
        if user_id:
            query = query.eq("user_id", user_id)
        return query.order("user_id").execute().data

    def get_question(self, user_id: str, plan_date: date) -> Optional[Dict[str, Any]]:
        rows = (self.client.table("meal_plan_questions").select("*").eq("user_id", user_id)
                .eq("plan_date", plan_date.isoformat()).limit(1).execute().data)
        return rows[0] if rows else None

    def create_question(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """None when that (user, plan_date) already has one: another run got there first."""
        try:
            return self.client.table("meal_plan_questions").insert(row).execute().data[0]
        except Exception as error:
            if "duplicate key" in str(error) or "23505" in str(error):
                return None
            raise

    def update_question(self, question_id: int, fields: Dict[str, Any]) -> None:
        self.client.table("meal_plan_questions").update(fields).eq("id", question_id).execute()

    def reply_window(self, phone_number: str) -> Optional[Dict[str, Any]]:
        rows = (self.client.table("whatsapp_reply_windows").select("*").eq("phone_number", phone_number)
                .limit(1).execute().data)
        return rows[0] if rows else None


def _default_sender() -> Callable[[str, str], None]:
    from whatsapp_client import WhatsAppClient
    return WhatsAppClient().send_text


def _default_memory(supabase: Any):
    from diet_agent.memory import SupabaseMemoryStore
    return SupabaseMemoryStore(supabase)


def ask_client(repo: QuestionRepository, client: Dict[str, Any], local_now: datetime, mode: str,
               get_sender: Callable[[], Callable[[str, str], None]], get_memory: Callable[[], Any],
               dry_run: bool = False) -> str:
    """Handle one client whose question is due; returns what happened."""
    user_id = client["user_id"]
    plan_date = local_now.date() + timedelta(days=1)
    if repo.get_question(user_id, plan_date):
        return "already_handled"

    phone = client.get("whatsapp_number")
    window = repo.reply_window(phone) if mode == LIVE and phone else None
    if mode == SHADOW:
        status = SHADOW_STATUS
    elif window and window.get("window_open"):
        status = SENT
    else:
        status = SKIPPED_WINDOW_CLOSED

    if dry_run:
        print(f"{user_id} ({client.get('timezone')}, {local_now:%Y-%m-%d %H:%M}): plan_date={plan_date} "
              f"mode={mode} window_open={bool(window and window.get('window_open'))} -> {status}")
        return status

    base = {"user_id": user_id, "plan_date": plan_date.isoformat()}
    if status != SENT:
        error = None if phone or status == SHADOW_STATUS else "no WhatsApp number"
        if repo.create_question({**base, "status": status, "error": error}) is None:
            return "already_handled"
    else:
        row = repo.create_question({**base, "status": PENDING})
        if row is None:
            return "already_handled"
        try:
            get_sender()(phone, QUESTION_TEXT)
        except Exception as error:
            logger.exception("Failed to send the 8 pm question to user_id=%s", user_id)
            repo.update_question(row["id"], {"status": FAILED, "error": str(error)[:500]})
            return FAILED
        repo.update_question(row["id"], {"status": SENT, "sent_at": _now()})

    if status in (SENT, SHADOW_STATUS):
        try:
            get_memory().record_outbound(user_id, "event", event_text(plan_date), shadow=mode == SHADOW)
        except Exception:
            logger.exception("Could not record the 8 pm question in user_id=%s's conversation", user_id)
    logger.info("8 pm question for user_id=%s (plan for %s): %s", user_id, plan_date, status)
    return status


def run(supabase: Any, due: bool = True, dry_run: bool = False, user_id: Optional[str] = None,
        memory: Any = None, sender: Optional[Callable[[str, str], None]] = None,
        now_fn: Callable[[Optional[str]], datetime] = now_in) -> Dict[str, int]:
    """One pass over every recipient; a count per outcome."""
    if not flag(PLAN_QUESTION_ENV):
        logger.info("8 pm plan question is off (%s not set); nothing to do.", PLAN_QUESTION_ENV)
        return {}
    repo = QuestionRepository(supabase)
    mode = agent_mode()
    cache: Dict[str, Any] = {"sender": sender, "memory": memory}

    def get_sender():
        if cache["sender"] is None:
            cache["sender"] = _default_sender()
        return cache["sender"]

    def get_memory():
        if cache["memory"] is None:
            cache["memory"] = _default_memory(supabase)
        return cache["memory"]

    counts: Dict[str, int] = {}
    for client in repo.recipients(user_id):
        try:
            local_now = now_fn(client.get("timezone"))
            if due and not is_due(local_now):
                outcome = "not_due"
                if dry_run:
                    print(f"{client['user_id']} ({client.get('timezone')}, {local_now:%H:%M}): not due")
            else:
                outcome = ask_client(repo, client, local_now, mode, get_sender, get_memory, dry_run)
        except Exception:
            logger.exception("8 pm question failed for user_id=%s", client.get("user_id"))
            outcome = FAILED
        counts[outcome] = counts.get(outcome, 0) + 1
    logger.info("8 pm plan question (%s, %s): %s", "due" if due else "now", mode, counts)
    return counts


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Ask diet clients at 8 pm what they'll eat tomorrow.")
    parser.add_argument("--due", action="store_true", help="only clients whose 20:00 just passed (the timer)")
    parser.add_argument("--dry-run", action="store_true", help="print decisions; store, send and record nothing")
    parser.add_argument("--user-id", help="only this client")
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv()
    if not flag(PLAN_QUESTION_ENV):
        logger.info("8 pm plan question is off (%s not set); nothing to do.", PLAN_QUESTION_ENV)
        return
    from supabase import create_client
    supabase = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    run(supabase, due=args.due, dry_run=args.dry_run, user_id=args.user_id)


if __name__ == "__main__":
    main()
