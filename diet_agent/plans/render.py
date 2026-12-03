"""A saved meal plan -> one-page HTML -> PDF (Chrome headless).

Ported from the nightly-plan dry runs (make_pdfs.py: her plan vs the changes,
with same / more / less / new tags and added rows in amber; full_day.py: a
day made from scratch with an "Or instead" column). Every number comes from
the stored plan (plan_math), and the ✓ / ✗ marks and good ranges from
plan_math.check_day, so the PDF says exactly what the checks said.

`render_html` is pure; `html_to_pdf` shells out to Chrome and returns None
when no Chrome is installed.
"""
import html
import logging
import os
import shutil
import subprocess
import tempfile
from datetime import date
from typing import Any, Dict, List, Optional

from diet_agent import plan_math
from diet_agent.contracts import MEALS

logger = logging.getLogger(__name__)

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
)
CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
CHROME_TIMEOUT_SECONDS = 60

# (plan_math key, label, unit)
NUTRIENT_ROWS = [("kcal", "Calories", "kcal"), ("protein", "Protein", "g"), ("carbs", "Carbs", "g"),
                 ("fibre", "Fibre", "g"), ("fat", "Fat", "g"), ("sat_fat", "Saturated fat", "g")]
DECIMALS = {key: dp for key, _, _, dp in plan_math.CHECK_NUTRIENTS}

TAG_LABELS = {"same": "Same", "more": "▲ More", "less": "▼ Less", "new": "+ Add", "removed": "✕ Leave out"}

CSS = """
@page { size: A4; margin: 9mm 11mm; }
* { -webkit-print-color-adjust: exact; print-color-adjust: exact; box-sizing: border-box; }
body { font-family: -apple-system, "Helvetica Neue", Arial, "Noto Sans Tamil", sans-serif; color: #1f2933;
       font-size: 12px; margin: 0; }
h1 { font-size: 20px; margin: 0 0 2px; }
.sub { color: #52606d; margin-bottom: 10px; font-size: 12.5px; }
h2 { font-size: 14px; margin: 8px 0 3px; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-size: 11.5px; color: #52606d; font-weight: 600; border-bottom: 1.5px solid #cbd2d9; padding: 4px 6px; }
td { padding: 2.5px 6px; border-bottom: 1px solid #e4e7eb; vertical-align: top; }
tr.meal td { background: #f0f4f8; font-weight: 700; font-size: 12.5px; border-bottom: none; padding-top: 5px; }
td.num, th.num { text-align: right; white-space: nowrap; }
.tag { display: inline-block; padding: 1px 7px; border-radius: 9px; font-size: 11px; font-weight: 600; white-space: nowrap; }
.same { background: #e4e7eb; color: #52606d; }
.more { background: #d9f2e3; color: #1d7a46; }
.less { background: #fde8d7; color: #a4531a; }
.new { background: #e0a800; color: #ffffff; }
.removed { background: #fde2e1; color: #b42318; }
tr.added td { background: #fff4d6; border-bottom: 1px solid #f5d98b; }
tr.added td:first-child { border-left: 5px solid #e0a800; }
tr.changed td.newamt { font-weight: 700; }
tr.dropped td { color: #7b8794; }
tr.dropped td.dish { text-decoration: line-through; }
.alt { color: #52606d; font-size: 11.5px; }
.en { color: #7b8794; font-size: 11px; }
.ta { font-family: "Tamil Sangam MN", "Tamil MN", "Noto Sans Tamil", sans-serif; }
.ok { color: #1d7a46; font-weight: 700; }
.bad { color: #b42318; font-weight: 700; }
.foot { margin-top: 8px; color: #9aa5b1; font-size: 10px; }
"""


def _e(value: Any) -> str:
    return html.escape(str(value)) if value is not None else ""


def _grams(value: Optional[float]) -> str:
    return f"{round(float(value)):g} g" if value is not None else ""


def _amount(household: Optional[str], grams: Optional[float]) -> str:
    """'2 pieces (90 g)', or just the grams."""
    if grams is None:
        return ""
    if household and not household.endswith(" g"):
        return f"{household} ({_grams(grams)})"
    return _grams(grams)


def _dish_name(name: Optional[str], tamil_name: Optional[str], bold: bool = False) -> str:
    """Tamil name with the English one after it (English alone when there's
    no Tamil name)."""
    if tamil_name:
        main = f"<span class='ta'>{_e(tamil_name)}</span>"
        main = f"<b>{main}</b>" if bold else main
        return f"{main} <span class='en'>({_e(name)})</span>"
    return f"<b>{_e(name)}</b>" if bold else _e(name)


def _alternative(item: Dict[str, Any], food_options_by_id: Dict[int, Dict[str, Any]]) -> str:
    alt_id = item.get("alternative_food_option_id")
    if not alt_id:
        return ""
    option = food_options_by_id.get(alt_id) or {}
    name = item.get("alternative_name") or option.get("name") or f"dish {alt_id}"
    tamil = item.get("alternative_tamil_name") or option.get("tamil_name")
    grams = item.get("alternative_grams")
    household = item.get("alternative_household")
    if not household and option.get("serving_grams") and grams:
        household = plan_math.household(option, grams)
    return f"{_dish_name(name, tamil)}, {_e(_amount(household, grams))}"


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


def _meal_rows(plan: Dict[str, Any], food_options_by_id: Dict[int, Dict[str, Any]]) -> List[str]:
    items = plan.get("items") or []
    scratch = plan.get("kind") == "scratch"
    with_alts = any(item.get("alternative_food_option_id") for item in items)
    if scratch:
        head = ["<th>Dish</th>", "<th class='num'>Amount</th>"]
    else:
        head = ["<th>Dish</th>", "<th class='num'>Your plan</th>", "<th class='num'>New amount</th>",
                "<th>Change</th>"]
    if with_alts:
        head.append("<th>Or instead</th>")
    out = [f"<h2>Your meals</h2><table><tr>{''.join(head)}</tr>"]
    for meal in MEALS:
        rows = [item for item in items if item.get("meal") == meal]
        if not rows:
            continue
        out.append(f"<tr class='meal'><td colspan='{len(head)}'>{meal.capitalize()}</td></tr>")
        for item in rows:
            change = item.get("change") or "same"
            new_amount = "–" if change == "removed" else _e(_amount(item.get("household"), item.get("grams")))
            alt = f"<td class='alt'>{_alternative(item, food_options_by_id) or '–'}</td>" if with_alts else ""
            if scratch:
                out.append(f"<tr><td class='dish'>{_dish_name(item.get('name'), item.get('tamil_name'), True)}</td>"
                           f"<td class='num'>{new_amount}</td>{alt}</tr>")
                continue
            cls = {"new": "added", "removed": "dropped", "same": ""}.get(change, "changed")
            old = "–" if change == "new" else _e(_original_amount(item, food_options_by_id))
            out.append(f"<tr class='{cls}'><td class='dish'>"
                       f"{_dish_name(item.get('name'), item.get('tamil_name'), change == 'new')}</td>"
                       f"<td class='num'>{old}</td><td class='num newamt'>{new_amount}</td>"
                       f"<td><span class='tag {_e(change)}'>{TAG_LABELS.get(change, _e(change))}</span></td>"
                       f"{alt}</tr>")
    out.append("</table>")
    return out


def _value_cell(check: Dict[str, Any], unit: str) -> str:
    dp = DECIMALS[check["nutrient"]]
    mark = "<span class='ok'>✓</span>" if check["ok"] else "<span class='bad'>✗</span>"
    return f"<td class='num'>{float(check['value']):.{dp}f} {unit} {mark}</td>"


def _range_text(check: Dict[str, Any], unit: str) -> str:
    if check["nutrient"] == "sat_fat":
        return f"up to {check['max']:.0f} {unit}"
    if check["max"] is None:
        return f"at least {check['min']:.0f} {unit}"
    return f"{check['min']:.0f}–{check['max']:.0f} {unit}"


def _nutrition_rows(plan: Dict[str, Any], targets: Dict[str, float]) -> List[str]:
    before = plan.get("before_totals") if plan.get("kind") != "scratch" else None
    after = plan.get("after_totals") or plan_math.sum_rows([])
    after_checks = {c["nutrient"]: c for c in plan_math.check_day(_full(after), targets)}
    before_checks = {c["nutrient"]: c for c in plan_math.check_day(_full(before), targets)} if before else None
    head = "<th>Nutrient</th>"
    head += "<th class='num'>Your plan</th><th class='num'>New plan</th>" if before_checks else \
        "<th class='num'>This plan</th>"
    out = [f"<h2>Your day's nutrition</h2><table><tr>{head}<th class='num'>Target</th>"
           "<th class='num'>Good range</th></tr>"]
    for key, label, unit in NUTRIENT_ROWS:
        check = after_checks[key]
        cells = (_value_cell(before_checks[key], unit) if before_checks else "") + _value_cell(check, unit)
        target = "–" if check["target"] is None else f"{check['target']:g} {unit}"
        out.append(f"<tr><td>{label}</td>{cells}<td class='num'>{target}</td>"
                   f"<td class='num'>{_range_text(check, unit)}</td></tr>")
    out.append("</table>")
    return out


def _full(totals: Optional[Dict[str, Any]]) -> Dict[str, float]:
    """Totals with every plan_math key (missing = 0)."""
    return plan_math.sum_rows([totals or {}])


def render_html(plan: Dict[str, Any], profile: Dict[str, Any], food_options_by_id: Dict[int, Dict[str, Any]]) -> str:
    """The one-page plan: her meals (with the changes, or a from-scratch day)
    and the day's nutrition against her targets. `plan` is a meal_plans row,
    `profile` a user_profiles row (name, nutrition_targets)."""
    targets = plan_math.day_targets((profile or {}).get("nutrition_targets"))
    name = ((profile or {}).get("name") or "").strip()
    plan_date = plan["plan_date"]
    day = plan_date if isinstance(plan_date, date) else date.fromisoformat(str(plan_date))
    title = f"{_e(name)}'s food plan" if name else "Your food plan"
    subtitle = "A full day made for you" if plan.get("kind") == "scratch" else "Your plan with our suggested changes"
    out = ["<!DOCTYPE html><html><head><meta charset='utf-8'>",
           f"<title>{title}</title><style>{CSS}</style></head><body>",
           f"<h1>{title}</h1>",
           f"<div class='sub'>{day:%A}, {day.day} {day:%B %Y} &nbsp;·&nbsp; {subtitle}</div>"]
    out += _meal_rows(plan, food_options_by_id)
    out += _nutrition_rows(plan, targets)
    out.append("<div class='foot'>Amounts are estimates. ✓ = within the good range.</div></body></html>")
    return "\n".join(out)


def find_chrome() -> Optional[str]:
    """CHROME_PATH, else a Chrome / Chromium found in the usual places."""
    configured = os.getenv("CHROME_PATH", "").strip()
    if configured:
        return configured if os.path.exists(configured) else None
    for path in CHROME_CANDIDATES:
        if os.path.exists(path):
            return path
    for name in CHROME_NAMES:
        found = shutil.which(name)
        if found:
            return found
    return None


def html_to_pdf(page: str, chrome: Optional[str] = None) -> Optional[bytes]:
    """The page printed to PDF by Chrome headless, or None when no Chrome is
    installed. Raises when Chrome runs but fails."""
    chrome = chrome or find_chrome()
    if not chrome:
        return None
    with tempfile.TemporaryDirectory(prefix="meal-plan-") as tmp:
        html_path = os.path.join(tmp, "plan.html")
        pdf_path = os.path.join(tmp, "plan.pdf")
        with open(html_path, "w", encoding="utf-8") as handle:
            handle.write(page)
        command = [chrome, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                   f"--user-data-dir={os.path.join(tmp, 'profile')}", f"--print-to-pdf={pdf_path}"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            command.append("--no-sandbox")   # Chrome refuses to run as root otherwise
        command.append(f"file://{html_path}")
        subprocess.run(command, check=True, capture_output=True, timeout=CHROME_TIMEOUT_SECONDS)
        with open(pdf_path, "rb") as handle:
            return handle.read()
