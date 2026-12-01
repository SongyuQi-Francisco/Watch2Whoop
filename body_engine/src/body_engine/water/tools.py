"""AI tools for water (registered by dl_app.py). Undo: rollback_write (kind water)."""
from datetime import date

from ..assistant import writelog
from ..rollout import flags
from ..toolspec import OPT_DAY, USER, nullable, schema
from . import params as P, store


def _get(conn, uid, a):
    flags.guard(conn, a.get("_viewer_id", uid), P.FEATURE)
    day = date.fromisoformat(a["date"]) if a.get("date") else None
    d = store.day_view(conn, uid, day)
    return {
        "date": d["date"],
        "total_ml": d["total_ml"],
        "goal_ml": d["goal"]["ml"],
        "percent": d["percent"],
        "entries": [{"at": e["at"], "ml": e["ml"], "source": e["source"]} for e in d["entries"][:12]],
    }


def _log(conn, uid, a):
    flags.guard(conn, uid, P.FEATURE)   # FlagOff while the water flag is off for this user
    at = store.parse_at(a["at"], store.tz_of(conn, uid))
    row = store.add(conn, uid, a["ml"], "ai", at)
    writelog.record(conn, "water", "create", row["id"], None, row)
    day = store.day_view(conn, uid, row["date"])
    return {"logged": row["ml"], "at": row["at"], "today_ml": day["total_ml"], "goal_ml": day["goal"]["ml"]}


TOOL_SPECS: list[dict] = [
    dict(
        name="log_water",
        description="记喝水（ml；一杯≈250）。at=HH:MM，null=现在。",
        input_schema=schema({"ml": {"type": "number"}, "at": nullable("string")}),
        handler=_log, group="nutrition", scope="nutrition", writes=True,
    ),
    dict(
        name="get_water",
        description="查指定日期饮水总量、目标进度与明细（ml）。",
        input_schema=schema({"user": USER, "date": OPT_DAY}),
        handler=_get, group="app", scope="nutrition",
    ),
]
