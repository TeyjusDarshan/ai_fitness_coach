"""SupabasePlanService (diet_agent/plans/service.py) and the PDF renderer, against
an in-memory fake of the supabase client. Also home of FakeSupabase, used by
the other plans_*_test.py files."""
import copy
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from diet_agent import plan_math
from diet_agent.plans import SupabasePlanService, meal_table, nutrition_table, render_pdf
from diet_agent.plans.render import title_lines


# --- fake supabase --------------------------------------------------------

UNIQUE = {"meal_plans": ("user_id", "plan_date", "shadow"), "meal_plan_questions": ("user_id", "plan_date")}


class _Not:
    def __init__(self, query):
        self.query = query

    def is_(self, column, value):
        self.query.filters.append(lambda row: row.get(column) is not None)
        return self.query


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters = db, table, []
        self.op, self.payload, self.limit_n, self.on_conflict = "select", None, None, None
        self.not_ = _Not(self)

    def select(self, *_):
        return self

    def eq(self, column, value):
        self.filters.append(lambda row: row.get(column) == value)
        return self

    def in_(self, column, values):
        self.filters.append(lambda row: row.get(column) in values)
        return self

    def order(self, *_, **__):
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    def insert(self, row):
        self.op, self.payload = "insert", row
        return self

    def update(self, fields):
        self.op, self.payload = "update", fields
        return self

    def upsert(self, row, on_conflict=None):
        self.op, self.payload, self.on_conflict = "upsert", row, on_conflict
        return self

    def _match(self):
        return [row for row in self.db.tables.setdefault(self.table, []) if all(f(row) for f in self.filters)]

    def execute(self):
        self.db.calls.append((self.table, self.op))
        rows = self.db.tables.setdefault(self.table, [])
        if self.op == "select":
            found = self._match()
            return SimpleNamespace(data=copy.deepcopy(found[: self.limit_n] if self.limit_n else found))
        if self.op == "update":
            for row in self._match():
                row.update(copy.deepcopy(self.payload))
            return SimpleNamespace(data=copy.deepcopy(self._match()))
        key = UNIQUE.get(self.table)
        clash = [r for r in rows if key and all(r.get(k) == self.payload.get(k) for k in key)]
        if self.op == "insert":
            if clash:
                raise Exception('duplicate key value violates unique constraint (23505)')
            row = {"id": self.db.next_id(), **copy.deepcopy(self.payload)}
            rows.append(row)
            return SimpleNamespace(data=[copy.deepcopy(row)])
        if clash:   # upsert
            clash[0].update(copy.deepcopy(self.payload))
            return SimpleNamespace(data=[copy.deepcopy(clash[0])])
        row = {"id": self.db.next_id(), "created_at": "2026-12-03T10:00:00+00:00", **copy.deepcopy(self.payload)}
        rows.append(row)
        return SimpleNamespace(data=[copy.deepcopy(row)])


class FakeSupabase:
    def __init__(self, tables=None):
        self.tables = copy.deepcopy(tables or {})
        self.calls = []
        self._id = 100
        self.bucket = MagicMock()
        self.bucket.create_signed_url.return_value = {"signedUrl": "https://signed/link"}
        self.storage = MagicMock()
        self.storage.from_.return_value = self.bucket

    def next_id(self):
        self._id += 1
        return self._id

    def table(self, name):
        return _Query(self, name)


# --- data -----------------------------------------------------------------

IDLI = {"id": 1, "name": "Idli", "tamil_name": "இட்லி", "serving_unit": "piece", "serving_quantity": 1,
        "serving_grams": 40, "active": True, "energy_kcal": 130, "protein_g": 4, "carbs_g": 28, "fibre_g": 1.5,
        "fat_g": 0.5, "saturated_fat_g": 0.1}
SUNDAL = {"id": 2, "name": "Chana sundal", "tamil_name": "சுண்டல்", "serving_unit": "cup", "serving_quantity": 1,
          "serving_grams": 150, "active": True, "energy_kcal": 160, "protein_g": 9, "carbs_g": 22, "fibre_g": 7,
          "fat_g": 4, "saturated_fat_g": 0.6}
EGG = {"id": 3, "name": "Boiled egg", "tamil_name": "அவித்த முட்டை", "serving_unit": "piece", "serving_quantity": 1,
       "serving_grams": 50, "active": True, "energy_kcal": 155, "protein_g": 13, "carbs_g": 1, "fibre_g": 0,
       "fat_g": 11, "saturated_fat_g": 3.3}
OLD = {**SUNDAL, "id": 4, "name": "Retired dish", "active": False}
DOSA_DISH = {"dish_name": "Dosa", "dish_name_ta": "தோசை", "quantity": 2, "unit": "piece", "portion_grams": 200,
             "nutrients": {"energy_kcal": 400, "protein_g": 8, "carbs_g": 60, "fibre_g": 3, "fat_g": 12,
                           "saturated_fat_g": 2}}


def tables():
    return {
        "user_profiles": [{"user_id": "u1", "name": "Priya", "nutrition_targets": {"energy_kcal": 1800}},
                          {"user_id": "u2", "name": "Other", "nutrition_targets": None}],
        "food_options": [IDLI, SUNDAL, EGG, OLD],
        "agent_estimates": [{"id": 10, "user_id": "u1", "dishes": [DOSA_DISH]},
                            {"id": 11, "user_id": "u2", "dishes": [DOSA_DISH]}],
        "meal_plans": [],
    }


DAY = date(2026, 12, 4)


@pytest.fixture
def db():
    return FakeSupabase(tables())


def test_save_resolves_options_and_estimates(db):
    service = SupabasePlanService(db)
    items = [
        {"meal": "breakfast", "estimate_id": 10, "dish_index": 0, "grams": 300, "original_grams": 200,
         "change": "more"},
        {"meal": "breakfast", "food_option_id": 1, "grams": 95, "change": "new",
         "alternative_food_option_id": 3, "alternative_grams": 60},
        {"meal": "snack", "food_option_id": 2, "grams": 150, "change": "same"},
    ]
    result = service.save_plan("u1", DAY, "partial", items, run_id=7, shadow=True)
    assert result["ok"], result
    saved = db.tables["meal_plans"][0]
    assert saved["shadow"] is True and saved["status"] == "draft" and saved["run_id"] == 7
    dosa, idli, sundal = saved["items"]
    assert dosa["source"] == "planned" and dosa["name"] == "Dosa" and dosa["estimate_dish_index"] == 0
    assert dosa["household"] == "3 pieces" and dosa["nutrients"]["kcal"] == pytest.approx(600)
    # 95 g of idli snaps to two whole pieces (80 g).
    assert idli["grams"] == 80 and idli["household"] == "2 pieces" and idli["tamil_name"] == "இட்லி"
    assert idli["nutrients"]["kcal"] == pytest.approx(104)
    assert idli["alternative_grams"] == 50 and idli["alternative_household"] == "1 piece"
    assert sundal["household"] == "1 cup"
    # Before: her own plan (dosa at 200 g + sundal), the new idli left out.
    assert saved["before_totals"]["kcal"] == pytest.approx(400 + 240)
    assert result["after_totals"]["kcal"] == pytest.approx(600 + 104 + 240)
    targets = plan_math.day_targets({"energy_kcal": 1800})
    assert result["checks"] == plan_math.check_day(plan_math.sum_rows(i["nutrients"] for i in saved["items"]), targets)
    assert result["failures"] == plan_math.failures(result["checks"])


def test_removed_items_count_before_but_not_after(db):
    items = [{"meal": "lunch", "food_option_id": 2, "grams": 0, "original_grams": 150, "change": "removed"},
             {"meal": "lunch", "food_option_id": 3, "grams": 100, "change": "new"}]
    result = SupabasePlanService(db).save_plan("u1", DAY, "partial", items, None, False)
    assert result["ok"], result
    saved = db.tables["meal_plans"][0]
    assert saved["before_totals"]["kcal"] == pytest.approx(240)
    assert result["after_totals"]["kcal"] == pytest.approx(155)


def test_scratch_has_no_before(db):
    result = SupabasePlanService(db).save_plan(
        "u1", DAY, "scratch", [{"meal": "dinner", "food_option_id": 1, "grams": 120, "change": "new"}], None, True)
    assert result["ok"] and db.tables["meal_plans"][0]["before_totals"] is None


@pytest.mark.parametrize("item, message", [
    ({"meal": "lunch", "estimate_id": 11, "dish_index": 0, "grams": 100}, "estimate 11 not found"),
    ({"meal": "lunch", "food_option_id": 99, "grams": 100}, "food option 99"),
    ({"meal": "lunch", "food_option_id": 4, "grams": 100}, "food option 4"),
    ({"meal": "brunch", "food_option_id": 1, "grams": 100}, "meal must be"),
    ({"meal": "lunch", "food_option_id": 1, "grams": 100, "change": "swap"}, "change must be"),
    ({"meal": "lunch", "estimate_id": 10, "dish_index": 3, "grams": 100}, "dish_index"),
    ({"meal": "lunch", "grams": 100}, "food_option_id or an estimate_id"),
])
def test_save_refuses_bad_items(db, item, message):
    result = SupabasePlanService(db).save_plan("u1", DAY, "partial", [item], None, True)
    assert result["ok"] is False and message in result["error"]
    assert db.tables["meal_plans"] == []


def test_save_refuses_bad_kind(db):
    result = SupabasePlanService(db).save_plan("u1", DAY, "weekly", [{"meal": "lunch", "food_option_id": 1,
                                                                      "grams": 40}], None, True)
    assert result["ok"] is False


def test_save_upserts_and_refuses_a_sent_plan(db):
    service = SupabasePlanService(db)
    item = {"meal": "lunch", "food_option_id": 2, "grams": 150, "change": "same"}
    first = service.save_plan("u1", DAY, "partial", [item], None, False)
    second = service.save_plan("u1", DAY, "partial", [{**item, "grams": 300, "change": "more",
                                                       "original_grams": 150}], None, False)
    assert first["plan_id"] == second["plan_id"] and len(db.tables["meal_plans"]) == 1
    assert db.tables["meal_plans"][0]["items"][0]["grams"] == 300
    # A shadow plan for the same day is its own row.
    service.save_plan("u1", DAY, "partial", [item], None, True)
    assert len(db.tables["meal_plans"]) == 2
    db.tables["meal_plans"][0]["status"] = "sent"
    refused = service.save_plan("u1", DAY, "partial", [item], None, False)
    assert refused["ok"] is False and "already sent" in refused["error"]
    assert db.tables["meal_plans"][0]["items"][0]["grams"] == 300


def test_get_plan(db):
    service = SupabasePlanService(db)
    assert service.get_plan("u1", DAY, True) is None
    service.save_plan("u1", DAY, "scratch", [{"meal": "lunch", "food_option_id": 2, "grams": 150}], None, True)
    assert service.get_plan("u1", DAY, True)["kind"] == "scratch"
    assert service.get_plan("u1", DAY, False) is None


# --- render ---------------------------------------------------------------

def _saved_partial(db):
    service = SupabasePlanService(db)
    service.save_plan("u1", DAY, "partial", [
        {"meal": "breakfast", "estimate_id": 10, "dish_index": 0, "grams": 200, "change": "same"},
        {"meal": "breakfast", "food_option_id": 3, "grams": 50, "change": "new",
         "alternative_food_option_id": 2, "alternative_grams": 150},
        {"meal": "lunch", "food_option_id": 2, "grams": 75, "original_grams": 150, "change": "less"},
    ], None, True)
    return service.get_plan("u1", DAY, True)


def test_meal_table_changes(db):
    plan = _saved_partial(db)
    table = meal_table(plan, {o["id"]: o for o in [IDLI, SUNDAL, EGG]})
    assert table["headings"] == ["Dish", "Your plan", "New amount", "Change", "Or instead"]
    assert [row.get("meal") for row in table["rows"] if "meal" in row] == ["Breakfast", "Lunch"]
    items = [row for row in table["rows"] if "cells" in row]
    assert [row["change"] for row in items] == ["same", "new", "less"]
    added = items[1]["cells"]
    assert added[1] == "-" and added[3] == "Add" and added[4].startswith("Chana sundal")
    assert items[2]["cells"][3] == "Less"
    assert all("சுண்டல்" not in cell for row in items for cell in row["cells"])   # English only


def test_nutrition_table_before_and_after(db):
    plan = _saved_partial(db)
    table = nutrition_table(plan, plan_math.day_targets(None))
    assert table["headings"] == ["Nutrient", "Your plan", "New plan", "Target", "Good range"]
    assert [row["label"] for row in table["rows"]][0] == "Calories"
    assert all(len(row["values"]) == 2 for row in table["rows"])


def test_scratch_tables(db):
    service = SupabasePlanService(db)
    service.save_plan("u1", DAY, "scratch", [{"meal": "dinner", "food_option_id": 1, "grams": 120}], None, True)
    plan = service.get_plan("u1", DAY, True)
    table = meal_table(plan, {1: IDLI})
    assert table["headings"] == ["Dish", "Amount"]
    assert table["rows"][1]["cells"][1] == "3 pieces (120 g)"
    assert nutrition_table(plan, plan_math.day_targets(None))["headings"][1:2] == ["This plan"]
    assert title_lines(plan, {"name": "Priya"}) == ("Priya's food plan",
                                                    "Friday, 4 December 2026  -  A full day made for you")


def test_render_pdf_draws_a_pdf(db):
    plan = _saved_partial(db)
    pdf = render_pdf(plan, {"name": "Priya ப்ரியா", "nutrition_targets": None}, {o["id"]: o for o in [IDLI, SUNDAL, EGG]})
    assert pdf.startswith(b"%PDF") and len(pdf) > 1000


# --- send -----------------------------------------------------------------

def test_send_shadow_never_sends(db):
    plan = _saved_partial(db)
    renderer = MagicMock(return_value=b"%PDF-1.4")
    send = MagicMock()
    result = SupabasePlanService(db, pdf_renderer=renderer).send_plan("u1", DAY, True, send)
    assert result == {"ok": True, "pdf_path": "u1/2026-12-04-shadow.pdf", "sent": False}
    send.assert_not_called()
    db.bucket.upload.assert_called_once()
    assert db.bucket.upload.call_args.kwargs["path"] == "u1/2026-12-04-shadow.pdf"
    row = db.tables["meal_plans"][0]
    assert row["id"] == plan["id"] and row["status"] == "draft" and row["pdf_path"] == "u1/2026-12-04-shadow.pdf"


def test_send_when_the_renderer_fails(db):
    _saved_partial(db)
    send = MagicMock()
    result = SupabasePlanService(db, pdf_renderer=MagicMock(side_effect=ValueError("boom"))).send_plan("u1", DAY, True, send)
    assert result["ok"] is False and "pdf render failed" in result["error"]
    send.assert_not_called()
    db.bucket.upload.assert_not_called()


def test_send_live_sends_once(db):
    service = SupabasePlanService(db, pdf_renderer=lambda *args: b"%PDF")
    service.save_plan("u1", DAY, "scratch", [{"meal": "dinner", "food_option_id": 1, "grams": 120}], None, False)
    send = MagicMock()
    result = service.send_plan("u1", DAY, False, send)
    assert result == {"ok": True, "pdf_path": "u1/2026-12-04.pdf", "sent": True}
    link, filename, caption = send.call_args.args
    assert link == "https://signed/link" and filename == "Priya plan 2026-12-04.pdf" and caption
    row = db.tables["meal_plans"][0]
    assert row["status"] == "sent" and row["sent_at"]
    again = service.send_plan("u1", DAY, False, send)
    assert again["already_sent"] is True and send.call_count == 1


def test_send_live_failure_keeps_draft(db):
    service = SupabasePlanService(db, pdf_renderer=lambda *args: b"%PDF")
    service.save_plan("u1", DAY, "scratch", [{"meal": "dinner", "food_option_id": 1, "grams": 120}], None, False)
    result = service.send_plan("u1", DAY, False, MagicMock(side_effect=RuntimeError("boom")))
    assert result["ok"] is False and db.tables["meal_plans"][0]["status"] == "draft"


def test_send_without_a_plan(db):
    assert SupabasePlanService(db).send_plan("u1", DAY, True, MagicMock())["ok"] is False
