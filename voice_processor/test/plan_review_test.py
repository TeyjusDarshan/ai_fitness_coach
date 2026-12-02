"""Tests for the weekly plan review handler (voice_processor/plan_review.py).
Every collaborator is a fake or a mock: no database, Claude, TTS or WhatsApp."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.coach_agent.apply import ApplyError
from backend.plan_review.contract import TARGET_PROGRESSION_REVIEW
from voice_processor import consumer, plan_review as pr

NOW = datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)
SOURCE_ID, NEW_ID = 5, 6


def row(row_id, source_id=None, exercise_id=3, name="Squat", sets=3, reps="10"):
    return {"id": row_id, "exercise_id": exercise_id, "sets": sets, "reps": reps, "skipped": False,
            "source_session_exercise_id": source_id, "progression_reason": "held",
            "exercises": {"name": name, "exercise_loaded_joints": []}}


def new_sessions():
    return [{"id": 11, "day_number": 1, "kind": "strength", "session_exercises": [row(110, 100)]},
            {"id": 12, "day_number": 2, "kind": "cardio", "cardio_rounds": 1, "cardio_work_seconds": 30,
             "session_exercises": []}]


def old_sessions():
    return [{"id": 1, "day_number": 1, "kind": "strength", "session_exercises": [row(100)]},
            {"id": 2, "day_number": 2, "kind": "cardio", "cardio_rounds": 1, "cardio_work_seconds": 30}]


def adjust(sid=7, status="pending"):
    return {"id": sid, "session_exercise_id": 110, "action": "adjust", "status": status, "reason": "r",
            "evidence": [], "proposed_sets": 4, "proposed_reps": "10", "proposed_exercise_id": None,
            "before": {"exercise_id": 3, "name": "Squat", "sets": 3, "reps": "10"}}


def make_deps(mode="shadow", review=None, suggestions=None):
    review = review if review is not None else {
        "id": 1, "user_id": "u", "source_plan_id": SOURCE_ID, "mode": mode, "status": "queued"}
    review_repo = MagicMock()
    review_repo.get_by_source.return_value = review
    review_repo.unfinished_child_plan.return_value = {"id": NEW_ID}
    review_repo.load_plan_sessions.side_effect = lambda plan_id: new_sessions() if plan_id == NEW_ID else old_sessions()
    review_repo.exercise_names.return_value = {}
    review_repo.painful_joints.return_value = ["knee"]
    review_repo.get_profile.return_value = {"name": "Priya", "gender": "female", "timezone": "Asia/Kolkata"}

    coach_repo = MagicMock()
    coach_repo.get_session.return_value = {"id": 11}
    coach_repo.save_run.side_effect = lambda *a, **k: {"id": 1, "exercise_suggestions": suggestions or [adjust()]}
    facts = {"user_id": "u", "exercises": {110: {"actionable": True}}}
    deps = pr.Deps(
        review_repo=review_repo, plan_repo=MagicMock(), coach_repo=coach_repo, summary_repo=MagicMock(),
        exercise_repo=MagicMock(), summarize_client=MagicMock(), summarize=MagicMock(),
        build_context=MagicMock(return_value=("ctx", facts)),
        suggest=MagicMock(return_value=SimpleNamespace(overview=" ok ", exercises=["x"])), suggest_model="m",
        validate_suggestions=MagicMock(return_value=["validated"]),
        apply_suggestion=MagicMock(),
        select_highlights=MagicMock(return_value=[{"rank": 1}]),
        write_note=MagicMock(return_value=("the note", "model")),
        fallback_note=MagicMock(return_value="fixed note"),
        delivery_window=MagicMock(return_value=(NOW, NOW.replace(hour=14))),
        generate_voice_note_at=MagicMock(return_value="https://audio/x.ogg"),
    )
    return deps


def final_update(deps):
    return deps.review_repo.update.call_args_list[-1].args[1]


def test_shadow_review_stores_everything_but_applies_nothing():
    deps = make_deps("shadow")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)

    deps.plan_repo.mark_plan_completed.assert_called_once_with(SOURCE_ID)
    deps.summarize_client.assert_called_once()
    assert deps.coach_repo.save_run.call_args.kwargs == {"plan_review_id": 1}
    deps.apply_suggestion.assert_not_called()
    deps.generate_voice_note_at.assert_not_called()
    fields = final_update(deps)
    assert fields["status"] == "ready" and fields["delivery_status"] == "skipped_shadow"
    assert fields["note_text"] == "the note" and fields["highlights"] == [{"rank": 1}]
    assert fields["error"] is None and "audio_url" not in fields
    [strength] = fields["changes"]  # unchanged cardio is left out
    assert strength["after"]["sets"] == 4 and strength["ai"]["status"] == "pending"
    assert {"new_plan_id": NEW_ID} == deps.review_repo.update.call_args_list[1].args[1]


def test_live_review_applies_speaks_and_sets_the_window():
    deps = make_deps("live")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)

    args, kwargs = deps.apply_suggestion.call_args
    assert args[3]["id"] == 7 and kwargs == {"status": "auto_applied"}
    fields = final_update(deps)
    assert fields["status"] == "ready" and fields["delivery_status"] == "pending"
    assert fields["audio_url"] == "https://audio/x.ogg"
    assert fields["deliver_after"] == NOW.isoformat() and "deliver_by" in fields
    name = deps.generate_voice_note_at.call_args.args[1]
    assert name == f"plan_{NEW_ID}/plan_review.ogg"
    assert deps.generate_voice_note_at.call_args.kwargs["prefer_elevenlabs"] is True
    assert fields["changes"][0]["ai"]["status"] == "auto_applied"


def test_apply_error_is_recorded_not_fatal():
    deps = make_deps("live")
    deps.apply_suggestion.side_effect = ApplyError("changed since")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    fields = final_update(deps)
    assert fields["status"] == "ready" and "changed since" in fields["error"]
    assert fields["changes"][0]["ai"]["status"] == "pending" and not fields["changes"][0]["changed"]


def test_ai_failure_keeps_the_engine_plan():
    deps = make_deps("shadow")
    deps.suggest.side_effect = RuntimeError("boom")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    fields = final_update(deps)
    assert fields["status"] == "ready" and "AI Coach failed: boom" in fields["error"]
    assert fields["changes"][0]["ai"] is None


def test_summary_failure_is_logged_and_the_run_continues():
    deps = make_deps("shadow")
    deps.summarize_client.side_effect = RuntimeError("no summary")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    assert deps.suggest.called and "summary refresh failed" in final_update(deps)["error"]


def test_note_failure_uses_fallback_note():
    deps = make_deps("shadow")
    deps.write_note.side_effect = RuntimeError("refused")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    fields = final_update(deps)
    assert fields["note_text"] == "fixed note" and fields["status"] == "ready"
    deps.fallback_note.assert_called_once_with([{"rank": 1}], "female")


def test_tts_failure_falls_back_to_in_app():
    deps = make_deps("live")
    deps.generate_voice_note_at.side_effect = RuntimeError("tts down")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    fields = final_update(deps)
    assert fields["status"] == "ready" and fields["delivery_status"] == "in_app" and fields["audio_url"] is None
    assert "voice note failed" in fields["error"]
    deps.delivery_window.assert_not_called()


def test_no_new_plan_fails_the_review():
    deps = make_deps()
    deps.review_repo.unfinished_child_plan.return_value = None
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    assert final_update(deps) == {"status": "failed", "error": "no_new_plan"}
    deps.suggest.assert_not_called()


def test_ready_review_is_skipped():
    deps = make_deps(review={"id": 1, "user_id": "u", "source_plan_id": SOURCE_ID, "mode": "live", "status": "ready"})
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    deps.review_repo.update.assert_not_called()
    deps.plan_repo.mark_plan_completed.assert_not_called()


def test_missing_review_is_queued_as_backfill():
    deps = make_deps()
    deps.review_repo.get_by_source.return_value = None
    deps.review_repo.get_plan.return_value = {"id": SOURCE_ID, "user_id": "u"}
    deps.review_repo.queue.return_value = {"id": 2, "user_id": "u", "source_plan_id": SOURCE_ID, "mode": "shadow"}
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    assert deps.review_repo.queue.call_args.args[:3] == ("u", SOURCE_ID, "backfill")
    assert final_update(deps)["status"] == "ready"


def test_unexpected_error_marks_failed():
    deps = make_deps()
    deps.plan_repo.mark_plan_completed.side_effect = RuntimeError("db down")
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    assert final_update(deps) == {"status": "failed", "error": "db down"}


def test_no_actionable_exercise_skips_the_ai():
    deps = make_deps()
    deps.build_context.return_value = ("ctx", {"user_id": "u", "exercises": {110: {"actionable": False}}})
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)
    deps.suggest.assert_not_called()
    assert final_update(deps)["status"] == "ready"


def test_target_is_registered(monkeypatch):
    from voice_processor import processors
    assert consumer.TARGET_PROGRESSION_REVIEW == TARGET_PROGRESSION_REVIEW
    handled = MagicMock()
    monkeypatch.setattr(processors.plan_review, "default_deps", lambda: "deps")
    monkeypatch.setattr(processors.plan_review, "handle_plan_review", handled)
    registry = processors.build_processors(MagicMock(), MagicMock())
    registry[TARGET_PROGRESSION_REVIEW].handle({"source_plan_id": 5})
    handled.assert_called_once_with("deps", {"source_plan_id": 5})


# ---------- real change list, highlights, note prompt input, delivery window ----------

def _knee_row(row_id, source_id, exercise_id, name, reason="held", reps="10"):
    entry = row(row_id, source_id, exercise_id, name, reps=reps)
    entry["progression_reason"] = reason
    entry["exercises"]["exercise_loaded_joints"] = [{"joint_load": "high", "joints": {"name": "knee"}}]
    return entry


def _suggestion(sid, row_id, action, **kwargs):
    base = {"id": sid, "session_exercise_id": row_id, "action": action, "status": "pending", "reason": "knee hurts",
            "evidence": [{"source": "last_7_days", "quote": "my knee hurts", "date": "2026-12-01", "verified": True}],
            "proposed_sets": None, "proposed_reps": None, "proposed_exercise_id": None,
            "before": {"exercise_id": 3, "name": "Squat", "sets": 3, "reps": "10"}}
    base.update(kwargs)
    return base


def _real_deps(mode, monkeypatch):
    """make_deps with the real pure pieces; only I/O stays fake."""
    from backend.plan_review import delivery, highlights, note
    deps = make_deps(mode)
    old = [{"id": 1, "day_number": 1, "kind": "strength",
            "session_exercises": [row(100, exercise_id=3, name="Squat"), row(101, exercise_id=8, name="Lunge"),
                                  row(102, exercise_id=9, name="Row")]}]
    new = [{"id": 11, "day_number": 1, "kind": "strength", "session_exercises": [
        _knee_row(110, 100, 4, "Box squat", reason="injury"),           # engine swap because of the knee
        _knee_row(111, 101, 8, "Lunge"),                                # AI regress
        _knee_row(112, 102, 9, "Row")]}]                                # AI keep
    deps.review_repo.load_plan_sessions.side_effect = lambda pid: new if pid == NEW_ID else old
    deps.review_repo.exercise_names.return_value = {20: "Split squat"}
    saved = [
        _suggestion(7, 111, "regress", proposed_exercise_id=20, proposed_sets=3, proposed_reps="8"),
        _suggestion(8, 112, "keep", status="no_change"),
    ]
    deps.coach_repo.save_run.side_effect = lambda *a, **k: {"id": 1, "exercise_suggestions": saved}
    deps.select_highlights = highlights.select_highlights
    deps.delivery_window = delivery.delivery_window
    deps.write_note = note.write_note
    deps.fallback_note = note.fallback_note
    claude = MagicMock(return_value=("Hi ma, ippo knee ku easy version", "claude-sonnet-5-5"))
    monkeypatch.setattr(note, "_call", claude)
    return deps, claude


def test_live_review_end_to_end_with_real_pure_pieces(monkeypatch):
    deps, claude = _real_deps("live", monkeypatch)
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)  # 06:00 UTC = 11:30 IST: inside the window

    fields = final_update(deps)
    assert fields["status"] == "ready" and fields["error"] is None
    by_id = {c["session_exercise_id"]: c for c in fields["changes"]}
    assert by_id[110]["after"]["name"] == "Box squat" and by_id[110]["ai"] is None
    assert by_id[111]["after"]["name"] == "Split squat" and by_id[111]["ai"]["status"] == "auto_applied"
    assert by_id[112]["changed"] is False and by_id[112]["ai"]["action"] == "keep"
    assert [(h["rank"], h["kind"], h["exercise_name"]) for h in fields["highlights"]] == [
        (1, "injury", "Box squat"), (2, "ai_swap", "Split squat")]
    claude.assert_called_once()
    assert fields["note_text"] == "Hi ma, ippo knee ku easy version"
    assert deps.apply_suggestion.call_count == 1  # the keep isn't applied
    assert fields["delivery_status"] == "pending"
    assert fields["deliver_after"] == NOW.isoformat()
    assert fields["deliver_by"] == datetime(2026, 12, 2, 14, 30, tzinfo=timezone.utc).isoformat()  # 20:00 IST
    assert fields["audio_url"] == "https://audio/x.ogg"


def test_shadow_review_end_to_end_applies_nothing(monkeypatch):
    deps, _ = _real_deps("shadow", monkeypatch)
    pr.handle_plan_review(deps, {"source_plan_id": SOURCE_ID}, NOW)

    deps.apply_suggestion.assert_not_called()
    deps.generate_voice_note_at.assert_not_called()
    fields = final_update(deps)
    assert fields["status"] == "ready" and fields["delivery_status"] == "skipped_shadow"
    swap = next(c for c in fields["changes"] if c["session_exercise_id"] == 111)
    assert swap["after"]["name"] == "Split squat" and swap["ai"]["status"] == "pending"  # would apply
    assert "deliver_after" not in fields
