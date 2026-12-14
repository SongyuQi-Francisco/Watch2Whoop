"""Training cards (docs/training-cards.md, rollout flag training_cards, migration 1240): reusable sessions built on the exercise library.

Layers: the exercise library (exercise_catalog + each user's custom exercises and restrictions) is the base. A card sits on
top of it: one session in two phases, `warmup` (the warm-up combination) and `main` (the training combination). The weekly
plan sits on top of cards: add_to_plan copies a card into a weekday of the active plan (every week) or onto one date.

- A card is usually read by the user's AI from a creator's post the user trains along with (frames of a video, an image +
  text post, its caption) and saved with save_training_card; the server never opens the post. `creator`, `platform` and
  `source_url` are attribution the user gave; no media and no caption text is stored.
- An item only names an exercise and its prescription. The name is resolved against the library when the card is written
  (a known exercise is stored as its slug, "A + B" becomes a superset, training/combo.py) and again whenever it is read, so
  a restriction the user sets later shows on the card. A name the library does not know is kept as written, `unresolved`,
  with replacement candidates (the same rule as a weekly plan item).
- A card may hold an exercise the user has banned (it records what the creator does), but the plan never does: add_to_plan
  refuses it, or swaps it for a safe alternative when asked to ("禁用动作照常拦截").
- Putting a card into the plan copies its items, marked `phase` and `card_id` (plans.card_marks): the warm-up phase is shown
  first and is not counted as weekly working volume (plans.is_warmup). Editing or deleting the card afterwards does not
  change what is already in the plan; add it again to refresh.
- The creator's explanation of an exercise (docs/training-cards.md section 3b): the cue is the item's `note`; where the
  explanation sits in the user's saved video is two numbers (`clip_start_sec`, `clip_end_sec`; the phone cuts the clip and
  keeps it, the server never holds media), or `media_index` for the picture of an image post. An item of the user's own combo
  that was taken from another card names it (`from_card_id`), so the phone shows that card's clip and the creator's name.
- Self-only: every query filters by user_id; nobody else ever sees another user's cards.
"""
from __future__ import annotations

import json
from datetime import date

import psycopg

from ..i18n import L, use_lang
from . import catalog, combo, params as P, plan_add, plans

_COLS = "id, user_id, title, focus, creator, platform, source_url, source_kind, notes, warmup, main, created_by, created_at, updated_at"
PLAN_NAME_ZH = "训练卡片周计划"   # the weekly plan add_to_plan creates when the user has none yet
PHASE_ZH = {"warmup": "热身", "main": "训练"}
PHASE_EN = {"warmup": "warm-up", "main": "training"}


def phase_name(phase: str) -> str:
    return L(PHASE_ZH[phase], PHASE_EN[phase])


# ---------------------------------------------------------------- validation
def _text(v, zh: str, en: str, limit: int, required: bool = False) -> str | None:
    s = " ".join(str(v or "").split())
    if not s:
        if required:
            raise ValueError(L(f"{zh}不能为空", f"{en} is required"))
        return None
    if len(s) > limit:
        raise ValueError(L(f"{zh}最多 {limit} 个字", f"{en}: at most {limit} characters"))
    return s


def _url(v) -> str | None:
    """The post's address as the user gave it: kept for attribution, never opened by the server."""
    s = str(v or "").strip()
    if not s:
        return None
    if len(s) > P.CARD_MAX_URL or not s.lower().startswith("https://") or any(c.isspace() for c in s):
        raise ValueError(L(f"来源链接要以 https:// 开头、不含空格、最多 {P.CARD_MAX_URL} 个字符",
                           f"The source link must start with https://, contain no spaces and be at most {P.CARD_MAX_URL} characters"))
    return s


def _int(v, lo: int, hi: int, zh: str, en: str) -> int | None:
    if v is None or v == "":
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = None
    if n is None or isinstance(v, bool) or not lo <= n <= hi:
        raise ValueError(L(f"{zh}要在 {lo}–{hi} 之间", f"{en} must be between {lo} and {hi}"))
    return n


def _item(raw, phase: str) -> dict:
    """One prescription as the caller wrote it, validated; the exercise name is resolved later (_resolve_phase)."""
    if not isinstance(raw, dict):
        raise ValueError(L("每个动作要是一个对象（exercise、sets…）", "Each exercise must be an object (exercise, sets, ...)"))
    name = _text(raw.get("exercise") or raw.get("slug") or raw.get("name"), "动作名", "Exercise name", P.CARD_MAX_TEXT, required=True)
    d = P.CARD_DEFAULTS[phase]
    sets = _int(raw.get("sets"), 1, 20, "组数", "Sets") or d["sets"]
    lo = _int(raw.get("rep_low"), 1, 100, "次数", "Reps")
    hi = _int(raw.get("rep_high"), 1, 100, "次数", "Reps")
    lo, hi = (lo if lo is not None else hi), (hi if hi is not None else lo)
    if lo is not None and lo > hi:
        raise ValueError(L("次数下限不能大于上限", "Reps: low must not be above high"))
    rest = _int(raw.get("rest_sec"), 0, 600, "休息秒数", "Rest seconds")
    return {"exercise": name, "sets": sets, "rep_low": lo, "rep_high": hi, "rest_sec": d["rest_sec"] if rest is None else rest,
            "duration_sec": _int(raw.get("duration_sec"), 1, 7200, "时长秒数", "Duration seconds"),
            "note": _text(raw.get("note"), "备注", "Note", P.CARD_MAX_ITEM_NOTE),
            **({"group": str(raw["group"])[:12]} if raw.get("group") else {}), **_explanation(raw)}


def _explanation(raw: dict) -> dict:
    """Where the creator explains this exercise, validated: the clip's seconds in the user's saved video (both ends or
    neither), the picture of an image post, and the card an item of the user's own combo was taken from."""
    out = {}
    start = _int(raw.get("clip_start_sec"), 0, P.CARD_MAX_CLIP_AT_SEC, "讲解片段开始秒数", "Clip start")
    end = _int(raw.get("clip_end_sec"), 0, P.CARD_MAX_CLIP_AT_SEC, "讲解片段结束秒数", "Clip end")
    if (start is None) != (end is None):
        raise ValueError(L("讲解片段的开始和结束秒数要一起给", "A clip needs both its start and its end"))
    if start is not None:
        if not 0 < end - start <= P.CARD_MAX_CLIP_SEC:
            raise ValueError(L(f"讲解片段要在开始之后结束，最长 {P.CARD_MAX_CLIP_SEC} 秒",
                               f"A clip ends after it starts and is at most {P.CARD_MAX_CLIP_SEC} seconds long"))
        out |= {"clip_start_sec": start, "clip_end_sec": end}
    media = _int(raw.get("media_index"), 0, P.CARD_MAX_MEDIA - 1, "图片序号", "Picture index")
    if media is not None:
        out["media_index"] = media
    src = _int(raw.get("from_card_id"), 1, 2 ** 53, "来源卡片", "Source card")
    if src is not None:
        out["from_card_id"] = src
    return out


def _items(values, phase: str) -> list[dict]:
    values = list(values or [])
    if len(values) > P.CARD_MAX_ITEMS[phase]:
        raise ValueError(L(f"{PHASE_ZH[phase]}动作最多 {P.CARD_MAX_ITEMS[phase]} 个",
                           f"At most {P.CARD_MAX_ITEMS[phase]} {PHASE_EN[phase]} exercises"))
    return [_item(v, phase) for v in values]


def _fields(a: dict) -> dict:
    """The card's own fields (everything but the exercises), validated."""
    platform = str(a.get("platform") or "").strip().lower() or None
    if platform is not None and platform not in P.CARD_PLATFORMS:
        raise ValueError(L(f"platform 只能是 {' / '.join(P.CARD_PLATFORMS)}", f"platform must be one of {', '.join(P.CARD_PLATFORMS)}"))
    kind = str(a.get("source_kind") or "").strip().lower() or "manual"
    if kind not in P.CARD_SOURCE_KINDS:
        raise ValueError(L(f"source_kind 只能是 {' / '.join(P.CARD_SOURCE_KINDS)}",
                           f"source_kind must be one of {', '.join(P.CARD_SOURCE_KINDS)}"))
    return {"title": _text(a.get("title"), "卡片名", "Card title", P.CARD_MAX_TITLE, required=True),
            "focus": _text(a.get("focus"), "训练部位", "Focus", P.CARD_MAX_TEXT),
            "creator": _text(a.get("creator"), "博主", "Creator", P.CARD_MAX_TEXT),
            "platform": platform, "source_url": _url(a.get("source_url")), "source_kind": kind,
            "notes": _text(a.get("notes"), "备注", "Notes", P.CARD_MAX_NOTES)}


# ---------------------------------------------------------------- the library underneath
def _resolve_phase(conn: psycopg.Connection, uid: int, items: list[dict], phase: str) -> list[dict]:
    """A phase's items resolved against the exercise library (plans._normalize_item: names, muscles, the user's restriction,
    `unresolved` + `candidates` for a name the library does not know); an "A + B" item becomes a superset of its parts.
    Superset ids are prefixed per phase ("w-ss1" / "m-ss1"), so the two phases never share one in a plan session."""
    raws = combo.expand_day(conn, uid, [{**it, "phase": phase} for it in items], plans._normalize_item)
    tag = phase[0] + "-"
    out = []
    for raw in raws:
        item = plans._normalize_item(conn, uid, {**raw, "phase": phase}, with_meta=True, hints=True)
        if item.get("group") and not str(item["group"]).startswith(tag):
            item["group"] = tag + str(item["group"])
        out.append(item)
    return out


def _stored(item: dict) -> dict:
    """What the card keeps of a resolved item: the exercise (its slug when the library knows it) and the prescription."""
    return {"exercise": item["slug"], "sets": item["sets"], "rep_low": item["rep_low"], "rep_high": item["rep_high"],
            "rest_sec": item["rest_sec"], "duration_sec": item["duration_sec"], "note": item["note"],
            **({"group": item["group"]} if item.get("group") else {}),
            **{k: item[k] for k in plans.CARD_ITEM_MARKS if item.get(k) is not None}}


def _sources(conn: psycopg.Connection, uid: int) -> dict[int, dict]:
    """The user's cards by id, as an item's `from_card_id` credits them: title, creator and platform."""
    return {r["id"]: r for r in conn.execute("SELECT id, title, creator, platform FROM training_cards WHERE user_id = %s", (uid,))}


def _item_view(item: dict, sources: dict[int, dict] | None = None) -> dict:
    name = plans._shown_name(item)
    out = {"exercise": item["slug"], "name": name, "sets_text": plans.format_sets_text(
               item["sets"], item["rep_low"], item["rep_high"], item["duration_sec"], None, item["note"]),
           "sets": item["sets"], "rep_low": item["rep_low"], "rep_high": item["rep_high"], "rest_sec": item["rest_sec"],
           "duration_sec": item["duration_sec"], "note": item["note"], "status": item["status"]}
    if item.get("group"):
        out["group"] = item["group"]
    if item.get("unresolved"):
        out["unresolved"] = True
        out["candidates"] = item.get("candidates") or []
    else:
        out["primary_muscles"] = item.get("primary_muscles") or []
    if item["status"] != "active":
        out["reason"] = item.get("reason")
    out |= {k: item[k] for k in plans.CARD_ITEM_MARKS if item.get(k) is not None}
    src = (sources or {}).get(item.get("from_card_id"))
    if src:   # the combo it was taken from still exists: credit its creator
        out["from"] = {"card_id": src["id"], "title": src["title"], "creator": src["creator"], "platform": src["platform"]}
    return out


def _checks(conn: psycopg.Connection, uid: int, phases: dict[str, list[dict]]) -> dict:
    """What the user should know before the card goes into a plan: banned exercises with safe alternatives, the ones to be
    careful with, the names the library does not know, and the working sets per major muscle group (training phase only)."""
    banned, cautions, unresolved = [], [], []
    for phase, items in phases.items():
        for it in items:
            if it.get("unresolved"):
                unresolved.append({"phase": phase, "name": it["name_zh"], "candidates": it.get("candidates") or []})
            elif it["status"] == "banned":
                alts = catalog.recommend_alternatives(conn, it["slug"], user_id=uid, limit=3)
                banned.append({"phase": phase, "exercise": it["slug"], "name": plans._shown_name(it), "reason": it.get("reason"),
                               "alternatives": [{"exercise": a["slug"], "name": plans._shown_name(a)} for a in alts]})
            elif it["status"] == "caution":
                cautions.append({"phase": phase, "exercise": it["slug"], "name": plans._shown_name(it), "reason": it.get("reason"),
                                 "cues": it.get("cues")})
    vol = plans.volume_summary([{"day_of_week": 1, "exercises": phases["main"]}])
    return {"banned": banned, "cautions": cautions, "unresolved": unresolved,
            "sets_by_group": {g: v["direct_sets"] for g, v in vol.items() if v["direct_sets"]},
            "can_add_to_plan": not banned}


def _platform_name(key: str | None) -> str | None:
    return L(*P.CARD_PLATFORMS[key]) if key in P.CARD_PLATFORMS else None


def _head(row: dict) -> dict:
    return {"id": row.get("id"), "title": row["title"], "focus": row["focus"], "creator": row["creator"],
            "platform": row["platform"], "platform_name": _platform_name(row["platform"]), "source_url": row["source_url"],
            "source_kind": row["source_kind"], "notes": row["notes"]}


def _view(conn: psycopg.Connection, uid: int, row: dict) -> dict:
    """A card with its items resolved now (so today's restrictions show) and the checks."""
    with catalog.lookup_scope():
        catalog.ensure_seeded(conn)
        phases = {ph: _resolve_phase(conn, uid, list(row[ph] or []), ph) for ph in P.CARD_PHASES}
        sources = _sources(conn, uid) if any(it.get("from_card_id") for ph in P.CARD_PHASES for it in phases[ph]) else {}
        return {"card": {**_head(row), **{ph: [_item_view(it, sources) for it in phases[ph]] for ph in P.CARD_PHASES},
                         **({"created_by": row["created_by"]} if row.get("created_by") else {}),
                         **({"updated_at": row["updated_at"].isoformat()} if row.get("updated_at") else {})},
                **_checks(conn, uid, phases)}


def _build(conn: psycopg.Connection, uid: int, a: dict) -> dict:
    """A validated card from tool / API input, not written: the row to store and the same view a saved card gives."""
    fields = _fields(a)
    raw = {ph: _items(a.get(ph), ph) for ph in P.CARD_PHASES}
    if not raw["main"]:
        raise ValueError(L("训练动作至少要一个（只有热身不算一张训练卡片）", "A card needs at least one training exercise (a warm-up alone is not a card)"))
    taken = {it["from_card_id"] for ph in P.CARD_PHASES for it in raw[ph] if it.get("from_card_id")}
    missing = sorted(taken - set(_sources(conn, uid))) if taken else []
    if missing:   # someone else's card and a missing one answer the same way
        raise ValueError(L(f"from_card_id 里没有这张训练卡片：{'、'.join(map(str, missing))}",
                           f"from_card_id: no such training card: {', '.join(map(str, missing))}"))
    with catalog.lookup_scope():
        catalog.ensure_seeded(conn)
        with use_lang("zh"):   # resolved once to store slugs; the names are looked up again in the request's language when read
            phases = {ph: _resolve_phase(conn, uid, raw[ph], ph) for ph in P.CARD_PHASES}
    return {**fields, **{ph: [_stored(it) for it in phases[ph]] for ph in P.CARD_PHASES}}


def _key(title: str | None, creator: str | None) -> tuple[str, str]:
    return catalog.norm(title or ""), catalog.norm(creator or "")


def _same_named(conn: psycopg.Connection, uid: int, title: str, creator: str | None, but: int | None = None) -> dict | None:
    rows = conn.execute("SELECT id, title, creator FROM training_cards WHERE user_id = %s ORDER BY id", (uid,)).fetchall()
    return next((r for r in rows if r["id"] != but and _key(r["title"], r["creator"]) == _key(title, creator)), None)


def _row(conn: psycopg.Connection, uid: int, card_id) -> dict:
    row = None
    if isinstance(card_id, int) or str(card_id).isdigit():
        row = conn.execute(f"SELECT {_COLS} FROM training_cards WHERE id = %s AND user_id = %s", (int(card_id), uid)).fetchone()
    if row is None:
        raise LookupError(L("没有这张训练卡片", "No such training card"))
    return row


# ---------------------------------------------------------------- read
def propose(conn: psycopg.Connection, uid: int, a: dict) -> dict:
    """The card as it would be saved, checked against the library and the user's restrictions. Writes nothing."""
    built = _build(conn, uid, a)
    out = _view(conn, uid, {**built, "id": None})
    twin = _same_named(conn, uid, built["title"], built["creator"], but=int(a["card_id"]) if a.get("card_id") else None)
    return {**out, "saved": False, "ask_user_first": P.CARD_QUESTIONS,
            **({"same_name_card_id": twin["id"]} if twin else {})}


def get(conn: psycopg.Connection, uid: int, card_id) -> dict:
    row = _row(conn, uid, card_id)
    return {**_view(conn, uid, row), "in_plan": in_plan(conn, uid).get(row["id"], [])}


def in_plan(conn: psycopg.Connection, uid: int) -> dict[int, list[dict]]:
    """Card id -> the weekdays of the active weekly plan that hold it (one-date placements are not listed)."""
    plan_row = plans._active_plan_row(conn, uid)
    out: dict[int, list[dict]] = {}
    for d in (plan_row or {}).get("days") or []:
        for cid in {e.get("card_id") for e in d.get("exercises") or [] if isinstance(e, dict) and e.get("card_id")}:
            dow = int(d["day_of_week"])
            out.setdefault(int(cid), []).append({"day_of_week": dow, "weekday": L(plans.WEEKDAY_ZH[dow], plans.WEEKDAY_EN[dow]),
                                                 "session_name": d.get("name")})
    return out


def list_cards(conn: psycopg.Connection, uid: int, creator: str | None = None, q: str | None = None) -> list[dict]:
    """The user's cards, newest first: one short row each (exercise names, not the prescriptions)."""
    rows = conn.execute(f"SELECT {_COLS} FROM training_cards WHERE user_id = %s ORDER BY updated_at DESC, id DESC", (uid,)).fetchall()
    placed = in_plan(conn, uid) if rows else {}
    by_id = {r["id"]: r for r in rows}
    want_creator, want = catalog.norm(creator or ""), catalog.norm(q or "")
    out = []
    with catalog.lookup_scope():
        catalog.ensure_seeded(conn)
        for r in rows:
            if want_creator and want_creator not in catalog.norm(r["creator"] or ""):
                continue
            items = {ph: _resolve_phase(conn, uid, list(r[ph] or []), ph) for ph in P.CARD_PHASES}
            names = {ph: [plans._shown_name(it) for it in items[ph]] for ph in P.CARD_PHASES}
            hay = catalog.norm(" ".join([r["title"], r["focus"] or "", r["creator"] or "", *names["warmup"], *names["main"]]))
            if want and want not in hay:
                continue
            credits = []   # the creators whose combos the items were taken from, in order (the user's own combo)
            for it in [*items["warmup"], *items["main"]]:
                src = by_id.get(it.get("from_card_id"))
                if src and src["creator"] and src["creator"] not in credits:
                    credits.append(src["creator"])
            out.append({"id": r["id"], "title": r["title"], "focus": r["focus"], "creator": r["creator"], "platform": r["platform"],
                        "platform_name": _platform_name(r["platform"]), "source_kind": r["source_kind"],
                        "warmup_count": len(names["warmup"]), "main_count": len(names["main"]),
                        "main_names": names["main"][:P.CARD_LIST_NAMES], "groups": _groups(items["main"]),
                        **({"from_creators": credits} if credits else {}),
                        "updated_at": r["updated_at"].isoformat(), "in_plan": placed.get(r["id"], [])})
    return out


def _groups(main: list[dict]) -> list[str]:
    """The major muscle groups the training phase works, most working sets first (the body-part filter of a creator's combos)."""
    vol = plans.volume_summary([{"day_of_week": 1, "exercises": main}])
    return [g for g, v in sorted(vol.items(), key=lambda kv: -kv[1]["direct_sets"]) if v["direct_sets"]]


# ---------------------------------------------------------------- write
def save(conn: psycopg.Connection, uid: int, a: dict, created_by: str = "ai") -> dict:
    """Create a card, or with `card_id` replace one of the user's own. A second card with the same title and creator is refused
    (saving the same post twice is an update, not a copy)."""
    built = _build(conn, uid, a)
    card_id = a.get("card_id")
    if card_id:
        _row(conn, uid, card_id)
    twin = _same_named(conn, uid, built["title"], built["creator"], but=int(card_id) if card_id else None)
    if twin:
        raise ValueError(L(f"已经有一张同名的训练卡片「{twin['title']}」（id {twin['id']}）；要改它就带上 card_id，要另存就换个名字",
                           f"A card named “{twin['title']}” already exists (id {twin['id']}); pass its card_id to change it, or use another title"))
    vals = (built["title"], built["focus"], built["creator"], built["platform"], built["source_url"], built["source_kind"], built["notes"],
            json.dumps(built["warmup"], ensure_ascii=False), json.dumps(built["main"], ensure_ascii=False))
    if card_id:
        row = conn.execute(
            f"""UPDATE training_cards SET title = %s, focus = %s, creator = %s, platform = %s, source_url = %s, source_kind = %s,
                notes = %s, warmup = %s::jsonb, main = %s::jsonb, updated_at = now() WHERE id = %s AND user_id = %s RETURNING {_COLS}""",
            (*vals, int(card_id), uid)).fetchone()
    else:
        n = conn.execute("SELECT count(*) AS n FROM training_cards WHERE user_id = %s", (uid,)).fetchone()["n"]
        if n >= P.CARD_MAX_PER_USER:
            raise ValueError(L(f"训练卡片最多 {P.CARD_MAX_PER_USER} 张，先删掉不用的", f"At most {P.CARD_MAX_PER_USER} training cards; delete some first"))
        row = conn.execute(
            f"""INSERT INTO training_cards (user_id, title, focus, creator, platform, source_url, source_kind, notes, warmup, main, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s) RETURNING {_COLS}""",
            (uid, *vals, created_by)).fetchone()
    return {**_view(conn, uid, row), "saved": True, "updated": bool(card_id)}


def delete(conn: psycopg.Connection, uid: int, card_id) -> dict:
    row = _row(conn, uid, card_id)
    still = in_plan(conn, uid).get(row["id"], [])
    conn.execute("DELETE FROM training_cards WHERE id = %s AND user_id = %s", (row["id"], uid))
    from . import card_plans   # a creator's plan no longer lists the deleted combo (card_plans imports this module)
    card_plans.forget_card(conn, uid, row["id"])
    return {"deleted": {"id": row["id"], "title": row["title"]},
            **({"still_in_plan": still,
                "note": L("周计划里已经排进去的这次训练不受影响；要拿掉用 remove_card_from_plan。",
                          "The session already in the weekly plan stays; remove it from the plan separately.")} if still else {})}


# ---------------------------------------------------------------- into the weekly plan
def _plan_items(conn: psycopg.Connection, uid: int, row: dict, auto_swap_banned: bool) -> tuple[list[dict], list[dict], list[dict]]:
    """The card's items as plan prescriptions (warm-up first, marked phase / card_id), the automatic swaps and the unresolved
    names. A banned exercise stops it (PermissionError) unless it can be swapped for a safe alternative and the caller asked."""
    items, swapped, unresolved, blocked = [], [], [], []
    for ph in P.CARD_PHASES:
        for it in _resolve_phase(conn, uid, list(row[ph] or []), ph):
            if it.get("unresolved"):
                unresolved.append({"phase": ph, "name": it["name_zh"], "candidates": it.get("candidates") or []})
            elif it["status"] == "banned":
                alts = catalog.recommend_alternatives(conn, it["slug"], user_id=uid, limit=3)
                if auto_swap_banned and alts:
                    swapped.append({"phase": ph, "from": plans._shown_name(it), "to": plans._shown_name(alts[0]), "reason": it.get("reason")})
                    it = {**it, "slug": alts[0]["slug"]}
                else:
                    blocked.append((it, alts))
                    continue
            items.append({"slug": it["slug"], "sets": it["sets"], "rep_low": it["rep_low"], "rep_high": it["rep_high"],
                          "rest_sec": it["rest_sec"], "duration_sec": it["duration_sec"], "weight_kg": None, "note": it["note"],
                          **({"group": it["group"]} if it.get("group") else {}), "phase": ph, "card_id": row["id"],
                          **({"from_card_id": it["from_card_id"]} if it.get("from_card_id") else {})})
    if blocked:
        zh = "；".join(f"「{it['name_zh']}」" + (f"（{it['reason']}）" if it.get("reason") else "")
                       + "，可换：" + ("、".join(a["name_zh"] for a in alts) or "无") for it, alts in blocked)
        en = "; ".join(f"“{it.get('name_en') or it['name_zh']}”" + (f" ({it['reason']})" if it.get("reason") else "")
                       + ", alternatives: " + (", ".join(a.get("name_en") or a["name_zh"] for a in alts) or "none") for it, alts in blocked)
        raise PermissionError(L(f"这张卡片里有禁用动作，不能排进训练计划：{zh}。先改卡片，或传 auto_swap_banned=true 自动换成安全动作。",
                                f"This card has banned exercises and can't go into the plan: {en}. Change the card, or switch on automatic safe swaps."))
    return items, swapped, unresolved


def _is_card_session(d: dict, card_id: int) -> bool:
    return any(isinstance(e, dict) and e.get("card_id") == card_id for e in d.get("exercises") or [])


def _write_days(conn: psycopg.Connection, uid: int, plan_row: dict, days: list[dict], sync_sparky: bool, client) -> dict:
    days.sort(key=lambda d: int(d["day_of_week"]))   # stable: several sessions of one weekday keep their order
    n_days = len({int(d["day_of_week"]) for d in days})
    conn.execute("UPDATE training_plans SET days = %s::jsonb, days_per_week = %s, updated_at = now() WHERE id = %s AND user_id = %s",
                 (json.dumps(days, ensure_ascii=False), n_days, plan_row["id"], uid))
    plan_row["days"], plan_row["days_per_week"] = days, n_days
    if not sync_sparky:
        return {"synced": False, "reason": "未请求同步"}
    return plans._sync_plan_to_sparky(conn, uid, plan_row, client=client)


def add_to_plan(conn: psycopg.Connection, uid: int, card_id, day_of_week: int | None = None, day: date | None = None,
                mode: str = "replace", auto_swap_banned: bool = False, sync_sparky: bool = True, client=None) -> dict:
    """Put a card into the plan: `day_of_week` = that weekday of the active weekly plan, every week (mode replace: instead of
    what that weekday holds; add: next to it), creating a weekly plan from the card when there is none; `day` = one date only,
    next to what is planned that day (stored with the day's added exercises, shown as a session of its own)."""
    if (day_of_week is None) == (day is None):
        raise ValueError(L("day_of_week（每周固定这天）和 date（只排这一天）要给一个，且只给一个",
                           "Give either day_of_week (that weekday every week) or date (one day only), not both"))
    if mode not in ("replace", "add"):
        raise ValueError(L("mode 只能是 replace 或 add", "mode must be replace or add"))
    row = _row(conn, uid, card_id)
    with catalog.lookup_scope():
        catalog.ensure_seeded(conn)
        items, swapped, unresolved = _plan_items(conn, uid, row, auto_swap_banned)
        base = {"added": True, "card": {"id": row["id"], "title": row["title"]}, "auto_swapped": swapped, "unresolved": unresolved}
        if day is not None:
            return {**base, **_add_to_day(conn, uid, row, items, day)}
        dow = int(day_of_week)
        if not 1 <= dow <= 7:
            raise ValueError(L(f"day_of_week 必须在 1（周一）到 7（周日）之间，收到 {dow}", f"day_of_week must be between 1 (Mon) and 7 (Sun), got {dow}"))
        where = {"scope": "weekly", "day_of_week": dow, "weekday": L(plans.WEEKDAY_ZH[dow], plans.WEEKDAY_EN[dow]), "session_name": row["title"]}
        plan_row = plans._active_plan_row(conn, uid)
        if plan_row is None:   # no weekly plan yet: the card starts one (save_plan checks, stores and mirrors it like any custom plan)
            saved = plans.save_plan(conn, uid, split_type="custom", name=PLAN_NAME_ZH, sync_sparky=sync_sparky, client=client,
                                    days=[{"day_of_week": dow, "name": row["title"], "exercises": items}])
            return {**base, **where, "created_plan": True, "plan_id": saved["saved"]["id"], "replaced": [],
                    "volume_by_group": saved["volume_by_group"], "sparky_sync": saved["sparky_sync"]}
        days = plan_row.get("days") or []
        gone = [d for d in days if int(d["day_of_week"]) == dow and (mode == "replace" or _is_card_session(d, row["id"]))]
        days = [d for d in days if not any(d is g for g in gone)]
        with use_lang("zh"):   # the stored plan keeps the Chinese catalog text, like save_plan
            stored = [plans._normalize_item(conn, uid, it, with_meta=True) for it in items]
        days.append({"day_of_week": dow, "name": row["title"], "exercises": stored})
        sync = _write_days(conn, uid, plan_row, days, sync_sparky, client)
        return {**base, **where, "created_plan": False, "plan_id": plan_row["id"], "replaced": [d.get("name") for d in gone],
                "volume_by_group": plans.volume_summary(days), "sparky_sync": sync}


def _add_to_day(conn: psycopg.Connection, uid: int, row: dict, items: list[dict], day: date) -> dict:
    plan_add.check_day(conn, uid, day)
    if plans._active_plan_row(conn, uid) is None:
        raise ValueError(L("当前没有生效的周训练计划：先用 day_of_week 把卡片排进每周某天（会自动建一个周计划）",
                           "There is no active weekly plan yet: put the card on a weekday first (that creates a weekly plan)"))
    cur = [e for e in plan_add.extras_for(conn, uid, day, day).get(day, []) if e.get("card_id") != row["id"]]
    new = [{**it, "card_title": row["title"]} for it in items]
    conn.execute(
        """INSERT INTO training_day_extras (user_id, date, exercises) VALUES (%s, %s, %s::jsonb)
           ON CONFLICT (user_id, date) DO UPDATE SET exercises = EXCLUDED.exercises, updated_at = now()""",
        (uid, day, json.dumps([*cur, *new], ensure_ascii=False)))
    week = plans.get_week_plan(conn, uid, uid, day, detail=False)
    also = [p["name"] for d in week["days"] if d["date"] == day for p in d["planned"] if p.get("card_id") != row["id"]]
    dow = day.isoweekday()
    return {"scope": "day", "date": day.isoformat(), "weekday": L(plans.WEEKDAY_ZH[dow], plans.WEEKDAY_EN[dow]),
            "session_name": row["title"], "also_planned": also}


def remove_from_plan(conn: psycopg.Connection, uid: int, card_id, day_of_week: int | None = None, day: date | None = None,
                     sync_sparky: bool = True, client=None) -> dict:
    """Take a card's session out of the plan again: from one date (`day`), from one weekday of the weekly plan (`day_of_week`),
    or from every weekday that holds it (neither given). The card itself stays in the library. Works for a deleted card's id too."""
    if day_of_week is not None and day is not None:
        raise ValueError(L("day_of_week 和 date 只给一个", "Give day_of_week or date, not both"))
    if not (isinstance(card_id, int) or str(card_id).isdigit()):
        raise LookupError(L("没有这张训练卡片", "No such training card"))
    cid = int(card_id)
    if day is not None:
        cur = plan_add.extras_for(conn, uid, day, day).get(day, [])
        keep = [e for e in cur if e.get("card_id") != cid]
        if len(keep) == len(cur):
            raise ValueError(L(f"{day} 没有排这张卡片", f"This card is not on {day}"))
        conn.execute("UPDATE training_day_extras SET exercises = %s::jsonb, updated_at = now() WHERE user_id = %s AND date = %s",
                     (json.dumps(keep, ensure_ascii=False), uid, day))
        return {"removed": True, "scope": "day", "date": day.isoformat(), "card_id": cid}
    plan_row = plans._active_plan_row(conn, uid)
    days = (plan_row or {}).get("days") or []
    gone = [d for d in days if _is_card_session(d, cid) and (day_of_week is None or int(d["day_of_week"]) == int(day_of_week))]
    if not gone:
        raise ValueError(L("周计划里没有排这张卡片", "This card is not in the weekly plan"))
    keep = [d for d in days if not any(d is g for g in gone)]
    if not keep:
        raise ValueError(L("这是周计划里唯一的训练，拿掉后计划就空了：先排进别的训练，或者换一个周计划",
                           "This is the only session in the weekly plan; add another session or switch plans first"))
    sync = _write_days(conn, uid, plan_row, keep, sync_sparky, client)
    return {"removed": True, "scope": "weekly", "card_id": cid,
            "sessions": [{"day_of_week": int(d["day_of_week"]),
                          "weekday": L(plans.WEEKDAY_ZH[int(d["day_of_week"])], plans.WEEKDAY_EN[int(d["day_of_week"])]),
                          "session_name": d.get("name")} for d in gone],
            "volume_by_group": plans.volume_summary(keep), "sparky_sync": sync}
