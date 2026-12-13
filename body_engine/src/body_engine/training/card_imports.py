"""Batch import of training cards (docs/training-cards.md section 9, rollout flag card_import, migration 1250).

The user saves a creator's posts with the platform's own button, picks several of them in the app, and confirms the cards in
one go. The server never opens a platform and stores no media:

- A batch (`training_card_imports`) is the posts picked in one go, all by one creator. An item
  (`training_card_import_items`) is one post: up to 8 frames of a video the phone extracted, or the screenshots of an
  image + text post.
- Each item is read by the user's own AI in a chat turn of its own (`start_item`): the same pipeline as a message typed
  to Jarvis (ai/chat.py: the user's provider, budget, scope guard, tool audit), with a prepared message
  (params.CARD_IMPORT_PROMPT) and the page `record.cards`, which carries the training-card tools. The turn runs in the
  background (ai/runs.py); the phone sends the next item when this one is done, so one import never takes more than one
  of the user's parallel turns.
- The model only proposes. When the turn ends, `settle` takes the arguments of its last successful propose_training_card
  call as the item's draft (attribution is overwritten with the batch's creator and platform, which the user chose), or
  marks the item failed with the reason, and deletes the turn's conversation: the frames do not stay on the server.
- Nothing is a training card until the user confirms (`confirm`): each draft is saved with cards.save, so the library's
  rules (same name, the per-user limit, banned exercises marked) hold; an item that cannot be saved stays a draft with the
  reason. A draft can be edited (`edit_item`) or discarded first.
- Self-only: every query filters by user_id.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Iterator

import psycopg

from ..i18n import L
from . import cards, creators, params as P

_ITEM_COLS = "id, import_id, user_id, position, source_kind, label, frames, conversation_id, status, draft, error, card_id, updated_at"
_CARD_KEYS = ("title", "focus", "creator", "platform", "source_url", "source_kind", "notes", "warmup", "main")
PROPOSE, SAVE = "propose_training_card", "save_training_card"


def _batch_row(conn: psycopg.Connection, uid: int, import_id, *, open_only: bool = False) -> dict:
    row = None
    if isinstance(import_id, int) or str(import_id).isdigit():
        row = conn.execute("SELECT * FROM training_card_imports WHERE id = %s AND user_id = %s", (int(import_id), uid)).fetchone()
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
           "status": r["status"], "error": r["error"], "card_id": r["card_id"]}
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
    n = conn.execute("SELECT count(*) AS n FROM training_card_imports WHERE user_id = %s AND state = 'open'", (uid,)).fetchone()["n"]
    if n >= P.CARD_IMPORT_MAX_OPEN:
        raise ValueError(L(f"还有 {n} 次导入没有确认或放弃，先处理完", f"{n} imports are still open; confirm or discard them first"))
    b = conn.execute(
        "INSERT INTO training_card_imports (user_id, creator_id, creator, platform) VALUES (%s, %s, %s, %s) RETURNING *",
        (uid, row["id"] if row else None, name, platform)).fetchone()
    return {"import": _batch_view(conn, uid, b)}


def _close(conn: psycopg.Connection, uid: int, import_id: int) -> None:
    conn.execute("UPDATE training_card_imports SET state = 'closed', closed_at = now() WHERE id = %s AND user_id = %s", (import_id, uid))


def discard(conn: psycopg.Connection, uid: int, import_id) -> dict:
    """Give the batch up: drafts are dropped, cards already saved from it stay. Items still being read are settled as discarded."""
    b = _batch_row(conn, uid, import_id, open_only=True)
    conn.execute("""UPDATE training_card_import_items SET status = 'discarded', draft = NULL, updated_at = now()
                    WHERE import_id = %s AND user_id = %s AND status IN ('reading', 'draft', 'failed')""", (b["id"], uid))
    _close(conn, uid, b["id"])
    return get(conn, uid, b["id"])


# ---------------------------------------------------------------- write: one item's turn
def prompt(batch: dict, kind: str, caption: str | None) -> str:
    platform = P.CARD_PLATFORMS[batch["platform"]][0] if batch["platform"] in P.CARD_PLATFORMS else P.CARD_IMPORT_NO_PLATFORM_ZH
    note = f"用户补充的说明：「{caption}」。" if caption else ""
    return P.CARD_IMPORT_PROMPT.format(kind=P.CARD_IMPORT_KIND_ZH[kind], creator=batch["creator"] or P.CARD_IMPORT_NO_CREATOR_ZH,
                                       platform=platform, caption=note)


def add_item(conn: psycopg.Connection, uid: int, import_id, kind: str, label: str | None, frames: int) -> tuple[dict, dict]:
    """The row of a new item in status `reading` (its turn is started by the caller); returns (batch, item)."""
    b = _batch_row(conn, uid, import_id, open_only=True)
    if kind not in P.CARD_IMPORT_KINDS:
        raise ValueError(L(f"source_kind 只能是 {' / '.join(P.CARD_IMPORT_KINDS)}", f"source_kind must be one of {' / '.join(P.CARD_IMPORT_KINDS)}"))
    got = conn.execute("""SELECT count(*) AS n, COALESCE(max(position), 0) AS last FROM training_card_import_items
                          WHERE import_id = %s AND user_id = %s""", (b["id"], uid)).fetchone()
    if got["n"] >= P.CARD_IMPORT_MAX_ITEMS:
        raise ValueError(L(f"一次导入最多 {P.CARD_IMPORT_MAX_ITEMS} 条", f"At most {P.CARD_IMPORT_MAX_ITEMS} posts per import"))
    item = conn.execute(
        f"""INSERT INTO training_card_import_items (import_id, user_id, position, source_kind, label, frames)
            VALUES (%s, %s, %s, %s, %s, %s) RETURNING {_ITEM_COLS}""",
        (b["id"], uid, got["last"] + 1, kind, _clip(label, P.CARD_IMPORT_MAX_LABEL), frames)).fetchone()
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
            conn.commit()


def _card_args(args: dict, batch: dict, kind: str) -> dict:
    """The proposed card with the attribution the user chose for the batch (not what the model read off the frames)."""
    out = {k: args.get(k) for k in _CARD_KEYS}
    return {**out, "creator": batch["creator"], "platform": batch["platform"], "source_kind": kind, "source_url": None}


def settle(conn: psycopg.Connection, uid: int, item_id: int, conv_id: int | None, said: str = "", failed: str | None = None) -> str:
    """Close an item whose turn ended: draft (a card was proposed), saved (the model saved it although told not to),
    failed (with the reason), or left alone when the user discarded it meanwhile. Deletes the turn's conversation."""
    item = conn.execute(f"SELECT {_ITEM_COLS} FROM training_card_import_items WHERE id = %s AND user_id = %s FOR UPDATE",
                        (item_id, uid)).fetchone()
    if item is None:
        return "gone"
    status, draft, error, card_id = item["status"], None, None, None
    if status == "reading":
        batch = conn.execute("SELECT * FROM training_card_imports WHERE id = %s AND user_id = %s", (item["import_id"], uid)).fetchone()
        calls = conn.execute(
            """SELECT tool, args FROM ai_tool_calls WHERE conversation_id = %s AND user_id = %s AND status = 'done'
               AND tool = ANY(%s) ORDER BY id DESC""", (conv_id, uid, [PROPOSE, SAVE])).fetchall() if conv_id else []
        saved = next((c for c in calls if c["tool"] == SAVE), None)
        proposed = next((c for c in calls if c["tool"] == PROPOSE), None)
        if saved:   # already in the library: show it as saved instead of a second copy to confirm
            twin = cards._same_named(conn, uid, str(saved["args"].get("title") or ""), saved["args"].get("creator"))
            status, card_id, draft = "saved", twin["id"] if twin else None, {"title": saved["args"].get("title")}
        elif proposed:
            draft = _card_args(proposed["args"], batch, item["source_kind"])
            try:
                cards.propose(conn, uid, draft)
                status = "draft"
            except ValueError as e:
                status, draft, error = "failed", None, str(e)
        else:
            status = "failed"
            error = failed or _clip(said, P.CARD_IMPORT_MAX_ERROR) or L("没有认出一次训练", "No workout was recognised")
        conn.execute(
            """UPDATE training_card_import_items SET status = %s, draft = %s::jsonb, error = %s, card_id = %s, updated_at = now()
               WHERE id = %s AND user_id = %s""",
            (status, json.dumps(draft, ensure_ascii=False) if draft else None, _clip(error, P.CARD_IMPORT_MAX_ERROR), card_id, item_id, uid))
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
    draft = _card_args(a, batch, item["source_kind"])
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
    left; a confirmed import also restarts the creator's reminder."""
    b = _batch_row(conn, uid, import_id, open_only=True)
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
    return {**get(conn, uid, b["id"]), "saved": saved, "kept": kept}
