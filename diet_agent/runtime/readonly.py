"""A read-only Supabase client for dry runs.

ReadOnlySupabase wraps a real supabase-py client:
- table(name).select(...) chains run against the real database;
- insert / upsert / update / delete never reach it: they're captured in
  `proxy.writes` and answered with fake rows (the payload plus a large fake
  `id` and `created_at`), and any chain after them (.eq, .select, .execute)
  works;
- later selects see those fake rows too (read-your-writes), as long as the
  query only uses plain filters (eq, neq, gt, gte, lt, lte, in_, is_, match);
  order and limit are re-applied after merging. Captured updates and deletes
  also apply to fake rows (not to real ones);
- rpc() runs only read functions (READ_RPCS); others are captured;
- storage.from_(bucket): uploads, removals and signed URLs are captured (a
  fake URL comes back); downloads and listings pass through.

Fake ids start at FAKE_ID_START so `id > cutoff` and `order id desc` treat
them as the newest rows."""
import copy
import itertools
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

READ_RPCS = frozenset({"search_conversation"})
FAKE_ID_START = 9_000_000_000
FAKE_URL = "https://dry-run.invalid/"
MERGEABLE_FILTERS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in_", "is_", "match"})
PASSIVE = frozenset({"order", "limit", "single", "maybe_single", "select"})


class _Response:
    def __init__(self, data: Any, count: Optional[int] = None):
        self.data = data
        self.count = count


def _same(a: Any, b: Any) -> bool:
    return a == b or (a is not None and b is not None and str(a) == str(b))


def _compare(a: Any, b: Any) -> Optional[int]:
    if a is None or b is None:
        return None
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        a, b = str(a), str(b)
    return (a > b) - (a < b)


def _matches(row: Dict[str, Any], filters: List[tuple]) -> bool:
    for op, args in filters:
        if op == "match":
            if not all(_same(row.get(k), v) for k, v in args[0].items()):
                return False
            continue
        column, value = args[0], args[1] if len(args) > 1 else None
        actual = row.get(column)
        if op == "eq" and not _same(actual, value):
            return False
        if op == "neq" and _same(actual, value):
            return False
        if op == "in_" and not any(_same(actual, v) for v in value):
            return False
        if op == "is_":
            wanted = None if str(value).lower() == "null" else str(value).lower() == "true"
            if actual is not wanted and actual != wanted:
                return False
        if op in ("gt", "gte", "lt", "lte"):
            cmp = _compare(actual, value)
            if cmp is None or not {"gt": cmp > 0, "gte": cmp >= 0, "lt": cmp < 0, "lte": cmp <= 0}[op]:
                return False
    return True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _Select:
    """A real select builder, watched: records filters, order, limit and
    single so fake rows can be merged in on execute."""

    def __init__(self, proxy: "ReadOnlySupabase", table: str, real: Any):
        self._proxy, self._table, self._real = proxy, table, real
        self._filters: List[tuple] = []
        self._orders: List[tuple] = []
        self._limit: Optional[int] = None
        self._single: Optional[str] = None
        self._mergeable = True

    def order(self, column: str, *args, desc: bool = False, **kwargs):
        self._real = self._real.order(column, *args, desc=desc, **kwargs)
        self._orders.append((column, desc))
        return self

    def limit(self, n: int, *args, **kwargs):
        self._real = self._real.limit(n, *args, **kwargs)
        self._limit = n
        return self

    def single(self):
        self._single = "single"
        return self

    def maybe_single(self):
        self._single = "maybe_single"
        return self

    @property
    def not_(self):
        self._real = self._real.not_
        self._mergeable = False
        return self

    def __getattr__(self, name: str):
        attr = getattr(self._real, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            self._real = attr(*args, **kwargs)
            if name in MERGEABLE_FILTERS:
                self._filters.append((name, args))
            elif name not in PASSIVE:
                self._mergeable = False
            return self

        return call

    def execute(self):
        response = self._real.execute()
        rows = list(response.data or []) if response is not None else []
        count = getattr(response, "count", None)
        fakes = [copy.deepcopy(r) for r in self._proxy._rows.get(self._table, []) if _matches(r, self._filters)] \
            if self._mergeable else []
        if fakes:
            rows += fakes
            for column, desc in reversed(self._orders):
                rows.sort(key=lambda r: (r.get(column) is None, _sort_key(r.get(column))), reverse=desc)
            if self._limit is not None:
                rows = rows[: self._limit]
            if count is not None:
                count += len(fakes)
        if self._single:
            if not rows:
                return None if self._single == "maybe_single" else _Response(None, count)
            return _Response(rows[0], count)
        return _Response(rows, count)


def _sort_key(value: Any):
    try:
        return (0, float(value), "")
    except (TypeError, ValueError):
        return (1, 0.0, str(value))


class _Write:
    """A captured insert / upsert / update / delete. Filter and modifier
    calls are recorded and return self; execute() records the write and
    answers with fake rows."""

    def __init__(self, proxy: "ReadOnlySupabase", table: str, op: str, payload: Any, options: Dict[str, Any]):
        self._proxy, self._table, self._op = proxy, table, op
        self._payload, self._options = payload, options
        self._filters: List[tuple] = []
        self._single: Optional[str] = None

    def single(self):
        self._single = "single"
        return self

    def maybe_single(self):
        self._single = "maybe_single"
        return self

    @property
    def not_(self):
        return self

    def __getattr__(self, name: str):
        def call(*args, **kwargs):
            if name in MERGEABLE_FILTERS:
                self._filters.append((name, args))
            return self
        return call

    def execute(self):
        self._proxy.writes.append({
            "table": self._table, "op": self._op, "payload": copy.deepcopy(self._payload),
            "filters": [(op, list(args)) for op, args in self._filters], "options": dict(self._options),
        })
        rows = getattr(self._proxy, f"_{self._op}")(self._table, self._payload, self._filters, self._options)
        if self._single:
            return _Response(rows[0] if rows else None)
        return _Response(rows)


class _Table:
    def __init__(self, proxy: "ReadOnlySupabase", name: str):
        self._proxy, self._name = proxy, name

    def select(self, *args, **kwargs):
        return _Select(self._proxy, self._name, self._proxy._real.table(self._name).select(*args, **kwargs))

    def insert(self, payload: Any, **options):
        return _Write(self._proxy, self._name, "insert", payload, options)

    def upsert(self, payload: Any, **options):
        return _Write(self._proxy, self._name, "upsert", payload, options)

    def update(self, payload: Any, **options):
        return _Write(self._proxy, self._name, "update", payload, options)

    def delete(self, **options):
        return _Write(self._proxy, self._name, "delete", None, options)


class _RpcCall:
    def __init__(self, data: Any = None):
        self._data = data

    def __getattr__(self, name: str):
        return lambda *args, **kwargs: self

    def execute(self):
        return _Response(self._data)


class _Bucket:
    CAPTURED = ("upload", "update", "remove", "move", "copy", "create_signed_url", "create_signed_urls",
                "create_signed_upload_url", "upload_to_signed_url")

    def __init__(self, proxy: "ReadOnlySupabase", bucket: str):
        self._proxy, self._bucket = proxy, bucket

    def __getattr__(self, name: str):
        if name not in self.CAPTURED:
            return getattr(self._proxy._real.storage.from_(self._bucket), name)

        def call(*args, **kwargs):
            self._proxy.writes.append({
                "table": f"storage:{self._bucket}", "op": name,
                "payload": [a if isinstance(a, (str, int, float, dict, list)) else f"<{type(a).__name__}>"
                            for a in args],
                "filters": [], "options": {k: v for k, v in kwargs.items() if isinstance(v, (str, int, dict))},
            })
            path = args[0] if args and isinstance(args[0], str) else kwargs.get("path") or "file"
            url = f"{FAKE_URL}{self._bucket}/{path}"
            if name == "create_signed_url":
                return {"signedURL": url, "signedUrl": url, "signed_url": url}
            if name == "create_signed_urls":
                return [{"path": p, "signedURL": f"{FAKE_URL}{self._bucket}/{p}", "signedUrl": f"{FAKE_URL}{self._bucket}/{p}"}
                        for p in (args[0] if args else [])]
            return {"path": path, "Key": f"{self._bucket}/{path}"}

        return call


class _Storage:
    def __init__(self, proxy: "ReadOnlySupabase"):
        self._proxy = proxy

    def from_(self, bucket: str) -> _Bucket:
        return _Bucket(self._proxy, bucket)

    def get_bucket(self, bucket: str):
        return self._proxy._real.storage.get_bucket(bucket)


class ReadOnlySupabase:
    def __init__(self, real: Any):
        self._real = real
        self.writes: List[Dict[str, Any]] = []
        self._rows: Dict[str, List[Dict[str, Any]]] = {}
        self._ids = itertools.count(FAKE_ID_START)
        self.storage = _Storage(self)

    def table(self, name: str) -> _Table:
        return _Table(self, name)

    from_ = table

    def rpc(self, fn: str, params: Optional[Dict[str, Any]] = None, *args, **kwargs):
        if fn in READ_RPCS:
            return self._real.rpc(fn, params or {}, *args, **kwargs)
        self.writes.append({"table": f"rpc:{fn}", "op": "rpc", "payload": copy.deepcopy(params),
                            "filters": [], "options": {}})
        return _RpcCall(None)

    def __getattr__(self, name: str):
        raise AttributeError(f"ReadOnlySupabase has no {name!r} (only table, rpc and storage)")

    # --- the fake rows ------------------------------------------------------

    def _new_row(self, table: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        row = {"id": next(self._ids), "created_at": _now()}
        row.update(copy.deepcopy(payload))
        self._rows.setdefault(table, []).append(row)
        return copy.deepcopy(row)

    def _insert(self, table, payload, filters, options):
        payloads = payload if isinstance(payload, list) else [payload]
        return [self._new_row(table, p) for p in payloads]

    def _upsert(self, table, payload, filters, options):
        payloads = payload if isinstance(payload, list) else [payload]
        conflict = [c.strip() for c in str(options.get("on_conflict") or "id").split(",") if c.strip()]
        out = []
        for p in payloads:
            existing = None
            if all(c in p for c in conflict):
                existing = next((r for r in self._rows.get(table, [])
                                 if all(_same(r.get(c), p[c]) for c in conflict)), None)
            if existing is not None:
                existing.update(copy.deepcopy(p))
                out.append(copy.deepcopy(existing))
            else:
                out.append(self._new_row(table, p))
        return out

    def _update(self, table, payload, filters, options):
        matched = [r for r in self._rows.get(table, []) if filters and _matches(r, filters)]
        for row in matched:
            row.update(copy.deepcopy(payload))
        if matched:
            return [copy.deepcopy(r) for r in matched]
        row = {args[0]: args[1] for op, args in filters if op == "eq" and len(args) > 1}
        row.update(copy.deepcopy(payload))
        return [row]

    def _delete(self, table, payload, filters, options):
        rows = self._rows.get(table, [])
        removed = [r for r in rows if filters and _matches(r, filters)]
        self._rows[table] = [r for r in rows if r not in removed]
        return removed
