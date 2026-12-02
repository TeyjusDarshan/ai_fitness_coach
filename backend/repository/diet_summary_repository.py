"""Reads for the coach's diet-summaries card: `diet_daily_summaries` and
`diet_weekly_notes` (diet/summaries_schema.sql)."""
import os
from datetime import date
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from supabase import Client, create_client

load_dotenv()

WEEKLY_COLUMNS = ("id, week_start, weight_week_id, status, mode, full_days, flags, fact_sheet, script, "
                  "audio_url, model, error, created_at, sent_at")
DAILY_COLUMNS = "id, summary_date, status, text, flags, error, sent_at"


class DietSummaryRepository:
    def __init__(self, client: Optional[Client] = None):
        self.client = client or create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])

    def user_exists(self, user_id: str) -> bool:
        rows = self.client.table("user_profiles").select("user_id").eq("user_id", user_id).limit(1).execute().data
        return bool(rows)

    def list_weekly_notes(self, user_id: str, limit: int) -> List[Dict[str, Any]]:
        """Her weekly notes, newest week first."""
        return (self.client.table("diet_weekly_notes").select(WEEKLY_COLUMNS).eq("user_id", user_id)
                .order("week_start", desc=True).limit(limit).execute().data)

    def list_daily_summaries(self, user_id: str, start_date: date) -> List[Dict[str, Any]]:
        """Her daily texts from `start_date` on, newest first."""
        return (self.client.table("diet_daily_summaries").select(DAILY_COLUMNS).eq("user_id", user_id)
                .gte("summary_date", start_date.isoformat()).order("summary_date", desc=True)
                .execute().data)
