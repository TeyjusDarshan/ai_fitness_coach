from backend.plan_review.highlights import select_highlights


def entry(sid, before, after, reason="easy", ai=None, joints=(), changed=True, kind="strength"):
    return {
        "kind": kind, "session_id": 1, "day_number": 1, "session_exercise_id": sid,
        "before": before, "engine": {**after, "reason": reason}, "after": after,
        "ai": ai, "loaded_joints": list(joints), "changed": changed,
    }


def ex(name, sets=3, reps="10", **extra):
    return {"exercise_id": 1, "name": name, "sets": sets, "reps": reps, **extra}


def ai(action, reason="because", quote=None, source="summary", status="auto_applied"):
    evidence = [{"source": source, "quote": quote, "date": None, "verified": True}] if quote else []
    return {"suggestion_id": 1, "action": action, "reason": reason, "evidence": evidence, "status": status}


def test_quiet_week_when_nothing():
    result = select_highlights([entry(1, ex("Squat"), ex("Squat", reps="11"))], [])
    assert [h["kind"] for h in result] == ["quiet_week"]
    assert result[0]["rank"] == 1


def test_engine_only_changes_and_cardio_never_highlighted():
    changes = [
        entry(1, ex("Squat"), ex("Squat", reps="12"), reason="advanced"),
        {"kind": "cardio", "session_id": 2, "day_number": 2, "before": {}, "after": {}, "changed": True},
        entry(2, ex("Row"), ex("Row"), changed=False),
    ]
    assert select_highlights(changes, [])[0]["kind"] == "quiet_week"


def test_injury_highlight_shape():
    change = entry(10, ex("Squat"), ex("Box squat", reps="12"), reason="injury", joints=["knee"])
    [h] = select_highlights([change], ["knee"])
    assert h == {
        "rank": 1, "kind": "injury", "session_exercise_id": 10, "exercise_name": "Box squat",
        "before_exercise_name": "Squat", "detail": "3x10 → 3x12", "reason_en": "knee pain",
        "quote": None, "joint": "knee",
    }


def test_ai_change_on_painful_joint_is_pain_tier_and_beats_swap():
    swap = entry(1, ex("A"), ex("B"), ai=ai("progress", quote="felt easy"))
    pain = entry(2, ex("Lunge"), ex("Lunge", sets=2), ai=ai("adjust", "knee hurts"), joints=["knee"])
    result = select_highlights([swap, pain], ["knee"])
    assert [h["session_exercise_id"] for h in result] == [2, 1]
    assert result[0]["joint"] == "knee"


def test_tier_order_and_cut_at_three():
    changes = [
        entry(1, ex("A"), ex("A", sets=4), ai=ai("adjust")),
        entry(2, ex("B"), ex("B", sets=4), ai=ai("adjust", quote="too easy")),
        entry(3, ex("C"), ex("C"), ai=ai("skip")),
        entry(4, ex("D"), ex("E"), ai=ai("regress")),
        entry(5, ex("F"), ex("G"), ai=ai("progress", quote="loved it")),
    ]
    result = select_highlights(changes, [])
    assert [h["session_exercise_id"] for h in result] == [5, 4, 3]
    assert [h["rank"] for h in result] == [1, 2, 3]


def test_quoted_adjust_before_unquoted_and_quote_sources():
    changes = [
        entry(1, ex("A"), ex("A", sets=4), ai=ai("adjust")),
        entry(2, ex("B"), ex("B", sets=4), ai=ai("adjust", quote="same_day text", source="same_day_history")),
        entry(3, ex("C"), ex("C", sets=4), ai=ai("adjust", quote="she said it", source="last_7_days")),
    ]
    result = select_highlights(changes, [])
    assert [h["session_exercise_id"] for h in result] == [3, 1, 2]
    assert result[0]["quote"] == "she said it"
    assert result[2]["quote"] is None  # a non-her-words source is not offered as a quote


def test_keep_and_dead_statuses_ignored():
    changes = [
        entry(1, ex("A"), ex("A"), ai=ai("keep")),
        entry(2, ex("B"), ex("B", sets=2), ai=ai("adjust", status="undone")),
    ]
    assert select_highlights(changes, [])[0]["kind"] == "quiet_week"


def test_skip_has_no_detail():
    change = entry(1, ex("A"), ex("A", skipped=True), ai=ai("skip", "shoulder tweak"))
    [h] = select_highlights([change], [])
    assert h["kind"] == "ai_skip" and h["detail"] is None and h["reason_en"] == "shoulder tweak"


def test_per_set_reps_compact():
    change = entry(1, ex("A", reps="10"), ex("A", reps="11,10,10"), ai=ai("adjust"))
    assert select_highlights([change], [])[0]["detail"] == "3x10 → 3x11,10,10"
    change = entry(1, ex("A", reps="10"), ex("A", reps=[12, 12, 12]), ai=ai("adjust"))
    assert select_highlights([change], [])[0]["detail"] == "3x10 → 3x12"


def test_pain_no_change_when_room_and_not_when_full():
    other = entry(1, ex("A"), ex("A", sets=4), ai=ai("adjust"))
    result = select_highlights([other], ["knee"])
    assert [h["kind"] for h in result] == ["pain_no_change", "ai_adjust"]
    assert result[0]["joint"] == "knee"

    full = [entry(i, ex("A"), ex("B"), ai=ai("progress")) for i in range(1, 4)]
    assert all(h["kind"] != "pain_no_change" for h in select_highlights(full, ["knee"]))


def test_pain_only_week_is_one_pain_no_change():
    result = select_highlights([], ["knee"])
    assert [h["kind"] for h in result] == ["pain_no_change"]


def test_long_reason_trimmed():
    change = entry(1, ex("A"), ex("B"), ai=ai("progress", "word " * 80))
    reason = select_highlights([change], [])[0]["reason_en"]
    assert len(reason) <= 125 and reason.endswith("...")
