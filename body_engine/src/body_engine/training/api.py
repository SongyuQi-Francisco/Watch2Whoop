"""HTTP endpoints for training history and Training V2 (exercise catalog, splits, weekly plan, exercise swap).
Authorization:
- Read endpoints require shares scope `training` (per-user restrictions additionally check `exercises`, readiness checks `scores`).
- Training day v2 (`/session`, rollout flag training_day_v2, FB-5): reading needs `training`; the draft and submit are self-only.
- Muscle load map (`/muscle-load`, `/muscle-load/{muscle}`, rollout flag muscle_load): needs `training` (a friend with the share can look); `/goals` is self-only.
- Own custom exercises (`/custom-exercises`, rollout flag muscle_load, issue #189): self-only, nobody else ever sees them.
- Add to plan (`/plan/add-options`, `/plan/add-exercise`, rollout flag exercise_add_to_plan, issue #154) is self-only.
- Hevy import (`/import/hevy`, rollout flag hevy_import, issue #161) is self-only; uploading needs `write`.
- Remove a planned exercise (`/plan/remove-exercise`, `/plan/restore-exercise`, issue #172; no flag) is self-only.
- Training cards (`/cards`, rollout flag training_cards, docs/training-cards.md): self-only, nobody else ever sees them.
- Write endpoints (`PUT /plan`, `POST /plan/swap`) are self-only and require `write` token scope (plus `X-Body-Web: 1` for cookie sessions, enforced globally).
"""
from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from .. import auth, deps, sparky_client
from ..records.api import _owner, _self, current_user, get_conn
from ..i18n import L
from ..rollout import flags
from . import card_imports, card_plans, cards, catalog, creators, custom, favorites, goals, hevy_import, history, loads, manual, muscle_load, plan_add, plan_remove, plans, session_log
from . import params as P

router = APIRouter(prefix="/v1/users/{user}/training", tags=["training"])


class PlanExerciseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercise: str = Field(min_length=1)
    sets: int = Field(default=3, ge=1, le=20)
    rep_low: int | None = Field(default=None, ge=1, le=100)
    rep_high: int | None = Field(default=None, ge=1, le=100)
    rest_sec: int | None = Field(default=90, ge=0, le=600)
    duration_sec: int | None = Field(default=None, ge=1, le=7200)
    weight_kg: float | None = Field(default=None, ge=0, le=500)
    note: str | None = None


class PlanDayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day_of_week: int = Field(ge=1, le=7)
    name: str = Field(min_length=1, max_length=80)
    exercises: list[PlanExerciseIn] = Field(default_factory=list)


class ProposePlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    split_type: str = "4_day_upper_lower"
    name: str | None = None
    notes: str | None = None
    auto_swap_banned: bool = False
    custom_days: list[PlanDayIn] | None = None
    training_days: list[int] | None = None   # issue #65: the user's weekdays, 1 = Monday
    start_date: date | None = None           # any day from today
    addons: list[str] | None = None          # optional mobility warm-ups (issue #66 FB-3)


class SavePlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    split_type: str = "4_day_upper_lower"
    name: str | None = None
    start_date: date | None = None
    notes: str | None = None
    auto_swap_banned: bool = False
    sync_sparky: bool = True
    custom_days: list[PlanDayIn] | None = None
    training_days: list[int] | None = None
    addons: list[str] | None = None


class SwapExerciseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    from_exercise: str = Field(min_length=1)
    to_exercise: str | None = None
    day_of_week: int | None = Field(default=None, ge=1, le=7)
    session_name: str | None = None
    sync_sparky: bool = True


@router.get("/calendar")
def training_calendar(user: str, month: str | None = None, start: date | None = None, end: date | None = None,
                      conn=Depends(get_conn), viewer=Depends(current_user)):
    """Per-day training count, duration, intensity, types, active energy, exercise minutes, strain and muscle load, heart-rate zone minutes
    and main muscles / muscle groups for a month (month=YYYY-MM, default this month; or start / end, at most 92 days);
    days without training are included too. summary aggregates this period."""
    owner_id = _owner(conn, viewer, user, "training")
    try:
        out = history.calendar(conn, viewer["id"], owner_id, month, start, end)
    except ValueError as e:
        raise HTTPException(422, str(e))
    history.add_muscles(conn, owner_id, out)   # each day's main muscles / groups (UI 2.0.1 history cards)
    return out


@router.get("/day/{day}")
def training_day(user: str, day: date, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Each workout of one day (watch + SparkyFitness merged): time, duration, energy, heart-rate zones, TRIMP, intensity, exercises and sets; that day's daily metrics."""
    return history.day(conn, viewer["id"], _owner(conn, viewer, user, "training"), day)


# ---------------------------------------------------------------- manual workouts (manual.py): cardio / ball games logged by hand
_Day = date   # the field below is called `date`


class ManualWorkoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: str = Field(min_length=1, max_length=40)
    duration_min: float = Field(ge=P.MANUAL_MIN_DURATION, le=P.MANUAL_MAX_DURATION)
    intensity: Literal["light", "moderate", "hard"]
    date: _Day | None = None          # the user's local date; without start the record is untimed (12:00, linked to a same-type watch workout of that day)
    start: datetime | None = None     # ISO 8601; without a zone = the user's time zone
    avg_hr: float | None = Field(default=None, ge=30, le=230)
    active_kcal: float | None = Field(default=None, ge=0, le=10000)
    client_id: str | None = Field(default=None, min_length=1, max_length=P.MANUAL_CLIENT_ID_MAX)   # idempotency key; the same key = the same record


@router.get("/manual-workouts/options")
def manual_workout_options(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The types and intensity levels the manual-workout form offers (any logged-in user)."""
    _self_or_read(viewer, user)
    return {"types": manual.type_options(), "intensities": manual.intensity_options(),
            "max_duration_min": P.MANUAL_MAX_DURATION, "max_past_days": P.MANUAL_MAX_PAST_DAYS}


@router.post("/manual-workouts")
def add_manual_workout(user: str, body: ManualWorkoutIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Log one cardio / ball-game session by hand. Self-only, token scope write. Idempotent by client_id (else start + type).
    A watch copy of the same session wins: duplicate_of says which one this record was linked to (it then counts nowhere)."""
    uid = _self(viewer, user)
    try:
        return manual.add(conn, uid, type_=body.type, duration_min=body.duration_min, intensity=body.intensity, day=body.date,
                          start=body.start, avg_hr=body.avg_hr, active_kcal=body.active_kcal, client_id=body.client_id)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.delete("/manual-workouts/{workout_id}")
def delete_manual_workout(user: str, workout_id: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Delete a workout the user logged by hand (never a watch one). Self-only, token scope write."""
    uid = _self(viewer, user)
    try:
        return manual.delete(conn, uid, workout_id)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:
        raise HTTPException(409, str(e))


def _self_or_read(viewer: dict, user: str) -> None:
    deps.require_self(viewer, user, L("只能看自己的", "Your own only"))


@router.get("/exercises")
def list_catalog_exercises(
    user: str,
    q: str | None = None,
    muscle: str | None = None,
    equipment: str | None = None,
    pattern: str | None = None,
    category: str | None = None,
    include_banned: bool = True,
    favorites_only: Annotated[bool, Query(alias="favorites")] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 60,
    conn=Depends(get_conn),
    viewer=Depends(current_user),
):
    """Search or browse the bilingual exercise catalog, merged with the user's exercise_meta restrictions when authorized.
    total = items in this answer; matched = every match before `limit`; library_total = the whole library this person is
    offered (no filters). Own library only: each item's `favorite` star and favorites=true (only starred ones)."""
    owner_id = _owner(conn, viewer, user, "training")
    with_meta = auth.can_view(conn, viewer["id"], owner_id, "exercises")
    own = owner_id == viewer["id"]
    stars = favorites.slugs(conn, owner_id) if own else set()
    stats: dict = {}
    args = dict(user_id=owner_id if with_meta else None, include_banned=True)
    items = catalog.search(
        conn,
        query=q,
        muscle=muscle,
        equipment=equipment,
        pattern=pattern,
        category=category,
        limit=limit,
        only=stars if own and favorites_only else None,
        stats=stats,
        **{**args, "include_banned": include_banned},
    )
    filtered = bool(q or muscle or equipment or pattern or category or not include_banned or (own and favorites_only))
    library = stats.get("matched", len(items))
    if filtered:
        whole: dict = {}
        catalog.search(conn, limit=1, stats=whole, **args)
        library = whole.get("matched", library)
    if own:
        for it in items:
            it["favorite"] = it.get("slug") in stars
    return {"exercises": items, "total": len(items), "matched": stats.get("matched", len(items)), "library_total": library,
            **({"favorites_count": len(stars)} if own else {})}


@router.put("/exercises/{slug}/favorite")
def star_exercise(user: str, slug: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Star an exercise of the library (self-only, token scope write; idempotent)."""
    uid = _self(viewer, user)
    try:
        return favorites.add(conn, uid, slug)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.delete("/exercises/{slug}/favorite")
def unstar_exercise(user: str, slug: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Remove the star (self-only, token scope write; idempotent)."""
    return favorites.remove(conn, _self(viewer, user), slug)


@router.get("/exercises/{slug}")
def get_catalog_exercise(user: str, slug: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Full exercise detail: bilingual names, muscles, equipment, instructions, cues, demo image URLs, joint stress flags, user status,
    safe alternatives, the recommended working weight and the last 3 logged sessions."""
    owner_id = _owner(conn, viewer, user, "training")
    with_meta = auth.can_view(conn, viewer["id"], owner_id, "exercises")
    try:
        ex = catalog.get_exercise(conn, owner_id if with_meta else None, slug)
    except ValueError as e:
        raise HTTPException(404, str(e))
    if owner_id == viewer["id"]:
        ex["favorite"] = ex.get("slug") in favorites.slugs(conn, owner_id)
    return {**ex, **loads.for_exercise(conn, viewer["id"], owner_id, ex, plans._user_today(conn, owner_id))}


@router.get("/splits")
def get_training_splits(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """List built-in 3 / 4 / 5-day training split templates."""
    _owner(conn, viewer, user, "training")
    return {"splits": plans.list_splits()}


@router.get("/plan")
def get_active_plan(user: str, day: Annotated[date | None, Query(alias="date")] = None,
                    conn=Depends(get_conn), viewer=Depends(current_user)):
    """Return the active weekly training plan with per-muscle-group volume, progression suggestions, and readiness advice."""
    owner_id = _owner(conn, viewer, user, "training")
    return plans.get_week_plan(conn, viewer["id"], owner_id, day=day, detail=True)


@router.get("/sparky")
def training_log_link(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Whether the training log (SparkyFitness) is connected / not_linked / unreadable (asks the server), issue #66 FB-4."""
    owner_id = _owner(conn, viewer, user, "training")
    st = sparky_client.link_state(conn, owner_id, probe=True)
    if owner_id != viewer["id"]:
        st.pop("reason", None)
    return {**st, "can_connect": owner_id == viewer["id"] and st["state"] == "not_linked"}


@router.post("/sparky/connect")
def connect_training_log(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Self-service connect: create this user's SparkyFitness account and keys (the provisioning step of self-signup)."""
    from ..account import provision
    uid = _self(viewer, user)
    if sparky_client.link_state(conn, uid)["state"] == "connected":
        return {**sparky_client.link_state(conn, uid, probe=True), "can_connect": False}
    res = provision.connect_sparky(conn, uid)
    st = sparky_client.link_state(conn, uid, probe=True)
    if not res["ok"]:
        admin = res.get("error") == "admin_linked"
        st["error"], st["error_en"] = (
            ("这个账号的训练记录由管理员关联，请联系管理员。", "The admin links this account's training log; please contact the admin.")
            if admin else
            ("现在连不上：服务器的训练记录服务没开放注册或暂时不可用，请联系管理员。",
             "Cannot connect now: the server's training log service does not allow sign-up or is unavailable; please contact the admin."))
    return {**st, "can_connect": st["state"] == "not_linked"}


@router.post("/plan/propose")
def propose_training_plan(user: str, body: ProposePlanIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Preview a 3 / 4 / 5-day or custom weekly training plan without saving."""
    owner_id = _owner(conn, viewer, user, "training")
    custom = [d.model_dump() for d in body.custom_days] if body.custom_days is not None else None
    try:
        return plans.propose_plan(
            conn,
            user_id=owner_id,
            split_type=body.split_type,
            custom_days=custom,
            name=body.name,
            notes=body.notes,
            auto_swap_banned=body.auto_swap_banned,
            training_days=body.training_days,
            start_date=body.start_date,
            addons=body.addons,
        )
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.put("/plan")
def save_training_plan(user: str, body: SavePlanIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Save and activate a weekly training plan for the current user."""
    uid = _self(viewer, user)
    custom = [d.model_dump() for d in body.custom_days] if body.custom_days is not None else None
    try:
        return plans.save_plan(
            conn,
            user_id=uid,
            split_type=body.split_type,
            days=custom,
            name=body.name,
            start_date=body.start_date,
            notes=body.notes,
            auto_swap_banned=body.auto_swap_banned,
            sync_sparky=body.sync_sparky,
            training_days=body.training_days,
            addons=body.addons,
        )
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.post("/plan/swap")
def swap_plan_exercise(user: str, body: SwapExerciseIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Swap an exercise in the user's active weekly plan (or preview alternatives when `to_exercise` is omitted)."""
    uid = _self(viewer, user)
    try:
        return plans.swap_exercise(
            conn,
            user_id=uid,
            from_exercise=body.from_exercise,
            to_exercise=body.to_exercise,
            day_of_week=body.day_of_week,
            session_name=body.session_name,
            sync_sparky=body.sync_sparky,
        )
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


# ---------------------------------------------------------------- add to plan (issue #154, rollout flag exercise_add_to_plan)
ADD = [Depends(flags.require("exercise_add_to_plan"))]


class AddExerciseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercise: str = Field(min_length=1)
    scope: Literal["template", "day"]
    day_of_week: int | None = Field(default=None, ge=1, le=7)   # template: which session (with session_name)
    session_name: str | None = None
    day: date | None = None                                     # day: which date
    sets: int | None = Field(default=None, ge=1, le=20)         # left out = the recommendation (params.ADD_*)
    rep_low: int | None = Field(default=None, ge=1, le=100)
    rep_high: int | None = Field(default=None, ge=1, le=100)
    duration_sec: int | None = Field(default=None, ge=1, le=7200)
    rest_sec: int | None = Field(default=None, ge=0, le=600)
    sync_sparky: bool = True


@router.get("/plan/add-options", dependencies=ADD)
def add_to_plan_options(user: str, exercise: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """What the exercise detail's "add to plan" sheet offers: the plan's sessions, the next days, default sets / reps, banned or not."""
    uid = _self(viewer, user)
    try:
        return plan_add.options(conn, uid, exercise)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.post("/plan/add-exercise", dependencies=ADD)
def add_plan_exercise(user: str, body: AddExerciseIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Add an exercise to one session of the weekly plan (scope template, every week) or to one date only (scope day).
    A banned exercise (exercise_meta) is refused with 409 and the alternatives."""
    uid = _self(viewer, user)
    try:
        return plan_add.add(conn, uid, body.scope, body.exercise, day_of_week=body.day_of_week, session_name=body.session_name,
                            day=body.day, sets=body.sets, rep_low=body.rep_low, rep_high=body.rep_high,
                            duration_sec=body.duration_sec, rest_sec=body.rest_sec, sync_sparky=body.sync_sparky)
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


# ---------------------------------------------------------------- remove a planned exercise (issue #172)
class RemoveExerciseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercise: str = Field(min_length=1)
    scope: Literal["day", "template"] = "day"
    day: date | None = None                                     # day: which date (today or later)
    day_of_week: int | None = Field(default=None, ge=1, le=7)   # template: which session (with session_name)
    session_name: str | None = None
    confirm: bool = False                                       # template: the page asked "every week, sure?"
    sync_sparky: bool = True


class RestoreExerciseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercise: str = Field(min_length=1)
    day: date


@router.post("/plan/remove-exercise")
def remove_plan_exercise(user: str, body: RemoveExerciseIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Remove a planned exercise for one date (scope day, undo with /plan/restore-exercise) or from the session template
    (scope template, every week; needs confirm=true and never empties a session)."""
    uid = _self(viewer, user)
    try:
        return plan_remove.remove(conn, uid, body.scope, body.exercise, day=body.day, day_of_week=body.day_of_week,
                                  session_name=body.session_name, confirm=body.confirm, sync_sparky=body.sync_sparky)
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.post("/plan/restore-exercise")
def restore_plan_exercise(user: str, body: RestoreExerciseIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Undo a day-only removal."""
    uid = _self(viewer, user)
    return plan_remove.restore_for_day(conn, uid, body.exercise, body.day)


# ---------------------------------------------------------------- training day v2 (FB-5): planned exercise cards + set-by-set log
class SessionSetIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    reps: int | None = Field(default=None, ge=0, le=100)
    weight_kg: float | None = Field(default=None, ge=0, le=400)
    duration_s: float | None = Field(default=None, gt=0, le=6 * 3600)
    rir: float | None = Field(default=None, ge=0, le=10)
    done: bool = False


class SessionExerciseIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    slug: str = Field(min_length=1, max_length=120)
    name: str | None = Field(default=None, max_length=120)
    sets: list[SessionSetIn] = Field(default_factory=list, max_length=session_log.MAX_SETS)


class SessionDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercises: list[SessionExerciseIn] = Field(default_factory=list, max_length=session_log.MAX_EXERCISES)
    notes: str | None = Field(default=None, max_length=500)
    client_id: str | None = Field(default=None, max_length=64)   # the app's resend key (#340 N2): one write per id
    started_at: datetime | None = None   # when the app saw the first set ticked (UI 2.0.1 timer); optional


class SessionSubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_duplicate: bool = False
    client_id: str | None = Field(default=None, max_length=64)


V2 = [Depends(flags.require("training_day_v2"))]


@router.get("/session", dependencies=V2)
def training_session(user: str, day: Annotated[date | None, Query(alias="date")] = None,
                     conn=Depends(get_conn), viewer=Depends(current_user)):
    """The day's planned exercises as cards (prescription, recommended weight, restriction, thumbnail, last session,
    pre-fill target) and the page's draft / submitted set log."""
    owner_id = _owner(conn, viewer, user, "training")
    return session_log.view(conn, viewer["id"], owner_id, day)


@router.put("/session/{day}", dependencies=V2)
def save_training_session(user: str, day: date, body: SessionDraftIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Save the sets being filled in (draft); each set has its own reps / weight and a done tick."""
    uid = _self(viewer, user)
    from ..nativesync import idem

    def save():
        try:
            return session_log.save_draft(conn, uid, day, [e.model_dump() for e in body.exercises], body.notes, body.started_at)
        except ValueError as e:
            raise HTTPException(422, str(e))
    return idem.once(conn, uid, body.client_id, f"training.session:{day}", save)


@router.post("/session/{day}/submit", dependencies=V2)
def submit_training_session(user: str, day: date, body: SessionSubmitIn | None = None,
                            conn=Depends(get_conn), viewer=Depends(current_user)):
    """Write the sets marked done to the training log (SparkyFitness) as one workout; a resubmit replaces it."""
    uid = _self(viewer, user)
    from ..nativesync import idem
    return idem.once(conn, uid, body and body.client_id, f"training.submit:{day}",
                     lambda: _submit(conn, uid, day, bool(body and body.allow_duplicate)))


def _submit(conn, uid: int, day: date, allow_duplicate: bool):
    try:
        return session_log.submit(conn, uid, day, allow_duplicate=allow_duplicate)
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except LookupError as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    except sparky_client.SparkyError as e:
        raise HTTPException(502, sparky_client.public_error(e))


# ---------------------------------------------------------------- Hevy CSV import (issue #161, rollout flag hevy_import)
HEVY = [Depends(flags.require("hevy_import"))]


class HevyMapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)          # the exercise name as in the Hevy file
    exercise: str | None = Field(default=None, max_length=120)   # a catalog slug or name; empty = forget the answer


def _hevy_self(viewer: dict, user: str) -> int:
    return deps.require_self(viewer, user, L("只能查看自己的导入", "You can only see your own imports"))


@router.get("/import/hevy", dependencies=HEVY)
def hevy_import_status(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The last Hevy import's summary, the imported exercise names not matched to the library yet, and the upload limits."""
    return hevy_import.status(conn, _hevy_self(viewer, user))


@router.post("/import/hevy", dependencies=HEVY)
async def hevy_import_upload(user: str, request: Request, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Import a Hevy workout export: the request body is the CSV, gzip-compressed (the page does it) or plain.
    Idempotent; returns workouts / sets imported, unmatched exercise names and skipped rows."""
    uid = _self(viewer, user)
    too_big = HTTPException(413, L(f"文件太大：压缩后最多 {P.HEVY_MAX_UPLOAD_BYTES // 1024} KB",
                                   f"The file is too large: at most {P.HEVY_MAX_UPLOAD_BYTES // 1024} KB compressed"))
    if int(request.headers.get("content-length") or 0) > P.HEVY_MAX_UPLOAD_BYTES:
        raise too_big
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > P.HEVY_MAX_UPLOAD_BYTES:
            raise too_big
    if not body:
        raise HTTPException(422, L("没有收到文件", "No file received"))
    try:
        return await run_in_threadpool(hevy_import.run, conn, uid, bytes(body))
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.put("/import/hevy/map", dependencies=HEVY)
def hevy_import_map(user: str, body: HevyMapIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Match an imported exercise name to a library exercise (every imported set with that name follows)."""
    uid = _self(viewer, user)
    try:
        return hevy_import.set_mapping(conn, uid, body.name, body.exercise)
    except LookupError as e:
        raise HTTPException(404, str(e))


# ---------------------------------------------------------------- muscle load map (rollout flag muscle_load)
MUSCLE = [Depends(flags.require("muscle_load"))]


class TrainingGoalsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    focus_muscles: list[str] = Field(default_factory=list, max_length=goals.MAX_FOCUS)
    physique_goal: str | None = Field(default=None, max_length=goals.MAX_GOAL_CHARS)


@router.get("/muscle-load", dependencies=MUSCLE)
def muscle_load_map(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Effective sets and volume per muscle for today / this week / the last 7 / 28 days, the weekly range (and x4 for 28 days) and colour status, last trained.
    The owner also gets their own training goals (they are not part of the training share)."""
    owner_id = _owner(conn, viewer, user, "training")
    out = muscle_load.compute(conn, owner_id)
    if owner_id == viewer["id"]:
        out["goals"] = goals.get(conn, owner_id)
    return out


@router.get("/muscle-load/{muscle}", dependencies=MUSCLE)
def muscle_load_detail(user: str, muscle: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """One muscle: its numbers, the last session and recommended exercises (banned ones left out)."""
    owner_id = _owner(conn, viewer, user, "training")
    try:
        return muscle_load.detail(conn, owner_id, muscle)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get("/goals", dependencies=MUSCLE)
def training_goals(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    owner_id = _owner(conn, viewer, user, "training")
    if owner_id != viewer["id"]:
        raise HTTPException(403, L("训练目标只能看自己的", "Training goals are private"))
    return goals.get(conn, owner_id)


@router.put("/goals", dependencies=MUSCLE)
def save_training_goals(user: str, body: TrainingGoalsIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    uid = _self(viewer, user)
    try:
        return goals.save(conn, uid, body.focus_muscles, body.physique_goal)
    except ValueError as e:
        raise HTTPException(422, str(e))


# ---------------------------------------------------------------- own custom exercises (issue #189, rollout flag muscle_load)
class CustomExerciseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name_zh: str | None = Field(default=None, max_length=custom.MAX_NAME)
    name_en: str | None = Field(default=None, max_length=custom.MAX_NAME)
    aliases: list[str] | None = Field(default=None, max_length=custom.MAX_ALIASES)
    primary_muscles: list[str] | None = Field(default=None, max_length=8)
    secondary_muscles: list[str] | None = Field(default=None, max_length=8)
    equipment: list[str] | None = Field(default=None, max_length=8)


@router.get("/custom-exercises", dependencies=MUSCLE)
def list_custom_exercises(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The user's own exercises (动作库 → 我的动作) and the muscle / equipment keys the form may use. Self-only."""
    owner_id = _owner(conn, viewer, user, "training")
    if owner_id != viewer["id"]:
        raise HTTPException(403, L("自定义动作只能看自己的", "Custom exercises are private"))
    return {"exercises": custom.list_mine(conn, owner_id), **custom.options()}


@router.post("/custom-exercises", dependencies=MUSCLE)
def add_custom_exercise(user: str, body: CustomExerciseIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    uid = _self(viewer, user)
    try:
        return custom.add(conn, uid, body.model_dump(), source="manual")
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.patch("/custom-exercises/{cid}", dependencies=MUSCLE)
def update_custom_exercise(user: str, cid: int, body: CustomExerciseIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    uid = _self(viewer, user)
    try:
        return custom.update(conn, uid, cid, body.model_dump(exclude_unset=True))
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.delete("/custom-exercises/{cid}", dependencies=MUSCLE)
def delete_custom_exercise(user: str, cid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    uid = _self(viewer, user)
    try:
        return custom.delete(conn, uid, cid)
    except LookupError as e:
        raise HTTPException(404, str(e))


# ---------------------------------------------------------------- training cards (docs/training-cards.md, rollout flag training_cards)
CARDS = [Depends(flags.require("training_cards"))]


class CardExerciseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    exercise: str = Field(min_length=1, max_length=P.CARD_MAX_TEXT)   # a slug or a name; "A + B" = a superset
    sets: int | None = Field(default=None, ge=1, le=20)
    rep_low: int | None = Field(default=None, ge=1, le=100)
    rep_high: int | None = Field(default=None, ge=1, le=100)
    rest_sec: int | None = Field(default=None, ge=0, le=600)
    duration_sec: int | None = Field(default=None, ge=1, le=7200)
    note: str | None = Field(default=None, max_length=P.CARD_MAX_ITEM_NOTE)
    clip_start_sec: int | None = Field(default=None, ge=0, le=P.CARD_MAX_CLIP_AT_SEC)   # the creator's explanation: seconds in
    clip_end_sec: int | None = Field(default=None, ge=0, le=P.CARD_MAX_CLIP_AT_SEC)     # the user's saved video (the phone cuts it)
    media_index: int | None = Field(default=None, ge=0, lt=P.CARD_MAX_MEDIA)            # or the picture of an image post
    from_card_id: int | None = Field(default=None, ge=1)                                # the card this item was taken from


class CardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=P.CARD_MAX_TITLE)
    focus: str | None = Field(default=None, max_length=P.CARD_MAX_TEXT)
    creator: str | None = Field(default=None, max_length=P.CARD_MAX_TEXT)
    platform: str | None = None
    source_url: str | None = Field(default=None, max_length=P.CARD_MAX_URL)
    source_kind: str | None = None
    notes: str | None = Field(default=None, max_length=P.CARD_MAX_NOTES)
    warmup: list[CardExerciseIn] = Field(default_factory=list, max_length=P.CARD_MAX_ITEMS["warmup"])
    main: list[CardExerciseIn] = Field(min_length=1, max_length=P.CARD_MAX_ITEMS["main"])


class CardToPlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    day_of_week: int | None = Field(default=None, ge=1, le=7)   # that weekday of the weekly plan, every week
    day: date | None = None                                     # or one date only
    mode: Literal["replace", "add"] = "replace"
    auto_swap_banned: bool = False
    sync_sparky: bool = True


def _own_cards(conn, viewer, user: str) -> int:
    owner_id = _owner(conn, viewer, user, "training")
    if owner_id != viewer["id"]:
        raise HTTPException(403, L("训练卡片只能看自己的", "Training cards are private"))
    return owner_id


def _card_call(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except PermissionError as e:   # a banned exercise in the card: 409 with the alternatives, like add-exercise
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.get("/cards", dependencies=CARDS)
def list_training_cards(user: str, creator: str | None = Query(None, max_length=80), q: str | None = Query(None, max_length=80),
                        conn=Depends(get_conn), viewer=Depends(current_user)):
    """The user's training cards (one short row each) and the platform / source keys a form may use. Self-only."""
    uid = _own_cards(conn, viewer, user)
    return {"cards": cards.list_cards(conn, uid, creator=creator, q=q),
            "platforms": [{"key": k, "name": L(*v)} for k, v in P.CARD_PLATFORMS.items()],
            "source_kinds": list(P.CARD_SOURCE_KINDS)}


@router.get("/cards/{cid}", dependencies=CARDS)
def get_training_card(user: str, cid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    """One card: both phases resolved against the exercise library now, its checks and where the weekly plan holds it."""
    return _card_call(cards.get, conn, _own_cards(conn, viewer, user), cid)


@router.post("/cards", dependencies=CARDS)
def create_training_card(user: str, body: CardIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(cards.save, conn, _self(viewer, user), body.model_dump(), created_by="manual")


@router.put("/cards/{cid}", dependencies=CARDS)
def replace_training_card(user: str, cid: int, body: CardIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(cards.save, conn, _self(viewer, user), {**body.model_dump(), "card_id": cid}, created_by="manual")


@router.delete("/cards/{cid}", dependencies=CARDS)
def delete_training_card(user: str, cid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(cards.delete, conn, _self(viewer, user), cid)


@router.post("/cards/{cid}/plan", dependencies=CARDS)
def add_training_card_to_plan(user: str, cid: int, body: CardToPlanIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Put the card on a weekday of the weekly plan (every week) or on one date. A banned exercise is refused with 409."""
    return _card_call(cards.add_to_plan, conn, _self(viewer, user), cid, day_of_week=body.day_of_week, day=body.day, mode=body.mode,
                      auto_swap_banned=body.auto_swap_banned, sync_sparky=body.sync_sparky)


class CardPlanDayIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    card_id: int = Field(ge=1)
    day_of_week: int | None = Field(default=None, ge=1, le=7)


class CardPlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=P.CARD_MAX_TITLE)
    creator: str = Field(min_length=1, max_length=P.CARD_MAX_TEXT)
    platform: str | None = None
    notes: str | None = Field(default=None, max_length=P.CARD_MAX_NOTES)
    days: list[CardPlanDayIn] = Field(min_length=1, max_length=P.CARD_PLAN_MAX_DAYS)


class FollowPlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weekdays: list[int] | None = Field(default=None, max_length=P.CARD_PLAN_MAX_DAYS)   # the user's weekdays, in the plan's order
    auto_swap_banned: bool = False
    sync_sparky: bool = True


@router.get("/follow", dependencies=CARDS)
def follow_along(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The follow-along page: the creators (their combos, plans, body parts, days a week, whether the week follows them) and
    the user's own combos. With the rollout flag card_import also on: each creator's `follow` record (profile link, reminder,
    due for a look), followed creators that have no combo yet, and `import` (the phone may add posts, and `ai`: which AI of the
    user's would read them, or why none can). Self-only."""
    uid = _own_cards(conn, viewer, user)
    page = card_plans.overview(conn, uid)
    if not flags.enabled(conn, uid, P.CARD_IMPORT_FLAG):
        return page
    page = creators.onto_follow(conn, uid, page)
    page["import"]["ai"] = card_imports.reader_status(conn, uid)
    return page


@router.post("/card-plans", dependencies=CARDS)
def create_card_plan(user: str, body: CardPlanIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(card_plans.save, conn, _self(viewer, user), body.model_dump(exclude_none=True), created_by="manual")


@router.put("/card-plans/{pid}", dependencies=CARDS)
def replace_card_plan(user: str, pid: int, body: CardPlanIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(card_plans.save, conn, _self(viewer, user), {**body.model_dump(exclude_none=True), "plan_id": pid}, created_by="manual")


@router.delete("/card-plans/{pid}", dependencies=CARDS)
def delete_card_plan(user: str, pid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(card_plans.delete, conn, _self(viewer, user), pid)


@router.post("/card-plans/{pid}/follow", dependencies=CARDS)
def follow_card_plan(user: str, pid: int, body: FollowPlanIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Follow a creator's plan: a new weekly plan with its combos on their weekdays. A banned exercise is refused with 409."""
    return _card_call(card_plans.follow, conn, _self(viewer, user), pid, on=body.weekdays, auto_swap_banned=body.auto_swap_banned,
                      sync_sparky=body.sync_sparky)


@router.delete("/cards/{cid}/plan", dependencies=CARDS)
def remove_training_card_from_plan(user: str, cid: int, day_of_week: int | None = Query(None, ge=1, le=7), day: date | None = None,
                                   conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(cards.remove_from_plan, conn, _self(viewer, user), cid, day_of_week=day_of_week, day=day)


# ---------------------------------------------------------------- followed creators and batch import (docs/training-cards.md
# sections 9-10, rollout flags training_cards + card_import, migration 1250). Self-only; the server opens no platform.
IMPORTS = [Depends(flags.require("training_cards")), Depends(flags.require(P.CARD_IMPORT_FLAG))]


class CreatorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=P.CARD_MAX_TEXT)
    platform: str | None = None
    profile_url: str | None = Field(default=None, max_length=P.CARD_MAX_URL)   # pasted by the user; opened by the phone only
    remind_days: int | None = Field(default=None, ge=0, le=P.CREATOR_REMIND_MAX_DAYS)   # 0 = never; None = the default (new) / unchanged


class CardImportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    creator_id: int | None = None                                   # a followed creator, or
    creator: str | None = Field(default=None, max_length=P.CARD_MAX_TEXT)   # a name typed in (may be empty)
    platform: str | None = None


class ImportImageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    media_type: str = Field(max_length=40)
    data: str = Field(max_length=7_200_000)   # base64 without the data: prefix (the same limits as a chat picture)


class CardImportItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_kind: Literal["video", "image_text"]
    label: str | None = Field(default=None, max_length=P.CARD_IMPORT_MAX_LABEL)       # shown in the queue
    caption: str | None = Field(default=None, max_length=P.CARD_IMPORT_MAX_CAPTION)   # what the user adds in their own words
    images: list[ImportImageIn] = Field(min_length=1, max_length=8)   # a video's timestamped frame sheets in order, or the post's pictures
    source_url: str | None = Field(default=None, max_length=P.CARD_MAX_URL)           # the post's link as the user pasted it (https)
    duration_sec: int | None = Field(default=None, ge=1, le=P.CARD_MAX_CLIP_AT_SEC)   # a video's length, measured on the phone
    transcript: str | None = Field(default=None, max_length=P.CARD_IMPORT_MAX_TRANSCRIPT)   # the voice-over as text with times (on-device)
    page_text: str | None = Field(default=None, max_length=P.CARD_IMPORT_MAX_PAGE_TEXT)     # what POST .../card-imports/link read, if anything
    ai: str | None = Field(default=None, max_length=40)   # the AI the page named (`import.ai.key` of GET .../follow): 409 if it or its settings changed since


class CardImportLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(max_length=P.CARD_MAX_URL)


class CardImportConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_ids: list[int] | None = Field(default=None, max_length=P.CARD_IMPORT_MAX_ITEMS)   # None = every draft, [] = none


@router.get("/creators", dependencies=IMPORTS)
def list_training_creators(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The creators the user follows along with: the ones due for a look first. Self-only."""
    uid = _own_cards(conn, viewer, user)
    return {"creators": creators.list_creators(conn, uid),
            "platforms": [{"key": k, "name": L(*v)} for k, v in P.CARD_PLATFORMS.items()],
            "remind_default_days": P.CREATOR_REMIND_DEFAULT_DAYS}


@router.post("/creators", dependencies=IMPORTS)
def add_training_creator(user: str, body: CreatorIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(creators.save, conn, _self(viewer, user), body.model_dump())


@router.put("/creators/{cid}", dependencies=IMPORTS)
def change_training_creator(user: str, cid: int, body: CreatorIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(creators.save, conn, _self(viewer, user), {**body.model_dump(), "creator_id": cid})


@router.delete("/creators/{cid}", dependencies=IMPORTS)
def remove_training_creator(user: str, cid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Stop following a creator; the creator's training cards stay."""
    return _card_call(creators.delete, conn, _self(viewer, user), cid)


@router.post("/creators/{cid}/checked", dependencies=IMPORTS)
def training_creator_checked(user: str, cid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The user looked at the creator's profile (nothing new, or the new posts are saved): the reminder starts over."""
    return _card_call(creators.mark_checked, conn, _self(viewer, user), cid)


@router.get("/card-imports", dependencies=IMPORTS)
def list_card_imports(user: str, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The imports still open (drafts to confirm, posts being read), newest first; `max_open` = how many may be open at once."""
    return {"imports": card_imports.list_open(conn, _own_cards(conn, viewer, user)), "max_items": P.CARD_IMPORT_MAX_ITEMS,
            "max_open": P.CARD_IMPORT_MAX_OPEN}


@router.post("/card-imports", dependencies=IMPORTS)
def start_card_import(user: str, body: CardImportIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Open a batch for one creator's posts. Posts are added one at a time with POST .../items."""
    return _card_call(card_imports.create, conn, _self(viewer, user), body.model_dump())


@router.post("/card-imports/link", dependencies=IMPORTS)
def read_post_link(user: str, body: CardImportLinkIn, viewer=Depends(current_user)):
    """What a pasted post link gives: the platform (by its host) and, only where the product's web rule lets the server read
    one page (ai/web/fetch.py, rollout flag ai_web: robots.txt obeyed, a login wall or bot check is a stop), the page's
    title and text. `read` is ok / not_read / blocked / failed / off; the link is attribution either way, and a video comes
    from the copy the user saved. Nothing is stored."""
    uid = _self(viewer, user)
    from .. import api as app_api
    from ..ai.web import params as web_params
    with app_api.pool.connection() as conn:   # released before the page is read
        web_on = flags.enabled(conn, uid, web_params.FLAG)
    try:
        return card_imports.read_link(body.url, web_on)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.get("/card-imports/{iid}", dependencies=IMPORTS)
def get_card_import(user: str, iid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    """The batch with each post's status (reading / draft / failed / saved / discarded) and a short row per draft."""
    return _card_call(card_imports.get, conn, _own_cards(conn, viewer, user), iid)


@router.delete("/card-imports/{iid}", dependencies=IMPORTS)
def discard_card_import(user: str, iid: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Give the batch up: its drafts are dropped; cards already saved from it stay."""
    return _card_call(card_imports.discard, conn, _self(viewer, user), iid)


@router.post("/card-imports/{iid}/items", dependencies=IMPORTS)
def add_card_import_item(user: str, iid: int, body: CardImportItemIn, viewer=Depends(current_user)):
    """One post: its link (attribution), the frames of the video the user saved (timestamped sheets) or its pictures, and what
    the phone heard in it. Starts a chat turn of the user's own AI that reads them and proposes a card with a cue and the clip
    seconds per exercise, and can do nothing else (card_imports.errand); answers at once with the item in status `reading`
    (poll GET .../card-imports/{id}). The turn runs in the background like a chat message (ai/runs.py): 409 `busy` while
    another turn of the user runs, the provider / budget / vision errors of POST /v1/assistant/chat, 409
    `import_needs_own_ai` when Jarvis is on the built-in AI, and 409 `import_ai_changed` when `ai` is not the AI in use now, with
    the settings it had.
    The AI is chosen once, here, and the turn runs on that one. The frames are deleted with the turn's conversation when it ends."""
    uid = _self(viewer, user)
    from .. import api as app_api
    from ..ai import chat, runs
    cm = app_api.pool.connection()
    conn = cm.__enter__()
    try:
        provider = card_imports.reader(conn, uid, body.ai)
        batch, item = card_imports.add_item(conn, uid, iid, body.source_kind, body.label, len(body.images),
                                            source_url=body.source_url, duration_sec=body.duration_sec)
        text = card_imports.prompt(batch, body.source_kind, body.caption, transcript=body.transcript, page_text=body.page_text,
                                   duration_sec=item["duration_sec"])
        conv_id, events = chat.start_chat(conn, viewer, text, [i.model_dump() for i in body.images], None, page=P.CARD_IMPORT_PAGE,
                                          errand=card_imports.errand(conn, uid, provider))
        card_imports.attach(conn, uid, item["id"], conv_id)
        runs.start(uid, conv_id, card_imports.watched(conn, uid, item["id"], conv_id, events), cm)   # owns cm from here on
    except chat.ChatError as e:
        cm.__exit__(type(e), e, e.__traceback__)   # rolled back: no item, no conversation
        raise HTTPException(e.status, {"code": e.code, "message": e.message, **e.extra})
    except LookupError as e:
        cm.__exit__(type(e), e, e.__traceback__)
        raise HTTPException(404, str(e))
    except ValueError as e:
        cm.__exit__(type(e), e, e.__traceback__)
        raise HTTPException(422, str(e))
    except BaseException as e:
        cm.__exit__(type(e), e, e.__traceback__)
        raise
    return {"item": {"id": item["id"], "position": item["position"], "source_kind": item["source_kind"], "label": item["label"],
                     "frames": item["frames"], "source_url": item["source_url"], "duration_sec": item["duration_sec"],
                     "status": "reading"}, "import_id": batch["id"]}


@router.get("/card-imports/{iid}/items/{item_id}", dependencies=IMPORTS)
def get_card_import_item(user: str, iid: int, item_id: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    """One post's draft in full: both phases resolved against the exercise library now, with its checks."""
    return _card_call(card_imports.get_item, conn, _own_cards(conn, viewer, user), iid, item_id)


@router.put("/card-imports/{iid}/items/{item_id}", dependencies=IMPORTS)
def edit_card_import_item(user: str, iid: int, item_id: int, body: CardIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Replace a draft with the corrected card (attribution stays the batch's creator and platform)."""
    return _card_call(card_imports.edit_item, conn, _self(viewer, user), iid, item_id, body.model_dump())


@router.delete("/card-imports/{iid}/items/{item_id}", dependencies=IMPORTS)
def discard_card_import_item(user: str, iid: int, item_id: int, conn=Depends(get_conn), viewer=Depends(current_user)):
    return _card_call(card_imports.discard_item, conn, _self(viewer, user), iid, item_id)


@router.post("/card-imports/{iid}/confirm", dependencies=IMPORTS)
def confirm_card_import(user: str, iid: int, body: CardImportConfirmIn, conn=Depends(get_conn), viewer=Depends(current_user)):
    """Save the drafts as training cards (all, or `item_ids`): `saved` lists the new cards, `kept` the drafts that could not
    be saved with the reason (for example the same name as another card). An empty `item_ids` saves none: it only closes an
    import that has no draft and nothing being read, and leaves any other as it is."""
    return _card_call(card_imports.confirm, conn, _self(viewer, user), iid, body.item_ids)
