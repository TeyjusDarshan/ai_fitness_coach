"""What code knows about her before a turn: contracts.ClientProfile from
user_profiles, and her own date and time (user_profiles.timezone)."""
from datetime import date, datetime
from typing import Any, Optional

from diet.dates import now_in, today_in
from diet_agent.contracts import ClientProfile

PROFILE_COLUMNS = "user_id, name, whatsapp_number, timezone, diet_enabled, diet_setup, nutrition_targets, gender"


def load_profile(supabase: Any, user_id: str) -> Optional[ClientProfile]:
    rows = supabase.table("user_profiles").select(PROFILE_COLUMNS).eq("user_id", user_id).limit(1).execute().data
    if not rows:
        return None
    row = rows[0]
    return ClientProfile(
        user_id=row["user_id"],
        name=row.get("name"),
        phone_number=row.get("whatsapp_number"),
        timezone=row.get("timezone"),
        diet_enabled=bool(row.get("diet_enabled")),
        diet_setup=row.get("diet_setup"),
        nutrition_targets=row.get("nutrition_targets"),
        gender=row.get("gender"),
    )


def local_now(profile: ClientProfile) -> datetime:
    return now_in(profile.timezone)


def local_today(profile: ClientProfile) -> date:
    return today_in(profile.timezone)
