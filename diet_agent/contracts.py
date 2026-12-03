"""Shared contracts for the diet agent (diet_agent/). Every part of the
package codes against the names, shapes and interfaces here; change them
here first.

Layout (each part owns its files):
- diet_agent/memory/   conversation store, English copies, context builder,
                       compaction, client facts, search      (MemoryStore)
- diet_agent/tools/    the agent's tools, shadow wrappers, idempotency
                       (build_toolset -> Toolset)
- diet_agent/runtime/  the Sonnet tool loop, debounce queue, worker, dry run
- diet_agent/plans/    meal plans, PDF render/send, 8 pm question job, and
                       the coach's view (backend + frontend)  (PlanService)
- diet_agent/plan_math.py  pure day totals / checks / household amounts
- diet_agent/schema.sql    the tables (migrations `diet_agent`,
                           `diet_agent_search_dedupe`)

Safety rules that hold everywhere:
1. `user_id` is bound by code (ToolContext.user_id); no tool takes a user id.
2. Mode comes from DIET_AGENT_MODE: `shadow` (default) or `live`. In shadow
   the agent never writes to her real data (meal_logs, meal_log_items,
   weight_logs) and never sends WhatsApp; those tools record what they would
   have done in agent_actions (shadow=true) and return a simulated result.
   The agent's own memory (conversation_messages, client_facts,
   conversation_summaries, agent_pending, agent_runs, agent_estimates) is
   written in both modes; meal_plans / coach_flags rows are written with
   shadow=true.
3. Every write/send goes through agent_actions with an idempotency key, so a
   redelivered message or a retried turn can't write or send twice.
4. Code computes every number (diet/nutrition.py, plan_math.py); the model
   passes ids (estimate_id, food_option_id, item_id), never nutrients.
"""
import os
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Protocol

# --- configuration --------------------------------------------------------

SHADOW, LIVE = "shadow", "live"


def agent_mode() -> str:
    """DIET_AGENT_MODE, `shadow` unless set to exactly `live`."""
    return LIVE if os.getenv("DIET_AGENT_MODE", SHADOW).strip().lower() == LIVE else SHADOW


def flag(name: str) -> bool:
    """An on/off env switch (1/true/yes/on), off by default."""
    return os.getenv(name, "").strip().lower() in ("1", "true", "yes", "on")


HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"
HELPER_MODEL = HAIKU                          # English copies
COMPACTION_MODEL = os.getenv("DIET_AGENT_COMPACTION_MODEL", SONNET)
PROMPT_CACHE_ENV = "DIET_AGENT_PROMPT_CACHE"   # on unless set to 0/false/off


def prompt_cache_on() -> bool:
    """Prompt caching for the agents' loops (on by default: in a tool loop the
    same prompt is re-read on every call, so cache writes pay for themselves)."""
    return os.getenv(PROMPT_CACHE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


# --- the agents -------------------------------------------------------------
# A Haiku dispatcher reads each turn's new messages and picks the agents
# (none, one or both, logger first). The meal logger (Haiku) logs what she
# ate — working out dishes and their ingredients — and handles corrections,
# skipped meals, weight and lasting facts. The meal planner (Sonnet) plans
# tomorrow's food from her plan and our dish table.
DISPATCHER, LOGGER, PLANNER = "dispatcher", "logger", "planner"
AGENTS = (LOGGER, PLANNER)
DISPATCH_MODEL = os.getenv("DIET_AGENT_DISPATCH_MODEL", HAIKU)
LOGGER_MODEL = os.getenv("DIET_AGENT_LOGGER_MODEL", HAIKU)
PLANNER_MODEL = os.getenv("DIET_AGENT_PLANNER_MODEL", SONNET)
# The model that identifies dishes and their ingredient grams for both agents
# (estimate_dishes -> diet.agent.estimate_meal): Sonnet, like the live router,
# uncached. Effort: the model's own default unless DIET_AGENT_ESTIMATOR_EFFORT
# is set (Haiku was run at "high" for a while).
ESTIMATOR_MODEL = os.getenv("DIET_AGENT_ESTIMATOR_MODEL", SONNET)
ESTIMATOR_EFFORT = os.getenv("DIET_AGENT_ESTIMATOR_EFFORT") or None
AGENT_MODEL = PLANNER_MODEL                   # kept for older imports

LOGGER_TOOLS = (
    "get_day_food", "get_recent_days", "get_weight_status", "get_client_memory",
    "estimate_dishes", "log_meal", "edit_logged_dish", "log_skipped_meal", "record_weight", "remember_fact",
    "send_text", "send_meal_feedback", "flag_for_coach", "no_reply",
)
PLANNER_TOOLS = (
    "get_day_food", "get_recent_days", "get_meal_plan", "search_food_options", "get_client_memory",
    "estimate_dishes", "evaluate_day", "save_meal_plan", "remember_fact",
    "send_text", "send_plan_pdf", "flag_for_coach", "no_reply",
)
AGENT_TOOLS = {LOGGER: LOGGER_TOOLS, PLANNER: PLANNER_TOOLS}
AGENT_MODELS = {LOGGER: LOGGER_MODEL, PLANNER: PLANNER_MODEL}
PLAN_QUESTION_ENV = "DIET_AGENT_PLAN_QUESTION_ENABLED"   # the 8 pm question job, off by default
ENQUEUE_ENV = "DIET_AGENT_ENABLED"             # the router enqueues turns only when on

DEBOUNCE_SECONDS = 90          # quiet gap after her last message
DEBOUNCE_MAX_SECONDS = 300     # never wait longer than this after her first
STALE_RUN_SECONDS = 600        # a turn stuck `running` this long is re-claimed
MAX_TOOL_STEPS = 12            # model calls per turn
SEND_CAP_PER_HOUR = 6          # agent WhatsApp sends per client per hour
MAX_TEXT_CHARS = 1000          # one send_text body

RECENT_MESSAGES_KEEP = 10      # kept word for word after compaction
COMPACT_AFTER_MESSAGES = 40    # compact when more than this since the summary...
COMPACT_AFTER_CHARS = 24000    # ...or this many characters (~6k tokens)
MAX_ACTIVE_FACTS = 50

# ai_usage features
FEATURE_TURN = "diet_agent_turn"              # older runs (one agent)
FEATURE_DISPATCH = "diet_agent_dispatch"
FEATURE_AGENT = {LOGGER: "diet_logger_turn", PLANNER: "diet_planner_turn"}
# estimate_dishes (diet.pipeline.estimate), per agent so the Costs tab can
# split food logging from meal planning (one shared "diet_agent_estimation"
# before 2026-12-03's split).
FEATURE_ESTIMATE = {LOGGER: "diet_logger_estimation", PLANNER: "diet_planner_estimation"}
FEATURE_ENGLISH = "conversation_english"
FEATURE_COMPACTION = "conversation_compaction"

# --- conversation ---------------------------------------------------------

DIRECTIONS = ("in", "out")
KINDS = ("text", "voice", "pdf", "template", "action", "event")
FACT_TOPICS = ("health", "dislike", "preference", "diet_rule", "routine", "event", "other")
FACT_SOURCES = ("agent", "compaction", "coach")
MEALS = ("breakfast", "lunch", "snack", "dinner")
PLAN_KINDS = ("full", "partial", "scratch")


@dataclass
class TurnInput:
    """What one agent turn works on."""
    user_id: str
    trigger: str                         # "messages" | "event"
    message_ids: List[int]               # conversation_messages ids that are new this turn
    turn_key: str                        # stable across retries: f"m{max(message_ids)}" or f"e{event_id}"


@dataclass
class ClientProfile:
    """What code knows about her before the agent runs."""
    user_id: str
    name: Optional[str]
    phone_number: Optional[str]          # user_profiles.whatsapp_number
    timezone: Optional[str]
    diet_enabled: bool
    diet_setup: Optional[Dict[str, Any]]
    nutrition_targets: Optional[Dict[str, Any]]
    gender: Optional[str] = None


@dataclass
class AgentContext:
    """The prompt material built by MemoryStore.build_context (short-term
    memory). `text` is the whole block that goes into the first user message,
    in this order: client facts, conversation summary, recent messages, new
    messages (marked)."""
    text: str
    fact_ids: List[int]
    summary_version: Optional[int]
    message_ids: List[int]


class MemoryStore(Protocol):
    """diet_agent/memory. All methods take the user id from code."""

    def record_inbound(self, user_id: str, kind: str, text: str, whatsapp_message_id: Optional[str],
                       inbound_message_id: Optional[int]) -> Optional[int]:
        """One of her messages -> conversation_messages id (an existing row
        for a redelivered whatsapp_message_id). Never raises."""

    def record_outbound(self, user_id: str, kind: str, text: str, agent_run_id: Optional[int] = None,
                        shadow: bool = False, meta: Optional[Dict[str, Any]] = None) -> Optional[int]:
        """A message we sent (or, shadow=True, the agent would have sent), an
        action line, or an event (e.g. the 8 pm question). Never raises."""

    def fill_english(self, user_id: str) -> int:
        """Write english_text for her messages that lack it (Haiku, one call
        for the batch). Returns how many were filled. Never raises."""

    def build_context(self, user_id: str, new_message_ids: List[int], mode: str,
                      today: date) -> AgentContext:
        """Short-term memory for one turn. Includes shadow=true agent messages
        only when mode is shadow; facts expired before `today` are left out."""

    def maybe_compact(self, user_id: str) -> bool:
        """Fold older messages into a new summary when over the limits (and
        extract lasting facts with checked quotes). True if it compacted."""

    def active_facts(self, user_id: str, today: date) -> List[Dict[str, Any]]:
        """Not superseded, not removed, not expired; oldest first."""

    def add_fact(self, user_id: str, topic: str, fact: str, quote: Optional[str], source: str,
                 source_message_id: Optional[int] = None, expires_on: Optional[date] = None,
                 replaces_fact_id: Optional[int] = None) -> Dict[str, Any]:
        """{ok, fact_id} or {ok: False, error}. The quote must appear in one
        of her inbound messages (case/punctuation/space-insensitive) unless
        source is `coach`; the replaced fact must be hers and gets
        superseded_by; at most MAX_ACTIVE_FACTS active."""

    def remove_fact(self, user_id: str, fact_id: int) -> bool:
        """Coach delete: sets removed_at."""

    def search(self, user_id: str, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """search_conversation RPC: [{id, created_at, direction, text, english_text, rank}]."""

    def latest_summary(self, user_id: str) -> Optional[Dict[str, Any]]:
        ...


# --- meal plans -----------------------------------------------------------

@dataclass
class PlanItem:
    """One row of a saved plan (meal_plans.items is a list of these as dicts).
    source: `planned` (from her own words, via an estimate) or `option`
    (a food_options dish). change: same | more | less | new | removed."""
    meal: str
    source: str
    name: str
    grams: float
    change: str = "same"
    food_option_id: Optional[int] = None
    estimate_id: Optional[int] = None
    estimate_dish_index: Optional[int] = None
    original_grams: Optional[float] = None
    household: Optional[str] = None
    alternative_food_option_id: Optional[int] = None
    alternative_grams: Optional[float] = None
    nutrients: Dict[str, float] = field(default_factory=dict)   # plan_math keys


class PlanService(Protocol):
    """diet_agent/plans."""

    def get_plan(self, user_id: str, plan_date: date, shadow: bool) -> Optional[Dict[str, Any]]:
        ...

    def save_plan(self, user_id: str, plan_date: date, kind: str, items: List[Dict[str, Any]],
                  run_id: Optional[int], shadow: bool) -> Dict[str, Any]:
        """Resolves items (see tools: save_meal_plan input), computes before /
        after totals and checks with plan_math, upserts meal_plans.
        {ok, plan_id, checks, after_totals} or {ok: False, error} — refused
        when that date's plan is already `sent`."""

    def send_plan(self, user_id: str, plan_date: date, shadow: bool,
                  send_document: Callable[[str, str, str], None]) -> Dict[str, Any]:
        """Render the saved plan to PDF, upload to the `meal-plans` bucket,
        and (live) send it via send_document(link, filename, caption); mark
        `sent`. Shadow: render + upload, no send, status stays draft.
        {ok, pdf_path, sent} or {ok: False, error}."""


# --- tools ----------------------------------------------------------------

@dataclass
class ToolContext:
    """Everything a tool may use; built per turn by the runtime."""
    user_id: str
    profile: ClientProfile
    mode: str
    run_id: int
    turn_key: str
    today: date                            # her local date
    memory: MemoryStore
    plans: PlanService
    supabase: Any                          # supabase Client
    diet_repo: Any                         # diet.repository.DietRepository
    weight_repo: Any                       # diet.weight.repository.WeightRepository
    whatsapp: Any                          # whatsapp_client.WhatsAppClient (never called in shadow)
    agent: str = LOGGER                    # which agent's tools and estimator mode
    ended: bool = False                    # set by no_reply / a final send
    sent_count: int = 0
    # Shadow mode: meal logs the live router already made from this turn's
    # messages. Food tools leave them out, so the agent sees her day as it
    # was before these messages (as it would in live mode).
    hidden_meal_log_ids: List[int] = field(default_factory=list)


@dataclass
class ToolResult:
    """What a tool returns to the model (`content`, JSON-able) and to the run
    log. `shadow` marks a simulated write/send."""
    content: Dict[str, Any]
    is_error: bool = False
    shadow: bool = False


class Toolset(Protocol):
    """diet_agent/tools.build_toolset(ctx) returns one of these."""

    def schemas(self) -> List[Dict[str, Any]]:
        """Anthropic tool definitions: [{name, description, input_schema}]."""

    def call(self, name: str, tool_input: Dict[str, Any]) -> ToolResult:
        """Run a tool. Never raises: errors come back as is_error results."""


TOOL_NAMES = (
    # read
    "get_client_context", "get_day_food", "get_recent_days", "get_meal_plan", "search_food_options",
    "get_weight_status", "get_client_memory",
    # compute
    "estimate_dishes", "evaluate_day",
    # write
    "log_meal", "edit_logged_dish", "log_skipped_meal", "save_meal_plan", "record_weight", "remember_fact",
    # reply
    "send_text", "send_meal_feedback", "send_plan_pdf",
    # control
    "flag_for_coach", "no_reply",
)
WRITE_TOOLS = ("log_meal", "edit_logged_dish", "log_skipped_meal", "save_meal_plan", "record_weight",
               "remember_fact", "flag_for_coach")
SEND_TOOLS = ("send_text", "send_meal_feedback", "send_plan_pdf")
ENDING_TOOLS = ("no_reply",)
