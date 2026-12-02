"""Picks the 1-3 changes the weekly voice note talks about (pure, no I/O).

Why so few: a client in her fifties, new to strength training, is not helped by
hearing about every tweak. We keep what she would actually notice or care
about: a change made because of her pain first, then swaps she can feel, then
skips and rep/set adjustments. Engine changes that are only "a bit more next
week" are left out on purpose; the in-app list still shows them.
"""
from typing import Any, Dict, List, Optional

from backend.plan_review.contract import MAX_HIGHLIGHTS, REASON_INJURY

# The AI Coach's evidence sources (backend/coach_agent/context.SOURCES) that
# carry what *she* said: the client summary and the last 7 days both hold the
# English notes taken from her voice notes and answers. `workout` and
# `same_day_history` are only numbers and coach notes, so never "her words".
HER_WORDS_SOURCES = ("summary", "last_7_days")

# AI statuses meaning the change is not (or no longer) going to happen.
_DEAD_AI_STATUSES = ("undone", "rejected", "superseded", "no_change")

MAX_REASON_CHARS = 120

_ENGINE_REASON_TEXT = {REASON_INJURY: "{joint} pain"}


def _compact_reps(reps: Any) -> str:
    """`"10"` -> `10`; `"11,10,10"` or `[11, 10, 10]` -> `11,10,10`; all-equal lists collapse."""
    if isinstance(reps, (list, tuple)):
        parts = [str(part).strip() for part in reps]
    else:
        parts = [part.strip() for part in str(reps).split(",")]
    parts = [part for part in parts if part]
    if parts and len(set(parts)) == 1:
        return parts[0]
    return ",".join(parts)


def _scheme(row: Optional[Dict[str, Any]]) -> Optional[str]:
    if not row or row.get("sets") is None or row.get("reps") in (None, ""):
        return None
    return f"{row['sets']}x{_compact_reps(row['reps'])}"


def _detail(entry: Dict[str, Any]) -> Optional[str]:
    """`3x10 → 3x12` (before → after); only the new scheme when there is no before."""
    if (entry.get("after") or {}).get("skipped"):
        return None
    after = _scheme(entry.get("after"))
    before = _scheme(entry.get("before"))
    if after is None:
        return None
    return f"{before} → {after}" if before and before != after else after


def _trim(text: str) -> str:
    text = " ".join((text or "").split())
    if len(text) <= MAX_REASON_CHARS:
        return text
    cut = text[:MAX_REASON_CHARS].rsplit(" ", 1)[0].rstrip(",;:")
    return cut + "..."


def _quote(ai: Dict[str, Any]) -> Optional[str]:
    for item in ai.get("evidence") or []:
        if item.get("source") in HER_WORDS_SOURCES and item.get("quote"):
            return item["quote"]
    return None


def _live_ai(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    ai = entry.get("ai")
    if not ai or ai.get("action") in (None, "keep") or ai.get("status") in _DEAD_AI_STATUSES:
        return None
    return ai


def _kind_for_action(action: str) -> str:
    return {"progress": "ai_swap", "regress": "ai_swap", "skip": "ai_skip"}.get(action, "ai_adjust")


def _highlight(entry: Dict[str, Any], kind: str, reason: str, quote: Optional[str], joint: Optional[str]) -> Dict[str, Any]:
    before = entry.get("before") or {}
    after = entry.get("after") or {}
    name = after.get("name") or (entry.get("engine") or {}).get("name") or before.get("name")
    swapped = before.get("name") and before.get("name") != name
    return {
        "rank": 0,
        "kind": kind,
        "session_exercise_id": entry.get("session_exercise_id"),
        "exercise_name": name,
        "before_exercise_name": before.get("name") if swapped else None,
        "detail": _detail(entry),
        "reason_en": reason,
        "quote": quote,
        "joint": joint,
    }


def _shared_joint(entry: Dict[str, Any], painful_joints: List[str]) -> Optional[str]:
    for joint in entry.get("loaded_joints") or []:
        if joint in painful_joints:
            return joint
    return None


def select_highlights(changes: List[Dict[str, Any]], painful_joints: List[str]) -> List[Dict[str, Any]]:
    """At most MAX_HIGHLIGHTS highlights, ranked 1.. (see CONTRACT.md).

    Tiers: 1 pain (engine `injury`, or an AI change on an exercise loading a
    painful joint), 2 AI swaps (quoted first), 3 AI skips, 4 AI adjusts with
    her words, 5 AI adjusts without. A painful joint nothing was done about
    gets one `pain_no_change` line if there is room; a week with nothing to
    say gives a single `quiet_week`."""
    painful_joints = list(painful_joints or [])
    tiered: List[tuple] = []  # (tier, quoted-first flag, input order, highlight)
    for order, entry in enumerate(changes):
        if entry.get("kind") != "strength" or not entry.get("changed"):
            continue
        ai = _live_ai(entry)
        quote = _quote(ai) if ai else None
        joint = _shared_joint(entry, painful_joints)
        engine_reason = (entry.get("engine") or {}).get("reason")

        if engine_reason == REASON_INJURY:
            joint = joint or next(iter(entry.get("loaded_joints") or []), None)
            reason = _ENGINE_REASON_TEXT[REASON_INJURY].format(joint=joint or "joint")
            tiered.append((1, 0, order, _highlight(entry, "injury", reason, quote, joint)))
        elif ai and joint:
            tiered.append((1, 0, order, _highlight(entry, _kind_for_action(ai["action"]), _trim(ai.get("reason")) or f"{joint} pain", quote, joint)))
        elif ai:
            kind = _kind_for_action(ai["action"])
            tier = {"ai_swap": 2, "ai_skip": 3}.get(kind, 4 if quote else 5)
            tiered.append((tier, 0 if quote else 1, order, _highlight(entry, kind, _trim(ai.get("reason")), quote, None)))

    tiered.sort(key=lambda item: item[:3])
    picked = [item[3] for item in tiered[:MAX_HIGHLIGHTS]]

    covered = {h["joint"] for h in picked if h["kind"] in ("injury", "ai_swap", "ai_skip", "ai_adjust") and h["joint"]}
    uncovered = [joint for joint in painful_joints if joint not in covered]
    if uncovered and len(picked) < MAX_HIGHLIGHTS:
        pain = {
            "rank": 0, "kind": "pain_no_change", "session_exercise_id": None, "exercise_name": None,
            "before_exercise_name": None, "detail": None, "reason_en": f"{uncovered[0]} pain", "quote": None,
            "joint": uncovered[0],
        }
        # Gentle pain talk comes first, after any change made because of pain.
        position = sum(1 for h in picked if h["joint"])
        picked.insert(position, pain)

    if not picked:
        picked = [{
            "rank": 0, "kind": "quiet_week", "session_exercise_id": None, "exercise_name": None,
            "before_exercise_name": None, "detail": None, "reason_en": "nothing big changed", "quote": None, "joint": None,
        }]
    for rank, highlight in enumerate(picked, start=1):
        highlight["rank"] = rank
    return picked
