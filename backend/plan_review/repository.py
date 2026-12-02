"""Supabase reads and writes for the weekly plan review: the `plan_reviews`
table (one row per plan that ended) and the reads the pipeline needs around
it. Built on an existing Supabase client, like CoachAgentRepository.
"""
import os
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from supabase import Client, create_client

from backend.plan_review.contract import (
    DELIVERY_PENDING,
    DELIVERY_SENDING,
    MODE_LIVE,
    STATUS_PROCESSING,
    STATUS_QUEUED,
)

TABLE = "plan_reviews"

# A plan's sessions with what build_changes needs: the exercises (names,
# loaded joints) and, on a new plan's rows, what progression learned from.
PLAN_SESSIONS_SELECT = (
    "id, plan_id, day_number, scheduled_date, completed_at, kind, cardio_rounds, cardio_work_seconds, "
    "session_exercises(id, exercise_id, sets, reps, skipped, source_session_exercise_id, progression_reason, "
    "exercises(name, exercise_loaded_joints(joint_load, joints(name))))"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PlanReviewRepository:
    def __init__(self, client: Optional[Client] = None):
        self.client = client or create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])

    def _table(self):
        return self.client.table(TABLE)

    # ---------- plan_reviews ----------

    def queue(self, user_id: str, source_plan_id: int, trigger: str, mode: str) -> Optional[Dict[str, Any]]:
        """Insert a queued review. None when the plan already has one (the
        source_plan_id unique key), so racing sweeps queue it once."""
        rows = (
            self._table()
            .upsert(
                {"user_id": user_id, "source_plan_id": source_plan_id, "trigger": trigger, "mode": mode,
                 "status": STATUS_QUEUED},
                on_conflict="source_plan_id", ignore_duplicates=True,
            )
            .execute()
            .data
        )
        return rows[0] if rows else None

    def get(self, review_id: int) -> Optional[Dict[str, Any]]:
        rows = self._table().select("*").eq("id", review_id).limit(1).execute().data
        return rows[0] if rows else None

    def get_by_source(self, source_plan_id: int) -> Optional[Dict[str, Any]]:
        rows = self._table().select("*").eq("source_plan_id", source_plan_id).limit(1).execute().data
        return rows[0] if rows else None

    def reviewed_source_plan_ids(self, plan_ids: Iterable[int]) -> Set[int]:
        """Which of these plans already have a review row (any status)."""
        ids = sorted(set(plan_ids))
        if not ids:
            return set()
        rows = self._table().select("source_plan_id").in_("source_plan_id", ids).execute().data
        return {row["source_plan_id"] for row in rows}

    def update(self, review_id: int, fields: Dict[str, Any]) -> None:
        self._table().update({**fields, "updated_at": _now()}).eq("id", review_id).execute()

    def claim_delivery(self, review_id: int) -> bool:
        """pending -> sending, only if it is still pending: one sender wins."""
        rows = (
            self._table()
            .update({"delivery_status": DELIVERY_SENDING, "updated_at": _now()})
            .eq("id", review_id)
            .eq("delivery_status", DELIVERY_PENDING)
            .execute()
            .data
        )
        return bool(rows)

    def stale(self, before: datetime) -> List[Dict[str, Any]]:
        """Queued / processing reviews nobody touched since `before`: the
        event was lost or the handler died, so the sweep republishes it."""
        return (
            self._table()
            .select("*")
            .in_("status", [STATUS_QUEUED, STATUS_PROCESSING])
            .lt("updated_at", before.isoformat())
            .execute()
            .data
        )

    def due_deliveries(self) -> List[Dict[str, Any]]:
        """Ready live reviews whose voice note hasn't been sent yet."""
        return (
            self._table()
            .select("*")
            .eq("status", "ready")
            .eq("mode", MODE_LIVE)
            .eq("delivery_status", DELIVERY_PENDING)
            .execute()
            .data
        )

    def latest_for_plan(self, new_plan_id: int) -> Optional[Dict[str, Any]]:
        """The live, ready review that produced this plan."""
        rows = (
            self._table()
            .select("*")
            .eq("new_plan_id", new_plan_id)
            .eq("status", "ready")
            .eq("mode", MODE_LIVE)
            .order("created_at", desc=True)
            .limit(1)
            .execute()
            .data
        )
        return rows[0] if rows else None

    def list_for_user(self, user_id: str, limit: int = 5) -> List[Dict[str, Any]]:
        return (
            self._table().select("*").eq("user_id", user_id).order("created_at", desc=True).limit(limit).execute().data
        )

    def mark_seen(self, review_id: int) -> Dict[str, Any]:
        """Set seen_at the first time only; returns the row either way."""
        self._table().update({"seen_at": _now()}).eq("id", review_id).is_("seen_at", "null").execute()
        return self.get(review_id)

    # ---------- reads around a review ----------

    def get_plan(self, plan_id: int) -> Optional[Dict[str, Any]]:
        rows = self.client.table("plans").select("*").eq("id", plan_id).limit(1).execute().data
        return rows[0] if rows else None

    def unfinished_child_plan(self, source_plan_id: int) -> Optional[Dict[str, Any]]:
        """The plan progressed from `source_plan_id` that is still unfinished."""
        rows = (
            self.client.table("plans")
            .select("*")
            .eq("parent_plan_id", source_plan_id)
            .eq("completed", False)
            .order("id", desc=True)
            .limit(1)
            .execute()
            .data
        )
        return rows[0] if rows else None

    def load_plan_sessions(self, plan_id: int) -> List[Dict[str, Any]]:
        return (
            self.client.table("sessions").select(PLAN_SESSIONS_SELECT).eq("plan_id", plan_id)
            .order("day_number").execute().data
        )

    def exercise_names(self, exercise_ids: Iterable[int]) -> Dict[int, str]:
        ids = sorted(set(exercise_ids))
        if not ids:
            return {}
        rows = self.client.table("exercises").select("id, name").in_("id", ids).execute().data
        return {row["id"]: row["name"] for row in rows}

    def painful_joints(self, user_id: str, source_plan_id: int) -> List[str]:
        """Joint names she has pain in now (user_joint_pain) or reported in
        the plan that just ended (workout_comments with category joint_pain)."""
        names: List[str] = []
        pain = self.client.table("user_joint_pain").select("joints(name)").eq("user_id", user_id).execute().data
        names += [(row.get("joints") or {}).get("name") for row in pain]
        session_ids = [
            row["id"] for row in self.client.table("sessions").select("id").eq("plan_id", source_plan_id).execute().data
        ]
        if session_ids:
            comments = (
                self.client.table("workout_comments").select("joints(name)")
                .in_("session_id", session_ids).eq("category", "joint_pain").execute().data
            )
            names += [(row.get("joints") or {}).get("name") for row in comments]
        return sorted({name for name in names if name})

    def get_profile(self, user_id: str) -> Optional[Dict[str, Any]]:
        """name, gender, whatsapp_number and timezone of the client."""
        rows = (
            self.client.table("user_profiles").select("user_id, name, gender, whatsapp_number, timezone")
            .eq("user_id", user_id).limit(1).execute().data
        )
        return rows[0] if rows else None

    def reply_window_open(self, phone_number: Optional[str]) -> bool:
        if not phone_number:
            return False
        rows = (
            self.client.table("whatsapp_reply_windows").select("window_open")
            .eq("phone_number", phone_number).limit(1).execute().data
        )
        return bool(rows) and rows[0].get("window_open") is True
