"""A tiny in-memory stand-in for the supabase client, used by the memory
tests (imported by the other memory_*_test.py files), plus a mocked
Anthropic client."""
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

UNIQUE = {
    "conversation_messages": [("whatsapp_message_id",)],
    "conversation_summaries": [("user_id", "version")],
}
DEFAULTS = {
    "conversation_messages": {"shadow": False, "english_text": None, "meta": None},
    "client_facts": {"superseded_by": None, "removed_at": None, "expires_on": None},
}
BASE_TIME = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)


class _Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.op, self.payload = "select", None
        self.filters, self.order_by, self.limit_n = [], None, None

    def select(self, *_args, **_kw):
        self.op = "select"
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def eq(self, col, val):
        self.filters.append(lambda r: r.get(col) == val)
        return self

    def neq(self, col, val):
        self.filters.append(lambda r: r.get(col) != val)
        return self

    def gt(self, col, val):
        self.filters.append(lambda r: r.get(col) is not None and r.get(col) > val)
        return self

    def gte(self, col, val):
        self.filters.append(lambda r: r.get(col) is not None and r.get(col) >= val)
        return self

    def lt(self, col, val):
        self.filters.append(lambda r: r.get(col) is not None and r.get(col) < val)
        return self

    def in_(self, col, vals):
        vals = list(vals)
        self.filters.append(lambda r: r.get(col) in vals)
        return self

    def is_(self, col, val):
        assert val == "null"
        self.filters.append(lambda r: r.get(col) is None)
        return self

    def order(self, col, desc=False):
        self.order_by = (col, desc)
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    def _matching(self):
        rows = self.db.tables.setdefault(self.table, [])
        return [r for r in rows if all(f(r) for f in self.filters)]

    def execute(self):
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "insert":
            out = []
            for item in (self.payload if isinstance(self.payload, list) else [self.payload]):
                row = {**DEFAULTS.get(self.table, {}), **copy.deepcopy(item)}
                for cols in UNIQUE.get(self.table, []):
                    if all(row.get(c) is not None for c in cols) and any(
                            all(r.get(c) == row.get(c) for c in cols) for r in rows):
                        raise RuntimeError(f"duplicate key {cols}")
                self.db.next_id += 1
                row.setdefault("id", self.db.next_id)
                row.setdefault("created_at", (BASE_TIME + timedelta(minutes=self.db.next_id)).isoformat())
                rows.append(row)
                out.append(copy.deepcopy(row))
            return SimpleNamespace(data=out)
        matched = self._matching()
        if self.op == "update":
            for r in matched:
                r.update(copy.deepcopy(self.payload))
            return SimpleNamespace(data=copy.deepcopy(matched))
        if self.order_by:
            col, desc = self.order_by
            matched = sorted(matched, key=lambda r: r.get(col), reverse=desc)
        if self.limit_n is not None:
            matched = matched[: self.limit_n]
        return SimpleNamespace(data=copy.deepcopy(matched))


class FakeSupabase:
    def __init__(self):
        self.tables = {}
        self.next_id = 0
        self.rpc_calls = []
        self.rpc_result = []

    def table(self, name):
        return _Query(self, name)

    def rpc(self, name, params):
        self.rpc_calls.append((name, params))
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.rpc_result))

    def rows(self, name):
        return self.tables.setdefault(name, [])


def fake_claude(parsed):
    """A mocked Anthropic client whose beta.messages.parse returns `parsed`."""
    client = MagicMock()
    client.beta.messages.parse.return_value = SimpleNamespace(
        parsed_output=parsed, stop_reason="end_turn", stop_details=None, model="claude-test",
        usage=SimpleNamespace(input_tokens=100, output_tokens=50, cache_read_input_tokens=0,
                              cache_creation_input_tokens=0),
    )
    return client


def make_store(client=None, tz="Asia/Kolkata"):
    from diet_agent.memory import SupabaseMemoryStore

    db = FakeSupabase()
    db.rows("user_profiles").append({"user_id": "u1", "timezone": tz})
    return db, SupabaseMemoryStore(db, anthropic_client=client or MagicMock())


def test_fake_supabase_basics():
    db = FakeSupabase()
    db.table("t").insert({"a": 1}).execute()
    db.table("t").insert({"a": 2}).execute()
    assert [r["a"] for r in db.table("t").select("*").gt("a", 1).execute().data] == [2]
