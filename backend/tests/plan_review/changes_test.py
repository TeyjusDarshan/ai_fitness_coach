"""Tests for backend/plan_review/changes.py: the change list of a weekly review."""
from backend.plan_review.changes import build_changes

KNEE = {"joint_load": "high", "joints": {"name": "knee"}}
NIL = {"joint_load": "nil", "joints": {"name": "ankle"}}


def src_row(row_id, exercise_id=3, name="Squat", sets=3, reps="10"):
    return {"id": row_id, "exercise_id": exercise_id, "sets": sets, "reps": reps, "exercises": {"name": name}}


def new_row(row_id, source_id, exercise_id=3, name="Squat", sets=3, reps="10", reason="held", skipped=False):
    return {"id": row_id, "exercise_id": exercise_id, "sets": sets, "reps": reps, "skipped": skipped,
            "source_session_exercise_id": source_id, "progression_reason": reason,
            "exercises": {"name": name, "exercise_loaded_joints": [KNEE, NIL]}}


def suggestion(sid, row_id, action, status="pending", **kwargs):
    row = {"id": sid, "session_exercise_id": row_id, "action": action, "status": status, "reason": "why",
           "evidence": [{"quote": "q"}], "proposed_sets": None, "proposed_reps": None, "proposed_exercise_id": None}
    row.update(kwargs)
    return row


SOURCE = [{"id": 1, "day_number": 1, "kind": "strength", "session_exercises": [src_row(100)]}]
NEW = [{"id": 11, "day_number": 1, "kind": "strength", "session_exercises": [new_row(110, 100)]}]


def test_unchanged_slot():
    [entry] = build_changes(SOURCE, NEW, [], "shadow")
    assert entry["changed"] is False
    assert entry["before"] == {"exercise_id": 3, "name": "Squat", "sets": 3, "reps": "10"}
    assert entry["engine"]["reason"] == "held"
    assert entry["after"] == {"exercise_id": 3, "name": "Squat", "sets": 3, "reps": "10", "skipped": False}
    assert entry["ai"] is None
    assert entry["loaded_joints"] == ["knee"]  # nil load left out
    assert (entry["session_id"], entry["day_number"], entry["session_exercise_id"]) == (11, 1, 110)


def test_engine_change_without_ai():
    new = [{**NEW[0], "session_exercises": [new_row(110, 100, 4, "Box squat", reps="12", reason="injury")]}]
    [entry] = build_changes(SOURCE, new, [], "live")
    assert entry["changed"] and entry["after"]["name"] == "Box squat" and entry["engine"]["reason"] == "injury"


def test_shadow_applies_pending_ai_swap_hypothetically():
    swap = suggestion(7, 110, "regress", proposed_exercise_id=5, proposed_sets=3, proposed_reps="8")
    [entry] = build_changes(SOURCE, NEW, [swap], "shadow", {5: "Sit to stand"})
    assert entry["after"] == {"exercise_id": 5, "name": "Sit to stand", "sets": 3, "reps": "8", "skipped": False}
    assert entry["engine"]["exercise_id"] == 3  # engine untouched
    assert entry["ai"]["status"] == "pending" and entry["ai"]["suggestion_id"] == 7 and entry["changed"]


def test_live_counts_only_auto_applied():
    applied = suggestion(7, 110, "adjust", "auto_applied", proposed_sets=4, proposed_reps="10")
    [entry] = build_changes(SOURCE, NEW, [applied], "live")
    assert entry["after"]["sets"] == 4 and entry["changed"] and entry["ai"]["status"] == "auto_applied"

    failed = suggestion(8, 110, "skip", "pending")  # ApplyError: still pending
    [entry] = build_changes(SOURCE, NEW, [failed], "live")
    assert entry["after"]["skipped"] is False and not entry["changed"] and entry["ai"]["status"] == "pending"


def test_skip_and_keep():
    [entry] = build_changes(SOURCE, NEW, [suggestion(7, 110, "skip")], "shadow")
    assert entry["after"]["skipped"] is True and entry["changed"]
    [entry] = build_changes(SOURCE, NEW, [suggestion(7, 110, "keep", "no_change")], "shadow")
    assert not entry["changed"] and entry["ai"]["action"] == "keep"


def test_newest_suggestion_wins():
    old = suggestion(7, 110, "skip", "superseded")
    new = suggestion(9, 110, "adjust", proposed_sets=4, proposed_reps=10)
    [entry] = build_changes(SOURCE, NEW, [new, old], "shadow")
    assert entry["ai"]["suggestion_id"] == 9 and entry["after"]["reps"] == "10"


def test_slot_without_source_is_a_change():
    [entry] = build_changes(SOURCE, [{**NEW[0], "session_exercises": [new_row(110, None)]}], [], "shadow")
    assert entry["before"] is None and entry["changed"]


def test_cardio_only_when_level_changed():
    source = SOURCE + [{"id": 2, "day_number": 2, "kind": "cardio", "cardio_rounds": 1, "cardio_work_seconds": 30}]
    same = NEW + [{"id": 12, "day_number": 2, "kind": "cardio", "cardio_rounds": 1, "cardio_work_seconds": 30}]
    assert [e["kind"] for e in build_changes(source, same, [], "shadow")] == ["strength"]
    harder = NEW + [{"id": 12, "day_number": 2, "kind": "cardio", "cardio_rounds": 1, "cardio_work_seconds": 40}]
    entry = build_changes(source, harder, [], "shadow")[1]
    assert entry == {"kind": "cardio", "session_id": 12, "day_number": 2,
                     "before": {"rounds": 1, "work_seconds": 30}, "after": {"rounds": 1, "work_seconds": 40},
                     "changed": True}
