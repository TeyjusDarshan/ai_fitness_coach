"""Supabase reads and writes for the daily 22:00 food text
(voice_processor/diet_daily.py): the `diet_daily_summaries` table, plus the
recipients, reply window, meal logs and latest weight it reads, which come
from the weight and diet repositories."""
import os
from datetime import date
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from supabase import Client, create_client

from diet.repository import DietRepository
from diet.weight.repository import WeightRepository

load_dotenv()

TABLE = "diet_daily_summaries"


class DietDailyRepository:
    def __init__(self, client: Optional[Client] = None):
        self.client = client or create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
        self.weight = WeightRepository(self.client)
        self.diet = DietRepository(self.client)

    # --- what the summary reads -------------------------------------------

    def list_clients(self, user_id: Optional[str] = None) -> List[Dict[str, Any]]:
        return self.weight.list_tracked_profiles(user_id)

    def reply_window_open(self, phone_number: Optional[str]) -> bool:
        return self.weight.reply_window_open(phone_number)

    def list_logs(self, user_id: str, day: date) -> List[Dict[str, Any]]:
        return self.diet.list_meal_logs(user_id, day, day)

    def latest_weight(self, user_id: str) -> Optional[float]:
        rows = (self.client.table("weight_logs").select("weight_kg").eq("user_id", user_id)
                .order("measured_on", desc=True).limit(1).execute().data)
        return float(rows[0]["weight_kg"]) if rows else None

    # --- diet_daily_summaries ---------------------------------------------

    def get_summary(self, user_id: str, day: date) -> Optional[Dict[str, Any]]:
        rows = (self.client.table(TABLE).select("*").eq("user_id", user_id)
                .eq("summary_date", day.isoformat()).limit(1).execute().data)
        return rows[0] if rows else None

    def create_summary(self, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Insert a summary row; None when one already exists for that
        (user, day): another run got there first."""
        try:
            return self.client.table(TABLE).insert(row).execute().data[0]
        except Exception as error:
            if "duplicate key" in str(error) or "23505" in str(error):
                return None
            raise

    def update_summary(self, summary_id: int, fields: Dict[str, Any]) -> None:
        self.client.table(TABLE).update(fields).eq("id", summary_id).execute()
