"""Constants shared by every part of the weekly plan review (see CONTRACT.md)."""
import os
from datetime import time, timedelta

FEEDBACK_WAIT = timedelta(hours=10)        # max wait after the last session is completed
NO_QUESTIONS_GRACE = timedelta(hours=1)    # no question round yet: wait this long for her to share
BACKFILL_WINDOW = timedelta(hours=24)      # closed plans without a review row, younger than this, get one
STALE_AFTER = timedelta(minutes=30)        # queued/processing rows older than this are republished
MAX_HIGHLIGHTS = 3                         # changes the voice note talks about
MAX_NOTE_WORDS = 80                        # the voice note's length cap
DELIVERY_START = time(8, 0)                # her local time: earliest we send
DELIVERY_END = time(20, 0)                 # her local time: latest we send
TARGET_PROGRESSION_REVIEW = "progression_review"  # Kafka `target` on user-conversation

MODE_SHADOW, MODE_LIVE = "shadow", "live"


def review_mode() -> str:
    """PLAN_REVIEW_MODE: `live` applies and delivers; anything else is `shadow`."""
    return MODE_LIVE if os.getenv("PLAN_REVIEW_MODE", "").strip().lower() == MODE_LIVE else MODE_SHADOW


# Engine reason codes (session_exercises.progression_reason).
REASON_INJURY = "injury"        # injury multiplier < 1 (painful joint loaded)
REASON_MISSED = "missed"        # session not completed or exercise coach-skipped: carried forward
REASON_HARD = "hard"            # RPE 10, missing RPE with short sets, or short sets: down
REASON_EASY = "easy"            # RPE 6: up
REASON_ADVANCED = "advanced"    # RPE 8 (or unrated + hit), held two weeks: up (incl. swap to progression)
REASON_HELD = "held"            # RPE 8 (or unrated + hit), not yet two weeks: unchanged
REASON_PERIOD = "period"        # day had only period history: carried forward unchanged
ENGINE_REASONS = (
    REASON_INJURY, REASON_MISSED, REASON_HARD, REASON_EASY,
    REASON_ADVANCED, REASON_HELD, REASON_PERIOD,
)

# plan_reviews.trigger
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
