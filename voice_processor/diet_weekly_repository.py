"""Supabase reads and writes for the weekly diet voice note: `diet_weekly_notes`
(diet/summaries_schema.sql) and the few other rows it needs."""
import os
from datetime import date
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv()


def _is_duplicate(error: Exception) -> bool:
    return "duplicate key" in str(error) or "23505" in str(error)


class DietWeeklyRepository:
    def __init__(self, client: Optional[Client] = None):
        self.client = client or create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])

    def get(self, user_id: str, week_start: date) -> Optional[Dict[str, Any]]:
        rows = (self.client.table("diet_weekly_notes").select("*").eq("user_id", user_id)
                .eq("week_start", week_start.isoformat()).limit(1).execute().data)
        return rows[0] if rows else None

    def create(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """None when that week already has a row (another run got there first)."""
        try:
            return self.client.table("diet_weekly_notes").insert(row).execute().data[0]
        except Exception as error:
            if _is_duplicate(error):
                return None
            raise

    def update(self, note_id: int, fields: Dict[str, Any]) -> None:
        self.client.table("diet_weekly_notes").update(fields).eq("id", note_id).execute()

    def get_weight_week(self, user_id: str, week_start: date) -> Optional[Dict[str, Any]]:
        rows = (self.client.table("weight_weeks").select("*").eq("user_id", user_id)
                .eq("week_start", week_start.isoformat()).limit(1).execute().data)
        return rows[0] if rows else None

    def latest_weight(self, user_id: str) -> Optional[float]:
        rows = (self.client.table("weight_logs").select("weight_kg").eq("user_id", user_id)
                .order("measured_on", desc=True).limit(1).execute().data)
        return float(rows[0]["weight_kg"]) if rows else None

    def get_profile_json(self, user_id: str) -> Optional[Dict[str, Any]]:
        rows = self.client.table("user_profiles").select("profile").eq("user_id", user_id).limit(1).execute().data
        return rows[0].get("profile") if rows else None
