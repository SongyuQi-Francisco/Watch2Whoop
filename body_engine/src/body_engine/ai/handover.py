"""A conversation the user held with their own AI goes on with the fallback AI: what the fallback may read of it.

The fallback's consent keeps some data from it (fallback_params.CONSENT_EXCLUDED: ECG, beat-to-beat heart data, family and
circle data), and it reads the user's own data only, never what others share with them. Its tools cannot reach any of that, but
the stored history could: tool results, the answers made from them, a summary of both. So from the turn that first looked such
data up until the conversation moved to the fallback, the fallback gets one line (NOTE) instead. Everything before that turn and
everything after the move goes out as usual, and a conversation that never touched such data moves over whole.

- Whole turns, not single results: every answer after the lookup may repeat it, and so may the user's own words about it.
- The move is ai_conversations.images_upto (chat._use_ai). A write that waited for its confirmation gets its result stored after
  the move, next to results of the same reply from before it: those belong to the part left out. The line then says how each
  confirmed write ended, by tool name only.
- Only what the fallback is sent changes. Nothing stored is removed or rewritten: the user, and their own AI after going back,
  still read all of it.
"""
from __future__ import annotations

from dataclasses import dataclass

import psycopg

from . import fallback

# AI-facing (Chinese, like the system prompt)
NOTE = ("（系统提示，不是用户说的）这之前有一段对话是用户和自己选的另一个 AI 聊的，里面查过家人、圈子成员的数据或心电类数据。"
        "按用户的同意范围，这段没有发给你；用户自己仍能看到原文。不要猜里面的内容，要用到时请用户再说一次。")
_ENDED = {"done": "已完成", "error": "没有成功"}


@dataclass(frozen=True)
class Withheld:
    """Messages start..end (ids, whole turns) that stay with the AI they were written with."""
    start: int
    end: int
    text: str

    def covers(self, summary_upto: int | None) -> bool:
        """Was this summary written from the withheld part? One that ends before it was not, and neither was the fallback's own:
        an AI never folds the turn it is answering, so only a summary made after the move reaches as far as `end`."""
        return summary_upto is not None and self.start <= summary_upto < self.end

    def apply(self, rows: list[dict]) -> list[dict]:
        """History with that part as one line, put in front of the user's next message. With none yet (the fallback is to finish
        what waited for a confirmation) the line is a message of its own, with the id of the last one left out."""
        before = [r for r in rows if r["id"] < self.start]
        after = [r for r in rows if r["id"] > self.end]
        if len(before) + len(after) == len(rows):
            return rows   # summarised by the fallback already
        note = [{"type": "text", "text": self.text}]
        if after and after[0]["role"] == "user":
            note[0]["text"] += "\n\n"   # some adapters join the text blocks of a message without a gap
            return [*before, {**after[0], "content": [*note, *after[0]["content"]]}, *after[1:]]
        return [*before, {"id": self.end, "role": "user", "content": note, "native": None, "native_key": None}, *after]


def withheld(conn: psycopg.Connection, conv_id: int, user_id: int, moved_at: int | None) -> Withheld | None:
    """What the fallback must not get of this conversation; None when it may read all of it. moved_at: the last message before the
    conversation came to the fallback (None: it has always been here)."""
    if moved_at is None:
        return None
    first = conn.execute("""SELECT min(message_id) AS id FROM ai_tool_calls
                            WHERE conversation_id = %s AND user_id = %s AND message_id <= %s
                              AND (tool = ANY(%s) OR coalesce(args ->> 'user', 'me') NOT IN ('me', %s))""",
                         (conv_id, user_id, moved_at, list(fallback.CONSENT_EXCLUDED), str(user_id))).fetchone()["id"]
    if first is None:
        return None
    # The turn starts at the user's message; results stored after the move still belong to the reply before it
    row = conn.execute("""SELECT (SELECT max(id) FROM ai_messages WHERE conversation_id = %(c)s AND user_id = %(u)s
                                    AND role = 'user' AND id < %(first)s) AS start,
                                 (SELECT max(id) FROM ai_messages WHERE conversation_id = %(c)s AND user_id = %(u)s
                                    AND id < coalesce((SELECT min(id) FROM ai_messages WHERE conversation_id = %(c)s
                                      AND user_id = %(u)s AND id > %(moved)s AND role <> 'tool'), 9223372036854775807)) AS end""",
                       {"c": conv_id, "u": user_id, "first": first, "moved": moved_at}).fetchone()
    start, end = row["start"] or first, row["end"]
    text = NOTE
    if end > moved_at:
        ended = conn.execute("""SELECT tool, status FROM ai_tool_calls WHERE conversation_id = %s AND user_id = %s AND writes
                                  AND message_id = (SELECT max(message_id) FROM ai_tool_calls WHERE conversation_id = %s
                                                      AND user_id = %s AND message_id <= %s) ORDER BY id""",
                             (conv_id, user_id, conv_id, user_id, moved_at)).fetchall()
        if ended:
            text += "刚才等用户确认的操作——" + "；".join(f"{r['tool']}：{_ENDED.get(r['status'], '没有执行')}" for r in ended) + "。"
    return Withheld(start, end, text)


def left_fallback(conn: psycopg.Connection, conv: dict) -> bool:
    """The conversation goes from the fallback back to another AI, and the stored summary is the fallback's, with the withheld part
    missing: the other AI is better off reading the messages again."""
    if not (conv["images_for"] or "").startswith("fallback|") or conv["summary_upto"] is None:
        return False
    w = withheld(conn, conv["id"], conv["user_id"], conv["images_upto"])
    return w is not None and conv["summary_upto"] >= w.end
