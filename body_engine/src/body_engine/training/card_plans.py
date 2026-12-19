"""A creator's training plan and the follow-along page (docs/training-cards.md sections 4, 5 and 8; rollout flag
training_cards; migration 1245).

A training card (training/cards.py) is one session; on screen it is a "combo". People follow a creator's whole week, not one
session, so on top of the cards sits the creator's **plan**: which combos, in which order, on how many days a week.

- A plan only lists the user's own cards (`days` = ordered {card_id, day_of_week?}); it holds no exercises of its own, so a
  combo that is changed later is what the next follow uses. Deleting a combo takes it out of the plans (forget_card); a plan
  left without a combo is deleted.
- follow() writes a new weekly plan (plans.save_plan, like any custom plan: banned exercises are refused or swapped, the start
  week is worked out, the mirror is synced) with each combo on its weekday, the other weekdays resting, and remembers which
  weekly plan that is. The plan reads as `following` only while that weekly plan is still the active one, so starting any
  other weekly plan ends it without a second place to update.
- overview() is the follow-along page: the creators (the distinct `creator` of the user's cards, with their combos and
  plans) and the user's own combos (cards without a creator). A creator is not a table here.
- Self-only, like the cards: every query filters by user_id.
"""
from __future__ import annotations

import json

import psycopg

from ..i18n import L
from . import cards, catalog, params as P, plans

_COLS = "id, user_id, creator, platform, name, notes, days, followed_plan_id, followed_at, created_by, created_at, updated_at"


# ---------------------------------------------------------------- validation
def _days(values, own: dict[int, dict]) -> list[dict]:
    """The plan's training days as given, validated: each one of the user's cards, at most one per weekday."""
    values = list(values or [])
    if not 1 <= len(values) <= P.CARD_PLAN_MAX_DAYS:
        raise ValueError(L(f"一套训练计划要有 1 到 {P.CARD_PLAN_MAX_DAYS} 个训练日", f"A plan has 1 to {P.CARD_PLAN_MAX_DAYS} training days"))
    out, used = [], set()
    for v in values:
        v = {"card_id": v} if isinstance(v, int) and not isinstance(v, bool) else v
        if not isinstance(v, dict):
            raise ValueError(L("每个训练日要是一个对象（card_id、day_of_week）", "Each training day must be an object (card_id, day_of_week)"))
        cid = cards._int(v.get("card_id"), 1, 2 ** 53, "card_id", "card_id")
        if cid is None or cid not in own:   # someone else's card and a missing one answer the same way
            raise ValueError(L(f"没有这张训练卡片：{v.get('card_id')}", f"No such training card: {v.get('card_id')}"))
        dow = cards._int(v.get("day_of_week"), 1, 7, "day_of_week", "day_of_week")
        if dow is not None and dow in used:
            raise ValueError(L(f"{plans.WEEKDAY_ZH[dow]}排了两个训练日，一天只能一个", f"Two training days on {plans.WEEKDAY_EN[dow]}; one per day"))
        used.add(dow)
        out.append({"card_id": cid, **({"day_of_week": dow} if dow is not None else {})})
    return out


def weekdays(days: list[dict], chosen: list[int] | None = None) -> list[int]:
    """The weekday of each training day, in the plan's order: `chosen` (the user's pick for this follow) when given, else what
    the plan remembers, else the default spread of a week of that many days (P.CARD_PLAN_WEEKDAYS); never one weekday twice."""
    if chosen is not None:
        chosen = [cards._int(d, 1, 7, "weekdays", "weekdays") for d in chosen]
        if len(chosen) != len(days) or None in chosen or len(set(chosen)) != len(chosen):
            raise ValueError(L(f"weekdays 要给 {len(days)} 个互不相同的星期几（1=周一…7=周日）",
                               f"weekdays must be {len(days)} different weekdays (1 = Mon ... 7 = Sun)"))
        return chosen
    out = [d.get("day_of_week") for d in days]
    free = [d for d in [*P.CARD_PLAN_WEEKDAYS[len(days)], *range(1, 8)] if d not in out]
    for i, d in enumerate(out):
        if d is None:
            out[i] = free.pop(0)
            free = [f for f in free if f != out[i]]
    return out


def _row(conn: psycopg.Connection, uid: int, plan_id) -> dict:
    row = None
    if isinstance(plan_id, int) and not isinstance(plan_id, bool) or str(plan_id).isdigit():
        row = conn.execute(f"SELECT {_COLS} FROM training_card_plans WHERE id = %s AND user_id = %s", (int(plan_id), uid)).fetchone()
    if row is None:
        raise LookupError(L("没有这套训练计划", "No such plan"))
    return row


def _key(name: str | None, creator: str | None) -> tuple[str, str]:
    return catalog.norm(name or ""), catalog.norm(creator or "")


# ---------------------------------------------------------------- read
def _view(row: dict, own: dict[int, dict], active_id: int | None) -> dict:
    days = [d for d in row["days"] or [] if d.get("card_id") in own]
    on = weekdays(days) if days else []
    return {"id": row["id"], "name": row["name"], "creator": row["creator"], "platform": row["platform"],
            "platform_name": cards._platform_name(row["platform"]), "notes": row["notes"], "per_week": len(days),
            "days": [{"card_id": d["card_id"], "title": own[d["card_id"]]["title"], "day_of_week": dow,
                      "weekday": L(plans.WEEKDAY_ZH[dow], plans.WEEKDAY_EN[dow])} for d, dow in zip(days, on)],
            "following": bool(row["followed_plan_id"]) and row["followed_plan_id"] == active_id,
            **({"followed_at": row["followed_at"].isoformat()} if row["followed_at"] else {}),
            "updated_at": row["updated_at"].isoformat()}


def _active_id(conn: psycopg.Connection, uid: int) -> int | None:
    row = conn.execute("SELECT id FROM training_plans WHERE user_id = %s AND active = TRUE ORDER BY updated_at DESC, id DESC LIMIT 1",
                       (uid,)).fetchone()
    return row["id"] if row else None


def list_plans(conn: psycopg.Connection, uid: int, creator: str | None = None) -> list[dict]:
    """The user's creator plans, newest first; `creator` filters by a part of the name."""
    rows = conn.execute(f"SELECT {_COLS} FROM training_card_plans WHERE user_id = %s ORDER BY updated_at DESC, id DESC", (uid,)).fetchall()
    own, active, want = cards._sources(conn, uid), _active_id(conn, uid), catalog.norm(creator or "")
    return [_view(r, own, active) for r in rows if not want or want in catalog.norm(r["creator"])]


def get(conn: psycopg.Connection, uid: int, plan_id) -> dict:
    return _view(_row(conn, uid, plan_id), cards._sources(conn, uid), _active_id(conn, uid))


def overview(conn: psycopg.Connection, uid: int) -> dict:
    """The follow-along page: `creators` (each with its combos, its plans, the body parts its combos train, how many days a
    week its followed or first plan has, and whether the weekly plan follows it), followed first then most recently changed;
    `mine` (the user's own combos: cards without a creator)."""
    rows = cards.list_cards(conn, uid)
    creators: dict[str, dict] = {}

    def entry(name: str, platform: str | None) -> dict:
        c = creators.setdefault(catalog.norm(name), {"key": catalog.norm(name), "creator": name, "platform": None, "platform_name": None,
                                                     "cards": [], "plans": []})
        if c["platform"] is None and platform:
            c["platform"], c["platform_name"] = platform, cards._platform_name(platform)
        return c

    mine = []
    for r in rows:
        (entry(r["creator"], r["platform"])["cards"] if r["creator"] else mine).append(r)
    for p in list_plans(conn, uid):
        entry(p["creator"], p["platform"])["plans"].append(p)
    out = []
    for c in creators.values():
        tally: dict[str, int] = {}
        for r in c["cards"]:
            for g in r["groups"]:
                tally[g] = tally.get(g, 0) + 1
        lead = next((p for p in c["plans"] if p["following"]), c["plans"][0] if c["plans"] else None)
        out.append({**c, "card_count": len(c["cards"]), "groups": sorted(tally, key=lambda g: -tally[g]),
                    "per_week": lead["per_week"] if lead else None, "following": bool(lead and lead["following"])})
    out.sort(key=lambda c: not c["following"])   # stable: list_cards is newest first, so creators keep that order
    return {"creators": out, "mine": mine,
            "platforms": [{"key": k, "name": L(*v)} for k, v in P.CARD_PLATFORMS.items()]}


# ---------------------------------------------------------------- write
def save(conn: psycopg.Connection, uid: int, a: dict, created_by: str = "ai") -> dict:
    """Create a creator's plan, or with `plan_id` replace one of the user's own. A second plan with the same name and creator
    is refused (reading the same post twice is an update)."""
    own = cards._sources(conn, uid)
    name = cards._text(a.get("name"), "计划名", "Plan name", P.CARD_MAX_TITLE, required=True)
    creator = cards._text(a.get("creator"), "博主", "Creator", P.CARD_MAX_TEXT, required=True)
    platform = str(a.get("platform") or "").strip().lower() or None
    if platform is not None and platform not in P.CARD_PLATFORMS:
        raise ValueError(L(f"platform 只能是 {' / '.join(P.CARD_PLATFORMS)}", f"platform must be one of {', '.join(P.CARD_PLATFORMS)}"))
    notes = cards._text(a.get("notes"), "备注", "Notes", P.CARD_MAX_NOTES)
    days = _days(a.get("days"), own)
    plan_id = a.get("plan_id")
    if plan_id:
        _row(conn, uid, plan_id)
    rows = conn.execute("SELECT id, name, creator FROM training_card_plans WHERE user_id = %s ORDER BY id", (uid,)).fetchall()
    twin = next((r for r in rows if r["id"] != (int(plan_id) if plan_id else None) and _key(r["name"], r["creator"]) == _key(name, creator)), None)
    if twin:
        raise ValueError(L(f"这位博主已经有一套同名的训练计划「{twin['name']}」（id {twin['id']}）；要改它就带上 plan_id，要另存就换个名字",
                           f"This creator already has a plan named “{twin['name']}” (id {twin['id']}); pass its plan_id to change it, or use another name"))
    vals = (creator, platform, name, notes, json.dumps(days, ensure_ascii=False))
    if plan_id:
        row = conn.execute(f"""UPDATE training_card_plans SET creator = %s, platform = %s, name = %s, notes = %s, days = %s::jsonb,
                               updated_at = now() WHERE id = %s AND user_id = %s RETURNING {_COLS}""", (*vals, int(plan_id), uid)).fetchone()
    else:
        if len(rows) >= P.CARD_PLAN_MAX_PER_USER:
            raise ValueError(L(f"训练计划最多 {P.CARD_PLAN_MAX_PER_USER} 套，先删掉不用的", f"At most {P.CARD_PLAN_MAX_PER_USER} plans; delete some first"))
        row = conn.execute(f"""INSERT INTO training_card_plans (user_id, creator, platform, name, notes, days, created_by)
                               VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s) RETURNING {_COLS}""", (uid, *vals, created_by)).fetchone()
    return {"plan": _view(row, own, _active_id(conn, uid)), "saved": True, "updated": bool(plan_id)}


def delete(conn: psycopg.Connection, uid: int, plan_id) -> dict:
    row = _row(conn, uid, plan_id)
    conn.execute("DELETE FROM training_card_plans WHERE id = %s AND user_id = %s", (row["id"], uid))
    return {"deleted": {"id": row["id"], "name": row["name"]},
            "note": L("周计划里已经排好的训练不受影响。", "What is already in the weekly plan stays.")}


def forget_card(conn: psycopg.Connection, uid: int, card_id: int) -> None:
    """A deleted combo leaves the plans that listed it; a plan left without a combo goes too."""
    for r in conn.execute("SELECT id, days FROM training_card_plans WHERE user_id = %s", (uid,)).fetchall():
        keep = [d for d in r["days"] or [] if d.get("card_id") != card_id]
        if len(keep) == len(r["days"] or []):
            continue
        if keep:
            conn.execute("UPDATE training_card_plans SET days = %s::jsonb, updated_at = now() WHERE id = %s AND user_id = %s",
                         (json.dumps(keep, ensure_ascii=False), r["id"], uid))
        else:
            conn.execute("DELETE FROM training_card_plans WHERE id = %s AND user_id = %s", (r["id"], uid))


def follow(conn: psycopg.Connection, uid: int, plan_id, on: list[int] | None = None, auto_swap_banned: bool = False,
           sync_sparky: bool = True, client=None) -> dict:
    """Follow a creator's plan: a new weekly plan with each of its combos on its weekday (`on`: the user's weekdays for this
    follow, in the plan's order; else what the plan remembers or the default spread) and the other weekdays resting. A banned
    exercise in any of the combos stops it before anything is written, unless `auto_swap_banned` swaps it for a safe one."""
    row = _row(conn, uid, plan_id)
    own = cards._sources(conn, uid)
    days = [d for d in row["days"] or [] if d.get("card_id") in own]
    if not days:
        raise ValueError(L("这套计划里的训练组合都不在了，先重新整理这套计划", "None of this plan's combos exist any more; rebuild the plan first"))
    on = weekdays(days, on)
    sessions, swapped, unresolved = [], [], []
    with catalog.lookup_scope():
        catalog.ensure_seeded(conn)
        for d, dow in zip(days, on):
            card = cards._row(conn, uid, d["card_id"])
            items, sw, un = cards._plan_items(conn, uid, card, auto_swap_banned)   # PermissionError names the banned exercises
            sessions.append({"day_of_week": dow, "name": card["title"], "exercises": items})
            swapped += [{**x, "card": card["title"]} for x in sw]
            unresolved += [{**x, "card": card["title"]} for x in un]
    sessions.sort(key=lambda s: s["day_of_week"])
    saved = plans.save_plan(conn, uid, split_type="custom", name=f"{row['creator']} · {row['name']}"[:P.CARD_MAX_TITLE],
                            days=sessions, sync_sparky=sync_sparky, client=client)
    kept = [{"card_id": d["card_id"], "day_of_week": dow} for d, dow in zip(days, on)]
    conn.execute("UPDATE training_card_plans SET followed_plan_id = NULL WHERE user_id = %s AND id <> %s", (uid, row["id"]))
    row = conn.execute(f"""UPDATE training_card_plans SET days = %s::jsonb, followed_plan_id = %s, followed_at = now(), updated_at = now()
                           WHERE id = %s AND user_id = %s RETURNING {_COLS}""",
                       (json.dumps(kept, ensure_ascii=False), saved["saved"]["id"], row["id"], uid)).fetchone()
    return {"followed": True, "plan": _view(row, own, saved["saved"]["id"]), "weekly_plan_id": saved["saved"]["id"],
            "rest_days": [L(plans.WEEKDAY_ZH[d], plans.WEEKDAY_EN[d]) for d in range(1, 8) if d not in on],
            "auto_swapped": swapped, "unresolved": unresolved, "volume_by_group": saved["volume_by_group"],
            "first_week": saved["first_week"], "sparky_sync": saved["sparky_sync"]}
