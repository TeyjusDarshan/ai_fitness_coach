# Weekly plan review — build contract

Shared spec for the four parallel work streams (A–D). Design and the reasons
behind it: the vault note "Automatic Weekly Plan Review and Voice Note".
**Do not change a name, shape or value in this file without the planner's
say-so** — the other streams code against it.

## What the feature does
When a client's plan has no workouts left, the plan is closed and progressed
by the existing engine, the existing AI Coach agent reviews each new strength
session and its changes are applied automatically, and she gets a ~30 s
Tanglish voice note about the 1–3 changes that matter. The coach sees
everything in Monitor clients and can undo any AI change.

## Global rules
- `voice_processor` may import `backend.*` (the VM runs from the repo root;
  the modules used need only supabase/anthropic/pydantic/dotenv). Never import
  Flask code (`backend.app`, `backend.controllers.*`, `backend.auth`) from
  `voice_processor` or from `backend/plan_review/`.
- Tests never call Claude, ElevenLabs, Sarvam, WhatsApp, Kafka or Supabase —
  mock them. Run tests with
  `/Users/joey/Desktop/Repos/ai_fitness_coach/.venv/bin/python -m pytest -q -m "not integration"`.
  Baseline before any change: 817 passed.
- The migration (`backend/plan_review/schema.sql`) is written, **not applied**.
- Env `PLAN_REVIEW_MODE` = `shadow` (default) | `live`.

## Constants — `backend/plan_review/contract.py` (stream A, phase 0)
```python
FEEDBACK_WAIT = timedelta(hours=10)        # max wait after the last session is completed
NO_QUESTIONS_GRACE = timedelta(hours=1)    # no question round yet: wait this long for her to share
BACKFILL_WINDOW = timedelta(hours=24)      # closed plans without a review row, younger than this, get one
STALE_AFTER = timedelta(minutes=30)        # queued/processing rows older than this are republished
MAX_HIGHLIGHTS = 3
MAX_NOTE_WORDS = 80
DELIVERY_START = time(8, 0)                # her local time
DELIVERY_END = time(20, 0)
TARGET_PROGRESSION_REVIEW = "progression_review"

MODE_SHADOW, MODE_LIVE = "shadow", "live"
def review_mode() -> str: ...              # PLAN_REVIEW_MODE, anything but "live" -> "shadow"

# engine reason codes (session_exercises.progression_reason)
REASON_INJURY = "injury"        # injury multiplier < 1 (painful joint loaded)
REASON_MISSED = "missed"        # session not completed or exercise coach-skipped: carried forward
REASON_HARD = "hard"            # RPE 10, missing RPE with short sets, or short sets: down
REASON_EASY = "easy"            # RPE 6: up
REASON_ADVANCED = "advanced"    # RPE 8 (or unrated + hit), held two weeks: up (incl. swap to progression)
REASON_HELD = "held"            # RPE 8 (or unrated + hit), not yet two weeks: unchanged
REASON_PERIOD = "period"        # day had only period history: carried forward unchanged
ENGINE_REASONS = (...all of the above...)

# triggers (plan_reviews.trigger)
TRIGGER_LAST_MISSED = "last_missed"
TRIGGER_ANSWERS_DONE = "answers_done"
TRIGGER_TIMEOUT = "timeout"
TRIGGER_NO_QUESTIONS = "no_questions"
TRIGGER_BACKFILL = "backfill"   # plan was closed by someone else (lazy close, coach) and has no review yet

# plan_reviews.status / delivery_status
STATUS_QUEUED, STATUS_PROCESSING, STATUS_READY, STATUS_FAILED = "queued", "processing", "ready", "failed"
DELIVERY_PENDING, DELIVERY_SENDING, DELIVERY_SENT = "pending", "sending", "sent"
DELIVERY_IN_APP, DELIVERY_SKIPPED_SHADOW, DELIVERY_FAILED = "in_app", "skipped_shadow", "failed"

# exercise_suggestions.status additions
SUGGESTION_AUTO_APPLIED = "auto_applied"
SUGGESTION_UNDONE = "undone"
```

## Schema — `backend/plan_review/schema.sql` (stream A, phase 0; NOT applied)
- `session_exercises`: add `source_session_exercise_id int4 null references
  session_exercises(id) on delete set null` (indexed) — the row progression
  learned from; add `progression_reason varchar null check (… ENGINE_REASONS)`.
  Both null for rows not made by `create_progressed_plan`.
- `exercise_suggestions`: replace `exercise_suggestions_status_check` with the
  old values + `auto_applied`, `undone`.
- `coach_suggestion_runs`: add `plan_review_id int4 null references
  plan_reviews(id) on delete set null` (indexed). Null = coach clicked.
- New `plan_reviews` (RLS off, like the other per-user tables):
  `id` identity PK; `user_id` text FK user_profiles cascade; `source_plan_id`
  int4 FK plans cascade **unique** (the plan that ended); `new_plan_id` int4
  FK plans set null (indexed); `trigger` varchar check (5 triggers); `mode`
  check (shadow, live); `status` check (queued, processing, ready, failed)
  default queued; `changes` jsonb default '[]'; `highlights` jsonb default
  '[]'; `note_text` text; `audio_url` text; `delivery_status` check (pending,
  sending, sent, in_app, skipped_shadow, failed) default pending;
  `deliver_after`, `deliver_by`, `delivered_at`, `seen_at` timestamptz;
  `error` text; `created_at`, `updated_at` timestamptz default now(). Index
  (`user_id`, `created_at`).

## Readiness — `backend/plan_review/readiness.py` (stream A)
```python
@dataclass(frozen=True)
class Readiness:
    ready: bool
    trigger: Optional[str]          # a TRIGGER_* when ready
    resolved: bool                  # every session completed or missed
    due_at: Optional[datetime]      # completed case, not ready: completed_at + FEEDBACK_WAIT

def plan_ready_to_progress(sessions, rounds_by_session_id, now, today) -> Readiness
```
- `sessions`: dicts with `id`, `day_number`, `scheduled_date` (ISO str),
  `completed_at` (ISO str | None). `rounds_by_session_id`: {session_id:
  [{"status", "expires_at"}]} from `session_clarifications`. `now` aware UTC;
  `today` = `app_today()`.
- No sessions, or any session neither completed nor missed
  (`is_session_missed`) → not ready, not resolved.
- Last session = max (`scheduled_date`, `day_number`). Not completed → ready,
  `last_missed`.
- Completed at T: `now >= T + FEEDBACK_WAIT` → `timeout`; else rounds exist and
  none is open-and-unexpired (`status == "open" and expires_at > now`) →
  `answers_done`; else no rounds and `now >= T + NO_QUESTIONS_GRACE` →
  `no_questions`; else not ready with `due_at = T + FEEDBACK_WAIT`.

## WorkoutPlanRepository additions (stream A)
- `create_progressed_plan` writes `source_session_exercise_id` and
  `progression_reason` on every new strength row (logic unchanged otherwise).
- `complete_session` **no longer calls `mark_plan_completed`**. Its
  `plan_completed` key now means "every session of the plan is resolved"
  (the PWA's summary message keeps working).
- `get_unfinished_plan` lazy-closes only when `plan_ready_to_progress(...).ready`
  (fallback while the VM timer isn't running; the sweep then backfills the
  review). It also returns `"readiness": Readiness` in its dict.
- `feedback_rounds(session_ids) -> Dict[int, List[dict]]`.
- `list_unfinished_plans(user_id=None) -> List[{"plan": row, "sessions": [...]}]`
  (sessions with `id, day_number, scheduled_date, completed_at, kind`).
- `list_recently_closed_plans(since, user_id=None) -> List[plan rows]`
  (`completed = true and completed_at >= since`).
- Dashboard (`backend/app.py`, `_dashboard_body`): new key
  `next_plan_pending: bool` = readiness.resolved and the plan is still unfinished.

## Coach-agent apply/undo — `backend/coach_agent/apply.py` (stream A, phase 0)
```python
class ApplyError(Exception):  # .message (str), shown to the coach; HTTP 409
def apply_suggestion(plan_repo, coach_repo, exercise_repo, suggestion: dict, status: str = "accepted") -> dict
def undo_suggestion(plan_repo, coach_repo, exercise_repo, suggestion: dict) -> dict
```
- `apply_suggestion`: exactly today's `accept_suggestion` checks and writes
  (pending only, workout scheduled, no set logs, unchanged since `before`;
  skip / adjust / progress / regress), then status = `status`. Returns the
  `exercise_update` dict the controller returns today. The controller is
  refactored to call it (behaviour and responses unchanged).
- `undo_suggestion`: status must be `auto_applied` or `accepted`; workout
  still scheduled; no set logs; the row still matches what was applied (skip
  → `skipped`; else exercise_id/sets/reps == proposed). Restores `before`
  (unskip, or prescription + swap back to `before.exercise_id`), status →
  `undone`. Returns the same `exercise_update` shape.
- `CoachAgentRepository.save_run(..., plan_review_id: Optional[int] = None)`.

## Change list — `backend/plan_review/changes.py` (stream B)
`build_changes(...) -> List[dict]`, one entry per strength slot of the new
plan plus one per cardio session whose level changed:
```json
{
  "kind": "strength",
  "session_id": 1, "day_number": 1, "session_exercise_id": 10,
  "before": {"exercise_id": 3, "name": "Squat", "sets": 3, "reps": "10"},   // source row, or null
  "engine": {"exercise_id": 4, "name": "Box squat", "sets": 3, "reps": "12", "reason": "injury"},
  "after":  {"exercise_id": 4, "name": "Box squat", "sets": 3, "reps": "12", "skipped": false},
  "ai": null | {"suggestion_id": 7, "action": "regress", "reason": "…", "evidence": [{"source","quote","date","verified"}], "status": "auto_applied"},
  "loaded_joints": ["knee"],
  "changed": true          // after differs from before (exercise, sets, reps or skipped)
}
{"kind": "cardio", "session_id": 2, "day_number": 2,
 "before": {"rounds": 1, "work_seconds": 30}, "after": {"rounds": 1, "work_seconds": 40}, "changed": true}
```
In shadow mode `after` is what *would* apply (engine + every non-keep AI
suggestion) and `ai.status` is `pending`.

## Highlights — `backend/plan_review/highlights.py` (stream C, pure)
`select_highlights(changes, painful_joints: List[str]) -> List[dict]` (≤ MAX_HIGHLIGHTS):
```json
{"rank": 1, "kind": "injury" | "ai_swap" | "ai_skip" | "ai_adjust" | "pain_no_change" | "quiet_week",
 "session_exercise_id": 10 | null, "exercise_name": "Box squat", "before_exercise_name": "Squat" | null,
 "detail": "3x10 → 3x12" | null, "reason_en": "knee pain", "quote": "her exact words" | null, "joint": "knee" | null}
```
Only `changed` strength entries count. Order: (1) pain — engine reason
`injury`, or any AI non-keep change on an exercise whose `loaded_joints`
meet `painful_joints`; (2) AI `progress`/`regress` swaps, quoted ones first;
(3) AI `skip`; (4) AI `adjust` with a quote; (5) AI `adjust` without one.
Never: AI keep, other engine reasons, cardio. Cut at MAX_HIGHLIGHTS. If a
painful joint has no pain highlight and there is room → one `pain_no_change`.
Nothing at all → a single `quiet_week`.

## Note — `backend/plan_review/note.py` + `prompts.py` (stream C)
`write_note(highlights, client_name, gender, user_id) -> Tuple[str, str]`
(text, model): `claude-sonnet-5-5` (env `PLAN_REVIEW_NOTE_MODEL`), structured
output `{text}`, server-side refusal fallback like `backend/client_summary/agent.py`,
`ai_usage` feature `plan_review_note`; over MAX_NOTE_WORDS → one shortening
pass (`plan_review_note_shorten`). Tanglish, greeting by gender as the workout
summary ("Hi ma" / "Hi pa" / "Hi"), from last week → next week, exercise
names in English exactly as given, one plain reason each, no questions, no
closing, no audio tags. `fallback_note(highlights, gender) -> str`: fixed
Tanglish template used when Claude fails.

## Delivery window — `backend/plan_review/delivery.py` (stream C, pure)
`delivery_window(ready_at, tz_name) -> Tuple[datetime, datetime]` (UTC
`deliver_after`, `deliver_by`): local time in [08:00, 20:00) → (ready_at, today
20:00); before 08:00 → (today 08:00, today 20:00); else (tomorrow 08:00,
tomorrow 20:00). Bad/missing zone → `Asia/Kolkata`.

## Repository — `backend/plan_review/repository.py` (stream B)
`PlanReviewRepository(client)`: `queue(user_id, source_plan_id, trigger, mode)
-> Optional[row]` (insert, None on unique conflict); `get(review_id)`;
`get_by_source(source_plan_id)`; `update(review_id, fields)`;
`claim_delivery(review_id) -> bool` (pending → sending, conditional);
`stale(before) -> rows` (queued/processing, updated_at < before);
`due_deliveries() -> rows` (ready, live, pending);
`latest_for_plan(new_plan_id) -> Optional[row]` (ready, live);
`list_for_user(user_id, limit=5) -> rows` (newest first);
`mark_seen(review_id) -> row` (sets seen_at only when null).
Stream D codes against these names (mocked in its tests).

## Pipeline — stream B
- `voice_processor/progression_jobs.py` (systemd `progression-jobs.timer`,
  every 15 min; `--due`, `--dry-run`, `--user-id`; unit files + README section
  in `voice_processor/deploy/`). Each pass: (1) every unfinished plan whose
  readiness is ready → `queue(...)`, publish if inserted; (2) closed plans from
  `list_recently_closed_plans(now - BACKFILL_WINDOW)` with no review row →
  queue `backfill`, publish; (3) `stale(now - STALE_AFTER)` → republish;
  (4) `due_deliveries()`: past `deliver_by` → `in_app`; at/after
  `deliver_after` with an open reply window (`whatsapp_reply_windows`) and a
  `whatsapp_number` → `claim_delivery`, send audio, `sent`/`failed`; closed
  window → leave pending. Publishing: `backend.kafka_producer`'s
  `send_user_conversation_event(TARGET_PROGRESSION_REVIEW, {"source_plan_id"}, key=user_id)`.
- `voice_processor/plan_review.py` handler (registered in `processors.py` /
  `consumer.py` under `TARGET_PROGRESSION_REVIEW`), payload `{source_plan_id}`:
  row ready → skip; missing → queue `backfill`; → processing;
  `mark_plan_completed(source)` (None is fine); new plan = unfinished plan with
  `parent_plan_id = source` (none → failed `no_new_plan`); refresh client
  summary (`summarize_client`, errors logged); per new strength session:
  `build_context` → `agent.suggest` → `validate_suggestions` → `save_run(...,
  plan_review_id)`; live → `apply_suggestion(..., status="auto_applied")` for
  every non-keep (an `ApplyError` is recorded, not fatal); per-session agent
  failure → recorded in `error`, engine plan kept; `build_changes` →
  `select_highlights` → `write_note` (fallback on failure); live → TTS via
  `voice.generate_voice_note_at(text, f"plan_{new_plan_id}/plan_review.ogg",
  usage={"feature": "plan_review_tts", ...}, prefer_elevenlabs=True)` and
  `delivery_window`; shadow → no TTS, `skipped_shadow`; → ready.

## API — stream D (new files, **not registered** in `backend/app.py`)
- `backend/controllers/plan_review_controller.py` (`plan_review_bp`):
  `GET /api/users/<user_id>/plan-review` (`require_auth`, own user) →
  `{"review": null | {"id", "new_plan_id", "note_text", "audio_url", "seen_at",
  "changes": [changed strength entries, client-safe: names, sets, reps, skipped,
  reason code, ai.reason]}}` — the live, ready review whose `new_plan_id` is her
  current unfinished plan. `POST /api/plan-reviews/<id>/seen` (own) → `{"id", "seen_at"}`.
- `backend/controllers/admin_plan_review_controller.py` (`admin_plan_review_bp`,
  `require_admin`): `GET /api/admin/users/<user_id>/plan-reviews?limit=5` →
  `{"reviews": [full rows, each change's ai.status overlaid with the
  suggestion's current status]}`; `POST /api/admin/exercise-suggestions/<id>/undo`
  → `undo_suggestion`; 404 / 409 (`ApplyError.message`) / 200 `{"id", "status": "undone", "exercise": {...}}`.

## Screens — stream D
- Dashboard: `next_plan_pending` → "Your next week is being prepared" card in
  place of the Today card's next-workout content.
- Dashboard: the review (from `GET …/plan-review`) when `seen_at` is null — a
  card with the audio player and the list of changes in plain English; marked
  seen once shown. English strings.
- Monitor clients: a Weekly review card per client (latest first): trigger,
  mode, status, error, note text + play, delivery status / time / seen, the
  highlights marked, every changed entry (before → engine → after, reason
  label, AI action + reason + quote) and Undo on AI changes.
