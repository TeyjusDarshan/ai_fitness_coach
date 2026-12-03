"""A saved meal plan -> a one-page PDF, drawn with fpdf2 (pure Python: no
browser, no system packages, no font files).

The page: her meals (her plan vs the changes, with Same / More / Less / Add /
Leave out tags and added rows in amber; or, for a day made from scratch, the
dishes with an "Or instead" column), then the day's nutrition against her
targets. Every number comes from the stored plan (plan_math), and the ticks
and good ranges from plan_math.check_day, so the PDF says exactly what the
checks said. English only: the built-in Helvetica font has no Tamil letters.

`meal_table` and `nutrition_table` are pure (rows of plain text, tested);
`render_pdf` draws them.
"""
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from diet_agent import plan_math
from diet_agent.contracts import MEALS

# (plan_math key, label, unit)
NUTRIENT_ROWS = [("kcal", "Calories", "kcal"), ("protein", "Protein", "g"), ("carbs", "Carbs", "g"),
                 ("fibre", "Fibre", "g"), ("fat", "Fat", "g"), ("sat_fat", "Saturated fat", "g")]
DECIMALS = {key: dp for key, _, _, dp in plan_math.CHECK_NUTRIENTS}

TAG_LABELS = {"same": "Same", "more": "More", "less": "Less", "new": "Add", "removed": "Leave out"}

# Colours (RGB)
INK = (31, 41, 51)
GREY = (82, 96, 109)
FAINT = (123, 135, 148)
LINE = (203, 210, 217)
MEAL_FILL = (240, 244, 248)
HEAD_FILL = (255, 255, 255)
ADDED_FILL = (255, 244, 214)
OK = (29, 122, 70)
BAD = (180, 35, 24)
TAG_STYLE = {   # text colour, fill
    "same": (GREY, (228, 231, 235)),
    "more": (OK, (217, 242, 227)),
    "less": ((164, 83, 26), (253, 232, 215)),
    "new": ((255, 255, 255), (224, 168, 0)),
    "removed": (BAD, (253, 226, 225)),
}
DASH = "-"


def _text(value: Any) -> str:
    """Plain text the built-in font can draw (Latin-1); anything else is dropped."""
    if value is None:
        return ""
    text = str(value)
    for bad, good in (("–", "-"), ("—", "-"), ("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("·", "-")):
        text = text.replace(bad, good)
    return text.encode("latin-1", "ignore").decode("latin-1").strip()


def _grams(value: Optional[float]) -> str:
    return f"{round(float(value)):g} g" if value is not None else ""


def _amount(household: Optional[str], grams: Optional[float]) -> str:
    """'2 pieces (90 g)', or just the grams."""
    if grams is None:
        return ""
    if household and not household.endswith(" g"):
        return f"{_text(household)} ({_grams(grams)})"
    return _grams(grams)


def _alternative(item: Dict[str, Any], food_options_by_id: Dict[int, Dict[str, Any]]) -> str:
    alt_id = item.get("alternative_food_option_id")
    if not alt_id:
        return ""
    option = food_options_by_id.get(alt_id) or {}
    name = item.get("alternative_name") or option.get("name") or f"dish {alt_id}"
    grams = item.get("alternative_grams")
    household = item.get("alternative_household")
    if not household and option.get("serving_grams") and grams:
        household = plan_math.household(option, grams)
    return f"{_text(name)}, {_amount(household, grams)}"


def _original_amount(item: Dict[str, Any], food_options_by_id: Dict[int, Dict[str, Any]]) -> str:
    grams = item.get("original_grams")
    if grams is None:
        grams = item.get("grams")
    household = item.get("original_household")
    if household is None and item.get("original_grams") is None:
        household = item.get("household")
    option = food_options_by_id.get(item.get("food_option_id")) if item.get("food_option_id") else None
    if household is None and option and option.get("serving_grams"):
        household = plan_math.household(option, grams)
    return _amount(household, grams)


def meal_table(plan: Dict[str, Any], food_options_by_id: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    """{headings, rows}: each row is {"meal": name} (a meal header) or
    {"cells": [...], "change": tag or None}. Scratch plans have no change
    columns; "Or instead" only when some dish has an alternative."""
    items = plan.get("items") or []
    scratch = plan.get("kind") == "scratch"
    with_alts = any(item.get("alternative_food_option_id") for item in items)
    headings = ["Dish", "Amount"] if scratch else ["Dish", "Your plan", "New amount", "Change"]
    if with_alts:
        headings.append("Or instead")
    rows: List[Dict[str, Any]] = []
    for meal in MEALS:
        meal_items = [item for item in items if item.get("meal") == meal]
        if not meal_items:
            continue
        rows.append({"meal": meal.capitalize()})
        for item in meal_items:
            change = None if scratch else (item.get("change") or "same")
            new_amount = DASH if change == "removed" else _amount(item.get("household"), item.get("grams"))
            cells = [_text(item.get("name"))]
            if scratch:
                cells.append(new_amount)
            else:
                old = DASH if change == "new" else _original_amount(item, food_options_by_id)
                cells += [old, new_amount, TAG_LABELS.get(change, _text(change))]
            if with_alts:
                cells.append(_alternative(item, food_options_by_id) or DASH)
            rows.append({"cells": cells, "change": change})
    return {"headings": headings, "rows": rows}


def _value(check: Dict[str, Any], unit: str) -> str:
    return f"{float(check['value']):.{DECIMALS[check['nutrient']]}f} {unit}"


def _range_text(check: Dict[str, Any], unit: str) -> str:
    if check["nutrient"] == "sat_fat":
        return f"up to {check['max']:.0f} {unit}"
    if check["max"] is None:
        return f"at least {check['min']:.0f} {unit}"
    return f"{check['min']:.0f}-{check['max']:.0f} {unit}"


def _full(totals: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """Totals with every plan_math key (missing = 0)."""
    return plan_math.sum_rows([totals or {}])


def nutrition_table(plan: Dict[str, Any], targets: Dict[str, float]) -> Dict[str, Any]:
    """{headings, rows}: each row is {"label", "values": [(text, ok), ...],
    "target", "range"}; two values (her plan, the new plan) unless the plan
    was made from scratch."""
    before = plan.get("before_totals") if plan.get("kind") != "scratch" else None
    after_checks = {c["nutrient"]: c for c in plan_math.check_day(_full(plan.get("after_totals")), targets)}
    before_checks = {c["nutrient"]: c for c in plan_math.check_day(_full(before), targets)} if before else None
    columns = ["Your plan", "New plan"] if before_checks else ["This plan"]
    rows = []
    for key, label, unit in NUTRIENT_ROWS:
        check = after_checks[key]
        values = ([(_value(before_checks[key], unit), before_checks[key]["ok"])] if before_checks else []) + \
            [(_value(check, unit), check["ok"])]
        target = DASH if check["target"] is None else f"{check['target']:g} {unit}"
        rows.append({"label": label, "values": values, "target": target, "range": _range_text(check, unit)})
    return {"headings": ["Nutrient", *columns, "Target", "Good range"], "rows": rows}


def title_lines(plan: Dict[str, Any], profile: Dict[str, Any]) -> Tuple[str, str]:
    name = _text((profile or {}).get("name"))
    plan_date = plan["plan_date"]
    day = plan_date if isinstance(plan_date, date) else date.fromisoformat(str(plan_date))
    title = f"{name}'s food plan" if name else "Your food plan"
    subtitle = "A full day made for you" if plan.get("kind") == "scratch" else "Your plan with our suggested changes"
    return title, f"{day:%A}, {day.day} {day:%B %Y}  -  {subtitle}"


# --- drawing ----------------------------------------------------------------

FONT = "helvetica"
BODY_PT = 9.5


def _style(**kwargs):
    from fpdf import FontFace
    return FontFace(family=FONT, **kwargs)


def _draw_meals(pdf, table_data: Dict[str, Any]) -> None:
    headings = table_data["headings"]
    widths = {"Dish": 34, "Amount": 22, "Your plan": 20, "New amount": 20, "Change": 12, "Or instead": 30}
    head_style = _style(emphasis="BOLD", color=GREY, fill_color=HEAD_FILL)
    with pdf.table(col_widths=[widths[h] for h in headings], headings_style=head_style,
                   borders_layout="HORIZONTAL_LINES", line_height=pdf.font_size * 1.9,
                   text_align=["LEFT" if h in ("Dish", "Change", "Or instead") else "RIGHT" for h in headings]
                   ) as table:
        table.row(headings)
        for row in table_data["rows"]:
            if "meal" in row:
                table.row().cell(row["meal"], colspan=len(headings), align="LEFT",
                                 style=_style(emphasis="BOLD", color=INK, fill_color=MEAL_FILL))
                continue
            change = row["change"]
            fill = ADDED_FILL if change == "new" else None
            faint = change == "removed"
            out = table.row()
            for index, (heading, text) in enumerate(zip(headings, row["cells"])):
                if heading == "Change" and change in TAG_STYLE:
                    color, tag_fill = TAG_STYLE[change]
                    out.cell(text, style=_style(emphasis="BOLD", color=color, fill_color=tag_fill))
                    continue
                emphasis = "BOLD" if (index == 0 and change == "new") or (heading == "New amount" and
                                                                          change in ("more", "less")) else None
                if index == 0 and faint:
                    emphasis = "STRIKETHROUGH"
                out.cell(text, style=_style(emphasis=emphasis, color=FAINT if faint else INK, fill_color=fill))


def _draw_nutrition(pdf, table_data: Dict[str, Any]) -> None:
    headings = table_data["headings"]
    value_columns = len(headings) - 3
    head_style = _style(emphasis="BOLD", color=GREY, fill_color=HEAD_FILL)
    with pdf.table(col_widths=[30] + [24] * value_columns + [22, 26], headings_style=head_style,
                   borders_layout="HORIZONTAL_LINES", line_height=pdf.font_size * 1.9,
                   text_align=["LEFT"] + ["RIGHT"] * (len(headings) - 1)) as table:
        table.row(headings)
        for row in table_data["rows"]:
            out = table.row()
            out.cell(row["label"], style=_style(color=INK))
            for text, ok in row["values"]:
                out.cell(f"{text}  {'OK' if ok else 'X'}", style=_style(emphasis="BOLD", color=OK if ok else BAD))
            out.cell(row["target"], style=_style(color=INK))
            out.cell(row["range"], style=_style(color=GREY))


def render_pdf(plan: Dict[str, Any], profile: Dict[str, Any],
               food_options_by_id: Dict[int, Dict[str, Any]]) -> bytes:
    """The one-page plan as PDF bytes. `plan` is a meal_plans row, `profile` a
    user_profiles row (name, nutrition_targets)."""
    from fpdf import FPDF   # lazy: only the plan sender needs it

    targets = plan_math.day_targets((profile or {}).get("nutrition_targets"))
    title, subtitle = title_lines(plan, profile)
    pdf = FPDF(format="A4")
    pdf.set_margins(12, 10, 12)
    pdf.set_auto_page_break(True, margin=10)
    pdf.add_page()
    pdf.set_draw_color(*LINE)
    pdf.set_line_width(0.2)

    pdf.set_font(FONT, "B", 18)
    pdf.set_text_color(*INK)
    pdf.cell(0, 9, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(FONT, "", 10.5)
    pdf.set_text_color(*GREY)
    pdf.cell(0, 6, subtitle, new_x="LMARGIN", new_y="NEXT")

    for heading, draw, data in (("Your meals", _draw_meals, meal_table(plan, food_options_by_id)),
                                ("Your day's nutrition", _draw_nutrition, nutrition_table(plan, targets))):
        pdf.ln(4)
        pdf.set_font(FONT, "B", 13)
        pdf.set_text_color(*INK)
        pdf.cell(0, 8, heading, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(FONT, "", BODY_PT)
        draw(pdf, data)

    pdf.ln(3)
    pdf.set_font(FONT, "", 8.5)
    pdf.set_text_color(*FAINT)
    pdf.cell(0, 5, "Amounts are estimates. OK = within the good range, X = outside it.")
    return bytes(pdf.output())
