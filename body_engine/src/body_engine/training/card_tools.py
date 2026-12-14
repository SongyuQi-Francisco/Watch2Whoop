"""AI assistant tool specs for training cards (training/cards.py, docs/training-cards.md; registered by dl_app.py).

Their own group `training_cards` (ai/params.GROUPS), reached with find_tools: no page carries them on every call. All of them are
self-only and behind the rollout flag training_cards. The descriptions are AI-facing, so Chinese.
"""
from datetime import date

from ..rollout import flags
from ..toolspec import nullable as _n, schema as _schema
from . import card_plans, cards, creators, params as P

FLAG = "training_cards"
IMPORT_FLAG = P.CARD_IMPORT_FLAG   # followed creators and the batch import (training/creators.py, card_imports.py)


def _d(s: str | None) -> date | None:
    return date.fromisoformat(s) if s else None


def built_in_extra(conn, user_id: int) -> tuple[str, ...]:
    """The card tools the built-in AI reaches for this user: the card tools with training_cards on, plus the followed-creator
    tools when card_import is on too."""
    if not flags.enabled(conn, user_id, FLAG):
        return ()
    return BUILT_IN_AI + (CREATOR_TOOLS if flags.enabled(conn, user_id, IMPORT_FLAG) else ())


def _guarded(fn):
    def handler(conn, uid, a):
        flags.guard(conn, uid, FLAG)   # FlagOff while the flag is off for this user
        try:
            return fn(conn, uid, a)
        except LookupError as e:   # someone else's card or no such id: the same answer
            raise ValueError(str(e)) from None
    return handler


def _creators_guarded(fn):
    inner = _guarded(fn)

    def handler(conn, uid, a):
        flags.guard(conn, uid, IMPORT_FLAG)
        return inner(conn, uid, a)
    return handler


def _creators(conn, uid, a):
    rows = creators.list_creators(conn, uid)
    return {"creators": rows, "count": len(rows), "due": [c["name"] for c in rows if c["due"]]}


def _save_creator(conn, uid, a):
    if a.get("checked") and a.get("creator_id") and not a.get("name"):   # only "I looked": nothing else changes
        return creators.mark_checked(conn, uid, a["creator_id"])
    out = creators.save(conn, uid, a)
    if a.get("checked"):
        out = {**out, **creators.mark_checked(conn, uid, out["creator"]["id"])}
    return out


CARD_EX = _schema({
    "exercise": {"type": "string", "description": "slug 或动作名；「A + B」=超级组"},
    "sets": _n("integer"),
    "rep_low": _n("integer"),
    "rep_high": _n("integer"),
    "rest_sec": _n("integer"),
    "duration_sec": _n("integer", "计时动作的秒数"),
    "note": _n("string", "博主对这个动作的要点（自己的话，一两句）、每侧、节奏、器械档位…"),
    "clip_start_sec": _n("integer", "博主讲这个动作的片段在视频里从第几秒开始（看得出才给）"),
    "clip_end_sec": _n("integer", "片段到第几秒结束"),
    "media_index": _n("integer", "图文帖里讲这个动作的是第几张图（从 0 数）"),
    "from_card_id": _n("integer", "用户自己拼的组合：这个动作取自哪张卡片（保留博主出处和讲解）"),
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
    return {"cards": rows, "count": len(rows), "plans": card_plans.list_plans(conn, uid, creator=a.get("creator"))}


PLAN_DAY = _schema({"card_id": {"type": "integer"}, "day_of_week": _n("integer", "1=周一…7=周日；博主没说就不给")})


TOOL_SPECS: list[dict] = [
    dict(
        name="get_training_cards",
        description="用户的训练卡片（界面上叫「训练组合」：一次训练的热身 + 训练两段，多半来自跟练的博主；没有博主的是用户自己拼的）。"
                    "不给 card_id=列表（可按博主 / 关键词筛，每张带练的部位 groups）和博主的训练计划 plans（一周练几天、哪天哪张卡片、是否正在跟练），"
                    "给 card_id=整张卡片：每个动作的处方、博主要点、禁用 / 小心、库里认不出的动作和候选、各肌群组数、排在周几。",
        input_schema=_schema({"card_id": _n("integer"), "creator": _n("string"), "q": _n("string", "卡片名 / 部位 / 动作名")}),
        handler=_guarded(_cards),
        group="training_cards", scope="training",
    ),
    dict(
        name="propose_training_card",
        description="训练卡片草案（不写库）：把从博主视频帧 / 图文 / 文字里认出的热身和训练动作对到动作库，返回 unresolved（库里没有，带候选）、"
                    "banned（禁用，带替代）、cautions、各肌群组数和 ask_user_first。先给用户看，确认后再 save_training_card。"
                    "用户要把几位博主的动作拼成自己的组合：先 get_training_cards 找到那些卡片，动作照抄并带 from_card_id，不填 creator。",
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
        name="save_card_plan",
        description="保存一位博主的训练计划：一周练几天、按顺序每天练哪张训练卡片（days，卡片要先存好）。博主说了周几就给 day_of_week，没说不给。"
                    "带 plan_id=整套替换。只是存下来，不动周计划；用户说要跟练再 follow_card_plan。",
        input_schema=_schema({
            "name": {"type": "string", "description": "计划名，如「推拉腿 一周四练」"},
            "creator": {"type": "string", "description": "博主名"},
            "platform": _n("string", "来源平台", enum=[*P.CARD_PLATFORMS, None]),
            "notes": _n("string"),
            "days": {"type": "array", "items": PLAN_DAY, "description": "按顺序的训练日，1–7 个"},
            "plan_id": _n("integer"),
        }),
        handler=_guarded(lambda conn, uid, a: card_plans.save(conn, uid, a, created_by="ai")),
        group="training_cards", scope="training", writes=True,
    ),
    dict(
        name="follow_card_plan",
        description="用户明确说要跟练这套博主计划后才调：用它新建周训练计划（每张卡片排到它的周几，其余天休息），原来的周计划被换掉。"
                    "weekdays=用户想要的周几（按计划里训练日的顺序，1=周一），不给就用计划记的或默认分布。有禁用动作会拒绝，"
                    "auto_swap_banned=true 自动换成安全动作。",
        input_schema=_schema({
            "plan_id": {"type": "integer"},
            "weekdays": {"type": ["array", "null"], "items": {"type": "integer"}},
            "auto_swap_banned": _n("boolean"),
        }),
        handler=_guarded(lambda conn, uid, a: card_plans.follow(
            conn, uid, a["plan_id"], on=a.get("weekdays"), auto_swap_banned=bool(a.get("auto_swap_banned")))),
        group="training_cards", scope="training", writes=True,
    ),
    dict(
        name="delete_card_plan",
        description="删除一套博主的训练计划（卡片还在，周计划里已经排好的训练不受影响）。",
        input_schema=_schema({"plan_id": {"type": "integer"}}),
        handler=_guarded(lambda conn, uid, a: card_plans.delete(conn, uid, a["plan_id"])),
        group="training_cards", scope="training", writes=True,
        confirm=True, confirm_label="Delete a creator's plan",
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
    dict(
        name="get_followed_creators",
        description="用户跟练的博主（训练卡片的来源）：平台、用户贴的主页链接、多少天提醒一次去看有没有新计划、上次看 / 上次导入是什么时候、"
                    "due=该去看了、已有几张卡片。服务器不会去平台抓内容：有新帖要用户自己保存下来，再在 app 里批量导入或把截帧发给你。",
        input_schema=_schema({}),
        handler=_creators_guarded(_creators),
        group="training_cards", scope="training",
    ),
    dict(
        name="save_followed_creator",
        description="添加或修改一位跟练的博主（带 creator_id=修改，参数整体替换）。profile_url 只能是用户自己给的 https 主页链接，"
                    "remind_days=多少天提醒一次（0=不提醒，null=默认 7 天）。checked=true：用户说已经去主页看过了，提醒从今天重新算"
                    "（只给 creator_id + checked 就只记这一件事）。",
        input_schema=_schema({
            "creator_id": _n("integer"),
            "name": _n("string", "博主名（新增 / 修改时必填）"),
            "platform": _n("string", enum=[*P.CARD_PLATFORMS, None]),
            "profile_url": _n("string"),
            "remind_days": _n("integer"),
            "checked": _n("boolean"),
        }),
        handler=_creators_guarded(_save_creator),
        group="training_cards", scope="training", writes=True,
    ),
]


# The card tools the built-in (fallback) AI reaches while the flag is on for the user (ai/chat._tool_sets), so "ask Jarvis to
# build a combo" works without the user's own AI key: all of them, the playbook card_from_post names nothing else it lacks
# (ai/playbooks FALLBACK_CARDS). The three that delete or undo still ask the user first (confirm=True).
# The followed-creator tools are behind card_import as well, so they join only when that flag is on (built_in_extra).
CREATOR_TOOLS = ("get_followed_creators", "save_followed_creator")
BUILT_IN_AI = tuple(spec["name"] for spec in TOOL_SPECS if spec["name"] not in CREATOR_TOOLS)
