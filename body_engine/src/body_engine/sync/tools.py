"""AI tool for personal sync status and missing-days summary (registered by dl_app.py)."""
from __future__ import annotations

from ..toolspec import schema
from . import missing_days, overview

_SENSITIVE_KINDS = {"ecg", "heartbeats"}


def _sync_status(ctx, _a: dict) -> dict:
    if ctx.owner_id != ctx.viewer_id:
        raise PermissionError("只能查自己的同步状态")
    ov = overview.collect(ctx.conn, ctx.viewer_id, in_app=True, persist=False)   # inside the tool's transaction: reads only
    miss = missing_days.collect(ctx.conn, ctx.viewer_id)
    types = [
        {"key": t["key"], "status": t["status"], "last_date": t["last_date"], "days": t["days"]}
        for t in ov.get("types") or []
        if t.get("key") not in _SENSITIVE_KINDS
    ]
    issue = ov.get("issue")
    return {
        "state": ov["state"],
        "label": ov["label"],
        "engine": ov.get("engine"),
        "last_sync_at": ov.get("last_sync_at"),
        "minutes_ago": ov.get("minutes_ago"),
        "issue": {"code": issue["code"], "label": issue["label"], "actions": issue["actions"]} if issue else None,
        "types": types,
        "missing_days_window": miss["window_days"],
        "missing_days_count": miss["count"],
        "missing_days": miss["days"][:10],
    }


TOOL_SPECS: list[dict] = [
    dict(
        name="get_sync_status",
        description="查本人同步状态、设备同步概况与近 30 天缺失天数摘要（只读）。",
        input_schema=schema({}),
        handler=_sync_status,
        group="app",
        scope="profile",
    ),
]
