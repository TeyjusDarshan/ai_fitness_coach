"""SupabasePlanService: save, read and send a day's meal plan (meal_plans).

The model passes ids (food_option_id, estimate_id + dish_index) and grams;
code resolves every row, works out the household amount and nutrients
(plan_math), the totals before (her own plan) and after (with the changes),
and the day's checks against her targets. Sending renders the plan to a
one-page PDF (render.py), stores it in the private `meal-plans` bucket and,
live only, sends a signed link through WhatsApp as a document.
"""
import logging
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from diet_agent import plan_math
from diet_agent.contracts import MEALS, PLAN_KINDS
from diet_agent.plans import render

logger = logging.getLogger(__name__)

BUCKET = "meal-plans"
SIGNED_URL_SECONDS = 7 * 24 * 3600
CHANGES = ("same", "more", "less", "new", "removed")
MAX_GRAMS = 2000
MAX_ITEMS = 40
CAPTION = "Naalaikku unga food plan ready 🙂 PDF-a paarunga"
GRAM_UNITS = ("grams", "gram", "g", "ml")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _date(value: Any) -> date:
    return value if isinstance(value, date) else date.fromisoformat(str(value))


def _round_totals(totals: Dict[str, float]) -> Dict[str, float]:
    return {key: round(value, 1) for key, value in totals.items()}


def _number(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def plan_pdf_path(user_id: str, plan_date: date, shadow: bool) -> str:
    return f"{user_id}/{plan_date.isoformat()}{'-shadow' if shadow else ''}.pdf"


def _estimate_household(dish: Dict[str, Any], grams: float) -> Optional[str]:
    """Her own words' amount ('2 piece', '1 cup') scaled to `grams`."""
    quantity, unit, portion = _number(dish.get("quantity")), dish.get("unit"), _number(dish.get("portion_grams"))
    if not quantity or not unit or not portion:
        return None
    if unit in GRAM_UNITS:
        return None   # the grams column already says it
    scaled = quantity * grams / portion
    if scaled > 1:
        unit = plan_math.PLURAL_UNITS.get(unit, unit)
    return f"{plan_math.nice_qty(scaled)} {unit}"


class _Basis:
    """How one resolved dish turns grams into nutrients and a household amount."""

    def __init__(self, nutrients_for: Callable[[float], Dict[str, float]], household_for: Callable[[float], Optional[str]],
                 snap: Callable[[float], float]):
        self.nutrients_for = nutrients_for
        self.household_for = household_for
        self.snap = snap


def _option_basis(option: Dict[str, Any]) -> _Basis:
    return _Basis(lambda grams: plan_math.nutrients_for_grams(option, grams),
                  lambda grams: plan_math.household(option, grams),
                  lambda grams: plan_math.snap_grams(option, grams))


def _estimate_basis(dish: Dict[str, Any]) -> _Basis:
    portion = float(dish["portion_grams"])
    whole = plan_math.from_nutrients(dish.get("nutrients"))
    return _Basis(lambda grams: {key: value * grams / portion for key, value in whole.items()},
                  lambda grams: _estimate_household(dish, grams),
                  lambda grams: round(grams))


class SupabasePlanService:
    """contracts.PlanService over an injected supabase client.

    `pdf_renderer(html) -> bytes | None` turns the page into a PDF (None =
    no renderer available); the default is Chrome headless."""

    def __init__(self, supabase: Any, pdf_renderer: Optional[Callable[[str], Optional[bytes]]] = None):
        self.supabase = supabase
        self._pdf_renderer = pdf_renderer or render.html_to_pdf

    # --- reads ------------------------------------------------------------

    def get_plan(self, user_id: str, plan_date: date, shadow: bool) -> Optional[Dict[str, Any]]:
        rows = (self.supabase.table("meal_plans").select("*").eq("user_id", user_id)
                .eq("plan_date", _date(plan_date).isoformat()).eq("shadow", shadow).limit(1).execute().data)
        return rows[0] if rows else None

    def _profile(self, user_id: str) -> Optional[Dict[str, Any]]:
        rows = (self.supabase.table("user_profiles").select("user_id, name, nutrition_targets")
                .eq("user_id", user_id).limit(1).execute().data)
        return rows[0] if rows else None

    def _food_options(self, ids: Iterable[int], active_only: bool) -> Dict[int, Dict[str, Any]]:
        ids = sorted({int(i) for i in ids if i is not None})
        if not ids:
            return {}
        query = self.supabase.table("food_options").select("*").in_("id", ids)
        if active_only:
            query = query.eq("active", True)
        return {row["id"]: row for row in query.execute().data}

    def _estimates(self, user_id: str, ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
        ids = sorted({int(i) for i in ids if i is not None})
        if not ids:
            return {}
        rows = (self.supabase.table("agent_estimates").select("id, user_id, dishes").in_("id", ids)
                .eq("user_id", user_id).execute().data)
        # Belt and braces: only her own estimates, whatever the query returned.
        return {row["id"]: row for row in rows if row.get("user_id") == user_id}

    # --- save -------------------------------------------------------------

    def _resolve(self, raw: Dict[str, Any], options: Dict[int, Dict[str, Any]],
                 estimates: Dict[int, Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, float]], Optional[str]]:
        """(PlanItem dict, nutrients at her own amount or None for a new dish, error)."""
        meal, change = raw.get("meal"), raw.get("change") or "same"
        if meal not in MEALS:
            return None, None, f"meal must be one of {', '.join(MEALS)} (got {meal!r})"
        if change not in CHANGES:
            return None, None, f"change must be one of {', '.join(CHANGES)} (got {change!r})"
        grams = _number(raw.get("grams"))
        original = _number(raw.get("original_grams"))
        if grams is None or grams < 0 or grams > MAX_GRAMS or (grams == 0 and change != "removed"):
            return None, None, f"grams must be between 1 and {MAX_GRAMS} (got {raw.get('grams')!r})"
        if original is not None and not 0 < original <= MAX_GRAMS:
            return None, None, f"original_grams must be between 1 and {MAX_GRAMS}"

        option_id, estimate_id = raw.get("food_option_id"), raw.get("estimate_id")
        item: Dict[str, Any] = {"meal": meal, "change": change}
        if option_id is not None:
            option = options.get(option_id)
            if option is None:
                return None, None, f"food option {option_id} is not an active food option"
            basis = _option_basis(option)
            item.update(source="option", name=option["name"], tamil_name=option.get("tamil_name"),
                        food_option_id=option_id, estimate_id=None, estimate_dish_index=None)
        elif estimate_id is not None:
            estimate = estimates.get(estimate_id)
            if estimate is None:
                return None, None, f"estimate {estimate_id} not found for this client"
            dishes = estimate.get("dishes") or []
            index = raw.get("dish_index", raw.get("estimate_dish_index"))
            if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(dishes):
                return None, None, f"dish_index {index!r} is not a dish of estimate {estimate_id}"
            dish = dishes[index]
            if not _number(dish.get("portion_grams")) or not dish.get("nutrients") or dish.get("needs_review"):
                return None, None, (f"dish {index} of estimate {estimate_id} ({dish.get('dish_name')}) "
                                    "has no worked-out portion or nutrients")
            basis = _estimate_basis(dish)
            item.update(source="planned", name=dish.get("dish_name") or "dish", tamil_name=dish.get("dish_name_ta"),
                        food_option_id=None, estimate_id=estimate_id, estimate_dish_index=index)
        else:
            return None, None, "each item needs a food_option_id or an estimate_id with a dish_index"

        if grams > 0:
            grams = basis.snap(grams)
        if original is not None:
            original = basis.snap(original)
        item.update(grams=grams, original_grams=original, household=basis.household_for(grams) if grams else None,
                    original_household=basis.household_for(original) if original else None,
                    nutrients={k: round(v, 2) for k, v in basis.nutrients_for(grams).items()})

        alt_id = raw.get("alternative_food_option_id")
        item.update(alternative_food_option_id=None, alternative_grams=None)
        if alt_id is not None:
            alt = options.get(alt_id)
            if alt is None:
                return None, None, f"alternative food option {alt_id} is not an active food option"
            alt_grams = _number(raw.get("alternative_grams"))
            if alt_grams is None or not 0 < alt_grams <= MAX_GRAMS:
                return None, None, f"alternative_grams must be between 1 and {MAX_GRAMS}"
            alt_grams = plan_math.snap_grams(alt, alt_grams)
            item.update(alternative_food_option_id=alt_id, alternative_grams=alt_grams, alternative_name=alt["name"],
                        alternative_tamil_name=alt.get("tamil_name"),
                        alternative_household=plan_math.household(alt, alt_grams))

        before = None
        if change != "new":
            before = basis.nutrients_for(original if original is not None else grams)
        return item, before, None

    def save_plan(self, user_id: str, plan_date: date, kind: str, items: List[Dict[str, Any]],
                  run_id: Optional[int], shadow: bool) -> Dict[str, Any]:
        plan_date = _date(plan_date)
        if kind not in PLAN_KINDS:
            return {"ok": False, "error": f"kind must be one of {', '.join(PLAN_KINDS)}"}
        if not isinstance(items, list) or not items:
            return {"ok": False, "error": "a plan needs at least one item"}
        if len(items) > MAX_ITEMS:
            return {"ok": False, "error": f"at most {MAX_ITEMS} items"}
        if not all(isinstance(raw, dict) for raw in items):
            return {"ok": False, "error": "each item must be an object"}

        profile = self._profile(user_id)
        if profile is None:
            return {"ok": False, "error": "client not found"}
        options = self._food_options(
            [raw.get("food_option_id") for raw in items] + [raw.get("alternative_food_option_id") for raw in items],
            active_only=True)
        estimates = self._estimates(user_id, [raw.get("estimate_id") for raw in items])

        resolved, before_rows, errors = [], [], []
        for number, raw in enumerate(items, start=1):
            try:
                item, before, error = self._resolve(raw, options, estimates)
            except (TypeError, ValueError, KeyError) as exc:
                item, before, error = None, None, f"could not read it ({exc})"
            if error:
                errors.append(f"item {number}: {error}")
                continue
            resolved.append(item)
            if before is not None:
                before_rows.append(before)
        if errors:
            return {"ok": False, "error": "; ".join(errors)}
        problems = plan_math.plan_problems(resolved, options)
        if problems:
            return {"ok": False, "error": "the plan isn't saved: " + "; ".join(problems), "problems": problems}

        # Checked on the stored (rounded) totals, so the PDF's marks match.
        after = _round_totals(plan_math.sum_rows(item["nutrients"] for item in resolved if item["change"] != "removed"))
        before_totals = None if kind == "scratch" else _round_totals(plan_math.sum_rows(before_rows))
        checks = plan_math.check_day(after, plan_math.day_targets(profile.get("nutrition_targets")))

        existing = self.get_plan(user_id, plan_date, shadow)
        if existing and existing.get("status") == "sent":
            return {"ok": False, "error": f"the plan for {plan_date.isoformat()} was already sent; it can't be changed"}
        row = {
            "user_id": user_id, "plan_date": plan_date.isoformat(), "kind": kind, "shadow": shadow,
            "status": "draft", "items": resolved, "before_totals": before_totals,
            "after_totals": after, "checks": checks, "pdf_path": None, "run_id": run_id,
            "sent_at": None, "updated_at": _now(),
        }
        saved = (self.supabase.table("meal_plans").upsert(row, on_conflict="user_id,plan_date,shadow")
                 .execute().data)
        plan_id = saved[0]["id"] if saved else (existing or {}).get("id")
        return {"ok": True, "plan_id": plan_id, "after_totals": row["after_totals"], "before_totals": before_totals,
                "checks": checks, "failures": plan_math.failures(checks)}

    # --- send -------------------------------------------------------------

    def render_plan_html(self, plan: Dict[str, Any], profile: Optional[Dict[str, Any]]) -> str:
        items = plan.get("items") or []
        ids = [i.get("food_option_id") for i in items] + [i.get("alternative_food_option_id") for i in items]
        return render.render_html(plan, profile or {}, self._food_options(ids, active_only=False))

    def send_plan(self, user_id: str, plan_date: date, shadow: bool,
                  send_document: Callable[[str, str, str], None]) -> Dict[str, Any]:
        plan_date = _date(plan_date)
        plan = self.get_plan(user_id, plan_date, shadow)
        if plan is None:
            return {"ok": False, "error": f"no saved plan for {plan_date.isoformat()}"}
        if not shadow and plan.get("status") == "sent":
            # Never send the same plan twice.
            return {"ok": True, "pdf_path": plan.get("pdf_path"), "sent": True, "already_sent": True}

        profile = self._profile(user_id) or {}
        page = self.render_plan_html(plan, profile)
        try:
            pdf = self._pdf_renderer(page)
        except Exception as exc:
            logger.exception("Rendering the plan PDF failed for user_id=%s %s", user_id, plan_date)
            return {"ok": False, "error": f"pdf render failed: {str(exc)[:200]}"}
        if not pdf:
            return {"ok": False, "error": "pdf renderer unavailable"}

        path = plan_pdf_path(user_id, plan_date, shadow)
        bucket = self.supabase.storage.from_(BUCKET)
        bucket.upload(path=path, file=pdf, file_options={"content-type": "application/pdf", "upsert": "true"})
        self.supabase.table("meal_plans").update({"pdf_path": path, "updated_at": _now()}).eq("id", plan["id"]).execute()
        if shadow:
            return {"ok": True, "pdf_path": path, "sent": False}

        link = bucket.create_signed_url(path, SIGNED_URL_SECONDS)["signedUrl"]
        name = (profile.get("name") or "").strip() or "Your"
        filename = f"{name} plan {plan_date.isoformat()}.pdf"
        try:
            send_document(link, filename, CAPTION)
        except Exception as exc:
            logger.exception("Sending the plan PDF failed for user_id=%s %s", user_id, plan_date)
            return {"ok": False, "error": f"send failed: {str(exc)[:200]}", "pdf_path": path, "sent": False}
        self.supabase.table("meal_plans").update({"status": "sent", "sent_at": _now(), "updated_at": _now()}) \
            .eq("id", plan["id"]).execute()
        return {"ok": True, "pdf_path": path, "sent": True}
