"""Flask API for the raw-text -> profile -> workout-plan pipeline.

Run (from the repo root):  python3 -m backend.app   then:

  curl -X POST http://localhost:8001/api/workout-plan \\
    -H "Content-Type: application/json" \\
    -H "X-Admin-Key: $ADMIN_API_KEY" \\
    -d '{"userid": "usr_10235", "raw_user_text": "..."}'

Coach/admin routes require the X-Admin-Key header; the PWA's routes require
a passkey sign-in session (see backend/auth.py and
backend/controllers/auth_controller.py).
"""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from flask import Flask, g, jsonify, request

from backend.auth import SESSION_COOKIE, auth_repo, hash_token, require_admin, require_auth
from backend.cardio import CARDIO_RATINGS
from backend.feedback_storage import (
    SIGNED_URL_TTL_SECONDS,
    UploadError,
    exercise_feedback_path,
    feedback_path,
    feedback_storage,
    read_audio_upload,
)
from backend.controllers.admin_coach_agent_controller import admin_coach_agent_bp
from backend.controllers.admin_client_summary_controller import admin_client_summary_bp
from backend.controllers.admin_cost_controller import admin_cost_bp
from backend.controllers.admin_monitor_controller import admin_monitor_bp
from backend.controllers.admin_plan_controller import admin_plan_bp
from backend.controllers.admin_plan_review_controller import admin_plan_review_bp
from backend.controllers.auth_controller import auth_bp, signed_in_user
from backend.controllers.diet_controller import diet_bp
from backend.controllers.plan_review_controller import plan_review_bp
from backend.controllers.weight_controller import weight_bp
from backend.controllers.whatsapp_webhook_controller import whatsapp_webhook_bp
from backend.repository.workout_plan_repository import (
    CardioLogError,
    PainLevel,
    WorkoutPlanRepository,
    app_today,
    is_session_missed,
    workout_duration_seconds,
    workout_status,
)


# The LangChain agents take about a second to import, so they're loaded only
# when a plan is actually generated — not on every serverless cold start.
def generate_user_profile(*args, **kwargs):
    from agents.preprocessor_agent import generate_user_profile as generate
    return generate(*args, **kwargs)


def generate_workout_plan_v1(*args, **kwargs):
    from agents.workout_agent import generate_workout_plan_v1 as generate
    return generate(*args, **kwargs)


app = Flask(__name__)
app.register_blueprint(whatsapp_webhook_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(admin_plan_bp)
app.register_blueprint(admin_monitor_bp)
app.register_blueprint(admin_coach_agent_bp)
app.register_blueprint(admin_client_summary_bp)
app.register_blueprint(admin_cost_bp)
app.register_blueprint(diet_bp)
app.register_blueprint(weight_bp)
app.register_blueprint(plan_review_bp)
app.register_blueprint(admin_plan_review_bp)
plan_repo = WorkoutPlanRepository()


def _deny_unless_session_open(session_id):
    """Error response unless the signed-in user owns this session, its
    scheduled_date has arrived, and it wasn't missed (date passed without
    being completed), else None. A completed session stays open, so its
    summary can be re-opened."""
    session = plan_repo.get_session(session_id)
    if session is None:
        return jsonify({"error": f"Session {session_id} not found."}), 404
    if (session.get("plans") or {}).get("user_id") != g.user_id:
        return jsonify({"error": "You don't have access to this session."}), 403
    today = app_today()
    scheduled = date.fromisoformat(session["scheduled_date"])
    if scheduled > today:
        return jsonify({
            "error": f"This workout opens on {scheduled:%a} {scheduled.day} {scheduled:%b}.",
            "scheduled_date": session["scheduled_date"],
        }), 409
    if is_session_missed(session, today):
        return jsonify({
            "error": "This workout was missed.",
            "scheduled_date": session["scheduled_date"],
            "missed": True,
        }), 409
    return None


# How many of this week's past (completed or missed) workouts the dashboard
# response includes before the upcoming ones. Her full history is the
# past-workouts endpoint's job; the dashboard needs only today's.
DASHBOARD_PAST_WORKOUTS = 2


def _dashboard_workout(workout, today):
    """A _workout_entries entry with its dashboard status and display date.
    is_today marks the one the dashboard's Today card shows: completed or
    scheduled today."""
    status, shown = workout_status(workout, today)
    return {
        **workout,
        "status": status,
        "date": shown,
        "is_today": shown == today.isoformat(),
        "duration_seconds": workout_duration_seconds(workout),
        "is_next": False,
        "can_start": False,
    }


def _dashboard_workouts(user_id, existing, today):
    """The dashboard's workout panels: this plan's last DASHBOARD_PAST_WORKOUTS
    past workouts (no extra query: earlier weeks aren't shown), then every
    workout still scheduled. The first scheduled one is is_next, and only a
    scheduled workout dated today can_start."""
    current = [_dashboard_workout(w, today) for w in existing["workouts"]]
    past = [w for w in current if w["status"] != "scheduled"][-DASHBOARD_PAST_WORKOUTS:]
    upcoming = [w for w in current if w["status"] == "scheduled"]

    for workout in upcoming:
        workout["can_start"] = workout["scheduled_date"] == today.isoformat()
    if upcoming:
        upcoming[0]["is_next"] = True
    return past + upcoming


def _plan_response(existing):
    response = dict(existing["plan"])
    response["plan_id"] = existing["id"]
    response["completed"] = existing["completed"]
    return response


def _persist_generated_plan(user_id, profile, plan, start_date, name=None, max_attempts=2):
    """Upsert the profile and insert the new plan, retrying once on failure.

    Safe to repeat: the profile upsert overwrites, and if a failed attempt
    left a partial plan behind, the retry is refused by the
    one-unfinished-plan-per-user index rather than creating a duplicate.
    """
    last_exc = None
    for attempt in range(max_attempts):
        try:
            plan_repo.upsert_user_profile(user_id, profile, name)
            return plan_repo.create_plan(user_id, plan, start_date)
        except Exception as e:
            last_exc = e
            if attempt < max_attempts - 1:
                time.sleep(0.5)
    raise last_exc


@app.post("/api/workout-plan")
@require_admin
def create_workout_plan():
    body = request.get_json(silent=True) or {}
    user_id = body.get("userid")
    raw_user_text = body.get("raw_user_text")

    if not user_id or not raw_user_text:
        return jsonify({"error": "Both 'userid' and 'raw_user_text' are required."}), 400
    # Optional client display name; left unchanged on an existing user when omitted.
    name = body.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        return jsonify({"error": "'name' must be a non-empty string."}), 400
    name = name.strip() if name else None

    start_date = app_today()
    if body.get("start_date") is not None:
        try:
            start_date = date.fromisoformat(body["start_date"])
        except (TypeError, ValueError):
            return jsonify({"error": "'start_date' must be a YYYY-MM-DD date."}), 400
        if start_date < app_today():
            return jsonify({"error": "'start_date' can't be in the past."}), 400

    existing = plan_repo.get_unfinished_plan(user_id)
    if existing is not None:
        return jsonify(_plan_response(existing)), 200

    try:
        profile = generate_user_profile(raw_user_text, user_id=user_id)
    except ValueError as e:
        return jsonify({"error": f"Failed to extract client profile: {e}"}), 502

    # The preprocessor assigns its own placeholder user_id (it's forbidden
    # from inventing one) — the caller's id is authoritative.
    profile["user_id"] = user_id

    plan = generate_workout_plan_v1(profile, user_id=user_id)
    if "error" in plan:
        return jsonify(plan), 500

    try:
        _persist_generated_plan(user_id, profile, plan, start_date, name)
    except Exception:
        app.logger.exception("Failed to persist generated plan for user_id=%s", user_id)
        return jsonify({"error": "Failed to save generated workout after retrying."}), 500

    return jsonify(_plan_response(plan_repo.get_unfinished_plan(user_id))), 200


@app.patch("/api/plans/<int:plan_id>/complete")
@require_admin
def complete_plan(plan_id):
    try:
        updated = plan_repo.mark_plan_completed(plan_id)
    except Exception:
        app.logger.exception("Failed to mark plan_id=%s completed", plan_id)
        return jsonify({"error": "Failed to mark the plan as completed."}), 500

    if updated is None:
        return jsonify({"error": f"Plan {plan_id} not found or already completed."}), 404
    return jsonify(updated), 200


@app.post("/api/users/<user_id>/progress-plan")
@require_admin
def progress_plan(user_id):
    existing = plan_repo.get_unfinished_plan(user_id)
    if existing is not None:
        return jsonify(_plan_response(existing)), 200

    last = plan_repo.get_last_completed_plan(user_id)
    if last is None:
        return jsonify({"error": f"No completed plan found for user_id={user_id}."}), 404

    try:
        plan_repo.create_progressed_plan(user_id, last["plan"], last["sessions"])
    except Exception:
        app.logger.exception("Failed to create progressed plan for user_id=%s", user_id)
        return jsonify({"error": "Failed to create the next plan."}), 500

    return jsonify(_plan_response(plan_repo.get_unfinished_plan(user_id))), 200


# Plant points per completed workout, shown on the dashboard. The levels they
# unlock are worked out by the PWA (frontend/src/plant3d/levels.ts).
POINTS_PER_WORKOUT = 25


@app.get("/api/users/<user_id>/dashboard")
@require_auth
def get_dashboard(user_id):
    if user_id != g.user_id:
        return jsonify({"error": "You don't have access to this user's plan."}), 403
    body = _dashboard_body(user_id)
    if body is None:
        return jsonify({"error": "No plan found for this user."}), 404
    return jsonify(body), 200


def _dashboard_body(user_id):
    """The dashboard for a user, or None when she has no plan."""
    existing = plan_repo.get_unfinished_plan(user_id)
    if existing is None:
        return None

    plan = existing["plan"]
    sessions = existing["sessions"]
    readiness = existing.get("readiness")
    today = app_today()
    # Rest days have no session row; date them from the plan's start (day 1).
    plan_start = min(
        (date.fromisoformat(s["scheduled_date"]) - timedelta(days=day_number - 1)
         for day_number, s in sessions.items()),
        default=today,
    )

    found_next = False
    days = []
    for day in plan["schedule"]:
        session = sessions.get(day["day_number"], {})
        day_date = (
            date.fromisoformat(session["scheduled_date"]) if session
            else plan_start + timedelta(days=day["day_number"] - 1)
        )
        if day["is_rest_day"]:
            status = "rest"
        elif session.get("completed_at"):
            status = "completed"
        elif is_session_missed(session, today):
            status = "missed"
        elif not found_next:
            status = "next"
            found_next = True
        else:
            status = "upcoming"
        days.append({
            **day,
            "status": status,
            "date": day_date.isoformat(),
            "locked": not day["is_rest_day"] and day_date > today,
            "started_at": session.get("started_at"),
            "completed_at": session.get("completed_at"),
        })

    profile = plan_repo.get_profile(user_id) or {}
    session_duration_minutes = (profile.get("availability") or {}).get("session_duration_minutes")

    return {
        "plan_id": existing["id"],
        "plan_type": plan["plan_type"],
        "plan_selection_reason": plan["plan_selection_reason"],
        "medical_clearance_warning": plan["medical_clearance_warning"],
        "coach_notes": plan["coach_notes"],
        "safety_summary": plan["safety_summary"],
        "session_duration_minutes": session_duration_minutes,
        "days": days,
        "workouts": _dashboard_workouts(user_id, existing, today),
        "points": plan_repo.count_completed_sessions(user_id) * POINTS_PER_WORKOUT,
        "week_number": plan_repo.week_number(user_id, existing["id"]),
        # Every session is done or missed but the plan isn't closed yet: the
        # weekly plan review is preparing next week.
        "next_plan_pending": bool(readiness and readiness.resolved and not existing["completed"]),
    }


# Page size bounds for the dashboard's Past Workouts list.
PAST_WORKOUTS_DEFAULT_LIMIT = 2
PAST_WORKOUTS_MAX_LIMIT = 20

# Coach-facing fields of get_user_workout_history entries the client's own
# past-workouts list doesn't show.
_COACH_ONLY_WORKOUT_FIELDS = ("analysis", "analysis_audio_url", "has_feedback")


@app.get("/api/users/<user_id>/past-workouts")
@require_auth
def get_past_workouts(user_id):
    """One page of the client's past workouts (completed or missed, across
    every plan, newest first) for the dashboard's Past Workouts section,
    which loads more on demand: ?offset=0&limit=2. Also returns the totals so
    the section can show its counts before it's opened.

    Reads the whole history on each page (get_user_workout_history) — a
    client has tens of sessions, so slicing here is cheaper than paging in
    SQL across the plans/sessions join."""
    if user_id != g.user_id:
        return jsonify({"error": "You don't have access to this user's plan."}), 403
    try:
        offset = int(request.args.get("offset", 0))
        limit = int(request.args.get("limit", PAST_WORKOUTS_DEFAULT_LIMIT))
    except ValueError:
        return jsonify({"error": "'offset' and 'limit' must be whole numbers."}), 400
    if offset < 0:
        return jsonify({"error": "'offset' can't be negative."}), 400
    limit = max(1, min(PAST_WORKOUTS_MAX_LIMIT, limit))

    try:
        return jsonify(_past_workouts_page(user_id, offset, limit)), 200
    except Exception:
        app.logger.exception("Failed to load past workouts for user_id=%s", user_id)
        return jsonify({"error": "Failed to load past workouts."}), 500


def _past_workouts_page(user_id, offset, limit):
    past = plan_repo.get_user_workout_history(user_id)["past"]
    today = app_today().isoformat()
    page = [
        {
            **{k: v for k, v in workout.items() if k not in _COACH_ONLY_WORKOUT_FIELDS},
            "is_today": workout["date"] == today,
            "is_next": False,
            "can_start": False,
        }
        for workout in past[offset:offset + limit]
    ]
    return {
        "workouts": page,
        "total": len(past),
        "completed": sum(1 for w in past if w["status"] == "completed"),
        "missed": sum(1 for w in past if w["status"] == "missed"),
    }


@app.get("/api/app/start")
@require_auth
def app_start():
    """Everything the PWA needs before it shows the dashboard, in one round
    trip: who's signed in (as /api/auth/me) and her dashboard (null with
    `dashboard_error` when she has no plan or it failed), read in parallel.
    Past workouts aren't included: the Your Workouts page fetches them when
    its Past tab is opened."""
    user_id = g.user_id
    token_hash = hash_token(request.cookies[SESSION_COOKIE])

    def touch():
        try:
            auth_repo.touch_session(token_hash)
        except Exception:
            app.logger.exception("Failed to touch the session of user_id=%s", user_id)

    def dashboard():
        try:
            body = _dashboard_body(user_id)
            return body, None if body else {"status": 404, "error": "No plan found for this user."}
        except Exception:
            app.logger.exception("Failed to load the dashboard for user_id=%s", user_id)
            return None, {"status": 500, "error": "Failed to load your workouts."}

    with ThreadPoolExecutor(max_workers=3) as pool:
        pool.submit(touch)
        me_future = pool.submit(signed_in_user, user_id)
        dashboard_future = pool.submit(dashboard)
        dashboard_body, dashboard_error = dashboard_future.result()
        return jsonify({
            "me": me_future.result(),
            "dashboard": dashboard_body,
            "dashboard_error": dashboard_error,
        }), 200


@app.post("/api/users/<user_id>/joint-pain")
@require_admin
def update_joint_pain(user_id):
    if not plan_repo.user_exists(user_id):
        return jsonify({"error": f"User {user_id} not found."}), 404

    body = request.get_json(silent=True) or {}
    joints = body.get("joints")
    if not isinstance(joints, list) or not joints:
        return jsonify({"error": "'joints' (non-empty list) is required."}), 400

    valid_pain_levels = {level.value for level in PainLevel}
    parsed = []
    for entry in joints:
        joint_id = entry.get("joint_id") if isinstance(entry, dict) else None
        pain_level = entry.get("pain_level") if isinstance(entry, dict) else None
        if (
            not isinstance(joint_id, int)
            or isinstance(joint_id, bool)
            or pain_level not in valid_pain_levels
        ):
            return jsonify({
                "error": "Each entry in 'joints' requires an int 'joint_id' and a 'pain_level' "
                         f"in {sorted(valid_pain_levels)}."
            }), 400
        parsed.append({"joint_id": joint_id, "pain_level": pain_level})

    try:
        updated = plan_repo.upsert_joint_pain(user_id, parsed)
    except Exception:
        app.logger.exception("Failed to update joint pain for user_id=%s", user_id)
        return jsonify({"error": "Failed to update joint pain."}), 500

    return jsonify({"joints": updated}), 200


@app.delete("/api/users/<user_id>/joint-pain/<int:joint_id>")
@require_admin
def delete_joint_pain(user_id, joint_id):
    if not plan_repo.user_exists(user_id):
        return jsonify({"error": f"User {user_id} not found."}), 404

    try:
        deleted = plan_repo.delete_joint_pain(user_id, joint_id)
    except Exception:
        app.logger.exception(
            "Failed to delete joint pain for user_id=%s joint_id=%s", user_id, joint_id
        )
        return jsonify({"error": "Failed to delete joint pain."}), 500

    if not deleted:
        return jsonify({
            "error": f"No joint pain reported for user_id={user_id}, joint_id={joint_id}."
        }), 404
    return jsonify({"user_id": user_id, "joint_id": joint_id, "deleted": True}), 200


@app.post("/api/sessions/<int:session_id>/start")
@require_auth
def start_session(session_id):
    if denied := _deny_unless_session_open(session_id):
        return denied

    # Only women are asked, and the answer is only honoured for them. On a
    # cardio day it shortens each exercise to 70% (applied when read).
    body = request.get_json(silent=True) or {}
    is_period = body.get("is_period") is True and plan_repo.get_gender(g.user_id) == "female"

    try:
        session = plan_repo.start_session(session_id, is_period)
    except Exception:
        app.logger.exception("Failed to start session_id=%s", session_id)
        return jsonify({"error": "Failed to start this workout."}), 500
    return jsonify(session), 200


def _store_feedback_upload(path_for, previous_path, save_path, what):
    """Store the uploaded voice recording (multipart field `audio`) at
    path_for(content_type), point the row at it with save_path(path), and
    remove previous_path if it was a different file. Returns the response."""
    try:
        content_type, data = read_audio_upload(request.files.get("audio"))
    except UploadError as error:
        return jsonify({"error": error.message}), error.status
    path = path_for(content_type)

    try:
        feedback_storage().store(data, path, content_type)
        save_path(path)
        if previous_path and previous_path != path:
            try:
                feedback_storage().remove(previous_path)
            except Exception:
                app.logger.warning("Could not remove old feedback %s", previous_path, exc_info=True)
    except Exception:
        app.logger.exception("Failed to store voice feedback for %s", what)
        return jsonify({"error": "Failed to save your recording."}), 500
    return jsonify({"feedback_audio_path": path}), 200


@app.post("/api/sessions/<int:session_id>/feedback-audio")
@require_auth
def upload_feedback_audio(session_id):
    """Store the client's recorded voice feedback for a finished session
    (multipart field `audio`), replacing any earlier recording."""
    if denied := _deny_unless_session_open(session_id):
        return denied
    try:
        previous_path = (plan_repo.get_session(session_id) or {}).get("feedback_audio_path")
    except Exception:
        app.logger.exception("Failed to read session_id=%s", session_id)
        return jsonify({"error": "Failed to save your recording."}), 500
    return _store_feedback_upload(
        lambda content_type: feedback_path(session_id, content_type),
        previous_path,
        lambda path: plan_repo.set_feedback_audio_path(session_id, path),
        f"session_id={session_id}",
    )


@app.post("/api/sessions/<int:session_id>/exercises/<int:session_exercise_id>/feedback-audio")
@require_auth
def upload_exercise_feedback_audio(session_id, session_exercise_id):
    """Store the client's optional voice note about one exercise, recorded on
    its feedback screen (multipart field `audio`), replacing any earlier one."""
    if denied := _deny_unless_session_open(session_id):
        return denied
    exercise = plan_repo.get_session_exercise(session_exercise_id, session_id)
    if exercise is None:
        return jsonify({"error": f"Exercise {session_exercise_id} is not in session {session_id}."}), 404
    if exercise.get("skipped") is True:
        return jsonify({"error": "Your coach skipped this exercise for today."}), 409
    return _store_feedback_upload(
        lambda content_type: exercise_feedback_path(session_id, session_exercise_id, content_type),
        exercise.get("feedback_audio_path"),
        lambda path: plan_repo.set_exercise_feedback_audio_path(session_exercise_id, path),
        f"session_exercise_id={session_exercise_id}",
    )


@app.get("/api/sessions/<int:session_id>/feedback-audio")
@require_auth
def get_feedback_audio(session_id):
    """A temporary link to the session's voice feedback, 404 if none."""
    if denied := _deny_unless_session_open(session_id):
        return denied
    path = (plan_repo.get_session(session_id) or {}).get("feedback_audio_path")
    if not path:
        return jsonify({"error": "No voice feedback for this session."}), 404
    return jsonify({"url": feedback_storage().create_signed_url(path, SIGNED_URL_TTL_SECONDS)}), 200


@app.get("/api/admin/sessions/<int:session_id>/feedback-audio")
@require_admin
def get_feedback_audio_for_coach(session_id):
    """The coach's temporary link to a session's voice feedback."""
    path = (plan_repo.get_session(session_id) or {}).get("feedback_audio_path")
    if not path:
        return jsonify({"error": "No voice feedback for this session."}), 404
    return jsonify({"url": feedback_storage().create_signed_url(path, SIGNED_URL_TTL_SECONDS)}), 200


@app.get("/api/admin/session-exercises/<int:session_exercise_id>/feedback-audio")
@require_admin
def get_exercise_feedback_audio_for_coach(session_exercise_id):
    """The coach's temporary link to the client's voice note on one exercise."""
    path = (plan_repo.get_session_exercise(session_exercise_id) or {}).get("feedback_audio_path")
    if not path:
        return jsonify({"error": "No voice note for this exercise."}), 404
    return jsonify({"url": feedback_storage().create_signed_url(path, SIGNED_URL_TTL_SECONDS)}), 200


@app.patch("/api/sessions/<int:session_id>/exercises/<int:session_exercise_id>/sets/<int:set_number>")
@require_auth
def log_set(session_id, session_exercise_id, set_number):
    if denied := _deny_unless_session_open(session_id):
        return denied

    body = request.get_json(silent=True) or {}
    completed_reps = body.get("completed_reps")
    if not isinstance(completed_reps, int) or isinstance(completed_reps, bool) or completed_reps < 0:
        return jsonify({"error": "'completed_reps' (non-negative int) is required."}), 400

    try:
        log = plan_repo.log_set(session_id, session_exercise_id, set_number, completed_reps)
    except Exception:
        app.logger.exception(
            "Failed to log set_number=%s for session_exercise_id=%s", set_number, session_exercise_id
        )
        return jsonify({"error": "Failed to log this set."}), 500

    if log is None:
        return jsonify({"error": "Exercise not found in this session (or skipped by the coach), or set_number out of range."}), 404
    return jsonify(log), 200


@app.patch("/api/sessions/<int:session_id>/exercises/<int:session_exercise_id>/rpe")
@require_auth
def log_rpe(session_id, session_exercise_id):
    if denied := _deny_unless_session_open(session_id):
        return denied

    body = request.get_json(silent=True) or {}
    rpe = body.get("rpe")
    if not isinstance(rpe, int) or isinstance(rpe, bool) or not (1 <= rpe <= 10):
        return jsonify({"error": "'rpe' (int 1-10) is required."}), 400

    try:
        log = plan_repo.log_rpe(session_id, session_exercise_id, rpe)
    except Exception:
        app.logger.exception("Failed to log rpe for session_exercise_id=%s", session_exercise_id)
        return jsonify({"error": "Failed to log RPE."}), 500

    if log is None:
        return jsonify({"error": "Exercise not found in this session (or skipped by the coach)."}), 404
    return jsonify(log), 200


@app.put("/api/sessions/<int:session_id>/cardio-rating")
@require_auth
def rate_cardio_session(session_id):
    """How a cardio session felt — easy / medium / hard. The week's ratings
    decide next week's cardio level (see backend/cardio.py)."""
    if denied := _deny_unless_session_open(session_id):
        return denied

    body = request.get_json(silent=True) or {}
    rating = body.get("rating")
    if rating not in CARDIO_RATINGS:
        return jsonify({"error": f"'rating' must be one of: {', '.join(CARDIO_RATINGS)}."}), 400

    try:
        session = plan_repo.set_cardio_rating(session_id, rating)
    except Exception:
        app.logger.exception("Failed to rate cardio session_id=%s", session_id)
        return jsonify({"error": "Failed to save your rating."}), 500

    if session is None:
        return jsonify({"error": "This isn't a cardio workout."}), 400
    return jsonify({"session_id": session_id, "rating": session["cardio_rating"]}), 200


@app.put("/api/sessions/<int:session_id>/cardio-log")
@require_auth
def log_cardio_step(session_id):
    """How one step of a cardio session went — an exercise, or the rest after
    it — sent by the PWA as each one ends:
    {"round": 1, "position": 0, "part": "exercise" | "rest",
     "actual_seconds": 30, "paused_seconds": 0, "skipped": false}."""
    if denied := _deny_unless_session_open(session_id):
        return denied

    body = request.get_json(silent=True) or {}
    numbers = {key: body.get(key) for key in ("round", "position", "actual_seconds", "paused_seconds")}
    if any(not isinstance(v, int) or isinstance(v, bool) for v in numbers.values()):
        return jsonify({"error": "'round', 'position', 'actual_seconds' and 'paused_seconds' must be whole numbers."}), 400
    if not isinstance(body.get("skipped"), bool):
        return jsonify({"error": "'skipped' must be true or false."}), 400

    try:
        row = plan_repo.log_cardio_step(
            plan_repo.get_session(session_id),
            numbers["round"],
            numbers["position"],
            body.get("part"),
            numbers["actual_seconds"],
            numbers["paused_seconds"],
            body["skipped"],
        )
    except CardioLogError as e:
        return jsonify({"error": str(e)}), 400
    except Exception:
        app.logger.exception("Failed to log a cardio step for session_id=%s", session_id)
        return jsonify({"error": "Failed to save this step."}), 500
    return jsonify(row), 200


@app.post("/api/sessions/<int:session_id>/complete")
@require_auth
def complete_session(session_id):
    if denied := _deny_unless_session_open(session_id):
        return denied

    try:
        summary = plan_repo.complete_session(session_id)
    except Exception:
        app.logger.exception("Failed to complete session_id=%s", session_id)
        return jsonify({"error": "Failed to complete this workout."}), 500

    if summary is None:
        return jsonify({"error": f"Session {session_id} not found."}), 404

    # For the PWA's grow screen: her points now, and what this workout added.
    newly_completed = summary.pop("newly_completed", False)
    summary["points_earned"] = POINTS_PER_WORKOUT if newly_completed else 0
    summary["points"] = plan_repo.count_completed_sessions(g.user_id) * POINTS_PER_WORKOUT
    return jsonify(summary), 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8001, debug=True)
