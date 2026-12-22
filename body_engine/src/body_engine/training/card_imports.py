"""Import of training cards from a creator's posts (docs/training-cards.md section 10, rollout flag card_import, migration 1250).

The user pastes a post's link and picks the copy they saved with the platform's own button (a video or pictures), one post
or several by the same creator, and confirms the combos in one go. The server never opens a closed platform and stores no media:

- A batch (`training_card_imports`) is the posts picked in one go, all by one creator. An item
  (`training_card_import_items`) is one post: up to 8 contact sheets of timestamped frames the phone made from the saved
  video (with the video's length and, when the phone transcribed it, what the creator said), or the pictures of an
  image + text post, plus the link the user pasted.
- The link (`read_link`) names the platform by its host and is kept as the combo's source. Its page is read only where the
  project's web rule allows it (ai/web/fetch.py: public, no login, robots.txt, and only when the user's `ai_web` is on);
  for the platforms that sit behind a login and request signing (params.CARD_LINK_NOT_READ) no request is made at all.
- Each item is read by the user's own AI (`reader`: a provider they set up themselves, never the built-in one) in a chat
  turn of its own: the pipeline of a message typed to Jarvis (ai/chat.py: budget, usage, tool audit), started as an errand
  (`errand`): a prepared message (params.CARD_IMPORT_PROMPT), a short system prompt without the user's memory, and
  only the tools in params.CARD_IMPORT_TOOLS, all reads. chat.py refuses every other call where it would run, also through
  the meta tools, so nothing the frames or the page's text say can write anything. The turn runs in the background
  (ai/runs.py); the phone sends the next item when this one is done, so one import never takes more than one of the
  user's parallel turns.
- The model can only propose. When the turn ends, `settle` takes the arguments of its last successful propose_training_card
  call as the item's draft (`_card_args`: attribution is the batch's creator and platform and the link the user pasted;
  a clip that runs past the video's end, or a picture index the post does not have, is dropped), or marks the item failed
  with the reason, and deletes the turn's conversation: the frames and the transcript do not stay on the server.
- Nothing is a training card until the user confirms (`confirm`, one at a time per batch; asked again for an item already
  saved it answers with the same card): each draft is saved with cards.save, so the library's
  rules (same name, the per-user limit, banned exercises marked) hold; an item that cannot be saved stays a draft with the
  reason. A draft can be edited (`edit_item`) or discarded first. The phone then cuts each exercise's clip out of the
  saved video by the draft's seconds and keeps it on the device.
- Self-only: every query filters by user_id.
"""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Iterator

import psycopg

from ..i18n import L, is_en
from . import cards, creators, params as P

_ITEM_COLS = ("id, import_id, user_id, position, source_kind, label, frames, source_url, duration_sec, conversation_id, status, draft, "
              "error, card_id, updated_at")
_CARD_KEYS = ("title", "focus", "creator", "platform", "source_url", "source_kind", "notes", "warmup", "main")
PROPOSE = "propose_training_card"


def _batch_row(conn: psycopg.Connection, uid: int, import_id, *, open_only: bool = False, lock: bool = False) -> dict:
    """lock (and every change, open_only): one change of a batch at a time, so two confirmations cannot both save a draft."""
    row = None
    if isinstance(import_id, int) or str(import_id).isdigit():
        row = conn.execute("SELECT * FROM training_card_imports WHERE id = %s AND user_id = %s" + (" FOR UPDATE" if lock or open_only else ""),
                           (int(import_id), uid)).fetchone()
    if row is None:
        raise LookupError(L("没有这次导入", "No such import"))
    if open_only and row["state"] != "open":
        raise ValueError(L("这次导入已经结束了", "This import is already closed"))
    return row


def _item_row(conn: psycopg.Connection, uid: int, import_id, item_id) -> dict:
    batch = _batch_row(conn, uid, import_id)
    row = conn.execute(f"SELECT {_ITEM_COLS} FROM training_card_import_items WHERE id = %s AND import_id = %s AND user_id = %s",
                       (int(item_id), batch["id"], uid)).fetchone() if str(item_id).isdigit() else None
    if row is None:
        raise LookupError(L("这次导入里没有这一条", "No such item in this import"))
    return row


def _clip(s: str | None, n: int) -> str | None:
    s = " ".join(str(s or "").split())
    return (s[:n - 1] + "…" if len(s) > n else s) or None


# ---------------------------------------------------------------- read
def _item_view(conn: psycopg.Connection, uid: int, r: dict, full: bool) -> dict:
    out = {"id": r["id"], "position": r["position"], "source_kind": r["source_kind"], "label": r["label"], "frames": r["frames"],
           "source_url": r["source_url"], "duration_sec": r["duration_sec"],
           "status": r["status"], "error": r["error"], "card_id": r["card_id"]}
    if r["source_url"] and r["status"] in ("reading", "draft", "failed"):   # the same post was made a combo before
        twin = conn.execute("SELECT id FROM training_cards WHERE user_id = %s AND source_url = %s ORDER BY id LIMIT 1",
                            (uid, r["source_url"])).fetchone()
        out["same_link_card_id"] = twin["id"] if twin else None
    draft = r["draft"] if r["status"] in ("draft", "saved") else None
    if not draft:
        return out
    out["title"] = draft.get("title")
    if r["status"] != "draft":
        return out
    try:   # resolved now, so today's restrictions show; a draft the library no longer accepts says why
        view = cards.propose(conn, uid, draft)
    except ValueError as e:
        return {**out, "error": out["error"] or str(e)}
    card = view["card"]
    out |= {"focus": card["focus"], "warmup_count": len(card["warmup"]), "main_count": len(card["main"]),
            "banned_count": len(view.get("banned") or []), "unresolved_count": len(view.get("unresolved") or []),
            "same_name_card_id": view.get("same_name_card_id")}
    if full:
        out |= {"card": card, "banned": view.get("banned") or [], "cautions": view.get("cautions") or [],
                "unresolved": view.get("unresolved") or [], "sets_by_group": view.get("sets_by_group") or {}}
    return out


def _batch_view(conn: psycopg.Connection, uid: int, b: dict, full: bool = False) -> dict:
    rows = conn.execute(f"SELECT {_ITEM_COLS} FROM training_card_import_items WHERE import_id = %s AND user_id = %s ORDER BY position",
                        (b["id"], uid)).fetchall()
    items = [_item_view(conn, uid, r, full) for r in rows]
    counts = {s: sum(i["status"] == s for i in items) for s in ("reading", "draft", "failed", "saved", "discarded")}
    return {"id": b["id"], "creator": b["creator"], "creator_id": b["creator_id"], "platform": b["platform"],
            "platform_name": L(*P.CARD_PLATFORMS[b["platform"]]) if b["platform"] in P.CARD_PLATFORMS else None,
            "state": b["state"], "created_at": b["created_at"].isoformat(), "items": items, "counts": counts,
            "can_confirm": b["state"] == "open" and counts["draft"] > 0 and counts["reading"] == 0,
            "max_items": P.CARD_IMPORT_MAX_ITEMS}


def get(conn: psycopg.Connection, uid: int, import_id) -> dict:
    return {"import": _batch_view(conn, uid, _batch_row(conn, uid, import_id))}


def get_item(conn: psycopg.Connection, uid: int, import_id, item_id) -> dict:
    return {"item": _item_view(conn, uid, _item_row(conn, uid, import_id, item_id), full=True)}


def list_open(conn: psycopg.Connection, uid: int) -> list[dict]:
    """The batches still open, newest first (the phone offers to pick one up again)."""
    rows = conn.execute("SELECT * FROM training_card_imports WHERE user_id = %s AND state = 'open' ORDER BY id DESC", (uid,)).fetchall()
    return [_batch_view(conn, uid, b) for b in rows]


# ---------------------------------------------------------------- write: batches
def create(conn: psycopg.Connection, uid: int, a: dict) -> dict:
    """Open a batch for one creator: `creator_id` (a followed creator) or `creator` + `platform` typed in, or neither."""
    row = creators._row(conn, uid, a["creator_id"]) if a.get("creator_id") else None
    name = row["name"] if row else cards._text(a.get("creator"), "博主名", "The creator's name", P.CARD_MAX_TEXT)
    platform = row["platform"] if row else creators._platform(a.get("platform"))
    if row is None:
        row = creators.find(conn, uid, name, platform)
    n = _open_count(conn, uid)
    if n >= P.CARD_IMPORT_MAX_OPEN:
        _close_spent(conn, uid)
        n = _open_count(conn, uid)
    if n >= P.CARD_IMPORT_MAX_OPEN:
        raise ValueError(L(f"还有 {n} 次导入没有确认或放弃，先处理完", f"{n} imports are still open; confirm or discard them first"))
    b = conn.execute(
        "INSERT INTO training_card_imports (user_id, creator_id, creator, platform) VALUES (%s, %s, %s, %s) RETURNING *",
        (uid, row["id"] if row else None, name, platform)).fetchone()
    return {"import": _batch_view(conn, uid, b)}


def _close(conn: psycopg.Connection, uid: int, import_id: int) -> None:
    conn.execute("UPDATE training_card_imports SET state = 'closed', closed_at = now() WHERE id = %s AND user_id = %s", (import_id, uid))


def _open_count(conn: psycopg.Connection, uid: int) -> int:
    return conn.execute("SELECT count(*) AS n FROM training_card_imports WHERE user_id = %s AND state = 'open'", (uid,)).fetchone()["n"]


def _close_spent(conn: psycopg.Connection, uid: int) -> None:
    """Close the open batches that took all their posts and have no draft and nothing being read: nothing can be added,
    confirmed or discarded there. One with room left stays, whatever is in it: another phone may be adding to it."""
    spent = """SELECT i.import_id AS id FROM training_card_import_items i JOIN training_card_imports b ON b.id = i.import_id
               WHERE b.user_id = %s AND b.state = 'open' AND (%s::bigint IS NULL OR b.id = %s) GROUP BY i.import_id
               HAVING count(*) >= %s AND NOT bool_or(i.status IN ('draft', 'reading')) ORDER BY 1"""
    for r in conn.execute(spent, (uid, None, None, P.CARD_IMPORT_MAX_ITEMS)).fetchall():
        _batch_row(conn, uid, r["id"], lock=True)   # then looked at again: a query sees what was committed before it started
        if conn.execute(spent, (uid, r["id"], r["id"], P.CARD_IMPORT_MAX_ITEMS)).fetchone():
            _close(conn, uid, r["id"])


def discard(conn: psycopg.Connection, uid: int, import_id) -> dict:
    """Give the batch up: drafts are dropped, cards already saved from it stay. Items still being read are settled as discarded."""
    b = _batch_row(conn, uid, import_id, open_only=True)
    conn.execute("""UPDATE training_card_import_items SET status = 'discarded', draft = NULL, updated_at = now()
                    WHERE import_id = %s AND user_id = %s AND status IN ('reading', 'draft', 'failed')""", (b["id"], uid))
    _close(conn, uid, b["id"])
    return get(conn, uid, b["id"])


# ---------------------------------------------------------------- write: one item's turn
def link_platform(url: str | None) -> str | None:
    """The platform a post link is from, by its host (params.CARD_PLATFORM_HOSTS); None for any other site."""
    host = (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()
    return next((key for key, hosts in P.CARD_PLATFORM_HOSTS.items() if any(host == h or host.endswith("." + h) for h in hosts)), None)


def read_link(url: str | None, web_on: bool, fetch=None) -> dict:
    """What a pasted post link gives: always the platform (by its host); the page's title and text only where the product's
    web rule lets the server read one page (ai/web/fetch.py: robots.txt obeyed, a login wall or a bot check is a stop, no
    retry, no other address). `read`: `ok` (title / text follow), `not_read` (a platform whose post pages are closed to this:
    no request is made), `blocked` (the site said no), `failed` (could not be opened), `off` (web reading is off for the user).
    Whatever it is, the link is kept as attribution and the content comes from the copy the user saved."""
    link = cards._url(url)
    if link is None:
        raise ValueError(L("先贴上帖子的链接", "Paste the post's link first"))
    platform = link_platform(link)
    out = {"url": link, "platform": platform, "platform_name": L(*P.CARD_PLATFORMS[platform]) if platform else None}
    if platform in P.CARD_LINK_NOT_READ:
        return {**out, "read": "not_read"}
    if not web_on:
        return {**out, "read": "off"}
    from ..ai.web import fetch as web_fetch
    try:
        page = (fetch or web_fetch.fetch)(link)
    except web_fetch.Blocked:
        return {**out, "read": "blocked"}
    except web_fetch.FetchError:
        return {**out, "read": "failed"}
    text = _clip(page.get("text"), P.CARD_IMPORT_MAX_PAGE_TEXT)
    return {**out, "read": "ok" if text else "failed", "title": _clip(page.get("title"), P.CARD_IMPORT_MAX_LABEL), "text": text}


def prompt(batch: dict, kind: str, caption: str | None, *, transcript: str | None = None, page_text: str | None = None,
           duration_sec: int | None = None) -> str:
    platform = P.CARD_PLATFORMS[batch["platform"]][0] if batch["platform"] in P.CARD_PLATFORMS else P.CARD_IMPORT_NO_PLATFORM_ZH
    note = f"用户补充的说明：「{caption}」。" if caption else ""
    if kind == "video" and duration_sec:
        note += f"视频全长 {duration_sec} 秒。"
    if page_text:
        note += f"帖子页面上的文字：「{page_text}」。"
    if transcript:
        note += f"手机在本地把视频里的讲解转成的文字（方括号里是时间，可能有错字）：「{transcript}」。"
    return P.CARD_IMPORT_PROMPT.format(kind=P.CARD_IMPORT_KIND_ZH[kind], creator=batch["creator"] or P.CARD_IMPORT_NO_CREATOR_ZH,
                                       platform=platform, caption=note, marks=P.CARD_IMPORT_MARKS_ZH[kind])


def _ai_key(provider: dict) -> str:
    """The AI as the page named it: which provider, and which version of its settings. The id stays the same when the user
    points a provider at another address, model or account, so the time its settings were last saved goes with it
    (`updated_at`, set by every change in ai/providers.py). Nothing of the settings themselves is in here, not even hashed.
    Only imports use this key; ai/choice.py names an option by its id alone."""
    saved = (provider["updated_at"] - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)
    return f"p:{provider['id']}:{saved:x}"


def reader(conn: psycopg.Connection, uid: int, shown: str | None = None) -> dict:
    """The AI that reads an import: the provider of their own the user has picked (ai/choice.py). The built-in AI is refused,
    also when it is the user's pick or what is left while their own is switched off: an import sends a creator's
    pictures and words, for which the user was told their own AI and their own bill. Everything that would stop the turn
    (no AI, a subscription used in its own app, no pictures, the month's budget) raises ChatError here, before anything
    is kept. `shown`: the AI the page named (`_ai_key`); another one now, or the same one with other settings, is asked about
    first (import_ai_changed)."""
    from ..ai import catalog, chat, choice, fallback
    if choice.effective(conn, uid)["source"] == "fallback":
        raise chat.ChatError("import_needs_own_ai", L("导入帖子要用你自己的 AI：先在「我 → AI 设置」里接入并选用它。内置的 Jarvis 不读导入的帖子",
                                                     "Importing a post needs your own AI: set one up and pick it in Me → AI settings. "
                                                     "The built-in Jarvis doesn't read imported posts"), status=409)
    provider = chat.resolve_provider(conn, uid)
    if fallback.is_fallback(provider):   # changed between the two reads
        raise chat.ChatError("import_needs_own_ai", L("导入帖子要用你自己的 AI", "Importing a post needs your own AI"), status=409)
    if shown is not None and shown != _ai_key(provider):
        name = catalog.display_name(provider)
        if shown.split(":")[:2] == ["p", str(provider["id"])]:   # the same name may be on the page already: say what is different
            why = L(f"「{name}」的设置可能改过（现在的模型是 {provider['model']}）。确认还要发给它，再点一次开始识别",
                    f"The settings of “{name}” may have changed (its model is now {provider['model']}). To send the post to it, start reading again")
        else:
            why = L(f"现在用的 AI 是「{name}」，和刚才页面上的不一样。确认要发给它，再点一次开始识别",
                    f"The AI in use is now “{name}”, not the one this page showed. To send the post to it, start reading again")
        raise chat.ChatError("import_ai_changed", why, status=409, ai=_reader_view(provider))
    if chat.can_see(provider) is False:
        raise chat.ChatError("no_vision", L("这个 AI 看不了图片，换一个能看图的再导入", "This AI can't read images; pick one that can, then import"), status=422)
    chat.check_budget(conn, uid, provider)
    return provider


def _reader_view(provider: dict) -> dict:
    """`sees`: null when it depends on the model (an OpenAI-compatible endpoint)."""
    from ..ai import catalog, chat
    return {"ready": True, "key": _ai_key(provider), "name": catalog.display_name(provider), "model": provider["model"],
            "sees": chat.can_see(provider)}


def reader_status(conn: psycopg.Connection, uid: int) -> dict:
    """For the import page, before the phone prepares anything: which AI would get the post, or why none can."""
    from ..ai import chat
    try:
        return _reader_view(reader(conn, uid))
    except chat.ChatError as e:
        return {"ready": False, "code": e.code, "message": e.message}


def errand(conn: psycopg.Connection, uid: int, provider: dict):
    """The turn that reads one post: this AI, the look-up and the proposal, nothing else (ai/chat.py Errand)."""
    from ..ai import chat
    lang = (conn.execute("SELECT language FROM users WHERE id = %s", (uid,)).fetchone() or {}).get("language") or ("en" if is_en() else "zh")
    return chat.Errand(provider=provider, tools=P.CARD_IMPORT_TOOLS, system=P.CARD_IMPORT_SYSTEM.format(language=lang))


def add_item(conn: psycopg.Connection, uid: int, import_id, kind: str, label: str | None, frames: int, *,
             source_url: str | None = None, duration_sec: int | None = None) -> tuple[dict, dict]:
    """The row of a new item in status `reading` (its turn is started by the caller); returns (batch, item). `source_url` is
    the post's link as the user pasted it: it becomes the card's `source_url`, never what the model read."""
    b = _batch_row(conn, uid, import_id, open_only=True)
    if kind not in P.CARD_IMPORT_KINDS:
        raise ValueError(L(f"source_kind 只能是 {' / '.join(P.CARD_IMPORT_KINDS)}", f"source_kind must be one of {' / '.join(P.CARD_IMPORT_KINDS)}"))
    link = cards._url(source_url)
    got = conn.execute("""SELECT count(*) AS n, COALESCE(max(position), 0) AS last FROM training_card_import_items
                          WHERE import_id = %s AND user_id = %s""", (b["id"], uid)).fetchone()
    if got["n"] >= P.CARD_IMPORT_MAX_ITEMS:
        raise ValueError(L(f"一次导入最多 {P.CARD_IMPORT_MAX_ITEMS} 条", f"At most {P.CARD_IMPORT_MAX_ITEMS} posts per import"))
    item = conn.execute(
        f"""INSERT INTO training_card_import_items (import_id, user_id, position, source_kind, label, frames, source_url, duration_sec)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_ITEM_COLS}""",
        (b["id"], uid, got["last"] + 1, kind, _clip(label, P.CARD_IMPORT_MAX_LABEL), frames, link,
         duration_sec if kind == "video" else None)).fetchone()
    return b, item


def attach(conn: psycopg.Connection, uid: int, item_id: int, conv_id: int) -> None:
    conn.execute("UPDATE training_card_import_items SET conversation_id = %s WHERE id = %s AND user_id = %s", (conv_id, item_id, uid))


def watched(conn: psycopg.Connection, uid: int, item_id: int, conv_id: int, events: Iterator[dict]) -> Iterator[dict]:
    """The turn's events, passed on unchanged; when the turn ends, however it ends, the item is settled."""
    said, failed = [], None
    try:
        conn.commit()   # the item row and the conversation exist from here on, whatever the turn does
        for e in events:
            if e.get("event") == "text":
                said.append(str((e.get("data") or {}).get("delta") or ""))
            elif e.get("event") == "error":
                failed = (e.get("data") or {}).get("message") or failed
            yield e
    except GeneratorExit:   # stopped for taking too long (runs.py closes the turn)
        failed = failed or L("识别超时了，可以重试这一条", "Reading this one took too long; try it again")
        raise
    except Exception:
        failed = failed or L("识别时出错了，可以重试这一条", "Something went wrong while reading this one; try it again")
        raise
    finally:
        try:
            close = getattr(events, "close", None)
            if close:
                close()   # the turn's own clean-up runs before the conversation goes
            if conn.info.transaction_status == psycopg.pq.TransactionStatus.INERROR:
                conn.rollback()
            settle(conn, uid, item_id, conv_id, "".join(said), failed)
            conn.commit()
        except Exception:   # the item must not stay "reading" forever: say so on the item, on a clean transaction
            conn.rollback()
            conn.execute("""UPDATE training_card_import_items SET status = 'failed', error = %s, updated_at = now()
                            WHERE id = %s AND user_id = %s AND status = 'reading'""",
                         (L("识别结果没能保存，可以重试这一条", "The result could not be kept; try this one again"), item_id, uid))
            conn.execute("DELETE FROM ai_conversations WHERE id = %s AND user_id = %s", (conv_id, uid))   # the frames never stay
            conn.commit()


def _card_args(args: dict, batch: dict, item: dict) -> dict:
    """The proposed card with the attribution the user chose: the batch's creator and platform and the link the user pasted
    for this post (not what the model read off the frames). Clip marks past the video's end are dropped, not kept wrong."""
    out = {k: args.get(k) for k in _CARD_KEYS}
    kind, length = item["source_kind"], item["duration_sec"]
    for phase in P.CARD_PHASES:
        rows = [dict(x) if isinstance(x, dict) else x for x in (out.get(phase) or [])]
        for x in rows:
            if not isinstance(x, dict):
                continue
            a, b = x.get("clip_start_sec"), x.get("clip_end_sec")
            ok = (kind == "video" and isinstance(a, int) and isinstance(b, int) and not isinstance(a, bool) and not isinstance(b, bool)
                  and 0 <= a < b and (not length or b <= length) and b - a <= P.CARD_MAX_CLIP_SEC)
            if not ok:
                x.pop("clip_start_sec", None), x.pop("clip_end_sec", None)
            if kind != "image_text" or not isinstance(x.get("media_index"), int) or not 0 <= x["media_index"] < item["frames"]:
                x.pop("media_index", None)
        out[phase] = rows
    return {**out, "creator": batch["creator"], "platform": batch["platform"], "source_kind": kind, "source_url": item["source_url"]}


def settle(conn: psycopg.Connection, uid: int, item_id: int, conv_id: int | None, said: str = "", failed: str | None = None) -> str:
    """Close an item whose turn ended: draft (a card was proposed), failed (with the reason), or left alone when the user
    discarded it meanwhile. Only `confirm` makes it `saved`. Deletes the turn's conversation."""
    item = conn.execute(f"SELECT {_ITEM_COLS} FROM training_card_import_items WHERE id = %s AND user_id = %s FOR UPDATE",
                        (item_id, uid)).fetchone()
    if item is None:
        return "gone"
    status, draft, error = item["status"], None, None
    if status == "reading":
        batch = conn.execute("SELECT * FROM training_card_imports WHERE id = %s AND user_id = %s", (item["import_id"], uid)).fetchone()
        proposed = conn.execute(
            """SELECT args FROM ai_tool_calls WHERE conversation_id = %s AND user_id = %s AND status = 'done'
               AND tool = %s ORDER BY id DESC LIMIT 1""", (conv_id, uid, PROPOSE)).fetchone() if conv_id else None
        if proposed:
            draft = _card_args(proposed["args"], batch, item)
            try:
                cards.propose(conn, uid, draft)
                status = "draft"
            except ValueError as e:
                status, draft, error = "failed", None, str(e)
        else:
            status = "failed"
            error = failed or _clip(said, P.CARD_IMPORT_MAX_ERROR) or L("没有认出一次训练", "No workout was recognised")
        conn.execute(
            """UPDATE training_card_import_items SET status = %s, draft = %s::jsonb, error = %s, updated_at = now()
               WHERE id = %s AND user_id = %s""",
            (status, json.dumps(draft, ensure_ascii=False) if draft else None, _clip(error, P.CARD_IMPORT_MAX_ERROR), item_id, uid))
    if conv_id:   # the frames go with it (ai_messages cascade); the usage rows stay (ai_usage.conversation_id becomes NULL)
        conn.execute("DELETE FROM ai_conversations WHERE id = %s AND user_id = %s", (conv_id, uid))
    return status


# ---------------------------------------------------------------- write: drafts
def edit_item(conn: psycopg.Connection, uid: int, import_id, item_id, a: dict) -> dict:
    """Replace a draft with the card the user corrected (the same fields as a card; attribution stays the batch's)."""
    batch = _batch_row(conn, uid, import_id, open_only=True)
    item = _item_row(conn, uid, import_id, item_id)
    if item["status"] != "draft":
        raise ValueError(L("只有草稿可以修改", "Only a draft can be changed"))
    draft = _card_args(a, batch, item)
    cards.propose(conn, uid, draft)   # ValueError when the card is not valid
    conn.execute("""UPDATE training_card_import_items SET draft = %s::jsonb, error = NULL, updated_at = now()
                    WHERE id = %s AND user_id = %s""", (json.dumps(draft, ensure_ascii=False), item["id"], uid))
    return get_item(conn, uid, import_id, item_id)


def discard_item(conn: psycopg.Connection, uid: int, import_id, item_id) -> dict:
    _batch_row(conn, uid, import_id, open_only=True)
    item = _item_row(conn, uid, import_id, item_id)
    if item["status"] == "saved":
        raise ValueError(L("这一条已经存成卡片了；不要它就到卡片里删除", "This one is already a card; delete the card instead"))
    conn.execute("""UPDATE training_card_import_items SET status = 'discarded', draft = NULL, updated_at = now()
                    WHERE id = %s AND user_id = %s""", (item["id"], uid))
    return get(conn, uid, import_id)


def confirm(conn: psycopg.Connection, uid: int, import_id, item_ids: list[int] | None = None, now: datetime | None = None) -> dict:
    """Save the drafts (all of them, or only `item_ids`) as training cards. An item that cannot be saved (the same name as
    another card, the card limit) stays a draft with the reason. The batch closes when no draft and nothing being read is
    left; a confirmed import also restarts the creator's reminder. An item named in `item_ids` that is saved already (tapped
    twice, or the answer was lost) is answered with the card it became, also after the batch closed; nothing is saved again.
    An empty `item_ids` (not None) names no draft: this is how the user ends a batch with nothing left in it."""
    b = _batch_row(conn, uid, import_id, lock=True)
    before = conn.execute("""SELECT id, card_id, draft FROM training_card_import_items WHERE import_id = %s AND user_id = %s
                             AND status = 'saved' AND card_id IS NOT NULL AND id = ANY(%s) ORDER BY position""",
                          (b["id"], uid, item_ids or [])).fetchall()
    already = [{"item_id": r["id"], "card_id": r["card_id"], "title": (r["draft"] or {}).get("title")} for r in before]
    if b["state"] != "open":
        if already and {r["id"] for r in before} == set(item_ids):
            return {**get(conn, uid, b["id"]), "saved": already, "kept": []}
        raise ValueError(L("这次导入已经结束了", "This import is already closed"))
    rows = conn.execute(f"""SELECT {_ITEM_COLS} FROM training_card_import_items WHERE import_id = %s AND user_id = %s AND status = 'draft'
                            ORDER BY position""", (b["id"], uid)).fetchall()
    if item_ids is not None:
        rows = [r for r in rows if r["id"] in set(item_ids)]
    saved, kept = [], []
    for r in rows:
        try:
            with conn.transaction():
                card = cards.save(conn, uid, r["draft"], created_by="ai")["card"]
                conn.execute("""UPDATE training_card_import_items SET status = 'saved', card_id = %s, error = NULL, updated_at = now()
                                WHERE id = %s AND user_id = %s""", (card["id"], r["id"], uid))
            saved.append({"item_id": r["id"], "card_id": card["id"], "title": card["title"]})
        except ValueError as e:
            conn.execute("UPDATE training_card_import_items SET error = %s, updated_at = now() WHERE id = %s AND user_id = %s",
                         (_clip(str(e), P.CARD_IMPORT_MAX_ERROR), r["id"], uid))
            kept.append({"item_id": r["id"], "title": (r["draft"] or {}).get("title"), "error": str(e)})
    left = conn.execute("""SELECT count(*) AS n FROM training_card_import_items WHERE import_id = %s AND user_id = %s
                           AND status IN ('draft', 'reading')""", (b["id"], uid)).fetchone()["n"]
    if left == 0:
        _close(conn, uid, b["id"])
    if saved and b["creator_id"]:
        try:
            creators.mark_checked(conn, uid, b["creator_id"], imported=True, now=now)
        except LookupError:   # the creator was removed meanwhile
            pass
    return {**get(conn, uid, b["id"]), "saved": already + saved, "kept": kept}
