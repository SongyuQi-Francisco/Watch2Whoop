"""AI tools for personal sharing summary (read-only) and basic profile updates (registered by dl_app.py).

Security boundary:
- `get_sharing_summary` is strictly read-only and self-only; AI never modifies sharing permissions.
- `update_profile_basics` only writes non-sensitive profile basics (display_name, birth_date, sex, height_cm,
  timezone, goal_weight_kg, target_bedtime) for the caller; account, email, password, consent and language are never touched.
"""
from __future__ import annotations

from ..goals import store as goals_store
from ..toolspec import nullable, schema
from ..web import views
from . import store as profile_store

BASIC_PROFILE_FIELDS = ("display_name", "birth_date", "sex", "height_cm", "timezone", "goal_weight_kg")


def _sharing_summary(ctx, _a: dict) -> dict:
    if ctx.owner_id != ctx.viewer_id:
        raise PermissionError("只能查自己的共享设置")
    row = ctx.conn.execute("SELECT id, display_name FROM users WHERE id = %s", (ctx.viewer_id,)).fetchone()
    viewer = {"id": ctx.viewer_id, "display_name": (row or {}).get("display_name") or ""}
    aud = views.audience(ctx.conn, viewer, limit=None)
    can_view = views.viewable(ctx.conn, viewer)
    return {
        "audience_count": aud["count"],
        "who_can_see_me": [{"name": p["name"], "scopes": p["scopes"]} for p in aud["people"]],
        "shared_with_me": [
            {"id": p["id"], "name": p.get("remark") or p["display_name"], "scopes": p["scopes"]}
            for p in can_view if not p["self"]
        ],
    }


def _update_profile_basics(ctx, a: dict) -> dict:
    if ctx.owner_id != ctx.viewer_id:
        raise PermissionError("只能修改自己的资料")
    patch = {k: a[k] for k in BASIC_PROFILE_FIELDS if a.get(k) is not None}
    bedtime = a.get("target_bedtime")
    if not patch and bedtime is None:
        raise ValueError("至少提供一项要修改的基础资料")
    out: dict = {}
    if patch:
        out["profile"] = profile_store.update(ctx.conn, ctx.viewer_id, patch)
    if bedtime is not None:
        sg = goals_store.set_goal(ctx.conn, ctx.viewer_id, bedtime)
        out["sleep_goal"] = {"target_bedtime": sg["target_bedtime"], "tonight_target_bedtime": sg["tonight_target_bedtime"]}
    return out


TOOL_SPECS: list[dict] = [
    dict(
        name="get_sharing_summary",
        description="查本人共享摘要：谁能看我的数据及范围、谁共享给了我（只读，不修改授权）。",
        input_schema=schema({}),
        handler=_sharing_summary,
        group="app",
        scope="profile",
    ),
    dict(
        name="update_profile_basics",
        description="改本人基础资料（称呼/生日/性别/身高/时区/目标体重/入睡目标，null=不改；不碰账号/邮箱/密码/同意书）。",
        input_schema=schema({
            "display_name": nullable("string"),
            "birth_date": nullable("string", "YYYY-MM-DD"),
            "sex": nullable("string", None, enum=["male", "female", None]),
            "height_cm": nullable("number"),
            "timezone": nullable("string"),
            "goal_weight_kg": nullable("number"),
            "target_bedtime": nullable("string", "HH:MM"),
        }),
        handler=_update_profile_basics,
        group="app",
        scope="profile",
        writes=True,
    ),
]
