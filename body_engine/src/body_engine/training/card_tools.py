"""AI assistant tool specs for training cards (training/cards.py, docs/training-cards.md; registered by dl_app.py).

Their own group `training_cards` (ai/params.GROUPS), reached with find_tools: no page carries them on every call. All of them are
self-only and behind the rollout flag training_cards. The descriptions are AI-facing, so Chinese.
"""
from datetime import date

from ..rollout import flags
from ..toolspec import nullable as _n, schema as _schema
from . import cards, params as P

FLAG = "training_cards"


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def _guarded(fn):
    def handler(conn, uid, a):
        flags.guard(conn, uid, FLAG)   # FlagOff while the flag is off for this user
        try:
            return fn(conn, uid, a)
        except LookupError as e:   # someone else's card or no such id: the same answer
            raise ValueError(str(e)) from None
    return handler


CARD_EX = _schema({
    "exercise": {"type": "string", "description": "slug 或动作名；「A + B」=超级组"},
    "sets": _n("integer"),
    "rep_low": _n("integer"),
    "rep_high": _n("integer"),
    "rest_sec": _n("integer"),
    "duration_sec": _n("integer", "计时动作的秒数"),
    "note": _n("string", "每侧、节奏、器械档位…"),
})
CARD = {
    "title": {"type": "string", "description": "卡片名，如「胸 + 肱三（跟练）」"},
    "focus": _n("string", "训练部位"),
    "creator": _n("string", "博主名"),
    "platform": _n("string", "来源平台", enum=[*P.CARD_PLATFORMS, None]),
    "source_url": _n("string", "用户给的帖子链接（https），只作出处，服务器不会打开"),
    "source_kind": _n("string", "从什么认出来的", enum=[*P.CARD_SOURCE_KINDS, None]),
    "notes": _n("string", "整张卡片的备注（自己的话，不抄原文）"),
    "warmup": {"type": ["array", "null"], "items": CARD_EX, "description": "热身动作组合"},
    "main": {"type": "array", "items": CARD_EX, "description": "训练动作组合，至少一个"},
}


def _cards(conn, uid, a):
    if a.get("card_id") is not None:
        return cards.get(conn, uid, a["card_id"])
    rows = cards.list_cards(conn, uid, creator=a.get("creator"), q=a.get("q"))
    return {"cards": rows, "count": len(rows)}


TOOL_SPECS: list[dict] = [
    dict(
        name="get_training_cards",
        description="用户的训练卡片（动作库里存的一次训练：热身 + 训练两段，多半来自跟练的博主）。不给 card_id=列表（可按博主 / 关键词筛），"
                    "给 card_id=整张卡片：每个动作的处方、禁用 / 小心、库里认不出的动作和候选、各肌群组数、排在周几。",
        input_schema=_schema({"card_id": _n("integer"), "creator": _n("string"), "q": _n("string", "卡片名 / 部位 / 动作名")}),
        handler=_guarded(_cards),
        group="training_cards", scope="training",
    ),
    dict(
        name="propose_training_card",
        description="训练卡片草案（不写库）：把从博主视频帧 / 图文 / 文字里认出的热身和训练动作对到动作库，返回 unresolved（库里没有，带候选）、"
                    "banned（禁用，带替代）、cautions、各肌群组数和 ask_user_first。先给用户看，确认后再 save_training_card。",
        input_schema=_schema({**CARD, "card_id": _n("integer", "改已有卡片时给")}),
        handler=_guarded(cards.propose),
        group="training_cards", scope="training",
    ),
    dict(
        name="save_training_card",
        description="用户确认草案后才调：保存训练卡片（参数同草案）；带 card_id=整张替换已有的。同名同博主的卡片不会存两张。",
        input_schema=_schema({**CARD, "card_id": _n("integer")}),
        handler=_guarded(lambda conn, uid, a: cards.save(conn, uid, a, created_by="ai")),
        group="training_cards", scope="training", writes=True,
    ),
    dict(
        name="add_card_to_plan",
        description="把训练卡片排进训练计划。day_of_week=每周固定这天（mode replace 换掉这天原来的训练 / add 并排；没有周计划时用它新建一个），"
                    "date=只排这一天（和当天原计划并排，返回 also_planned）。二选一。有禁用动作会拒绝，auto_swap_banned=true 自动换成安全动作。",
        input_schema=_schema({
            "card_id": {"type": "integer"},
            "day_of_week": _n("integer", "1=周一…7=周日"),
            "date": _n("string", "YYYY-MM-DD"),
            "mode": _n("string", enum=["replace", "add", None]),
            "auto_swap_banned": _n("boolean"),
        }),
        handler=_guarded(lambda conn, uid, a: cards.add_to_plan(
            conn, uid, a["card_id"], day_of_week=a.get("day_of_week"), day=_d(a.get("date")), mode=a.get("mode") or "replace",
            auto_swap_banned=bool(a.get("auto_swap_banned")))),
        group="training_cards", scope="training", writes=True,
    ),
    dict(
        name="remove_card_from_plan",
        description="把一张训练卡片从训练计划里拿掉，卡片本身还在。date=那一天，day_of_week=周计划的那天，都不给=周计划里所有排了它的日子。",
        input_schema=_schema({"card_id": {"type": "integer"}, "day_of_week": _n("integer"), "date": _n("string", "YYYY-MM-DD")}),
        handler=_guarded(lambda conn, uid, a: cards.remove_from_plan(
            conn, uid, a["card_id"], day_of_week=a.get("day_of_week"), day=_d(a.get("date")))),
        group="training_cards", scope="training", writes=True,
        confirm=True, confirm_label="Remove a training card's session from the plan",
    ),
    dict(
        name="delete_training_card",
        description="删除用户的一张训练卡片。已经排进周计划的那次训练不受影响。",
        input_schema=_schema({"card_id": {"type": "integer"}}),
        handler=_guarded(lambda conn, uid, a: cards.delete(conn, uid, a["card_id"])),
        group="training_cards", scope="training", writes=True,
        confirm=True, confirm_label="Delete one of your training cards",
    ),
]
