"""Creators a user trains along with (docs/training-cards.md section 10, rollout flag card_import, migration 1250).

A row is attribution (the name training cards carry) plus a reminder: every `remind_days` the user is told to look at the
creator's profile for new posts, then saves the new ones with the platform's own button and imports them (card_imports.py).
The server never opens a platform: `profile_url` is a link the user pasted, the phone opens it, and "nothing new" is
something the user says (`mark_checked`).

- The reminder counts from `last_checked_at` (set by mark_checked and by a confirmed import; a new row: from `created_at`),
  in whole days of the user's own calendar.
- `remind(conn)` runs every hour (deploy/ops/ops.py): a user whose local clock is in the send slot gets one notification
  that names the creators that are due, at most once per `remind_days` per creator. No crawling, no polling of anything.
- Self-only: every query filters by user_id.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg

from .. import queries
from ..i18n import L
from ..notify import core as notify_core, notify
from ..rollout import flags
from . import catalog, params as P

_COLS = ("id, user_id, name, platform, profile_url, remind_days, last_checked_at, last_imported_at, last_reminded_at, "
         "created_at, updated_at")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _name(v) -> str:
    s = " ".join(str(v or "").split())
    if not s:
        raise ValueError(L("博主名不能为空", "The creator's name is required"))
    if len(s) > P.CARD_MAX_TEXT:
        raise ValueError(L(f"博主名最多 {P.CARD_MAX_TEXT} 个字", f"The creator's name: at most {P.CARD_MAX_TEXT} characters"))
    return s


def _platform(v) -> str | None:
    if v in (None, ""):
        return None
    if v not in P.CARD_PLATFORMS:
        raise ValueError(L(f"平台只能是 {' / '.join(P.CARD_PLATFORMS)}", f"platform must be one of {' / '.join(P.CARD_PLATFORMS)}"))
    return v


def _url(v) -> str | None:
    """The creator's profile link as the user pasted it: opened by the phone, never by the server."""
    s = str(v or "").strip()
    if not s:
        return None
    if len(s) > P.CARD_MAX_URL or not s.lower().startswith("https://") or any(c.isspace() for c in s):
        raise ValueError(L(f"主页链接要以 https:// 开头、不含空格、最多 {P.CARD_MAX_URL} 个字符",
                           f"The profile link must start with https://, contain no spaces and be at most {P.CARD_MAX_URL} characters"))
    return s


def _days(v) -> int:
    if v is None:
        return P.CREATOR_REMIND_DEFAULT_DAYS
    if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= P.CREATOR_REMIND_MAX_DAYS:
        raise ValueError(L(f"提醒间隔是 0（不提醒）到 {P.CREATOR_REMIND_MAX_DAYS} 天",
                           f"The reminder interval is 0 (never) to {P.CREATOR_REMIND_MAX_DAYS} days"))
    return v


def _row(conn: psycopg.Connection, uid: int, creator_id) -> dict:
    row = None
    if isinstance(creator_id, int) or str(creator_id).isdigit():
        row = conn.execute(f"SELECT {_COLS} FROM training_creators WHERE id = %s AND user_id = %s", (int(creator_id), uid)).fetchone()
    if row is None:
        raise LookupError(L("没有这位博主", "No such creator"))
    return row


def anchor_day(row: dict, tz: ZoneInfo) -> date:
    """The user's calendar day the reminder counts from: the last look at the profile, else the day the row was made."""
    return (row["last_checked_at"] or row["created_at"]).astimezone(tz).date()


def due_on(row: dict, tz: ZoneInfo) -> date | None:
    """The first day the creator is due for a look; None when the reminder is off."""
    return anchor_day(row, tz) + timedelta(days=row["remind_days"]) if row["remind_days"] else None


def _view(row: dict, tz: ZoneInfo, today: date, cards: int) -> dict:
    due = due_on(row, tz)
    iso = lambda t: t.isoformat() if t else None   # noqa: E731
    return {"id": row["id"], "name": row["name"], "platform": row["platform"],
            "platform_name": L(*P.CARD_PLATFORMS[row["platform"]]) if row["platform"] in P.CARD_PLATFORMS else None,
            "profile_url": row["profile_url"], "remind_days": row["remind_days"],
            "last_checked_at": iso(row["last_checked_at"]), "last_imported_at": iso(row["last_imported_at"]),
            "days_since_check": (today - anchor_day(row, tz)).days,
            "due": bool(due and today >= due), "next_check": due.isoformat() if due else None, "cards": cards}


def _card_counts(conn: psycopg.Connection, uid: int) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in conn.execute("SELECT creator FROM training_cards WHERE user_id = %s AND creator IS NOT NULL", (uid,)).fetchall():
        key = catalog.norm(r["creator"])
        out[key] = out.get(key, 0) + 1
    return out


def list_creators(conn: psycopg.Connection, uid: int) -> list[dict]:
    """The user's creators, the ones due for a look first, then by name."""
    rows = conn.execute(f"SELECT {_COLS} FROM training_creators WHERE user_id = %s ORDER BY id", (uid,)).fetchall()
    if not rows:
        return []
    tz, today, counts = queries.user_tz(conn, uid), queries.local_today(conn, uid), _card_counts(conn, uid)
    out = [_view(r, tz, today, counts.get(catalog.norm(r["name"]), 0)) for r in rows]
    return sorted(out, key=lambda c: (not c["due"], catalog.norm(c["name"]), c["id"]))


def onto_follow(conn: psycopg.Connection, uid: int, page: dict) -> dict:
    """The follow-along page (card_plans.overview) with the followed-creator records on it, for a user with card_import on:
    a creator of the page that has a record gets `follow` (its id, the profile link the user pasted, the reminder interval,
    whether it is due for a look); a followed creator with no combos yet is added with empty `cards` and `plans`, so a post
    can be added under it. `import` tells the phone it may add posts, and the numbers it prepares a post by."""
    left = {}
    for c in list_creators(conn, uid):
        left.setdefault(catalog.norm(c["name"]), c)
    brief = lambda c: {k: c[k] for k in ("id", "profile_url", "remind_days", "due", "days_since_check", "next_check",   # noqa: E731
                                         "last_checked_at", "last_imported_at")}
    out = []
    for c in page["creators"]:
        rec = left.pop(c["key"], None)
        out.append({**c, "follow": brief(rec) if rec else None})
    for key, rec in left.items():
        out.append({"key": key, "creator": rec["name"], "platform": rec["platform"], "platform_name": rec["platform_name"],
                    "cards": [], "plans": [], "card_count": 0, "groups": [], "per_week": None, "following": False, "follow": brief(rec)})
    return {**page, "creators": out,
            "import": {"max_items": P.CARD_IMPORT_MAX_ITEMS, "max_images": 8, "frame_seconds": P.CARD_IMPORT_FRAME_SECONDS,
                       "sheet_tiles": P.CARD_IMPORT_SHEET_TILES, "remind_default_days": P.CREATOR_REMIND_DEFAULT_DAYS,
                       "remind_max_days": P.CREATOR_REMIND_MAX_DAYS, "max_transcript": P.CARD_IMPORT_MAX_TRANSCRIPT,
                       "max_clip_sec": P.CARD_MAX_CLIP_SEC, "max_label": P.CARD_IMPORT_MAX_LABEL,
                       "platform_hosts": {k: list(v) for k, v in P.CARD_PLATFORM_HOSTS.items()}}}


def get(conn: psycopg.Connection, uid: int, creator_id) -> dict:
    row = _row(conn, uid, creator_id)
    return _view(row, queries.user_tz(conn, uid), queries.local_today(conn, uid),
                 _card_counts(conn, uid).get(catalog.norm(row["name"]), 0))


def save(conn: psycopg.Connection, uid: int, a: dict) -> dict:
    """Add a creator, or with `creator_id` change one. One row per name and platform."""
    creator_id = a.get("creator_id")
    old = _row(conn, uid, creator_id) if creator_id else None
    name, platform, url = _name(a.get("name")), _platform(a.get("platform")), _url(a.get("profile_url"))
    days = _days(a.get("remind_days")) if (a.get("remind_days") is not None or old is None) else old["remind_days"]
    key = catalog.norm(name)
    twin = conn.execute(
        """SELECT id FROM training_creators WHERE user_id = %s AND name_key = %s AND COALESCE(platform, '') = %s AND id <> %s""",
        (uid, key, platform or "", old["id"] if old else 0)).fetchone()
    if twin:
        raise ValueError(L(f"已经关注了「{name}」", f"“{name}” is already on your list"))
    if old:
        row = conn.execute(
            f"""UPDATE training_creators SET name = %s, name_key = %s, platform = %s, profile_url = %s, remind_days = %s,
                updated_at = now() WHERE id = %s AND user_id = %s RETURNING {_COLS}""",
            (name, key, platform, url, days, old["id"], uid)).fetchone()
    else:
        n = conn.execute("SELECT count(*) AS n FROM training_creators WHERE user_id = %s", (uid,)).fetchone()["n"]
        if n >= P.CREATOR_MAX_PER_USER:
            raise ValueError(L(f"最多关注 {P.CREATOR_MAX_PER_USER} 位博主", f"At most {P.CREATOR_MAX_PER_USER} creators"))
        row = conn.execute(
            f"""INSERT INTO training_creators (user_id, name, name_key, platform, profile_url, remind_days)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING {_COLS}""", (uid, name, key, platform, url, days)).fetchone()
    return {"creator": get(conn, uid, row["id"]), "saved": True, "updated": bool(old)}


def delete(conn: psycopg.Connection, uid: int, creator_id) -> dict:
    """Stop following: the creator's training cards stay as they are."""
    row = _row(conn, uid, creator_id)
    conn.execute("DELETE FROM training_creators WHERE id = %s AND user_id = %s", (row["id"], uid))
    return {"deleted": {"id": row["id"], "name": row["name"]}}


def mark_checked(conn: psycopg.Connection, uid: int, creator_id, *, imported: bool = False, now: datetime | None = None) -> dict:
    """The user looked at the creator's profile (imported=True: and confirmed an import): the reminder starts over."""
    row = _row(conn, uid, creator_id)
    now = now or _now()
    conn.execute(
        """UPDATE training_creators SET last_checked_at = %s, last_imported_at = CASE WHEN %s THEN %s ELSE last_imported_at END,
           updated_at = now() WHERE id = %s AND user_id = %s""", (now, imported, now, row["id"], uid))
    return {"creator": get(conn, uid, row["id"])}


def find(conn: psycopg.Connection, uid: int, name: str | None, platform: str | None) -> dict | None:
    """The creator row a card's attribution points to: same name, and the same platform when both give one."""
    if not name:
        return None
    rows = conn.execute(f"SELECT {_COLS} FROM training_creators WHERE user_id = %s AND name_key = %s ORDER BY id",
                        (uid, catalog.norm(name))).fetchall()
    return next((r for r in rows if not platform or not r["platform"] or r["platform"] == platform), None)


# ---------------------------------------------------------------- the reminder
def slot(now: datetime, tz: ZoneInfo) -> date | None:
    """The user's calendar day when their clock is inside today's send slot, else None."""
    local = now.astimezone(tz)
    start = local.replace(hour=P.CREATOR_REMIND_HOUR, minute=0, second=0, microsecond=0)
    return local.date() if start <= local < start + timedelta(hours=P.CREATOR_REMIND_CATCHUP_HOURS) else None


def _to_remind(row: dict, tz: ZoneInfo, today: date) -> bool:
    due = due_on(row, tz)
    if not due or today < due:
        return False
    last = row["last_reminded_at"]
    return last is None or (today - last.astimezone(tz).date()).days >= row["remind_days"]


def message(names: list[str]) -> tuple[dict, dict]:
    shown = names[:P.CREATOR_REMIND_NAMES]
    more = len(names) - len(shown)
    zh = "、".join(f"「{n}」" for n in shown) + (f" 等 {len(names)} 位" if more > 0 else "")
    en = ", ".join(shown) + (f" and {more} more" if more > 0 else "")
    return ({"zh": "看看跟练博主有没有新计划", "en": "Check your creators for new plans"},
            {"zh": f"{zh}：该去主页看一眼了。有新的就保存下来，回来批量导入。",
             "en": f"{en}: time to look at the profile. Save what is new, then import it here."})


def remind(conn: psycopg.Connection, user_id: int | None = None, now: datetime | None = None, dry_run: bool = False) -> list[dict]:
    """One result per user in their send slot with a creator to remind about: status sent / would_send / off (the user
    switched the category off: the creators are marked reminded all the same, so it is not retried every hour)."""
    now = now or _now()
    users = conn.execute(
        """SELECT u.id, u.timezone FROM users u WHERE u.status = 'active' AND (%s::int IS NULL OR u.id = %s)
           AND EXISTS (SELECT 1 FROM training_creators c WHERE c.user_id = u.id AND c.remind_days > 0) ORDER BY u.id""",
        (user_id, user_id)).fetchall()
    out = []
    for u in users:
        try:
            tz = ZoneInfo(u["timezone"] or "Australia/Sydney")
        except Exception:  # noqa: BLE001 - a bad zone name must not stop everyone else
            tz = ZoneInfo("Australia/Sydney")
        today = slot(now, tz)
        if today is None or not flags.enabled(conn, u["id"], P.CARD_IMPORT_FLAG):
            continue
        rows = conn.execute(f"SELECT {_COLS} FROM training_creators WHERE user_id = %s AND remind_days > 0 ORDER BY id",
                            (u["id"],)).fetchall()
        due = sorted((r for r in rows if _to_remind(r, tz, today)), key=lambda r: (anchor_day(r, tz), r["id"]))
        if not due:
            continue
        res = {"user_id": u["id"], "creators": len(due)}
        if dry_run:
            out.append({**res, "status": "would_send"})
            continue
        on = notify_core.settings(conn, u["id"])["categories"].get(notify_core.category_of(P.CREATOR_REMIND_KIND), True)
        with conn.transaction():
            conn.execute("UPDATE training_creators SET last_reminded_at = %s WHERE user_id = %s AND id = ANY(%s)",
                         (now, u["id"], [r["id"] for r in due]))
            if on:
                title, body = message([r["name"] for r in due])
                notify(conn, u["id"], P.CREATOR_REMIND_KIND, title, body, url=P.CREATOR_REMIND_URL,
                       data={"creators": len(due)}, now=now)
        conn.commit()
        out.append({**res, "status": "sent" if on else "off"})
    return out
