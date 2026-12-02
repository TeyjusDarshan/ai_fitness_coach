"""The change list of a weekly plan review: what the engine and the AI Coach
did to each slot of the new plan, compared with the plan that just ended.

Pure: it takes rows that were already loaded (see PlanReviewRepository
.load_plan_sessions) and returns the CONTRACT shape. Nothing here touches the
database, so shadow and live reviews are built by the same code.
"""
from typing import Any, Dict, List, Optional

from backend.plan_review.contract import MODE_LIVE, SUGGESTION_AUTO_APPLIED

KIND_CARDIO = "cardio"


def _exercise_name(row: Dict[str, Any]) -> Optional[str]:
    return (row.get("exercises") or {}).get("name")


def _loaded_joints(row: Dict[str, Any]) -> List[str]:
    """Joints the exercise loads (load not nil), by name."""
    joints = []
    for link in (row.get("exercises") or {}).get("exercise_loaded_joints") or []:
        name = (link.get("joints") or {}).get("name")
        if name and link.get("joint_load") != "nil" and name not in joints:
            joints.append(name)
    return joints


def _prescription(exercise_id: Optional[int], name: Optional[str], sets: Any, reps: Any) -> Dict[str, Any]:
    return {"exercise_id": exercise_id, "name": name, "sets": sets, "reps": None if reps is None else str(reps)}


def _applied_suggestion(suggestion: Optional[Dict[str, Any]], mode: str) -> Optional[Dict[str, Any]]:
    """The suggestion if it is (or, in shadow mode, would be) applied.
    Live: only the ones the pipeline really applied (auto_applied — a
    suggestion that hit an ApplyError stays pending and is not counted).
    Shadow: every non-keep suggestion, still pending."""
    if suggestion is None or suggestion["action"] == "keep":
        return None
    applied_status = SUGGESTION_AUTO_APPLIED if mode == MODE_LIVE else "pending"
    return suggestion if suggestion["status"] == applied_status else None


def _strength_entry(session: Dict[str, Any], row: Dict[str, Any], source_rows: Dict[int, Dict[str, Any]],
                    suggestion: Optional[Dict[str, Any]], names: Dict[int, str], mode: str) -> Dict[str, Any]:
    source = source_rows.get(row.get("source_session_exercise_id"))
    before = _prescription(source["exercise_id"], _exercise_name(source), source["sets"], source["reps"]) if source else None
    engine = {**_prescription(row["exercise_id"], _exercise_name(row), row["sets"], row["reps"]),
              "reason": row.get("progression_reason")}

    after = {**{key: engine[key] for key in ("exercise_id", "name", "sets", "reps")}, "skipped": bool(row.get("skipped"))}
    applied = _applied_suggestion(suggestion, mode)
    if applied:
        action = applied["action"]
        if action == "skip":
            after["skipped"] = True
        else:  # adjust / progress / regress
            after["sets"], after["reps"] = applied["proposed_sets"], str(applied["proposed_reps"])
            if action in ("progress", "regress") and applied.get("proposed_exercise_id"):
                after["exercise_id"] = applied["proposed_exercise_id"]
                after["name"] = names.get(applied["proposed_exercise_id"]) or after["name"]

    ai = None
    if suggestion:
        ai = {"suggestion_id": suggestion["id"], "action": suggestion["action"], "reason": suggestion.get("reason"),
              "evidence": suggestion.get("evidence") or [], "status": suggestion["status"]}
    changed = before is None or (
        after["exercise_id"] != before["exercise_id"] or after["sets"] != before["sets"]
        or after["reps"] != before["reps"] or after["skipped"]
    )
    return {
        "kind": "strength", "session_id": session["id"], "day_number": session["day_number"],
        "session_exercise_id": row["id"], "before": before, "engine": engine, "after": after,
        "ai": ai, "loaded_joints": _loaded_joints(row), "changed": changed,
    }


def _cardio_entry(session: Dict[str, Any], source: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    before = {"rounds": source.get("cardio_rounds"), "work_seconds": source.get("cardio_work_seconds")}
    after = {"rounds": session.get("cardio_rounds"), "work_seconds": session.get("cardio_work_seconds")}
    if before == after:
        return None
    return {"kind": "cardio", "session_id": session["id"], "day_number": session["day_number"],
            "before": before, "after": after, "changed": True}


def build_changes(source_sessions: List[Dict[str, Any]], new_sessions: List[Dict[str, Any]],
                  suggestions: List[Dict[str, Any]], mode: str,
                  exercise_names: Optional[Dict[int, str]] = None) -> List[Dict[str, Any]]:
    """One entry per strength slot of the new plan, plus one per cardio
    session whose level changed.

    - `source_sessions`: the plan that ended, each session with its
      `session_exercises` (id, exercise_id, sets, reps, exercises(name)) and
      for cardio `cardio_rounds` / `cardio_work_seconds`.
    - `new_sessions`: the new plan as the engine made it (load it before the
      AI changes anything): `session_exercises` also carry
      `source_session_exercise_id`, `progression_reason` and the exercise's
      loaded joints.
    - `suggestions`: exercise_suggestions rows of the review's runs. If a
      slot has several, the newest (highest id) counts.
    - `exercise_names`: id -> name for exercises an AI swap brings in.
    """
    names = exercise_names or {}
    source_rows = {row["id"]: row for session in source_sessions for row in session.get("session_exercises") or []}
    source_cardio = {s["day_number"]: s for s in source_sessions if s.get("kind") == KIND_CARDIO}
    latest: Dict[int, Dict[str, Any]] = {}
    for suggestion in sorted(suggestions, key=lambda s: s["id"]):
        latest[suggestion["session_exercise_id"]] = suggestion

    entries = []
    for session in sorted(new_sessions, key=lambda s: s["day_number"]):
        if session.get("kind") == KIND_CARDIO:
            source = source_cardio.get(session["day_number"])
            entry = _cardio_entry(session, source) if source else None
            if entry:
                entries.append(entry)
            continue
        for row in sorted(session.get("session_exercises") or [], key=lambda r: r["id"]):
            entries.append(_strength_entry(session, row, source_rows, latest.get(row["id"]), names, mode))
    return entries
