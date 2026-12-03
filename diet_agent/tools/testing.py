"""In-memory fakes for testing the tools (no network): a tiny supabase
client, and fake memory / plans / diet repo / weight repo / WhatsApp, plus
make_ctx to build a ToolContext from them."""
import copy
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from diet_agent.contracts import SHADOW, ClientProfile, ToolContext

UNIQUE = {"agent_actions": ("idempotency_key",)}


class _Query:
    def __init__(self, db: "FakeSupabase", table: str):
        self.db, self.table = db, table
        self.filters: List[Any] = []
        self.op, self.payload = "select", None
        self._order: Optional[tuple] = None
        self._limit: Optional[int] = None
        self._negate = False

    # --- verbs ---
    def select(self, *_args, **_kwargs):
        self.op = "select"
        return self

    def insert(self, rows):
        self.op, self.payload = "insert", rows
        return self

    def update(self, fields):
        self.op, self.payload = "update", fields
        return self

    def delete(self):
        self.op = "delete"
        return self

    # --- filters ---
    def _add(self, test):
        negate, self._negate = self._negate, False
        self.filters.append((lambda row: not test(row)) if negate else test)
        return self

    @property
    def not_(self):
        self._negate = True
        return self

    def eq(self, column, value):
        return self._add(lambda row: row.get(column) == value)

    def neq(self, column, value):
        return self._add(lambda row: row.get(column) != value)

    def in_(self, column, values):
        values = list(values)
        return self._add(lambda row: row.get(column) in values)

    def gte(self, column, value):
        return self._add(lambda row: row.get(column) is not None and str(row.get(column)) >= str(value))

    def lte(self, column, value):
        return self._add(lambda row: row.get(column) is not None and str(row.get(column)) <= str(value))

    def is_(self, column, value):
        assert value == "null"
        return self._add(lambda row: row.get(column) is None)

    def order(self, column, desc=False):
        self._order = (column, desc)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "insert":
            new = self.payload if isinstance(self.payload, list) else [self.payload]
            out = []
            for row in new:
                row = copy.deepcopy(row)
                for column in UNIQUE.get(self.table, ()):
                    if any(existing.get(column) == row.get(column) for existing in rows):
                        raise Exception('duplicate key value violates unique constraint (23505)')
                self.db.next_id += 1
                row.setdefault("id", self.db.next_id)
                row.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                rows.append(row)
                out.append(copy.deepcopy(row))
            return SimpleNamespace(data=out)
        matched = [row for row in rows if all(test(row) for test in self.filters)]
        if self.op == "update":
            for row in matched:
                row.update(copy.deepcopy(self.payload))
            return SimpleNamespace(data=copy.deepcopy(matched))
        if self.op == "delete":
            self.db.tables[self.table] = [row for row in rows if row not in matched]
            return SimpleNamespace(data=copy.deepcopy(matched))
        if self._order:
            column, desc = self._order
            matched = sorted(matched, key=lambda row: (row.get(column) is None, row.get(column)), reverse=desc)
        if self._limit is not None:
            matched = matched[: self._limit]
        return SimpleNamespace(data=copy.deepcopy(matched))


class FakeSupabase:
    def __init__(self, tables: Optional[Dict[str, List[Dict[str, Any]]]] = None):
        self.tables = copy.deepcopy(tables or {})
        self.next_id = 1000

    def table(self, name: str) -> _Query:
        return _Query(self, name)


class FakeDietRepo:
    """Holds meal logs with nested items, like DietRepository returns them."""

    def __init__(self, logs: Optional[List[Dict[str, Any]]] = None, profile: Optional[Dict[str, Any]] = None):
        self.logs = copy.deepcopy(logs or [])
        self.profile = profile or {"name": "Priya", "gender": "female", "diet_setup": {"goal": "lose"}}
        self.next_id = 500
        self.calls: List[tuple] = []

    def _id(self):
        self.next_id += 1
        return self.next_id

    def create_meal_log(self, user_id, logged_for, source="app"):
        log = {"id": self._id(), "user_id": user_id, "logged_for": logged_for.isoformat(), "source": source,
               "status": "processing", "created_at": datetime.now(timezone.utc).isoformat(), "meal_log_items": [],
               "skipped_meals": []}
        self.logs.append(log)
        self.calls.append(("create_meal_log", log["id"]))
        return {k: v for k, v in log.items() if k != "meal_log_items"}

    def _log(self, meal_log_id):
        return next((log for log in self.logs if log["id"] == meal_log_id), None)

    def update_meal_log(self, meal_log_id, fields):
        self.calls.append(("update_meal_log", meal_log_id))
        self._log(meal_log_id).update(fields)

    def finish_meal_log(self, meal_log_id, fields):
        self.calls.append(("finish_meal_log", meal_log_id))
        log = self._log(meal_log_id)
        if log["status"] != "processing":
            return False
        log.update(fields)
        return True

    def replace_items(self, meal_log_id, items):
        self.calls.append(("replace_items", meal_log_id))
        log = self._log(meal_log_id)
        log["meal_log_items"] = [
            {**{k: v for k, v in item.items() if k != "ingredients"}, "id": self._id(), "meal_log_id": meal_log_id,
             "meal_log_item_ingredients": [{**line, "default_grams": line["grams"]}
                                           for line in item.get("ingredients") or []]}
            for item in items
        ]

    def get_meal_log(self, meal_log_id):
        log = self._log(meal_log_id)
        return {k: v for k, v in log.items() if k != "meal_log_items"} if log else None

    def get_meal_log_detail(self, meal_log_id):
        return copy.deepcopy(self._log(meal_log_id))

    def list_meal_logs(self, user_id, start, end):
        return copy.deepcopy([log for log in self.logs if log["user_id"] == user_id and log["status"] != "discarded"
                              and start.isoformat() <= log["logged_for"] <= end.isoformat()])

    def get_item(self, item_id):
        for log in self.logs:
            for item in log.get("meal_log_items") or []:
                if item["id"] == item_id:
                    return {**copy.deepcopy(item), "meal_logs": {
                        "user_id": log["user_id"], "status": log["status"], "logged_for": log["logged_for"]}}
        return None

    def update_item(self, item_id, fields):
        self.calls.append(("update_item", item_id))
        for log in self.logs:
            for item in log.get("meal_log_items") or []:
                if item["id"] == item_id:
                    item.update(fields)

    def delete_item(self, item_id):
        self.calls.append(("delete_item", item_id))
        for log in self.logs:
            log["meal_log_items"] = [item for item in log.get("meal_log_items") or [] if item["id"] != item_id]

    def set_item_ingredients(self, item_id, rows):
        self.calls.append(("set_item_ingredients", item_id))

    def get_targets(self, user_id):
        return None

    def get_profile_basics(self, user_id):
        return self.profile

    def reference_ingredients(self):
        return []


class FakeWeightRepo:
    def __init__(self, window_open: bool = True, profile: Optional[Dict[str, Any]] = None,
                 readings: Optional[List[Dict[str, Any]]] = None):
        self.window_open = window_open
        self.profile = profile
        self.readings = list(readings or [])
        self.upserts: List[Dict[str, Any]] = []

    def reply_window_open(self, phone):
        return bool(phone) and self.window_open

    def get_profile(self, user_id):
        return self.profile

    def list_readings(self, user_id, start, end):
        return [row for row in self.readings if start.isoformat() <= row["measured_on"] <= end.isoformat()]

    def first_reading(self, user_id):
        return self.readings[0] if self.readings else None

    def list_weeks(self, user_id, limit=104):
        return []

    def list_changes(self, user_id):
        return []

    def upsert_reading(self, row):
        self.upserts.append(row)
        return {**row, "id": len(self.upserts)}


class FakeMemory:
    def __init__(self, facts: Optional[List[Dict[str, Any]]] = None):
        self.facts = list(facts or [])
        self.outbound: List[Dict[str, Any]] = []

    def record_outbound(self, user_id, kind, text, agent_run_id=None, shadow=False, meta=None):
        self.outbound.append({"user_id": user_id, "kind": kind, "text": text, "agent_run_id": agent_run_id,
                              "shadow": shadow, "meta": meta})
        return len(self.outbound)

    def active_facts(self, user_id, today):
        return list(self.facts)

    def add_fact(self, user_id, topic, fact, quote, source, source_message_id=None, expires_on=None,
                 replaces_fact_id=None):
        fact_id = 900 + len(self.facts)
        self.facts.append({"id": fact_id, "topic": topic, "fact": fact})
        return {"ok": True, "fact_id": fact_id}

    def search(self, user_id, query, limit=5):
        return []

    def latest_summary(self, user_id):
        return None


class FakePlans:
    def __init__(self):
        self.saved: List[tuple] = []
        self.sent: List[tuple] = []

    def get_plan(self, user_id, plan_date, shadow):
        return None

    def save_plan(self, user_id, plan_date, kind, items, run_id, shadow):
        self.saved.append((user_id, plan_date, kind, items, run_id, shadow))
        return {"ok": True, "plan_id": len(self.saved), "checks": [], "after_totals": {}}

    def send_plan(self, user_id, plan_date, shadow, send_document):
        self.sent.append((user_id, plan_date, shadow))
        if not shadow:
            send_document("https://example.invalid/plan.pdf", "plan.pdf", "Your plan")
        return {"ok": True, "pdf_path": f"{user_id}/{plan_date}.pdf", "sent": not shadow}


class FakeWhatsApp:
    def __init__(self):
        self.texts: List[tuple] = []
        self.documents: List[tuple] = []

    def send_text(self, to, body):
        self.texts.append((to, body))

    def send_document(self, to, link, filename, caption):
        self.documents.append((to, link, filename, caption))


def make_ctx(mode: str = SHADOW, user_id: str = "u1", today: date = date(2026, 12, 3), supabase=None,
             diet_repo=None, weight_repo=None, memory=None, plans=None, whatsapp=None, turn_key: str = "m1",
             targets: Optional[Dict[str, Any]] = None, phone: Optional[str] = "919000000001",
             agent: str = "all") -> ToolContext:
    """agent: `logger` / `planner` for that agent's tools; `all` (tests) for every tool."""
    profile = ClientProfile(user_id=user_id, name="Priya", phone_number=phone, timezone="Asia/Kolkata",
                            diet_enabled=True, diet_setup={"goal": "lose"}, nutrition_targets=targets)
    return ToolContext(
        user_id=user_id, profile=profile, mode=mode, run_id=7, turn_key=turn_key, today=today,
        memory=memory or FakeMemory(), plans=plans or FakePlans(), supabase=supabase or FakeSupabase(),
        diet_repo=diet_repo or FakeDietRepo(), weight_repo=weight_repo or FakeWeightRepo(),
        whatsapp=whatsapp or FakeWhatsApp(), agent=agent,
    )
