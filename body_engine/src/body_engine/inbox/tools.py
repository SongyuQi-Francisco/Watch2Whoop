"""AI tool for the personal message inbox summary (registered by dl_app.py)."""
from __future__ import annotations

from ..rollout import flags
from ..toolspec import nullable, schema
from . import params as P, store


def _inbox_summary(ctx, a: dict) -> dict:
    if ctx.owner_id != ctx.viewer_id:
        raise PermissionError("只能查自己的消息中心")
    flags.guard(ctx.conn, ctx.viewer_id, P.FLAG)
    limit = max(1, min(20, int(a.get("limit") or 10)))
    res = store.listing(ctx.conn, ctx.viewer_id, limit=limit)
    items = [
        {
            "id": i["id"],
            "type": i["type"],
            "at": i["at"],
            "title": i.get("title"),
            "body": (i.get("body") or "")[:120],
            "read": bool(i.get("read")),
        }
        for i in res.get("items") or []
    ]
    return {"unread": res["unread"], "more": bool(res.get("more")), "items": items}


TOOL_SPECS: list[dict] = [
    dict(
        name="get_inbox_summary",
        description="查本人消息中心未读数和最近条目摘要（只读）。",
        input_schema=schema({"limit": nullable("integer", "1–20，默认 10")}),
        handler=_inbox_summary,
        group="app",
        scope="profile",
    ),
]
