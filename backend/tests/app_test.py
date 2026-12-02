"""Tests for the PWA's session endpoints (POST /api/sessions/<session_id>/start
and /complete, plus the scheduled-date lock shared with set/RPE logging) and
the dashboard.

Supabase is mocked (see conftest.app_module): the plan_repo methods these
endpoints call are swapped for MagicMocks so these tests exercise only the
endpoints' own logic, not the repository's Supabase queries.
"""
from datetime import date
from unittest.mock import MagicMock

import pytest

from backend.plan_review.readiness import Readiness

TODAY = date(2026, 10, 13)


@pytest.fixture(autouse=True)
def fixed_today(app_module, monkeypatch):
    monkeypatch.setattr(app_module, "app_today", lambda: TODAY)


def _summary(plan_completed=False):
    return {
        "session_id": 42,
        "day_number": 2,
        "exercises_completed": 3,
        "total_exercises": 3,
        "sets_completed": 9,
        "total_sets": 9,
        "total_time_seconds": 1800,
        "plan_completed": plan_completed,
    }


def _session_42(app_module, monkeypatch, owner="usr_1", scheduled_date="2026-10-13", completed_at=None,
                kind="strength"):
    monkeypatch.setattr(app_module.plan_repo, "get_session", MagicMock(return_value={
        "id": 42,
        "plan_id": 7,
        "day_number": 2,
        "kind": kind,
        "scheduled_date": scheduled_date,
        "completed_at": completed_at,
        "plans": {"user_id": owner, "plan_type": "3_day", "completed": False},
    }))


# --- complete ------------------------------------------------------------------

@pytest.fixture(autouse=True)
def completed_count(app_module, monkeypatch):
    count = MagicMock(return_value=4)
    monkeypatch.setattr(app_module.plan_repo, "count_completed_sessions", count)
    monkeypatch.setattr(app_module.plan_repo, "week_number", MagicMock(return_value=1))
    return count


def test_complete_session_success_returns_summary_with_points(app_module, sign_in, monkeypatch, completed_count):
    _session_42(app_module, monkeypatch)
    monkeypatch.setattr(
        app_module.plan_repo, "complete_session", MagicMock(return_value={**_summary(), "newly_completed": True})
    )

    response = sign_in("usr_1").post("/api/sessions/42/complete")

    assert response.status_code == 200
    assert response.get_json() == {**_summary(), "points": 100, "points_earned": 25}
    app_module.plan_repo.complete_session.assert_called_once_with(42)
    completed_count.assert_called_once_with("usr_1")


def test_recompleting_a_session_earns_no_points(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch, completed_at="2026-10-13T04:00:00+00:00")
    monkeypatch.setattr(
        app_module.plan_repo, "complete_session", MagicMock(return_value={**_summary(), "newly_completed": False})
    )

    body = sign_in("usr_1").post("/api/sessions/42/complete").get_json()

    assert (body["points"], body["points_earned"]) == (100, 0)


def test_complete_session_not_found_returns_404(app_module, sign_in, monkeypatch):
    monkeypatch.setattr(app_module.plan_repo, "get_session", MagicMock(return_value=None))
    monkeypatch.setattr(app_module.plan_repo, "complete_session", MagicMock())

    response = sign_in("usr_1").post("/api/sessions/999/complete")

    assert response.status_code == 404
    app_module.plan_repo.complete_session.assert_not_called()


def test_complete_session_repo_failure_returns_500(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch)
    monkeypatch.setattr(
        app_module.plan_repo, "complete_session", MagicMock(side_effect=RuntimeError("db unreachable"))
    )

    response = sign_in("usr_1").post("/api/sessions/42/complete")

    assert response.status_code == 500


# --- start + scheduled-date lock -------------------------------------------------

def test_start_session_on_its_date_starts_it(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch, scheduled_date="2026-10-13")
    monkeypatch.setattr(app_module.plan_repo, "start_session", MagicMock(return_value={"id": 42}))

    response = sign_in("usr_1").post("/api/sessions/42/start")

    assert response.status_code == 200
    app_module.plan_repo.start_session.assert_called_once_with(42, False)


@pytest.mark.parametrize("gender, body, expected", [
    ("female", {"is_period": True}, True),
    ("female", {"is_period": False}, False),
    ("female", {"is_period": "yes"}, False),
    ("female", {}, False),
    ("male", {"is_period": True}, False),
    ("other", {"is_period": True}, False),
    (None, {"is_period": True}, False),
])
def test_start_session_honours_is_period_only_for_women(app_module, sign_in, monkeypatch, gender, body, expected):
    _session_42(app_module, monkeypatch, scheduled_date="2026-10-13")
    monkeypatch.setattr(app_module.plan_repo, "start_session", MagicMock(return_value={"id": 42}))
    monkeypatch.setattr(app_module.plan_repo, "get_gender", MagicMock(return_value=gender))

    response = sign_in("usr_1").post("/api/sessions/42/start", json=body)

    assert response.status_code == 200
    app_module.plan_repo.start_session.assert_called_once_with(42, expected)


@pytest.mark.parametrize("method, path, body, repo_method", [
    ("post", "/api/sessions/42/start", None, "start_session"),
    ("patch", "/api/sessions/42/exercises/7/sets/1", {"completed_reps": 10}, "log_set"),
    ("patch", "/api/sessions/42/exercises/7/rpe", {"rpe": 8}, "log_rpe"),
    ("post", "/api/sessions/42/complete", None, "complete_session"),
])
def test_uncompleted_session_after_its_date_is_missed(app_module, sign_in, monkeypatch, method, path, body, repo_method):
    _session_42(app_module, monkeypatch, scheduled_date="2026-10-12")
    monkeypatch.setattr(app_module.plan_repo, repo_method, MagicMock())

    response = getattr(sign_in("usr_1"), method)(path, json=body)

    assert response.status_code == 409
    assert response.get_json() == {
        "error": "This workout was missed.",
        "scheduled_date": "2026-10-12",
        "missed": True,
    }
    getattr(app_module.plan_repo, repo_method).assert_not_called()


def test_completed_session_after_its_date_can_still_be_reopened(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch, scheduled_date="2026-10-12", completed_at="2026-10-12T10:30:00+00:00")
    monkeypatch.setattr(app_module.plan_repo, "complete_session", MagicMock(return_value=_summary()))

    assert sign_in("usr_1").post("/api/sessions/42/complete").status_code == 200


@pytest.mark.parametrize("method, path, body, repo_method", [
    ("post", "/api/sessions/42/start", None, "start_session"),
    ("patch", "/api/sessions/42/exercises/7/sets/1", {"completed_reps": 10}, "log_set"),
    ("patch", "/api/sessions/42/exercises/7/rpe", {"rpe": 8}, "log_rpe"),
    ("post", "/api/sessions/42/complete", None, "complete_session"),
])
def test_session_before_its_date_is_locked(app_module, sign_in, monkeypatch, method, path, body, repo_method):
    _session_42(app_module, monkeypatch, scheduled_date="2026-10-14")
    monkeypatch.setattr(app_module.plan_repo, repo_method, MagicMock())

    response = getattr(sign_in("usr_1"), method)(path, json=body)

    assert response.status_code == 409
    assert response.get_json() == {
        "error": "This workout opens on Wed 14 Oct.",
        "scheduled_date": "2026-10-14",
    }
    getattr(app_module.plan_repo, repo_method).assert_not_called()


# --- dashboard -------------------------------------------------------------------

def _schedule_day(day_number, is_rest_day, session_id=None, scheduled_date=None):
    return {
        "day_number": day_number,
        "day_label": f"Day {day_number}",
        "split_name": "Rest" if is_rest_day else "Full Body",
        "is_rest_day": is_rest_day,
        "session_id": session_id,
        "scheduled_date": scheduled_date,
        "primary": [],
        "secondary": [],
    }


def test_dashboard_dates_and_locks_each_day(app_module, sign_in, monkeypatch):
    sessions = {
        1: {"id": 11, "scheduled_date": "2026-10-12", "started_at": "x", "completed_at": "y"},
        3: {"id": 13, "scheduled_date": "2026-10-14", "started_at": None, "completed_at": None},
    }
    plan = {
        "plan_type": "3_day",
        "plan_selection_reason": None,
        "medical_clearance_warning": None,
        "coach_notes": None,
        "safety_summary": None,
        "schedule": [
            _schedule_day(1, False, 11, "2026-10-12"),
            _schedule_day(2, True),
            _schedule_day(3, False, 13, "2026-10-14"),
        ],
    }
    monkeypatch.setattr(
        app_module.plan_repo,
        "get_unfinished_plan",
        MagicMock(return_value={"id": 7, "completed": False, "plan": plan, "sessions": sessions, "workouts": []}),
    )
    monkeypatch.setattr(app_module.plan_repo, "get_profile", MagicMock(return_value={}))

    response = sign_in("usr_1").get("/api/users/usr_1/dashboard")

    assert response.status_code == 200
    data = response.get_json()
    assert data["plan_id"] == 7
    days = [(d["day_number"], d["session_id"], d["date"], d["status"], d["locked"]) for d in data["days"]]
    assert days == [
        (1, 11, "2026-10-12", "completed", False),
        (2, None, "2026-10-13", "rest", False),
        (3, 13, "2026-10-14", "next", True),
    ]


def test_dashboard_marks_a_missed_day_and_moves_next_past_it(app_module, sign_in, monkeypatch):
    sessions = {
        1: {"id": 11, "scheduled_date": "2026-10-12", "started_at": "x", "completed_at": None},
        2: {"id": 12, "scheduled_date": "2026-10-13", "started_at": None, "completed_at": None},
        4: {"id": 14, "scheduled_date": "2026-10-15", "started_at": None, "completed_at": None},
    }
    plan = {
        "plan_type": "4_day",
        "plan_selection_reason": None,
        "medical_clearance_warning": None,
        "coach_notes": None,
        "safety_summary": None,
        "schedule": [
            _schedule_day(1, False, 11, "2026-10-12"),
            _schedule_day(2, False, 12, "2026-10-13"),
            _schedule_day(3, True),
            _schedule_day(4, False, 14, "2026-10-15"),
        ],
    }
    monkeypatch.setattr(
        app_module.plan_repo,
        "get_unfinished_plan",
        MagicMock(return_value={"id": 7, "completed": False, "plan": plan, "sessions": sessions, "workouts": []}),
    )
    monkeypatch.setattr(app_module.plan_repo, "get_profile", MagicMock(return_value={}))

    data = sign_in("usr_1").get("/api/users/usr_1/dashboard").get_json()

    assert [(d["day_number"], d["status"], d["locked"]) for d in data["days"]] == [
        (1, "missed", False),
        (2, "next", False),
        (3, "rest", False),
        (4, "upcoming", True),
    ]


# --- dashboard workout panels ------------------------------------------------------

def _workout(session_id, plan_id, scheduled_date, completed_at=None, started_at=None, name="Full Body"):
    return {
        "session_id": session_id,
        "plan_id": plan_id,
        "day_number": session_id % 10,
        "name": name,
        "scheduled_date": scheduled_date,
        "started_at": started_at,
        "completed_at": completed_at,
        "exercises": [],
    }


def _dashboard_with_workouts(app_module, sign_in, monkeypatch, workouts):
    plan = {
        "plan_type": "4_day",
        "plan_selection_reason": None,
        "medical_clearance_warning": None,
        "coach_notes": None,
        "safety_summary": None,
        "schedule": [],
    }
    monkeypatch.setattr(
        app_module.plan_repo,
        "get_unfinished_plan",
        MagicMock(return_value={"id": 7, "completed": False, "plan": plan, "sessions": {}, "workouts": workouts}),
    )
    monkeypatch.setattr(app_module.plan_repo, "get_profile", MagicMock(return_value={}))
    monkeypatch.setattr(app_module.plan_repo, "count_completed_sessions", MagicMock(return_value=3))
    monkeypatch.setattr(app_module.plan_repo, "week_number", MagicMock(return_value=2))
    response = sign_in("usr_1").get("/api/users/usr_1/dashboard")
    assert response.status_code == 200
    assert response.get_json()["week_number"] == 2
    app_module.plan_repo.week_number.assert_called_with("usr_1", 7)
    return response.get_json()["workouts"]


def _panels(workouts):
    return [(w["session_id"], w["status"], w["date"], w["is_next"], w["can_start"]) for w in workouts]


def test_dashboard_workouts_show_last_two_past_then_every_scheduled_one(app_module, sign_in, monkeypatch):
    # TODAY is Tue 2026-10-13.
    workouts = _dashboard_with_workouts(app_module, sign_in, monkeypatch, [
        _workout(11, 7, "2026-10-10", completed_at="2026-10-10T04:00:00+00:00"),
        _workout(12, 7, "2026-10-11"),
        # 19:00 UTC on the 12th is 00:30 IST on the 13th: shown on the 13th.
        _workout(13, 7, "2026-10-12", completed_at="2026-10-12T19:00:00+00:00"),
        _workout(14, 7, "2026-10-13", started_at="2026-10-13T03:00:00+00:00"),
        _workout(15, 7, "2026-10-15"),
    ])

    assert _panels(workouts) == [
        (12, "missed", "2026-10-11", False, False),
        (13, "completed", "2026-10-13", False, False),
        (14, "scheduled", "2026-10-13", True, True),
        (15, "scheduled", "2026-10-15", False, False),
    ]


def test_dashboard_workouts_mark_todays_and_carry_their_duration(app_module, sign_in, monkeypatch):
    workouts = _dashboard_with_workouts(app_module, sign_in, monkeypatch, [
        _workout(13, 7, "2026-10-13", started_at="2026-10-13T03:00:00+00:00",
                 completed_at="2026-10-13T03:40:00+00:00"),
        _workout(15, 7, "2026-10-15"),
    ])

    assert [(w["session_id"], w["is_today"], w["duration_seconds"]) for w in workouts] == [
        (13, True, 2400),
        (15, False, None),
    ]


def test_dashboard_gives_25_points_per_completed_workout(app_module, sign_in, monkeypatch):
    _dashboard_with_workouts(app_module, sign_in, monkeypatch, [])
    count = app_module.plan_repo.count_completed_sessions

    body = sign_in("usr_1").get("/api/users/usr_1/dashboard").get_json()

    assert body["points"] == 75
    count.assert_called_with("usr_1")


# --- past workouts ----------------------------------------------------------------

def _history_entry(session_id, status, shown_date):
    return {
        **_workout(session_id, 7, shown_date),
        "status": status,
        "date": shown_date,
        "duration_seconds": 1800 if status == "completed" else None,
        "analysis": "coach text",
        "analysis_audio_url": "https://audio",
        "has_feedback": True,
    }


@pytest.fixture
def past_history(app_module, monkeypatch):
    # Newest first, as get_user_workout_history returns them; TODAY is 2026-10-13.
    past = [
        _history_entry(5, "completed", "2026-10-13"),
        _history_entry(4, "missed", "2026-10-11"),
        _history_entry(3, "completed", "2026-10-09"),
        _history_entry(2, "completed", "2026-10-07"),
        _history_entry(1, "completed", "2026-10-05"),
    ]
    history = MagicMock(return_value={"scheduled": [], "past": past})
    monkeypatch.setattr(app_module.plan_repo, "get_user_workout_history", history)
    return history


@pytest.mark.parametrize("query, expected_ids", [
    ("", [5, 4]),
    ("?offset=2&limit=2", [3, 2]),
    ("?offset=4&limit=2", [1]),
    ("?offset=9", []),
])
def test_past_workouts_are_paged_newest_first_with_totals(sign_in, past_history, query, expected_ids):
    response = sign_in("usr_1").get(f"/api/users/usr_1/past-workouts{query}")

    assert response.status_code == 200
    body = response.get_json()
    assert [w["session_id"] for w in body["workouts"]] == expected_ids
    assert (body["total"], body["completed"], body["missed"]) == (5, 4, 1)


def test_past_workouts_drop_coach_only_fields_and_mark_today(sign_in, past_history):
    [today, missed] = sign_in("usr_1").get("/api/users/usr_1/past-workouts").get_json()["workouts"]

    for workout in (today, missed):
        assert not {"analysis", "analysis_audio_url", "has_feedback"} & workout.keys()
        assert (workout["is_next"], workout["can_start"]) == (False, False)
    assert (today["is_today"], today["duration_seconds"]) == (True, 1800)
    assert missed["is_today"] is False


@pytest.mark.parametrize("query, expected", [("?limit=0", 1), ("?limit=500", 5)])
def test_past_workouts_limit_is_clamped(sign_in, past_history, query, expected):
    body = sign_in("usr_1").get(f"/api/users/usr_1/past-workouts{query}").get_json()
    assert len(body["workouts"]) == expected


@pytest.mark.parametrize("query", ["?offset=-1", "?offset=abc", "?limit=x"])
def test_past_workouts_reject_bad_paging(sign_in, past_history, query):
    assert sign_in("usr_1").get(f"/api/users/usr_1/past-workouts{query}").status_code == 400


def test_past_workouts_of_another_user_are_forbidden(sign_in, past_history):
    assert sign_in("usr_1").get("/api/users/usr_2/past-workouts").status_code == 403
    past_history.assert_not_called()


# --- voice feedback ---------------------------------------------------------------

@pytest.fixture
def storage(app_module, monkeypatch):
    stub = MagicMock()
    stub.create_signed_url.return_value = "https://signed.example/session_42.webm?token=abc"
    monkeypatch.setattr(app_module, "feedback_storage", lambda: stub)
    monkeypatch.setattr(app_module.plan_repo, "set_feedback_audio_path", MagicMock())
    return stub


def _upload(client, data=b"voice", mimetype="audio/webm;codecs=opus", field="audio"):
    import io

    return client.post(
        "/api/sessions/42/feedback-audio",
        data={field: (io.BytesIO(data), "feedback", mimetype)} if field else {},
        content_type="multipart/form-data",
    )


def test_feedback_upload_stores_the_recording_and_records_its_path(app_module, sign_in, monkeypatch, storage):
    _session_42(app_module, monkeypatch, completed_at="2026-10-13T10:00:00+00:00")

    response = _upload(sign_in("usr_1"))

    assert response.status_code == 200
    assert response.get_json() == {"feedback_audio_path": "session_42.webm"}
    storage.store.assert_called_once_with(b"voice", "session_42.webm", "audio/webm")
    app_module.plan_repo.set_feedback_audio_path.assert_called_once_with(42, "session_42.webm")
    storage.remove.assert_not_called()


def test_rerecording_in_another_format_removes_the_old_file(app_module, sign_in, monkeypatch, storage):
    _session_42(app_module, monkeypatch)
    session = app_module.plan_repo.get_session.return_value
    session["feedback_audio_path"] = "session_42.webm"

    response = _upload(sign_in("usr_1"), mimetype="audio/mp4")

    assert response.get_json() == {"feedback_audio_path": "session_42.m4a"}
    storage.remove.assert_called_once_with("session_42.webm")


@pytest.mark.parametrize("kwargs, status", [
    ({"field": None}, 400),                       # no file
    ({"data": b""}, 400),                         # empty
    ({"mimetype": "video/mp4"}, 415),             # not audio we store
    ({"data": b"x" * (4 * 1024 * 1024 + 1)}, 413),  # too big
])
def test_feedback_upload_rejects_bad_files(app_module, sign_in, monkeypatch, storage, kwargs, status):
    _session_42(app_module, monkeypatch)

    response = _upload(sign_in("usr_1"), **kwargs)

    assert response.status_code == status
    storage.store.assert_not_called()


def test_feedback_upload_to_another_users_session_is_refused(app_module, sign_in, monkeypatch, storage):
    _session_42(app_module, monkeypatch, owner="usr_2")

    response = _upload(sign_in("usr_1"))

    assert response.status_code == 403
    storage.store.assert_not_called()


def test_feedback_upload_storage_failure_returns_500_without_recording_a_path(app_module, sign_in, monkeypatch, storage):
    _session_42(app_module, monkeypatch)
    storage.store.side_effect = RuntimeError("bucket unreachable")

    response = _upload(sign_in("usr_1"))

    assert response.status_code == 500
    app_module.plan_repo.set_feedback_audio_path.assert_not_called()


def test_feedback_link_is_a_signed_url_for_the_stored_path(app_module, sign_in, monkeypatch, storage):
    _session_42(app_module, monkeypatch)
    app_module.plan_repo.get_session.return_value["feedback_audio_path"] = "session_42.webm"

    response = sign_in("usr_1").get("/api/sessions/42/feedback-audio")

    assert response.status_code == 200
    assert response.get_json() == {"url": "https://signed.example/session_42.webm?token=abc"}
    storage.create_signed_url.assert_called_once_with("session_42.webm", 3600)


def test_feedback_link_without_a_recording_is_404(app_module, sign_in, monkeypatch, storage):
    _session_42(app_module, monkeypatch)

    assert sign_in("usr_1").get("/api/sessions/42/feedback-audio").status_code == 404


def test_coach_can_get_a_feedback_link_with_the_admin_key(app_module, monkeypatch, storage):
    _session_42(app_module, monkeypatch)
    app_module.plan_repo.get_session.return_value["feedback_audio_path"] = "session_42.webm"
    monkeypatch.setenv("ADMIN_API_KEY", "k")
    client = app_module.app.test_client()

    assert client.get("/api/admin/sessions/42/feedback-audio").status_code == 401
    ok = client.get("/api/admin/sessions/42/feedback-audio", headers={"X-Admin-Key": "k"})

    assert ok.status_code == 200
    assert ok.get_json()["url"].startswith("https://signed.example/")


# --- per-exercise voice notes (feedback screen) ------------------------------------

@pytest.fixture
def exercise_51(app_module, monkeypatch, storage):
    """Session 42's exercise 51, with no voice note yet."""
    _session_42(app_module, monkeypatch)
    row = {"id": 51, "session_id": 42, "feedback_audio_path": None}
    lookup = MagicMock(side_effect=lambda seid, session_id=None: (
        row if seid == 51 and session_id in (None, 42) else None
    ))
    monkeypatch.setattr(app_module.plan_repo, "get_session_exercise", lookup)
    monkeypatch.setattr(app_module.plan_repo, "set_exercise_feedback_audio_path", MagicMock())
    return row


def _upload_exercise_note(client, seid=51, mimetype="audio/webm;codecs=opus"):
    import io

    return client.post(
        f"/api/sessions/42/exercises/{seid}/feedback-audio",
        data={"audio": (io.BytesIO(b"note"), "feedback", mimetype)},
        content_type="multipart/form-data",
    )


def test_exercise_voice_note_is_stored_against_the_exercise(app_module, sign_in, storage, exercise_51):
    response = _upload_exercise_note(sign_in("usr_1"))

    assert response.status_code == 200
    assert response.get_json() == {"feedback_audio_path": "session_42_exercise_51.webm"}
    storage.store.assert_called_once_with(b"note", "session_42_exercise_51.webm", "audio/webm")
    app_module.plan_repo.set_exercise_feedback_audio_path.assert_called_once_with(51, "session_42_exercise_51.webm")
    app_module.plan_repo.set_feedback_audio_path.assert_not_called()


def test_rerecording_an_exercise_note_in_another_format_removes_the_old_file(sign_in, storage, exercise_51):
    exercise_51["feedback_audio_path"] = "session_42_exercise_51.webm"

    response = _upload_exercise_note(sign_in("usr_1"), mimetype="audio/mp4")

    assert response.get_json() == {"feedback_audio_path": "session_42_exercise_51.m4a"}
    storage.remove.assert_called_once_with("session_42_exercise_51.webm")


def test_exercise_voice_note_rejects_unsupported_audio(sign_in, storage, exercise_51):
    assert _upload_exercise_note(sign_in("usr_1"), mimetype="video/mp4").status_code == 415
    storage.store.assert_not_called()


def test_exercise_voice_note_for_an_exercise_of_another_session_is_404(sign_in, storage, exercise_51):
    assert _upload_exercise_note(sign_in("usr_1"), seid=99).status_code == 404
    storage.store.assert_not_called()


def test_exercise_voice_note_on_another_users_session_is_refused(app_module, sign_in, monkeypatch, storage, exercise_51):
    _session_42(app_module, monkeypatch, owner="usr_2")

    assert _upload_exercise_note(sign_in("usr_1")).status_code == 403
    storage.store.assert_not_called()


def test_coach_gets_a_link_to_an_exercise_voice_note(app_module, monkeypatch, storage, exercise_51):
    monkeypatch.setenv("ADMIN_API_KEY", "k")
    client = app_module.app.test_client()
    url = "/api/admin/session-exercises/51/feedback-audio"

    assert client.get(url).status_code == 401
    assert client.get(url, headers={"X-Admin-Key": "k"}).status_code == 404  # none recorded yet

    exercise_51["feedback_audio_path"] = "session_42_exercise_51.webm"
    ok = client.get(url, headers={"X-Admin-Key": "k"})

    assert ok.status_code == 200
    storage.create_signed_url.assert_called_once_with("session_42_exercise_51.webm", 3600)


# --- cardio --------------------------------------------------------------------

def test_a_cardio_day_takes_the_period_answer_too(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch, kind="cardio")
    monkeypatch.setattr(app_module.plan_repo, "get_gender", MagicMock(return_value="female"))
    monkeypatch.setattr(app_module.plan_repo, "start_session", MagicMock(return_value={"id": 42}))

    response = sign_in("usr_1").post("/api/sessions/42/start", json={"is_period": True})

    assert response.status_code == 200
    app_module.plan_repo.start_session.assert_called_once_with(42, True)


def test_rating_a_cardio_session_saves_it(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch, kind="cardio")
    monkeypatch.setattr(
        app_module.plan_repo, "set_cardio_rating", MagicMock(return_value={"id": 42, "cardio_rating": "easy"})
    )

    response = sign_in("usr_1").put("/api/sessions/42/cardio-rating", json={"rating": "easy"})

    assert response.status_code == 200
    assert response.get_json() == {"session_id": 42, "rating": "easy"}
    app_module.plan_repo.set_cardio_rating.assert_called_once_with(42, "easy")


@pytest.mark.parametrize("body", [{}, {"rating": "brutal"}, {"rating": 8}])
def test_rating_needs_easy_medium_or_hard(app_module, sign_in, monkeypatch, body):
    _session_42(app_module, monkeypatch, kind="cardio")
    monkeypatch.setattr(app_module.plan_repo, "set_cardio_rating", MagicMock())

    response = sign_in("usr_1").put("/api/sessions/42/cardio-rating", json=body)

    assert response.status_code == 400
    app_module.plan_repo.set_cardio_rating.assert_not_called()


def test_rating_a_strength_session_is_refused(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch)
    monkeypatch.setattr(app_module.plan_repo, "set_cardio_rating", MagicMock(return_value=None))

    response = sign_in("usr_1").put("/api/sessions/42/cardio-rating", json={"rating": "hard"})

    assert response.status_code == 400


@pytest.mark.parametrize("scheduled_date", ["2026-10-14", "2026-10-12"])   # future, missed
def test_rating_a_future_or_missed_cardio_session_is_refused(app_module, sign_in, monkeypatch, scheduled_date):
    _session_42(app_module, monkeypatch, kind="cardio", scheduled_date=scheduled_date)
    monkeypatch.setattr(app_module.plan_repo, "set_cardio_rating", MagicMock())

    response = sign_in("usr_1").put("/api/sessions/42/cardio-rating", json={"rating": "hard"})

    assert response.status_code == 409
    app_module.plan_repo.set_cardio_rating.assert_not_called()


def test_rating_someone_elses_session_is_forbidden(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch, owner="usr_2", kind="cardio")
    monkeypatch.setattr(app_module.plan_repo, "set_cardio_rating", MagicMock())

    response = sign_in("usr_1").put("/api/sessions/42/cardio-rating", json={"rating": "hard"})

    assert response.status_code == 403


def test_dashboard_shows_a_cardio_day_as_a_workout_day(app_module, sign_in, monkeypatch):
    cardio = {"rounds": 1, "work_seconds": 30, "exercises": []}
    sessions = {
        1: {"id": 11, "kind": "strength", "scheduled_date": "2026-10-12", "started_at": "x", "completed_at": "y"},
        2: {"id": 12, "kind": "cardio", "scheduled_date": "2026-10-13", "started_at": None, "completed_at": None},
    }
    plan = {
        "plan_type": "3_day",
        "plan_selection_reason": None,
        "medical_clearance_warning": None,
        "coach_notes": None,
        "safety_summary": None,
        "schedule": [
            {**_schedule_day(1, False, 11, "2026-10-12"), "kind": "strength"},
            {**_schedule_day(2, False, 12, "2026-10-13"), "split_name": "Cardio", "kind": "cardio",
             "cardio": cardio},
        ],
    }
    monkeypatch.setattr(
        app_module.plan_repo,
        "get_unfinished_plan",
        MagicMock(return_value={"id": 7, "completed": False, "plan": plan, "sessions": sessions, "workouts": []}),
    )
    monkeypatch.setattr(app_module.plan_repo, "get_profile", MagicMock(return_value={}))

    days = sign_in("usr_1").get("/api/users/usr_1/dashboard").get_json()["days"]

    day2 = days[1]
    assert (day2["kind"], day2["status"], day2["locked"], day2["split_name"]) == ("cardio", "next", False, "Cardio")
    assert day2["cardio"] == cardio


def _step(**overrides):
    return {"round": 1, "position": 0, "part": "exercise", "actual_seconds": 30, "paused_seconds": 0,
            "skipped": False, **overrides}


def test_logging_a_cardio_step_saves_it(app_module, sign_in, monkeypatch):
    _session_42(app_module, monkeypatch, kind="cardio")
    monkeypatch.setattr(app_module.plan_repo, "log_cardio_step", MagicMock(return_value={"id": 1}))

    response = sign_in("usr_1").put("/api/sessions/42/cardio-log", json=_step(skipped=True, actual_seconds=12))

    assert response.status_code == 200
    args = app_module.plan_repo.log_cardio_step.call_args.args
    assert args[0]["id"] == 42
    assert args[1:] == (1, 0, "exercise", 12, 0, True)


@pytest.mark.parametrize("body", [
    _step(round="1"), _step(actual_seconds=None), _step(skipped="no"), _step(position=True),
])
def test_logging_a_cardio_step_needs_whole_numbers_and_a_skip_flag(app_module, sign_in, monkeypatch, body):
    _session_42(app_module, monkeypatch, kind="cardio")
    monkeypatch.setattr(app_module.plan_repo, "log_cardio_step", MagicMock())

    response = sign_in("usr_1").put("/api/sessions/42/cardio-log", json=body)

    assert response.status_code == 400
    app_module.plan_repo.log_cardio_step.assert_not_called()


def test_a_step_the_session_doesnt_have_is_refused(app_module, sign_in, monkeypatch):
    from backend.repository.workout_plan_repository import CardioLogError

    _session_42(app_module, monkeypatch)
    monkeypatch.setattr(
        app_module.plan_repo, "log_cardio_step", MagicMock(side_effect=CardioLogError("This isn't a cardio workout."))
    )

    response = sign_in("usr_1").put("/api/sessions/42/cardio-log", json=_step())

    assert response.status_code == 400
    assert response.get_json()["error"] == "This isn't a cardio workout."


@pytest.mark.parametrize("scheduled_date, owner, status", [
    ("2026-10-14", "usr_1", 409),   # not open yet
    ("2026-10-12", "usr_1", 409),   # missed
    ("2026-10-13", "usr_2", 403),   # someone else's
])
def test_logging_a_cardio_step_follows_the_session_lock(app_module, sign_in, monkeypatch, scheduled_date, owner, status):
    _session_42(app_module, monkeypatch, kind="cardio", scheduled_date=scheduled_date, owner=owner)
    monkeypatch.setattr(app_module.plan_repo, "log_cardio_step", MagicMock())

    response = sign_in("usr_1").put("/api/sessions/42/cardio-log", json=_step())

    assert response.status_code == status
    app_module.plan_repo.log_cardio_step.assert_not_called()


# --- app start (one call before the dashboard) --------------------------------

ME = {"user_id": "usr_1", "name": "Priya", "gender": "female", "diet_enabled": False,
      "diet_setup_done": False, "timezone": "Asia/Kolkata"}


@pytest.fixture
def start_mocks(app_module, monkeypatch):
    import backend.auth as auth
    mocks = {
        "me": MagicMock(return_value=ME),
        "dashboard": MagicMock(return_value={"plan_id": 7, "workouts": []}),
        "touch": MagicMock(),
    }
    monkeypatch.setattr(app_module, "signed_in_user", mocks["me"])
    monkeypatch.setattr(app_module, "_dashboard_body", mocks["dashboard"])
    monkeypatch.setattr(auth.auth_repo, "touch_session", mocks["touch"])
    return mocks


def test_app_start_returns_me_and_dashboard_in_one_call(app_module, sign_in, start_mocks, monkeypatch):
    past = MagicMock()
    monkeypatch.setattr(app_module, "_past_workouts_page", past)

    response = sign_in("usr_1").get("/api/app/start")

    assert response.status_code == 200
    assert response.get_json() == {
        "me": ME,
        "dashboard": {"plan_id": 7, "workouts": []},
        "dashboard_error": None,
    }
    start_mocks["me"].assert_called_once_with("usr_1")
    start_mocks["dashboard"].assert_called_once_with("usr_1")
    past.assert_not_called()  # the Past tab fetches its own
    start_mocks["touch"].assert_called_once()


def test_app_start_without_a_plan_still_signs_her_in(app_module, sign_in, start_mocks):
    start_mocks["dashboard"].return_value = None

    body = sign_in("usr_1").get("/api/app/start").get_json()

    assert body["me"] == ME and body["dashboard"] is None
    assert body["dashboard_error"] == {"status": 404, "error": "No plan found for this user."}


def test_app_start_survives_a_failing_dashboard(app_module, sign_in, start_mocks):
    start_mocks["dashboard"].side_effect = RuntimeError("supabase down")

    body = sign_in("usr_1").get("/api/app/start").get_json()

    assert body["me"] == ME
    assert body["dashboard"] is None and body["dashboard_error"]["status"] == 500


def test_app_start_needs_a_session(app_module):
    assert app_module.app.test_client().get("/api/app/start").status_code == 401


@pytest.mark.parametrize("readiness, expected", [
    (None, False),
    (Readiness(False, None, False, None), False),
    (Readiness(False, None, True, None), True),
    (Readiness(True, "timeout", True, None), True),
])
def test_dashboard_next_plan_pending_follows_readiness(app_module, sign_in, monkeypatch, readiness, expected):
    plan = {"plan_type": "3_day", "plan_selection_reason": None, "medical_clearance_warning": None,
            "coach_notes": None, "safety_summary": None, "schedule": [_schedule_day(1, False, 11, "2026-10-12")]}
    existing = {"id": 7, "completed": False, "plan": plan, "workouts": [],
                "sessions": {1: {"id": 11, "scheduled_date": "2026-10-12", "started_at": "x", "completed_at": "x"}}}
    if readiness is not None:
        existing["readiness"] = readiness
    monkeypatch.setattr(app_module.plan_repo, "get_unfinished_plan", MagicMock(return_value=existing))
    monkeypatch.setattr(app_module.plan_repo, "get_profile", MagicMock(return_value={}))

    data = sign_in("usr_1").get("/api/users/usr_1/dashboard").get_json()

    assert data["next_plan_pending"] is expected
