"""AI tools for the Friends / Circles module (docs/friends-social-plan.md, docs/jarvis-actions-design.md §2.3).

All tools here act strictly on the caller's own circles and what co-members explicitly share with them.
Not in the fallback AI's tool set (CONSENT_EXCLUDED: other people's data).
Social writes visible to others (`like_circle_post`, `comment_circle_post`, `create_circle_invite`) all require
explicit confirmation (`confirm=True`) and enforce membership/ownership checks in `friends/feed.py` & `friends/store.py`.
"""
from __future__ import annotations

from .. import auth
from ..i18n import L
from ..rollout import flags
from ..toolspec import nullable, schema
from . import cards as friend_cards, feed, leaderboard, params as FP, store as friends_store


def _run_friends(fn, *args, **kw):
    try:
        return fn(*args, **kw)
    except friends_store.FriendsError as e:
        if e.status == 403:
            raise PermissionError(str(e)) from None
        raise ValueError(str(e)) from None


def _self_only(uid: int, a: dict) -> int:
    viewer_id = a.get("_viewer_id", uid)
    if uid != viewer_id:
        raise PermissionError("只能看自己的")
    return viewer_id


def _overview(conn, uid: int, a: dict) -> dict:
    viewer_id = _self_only(uid, a)
    flags.guard(conn, viewer_id, auth.CIRCLES_FLAG)   # behind the `friends` flag like the Friends page
    return leaderboard.ai_overview(conn, viewer_id, a.get("circle"))


def _circle_feed(conn, uid: int, a: dict) -> dict:
    viewer_id = _self_only(uid, a)
    flags.guard(conn, viewer_id, auth.CIRCLES_FLAG)
    flags.guard(conn, viewer_id, FP.FEED_FLAG)
    cid = leaderboard._ai_circle(conn, viewer_id, a.get("circle"))
    limit = max(1, min(20, int(a.get("limit") or 10)))
    res = _run_friends(feed.feed, conn, viewer_id, limit=limit, circle_id=cid)
    posts = [
        {
            "id": p["id"],
            "date": p["date"],
            "user": p["user"].get("remark") or p["user"]["name"],
            "self": bool(p["user"].get("self")),
            "circles": p.get("circles") or [],
            "title": p.get("title"),
            "duration_min": p.get("duration_min"),
            "set_count": p.get("set_count"),
            "volume_kg": p.get("volume_kg"),
            "likes": (p.get("likes") or {}).get("count", 0),
            "liked": bool((p.get("likes") or {}).get("mine")),
            "comment_count": p.get("comment_count", 0),
            "preview_comments": [
                {"user": c["user"].get("remark") or c["user"]["name"], "body": c["body"]}
                for c in p.get("preview_comments") or []
            ],
        }
        for p in res.get("posts") or []
    ]
    return {"posts": posts, "has_circles": bool(res.get("has_circles"))}


def _circle_leaderboard(conn, uid: int, a: dict) -> dict:
    viewer_id = _self_only(uid, a)
    flags.guard(conn, viewer_id, auth.CIRCLES_FLAG)
    cid = leaderboard._ai_circle(conn, viewer_id, a.get("circle"))
    res = _run_friends(leaderboard.board, conn, viewer_id, a["board"], cid)
    rows = [
        {
            "rank": r["rank"],
            "name": r.get("remark") or r["display_name"],
            "self": bool(r["self"]),
            "status": r["status"],
            "score": r["score"],
            "sub": r.get("sub") or {},
        }
        for r in res.get("rows") or []
    ]
    return {"board": res["board"], "window_days": res["window_days"], "circle": res.get("circle"), "rows": rows}


def _like_post(conn, uid: int, a: dict) -> dict:
    viewer_id = _self_only(uid, a)
    flags.guard(conn, viewer_id, auth.CIRCLES_FLAG)
    flags.guard(conn, viewer_id, FP.FEED_FLAG)
    res = _run_friends(feed.like, conn, viewer_id, int(a["post_id"]))
    return {"post_id": int(a["post_id"]), "likes": res["count"], "liked": bool(res["mine"])}


def _comment_post(conn, uid: int, a: dict) -> dict:
    viewer_id = _self_only(uid, a)
    flags.guard(conn, viewer_id, auth.CIRCLES_FLAG)
    flags.guard(conn, viewer_id, FP.FEED_FLAG)
    # one request, one comment: the model asking twice, or the app's own button before it, must not post it again
    if (same := _run_friends(feed.same_comment, conn, viewer_id, int(a["post_id"]), a["text"])) is not None:
        return {"post_id": int(a["post_id"]), "comment_id": same["id"], "body": same["body"], "already_posted": True}
    res = _run_friends(feed.add_comment, conn, viewer_id, int(a["post_id"]), a["text"])
    return {"post_id": int(a["post_id"]), "comment_id": res["id"], "body": res["body"]}


def confirm_text(conn, viewer_id: int, name: str, args: dict) -> str | None:
    """What the user says yes to before a like or a comment goes out: whose post (author, day, title) and the whole comment as
    it will be published. None for every other tool (ai/chat._summary words those)."""
    if name not in ("like_circle_post", "comment_circle_post"):
        return None
    try:
        post = feed.target(conn, viewer_id, int(args["post_id"]))
    except (friends_store.FriendsError, KeyError, TypeError, ValueError):
        post = L("找不到这条动态，确认了也不会执行", "this post can't be found, so nothing will happen")
    if name == "like_circle_post":
        return L(f"点赞（圈子里的人看得到）：{post}", f"Like (people in the circle can see it): {post}")
    text = str(args.get("text") or "")
    try:
        text = feed.clean_comment(text)
    except friends_store.FriendsError:
        pass   # refused when it runs, with the reason; shown as it is
    return L(f"发表评论（圈子里的人看得到）：{post}\n「{text}」", f"Post a comment (people in the circle can see it): {post}\n“{text}”")


def _resolve_member_circle(conn, uid: int, circle_ref: str) -> dict:
    mine = friend_cards.circle_list(conn, uid)
    text = str(circle_ref or "").strip()
    if not text:
        raise ValueError("没有这个圈子（或你不在里面）")
    hit = [c for c in mine if str(c["id"]) == text or c["name"] == text] or \
          [c for c in mine if c["name"].casefold().startswith(text.casefold())]
    if len(hit) != 1:
        raise ValueError("没有这个圈子（或你不在里面）")
    return hit[0]


def _create_invite(conn, uid: int, a: dict) -> dict:
    viewer_id = _self_only(uid, a)
    flags.guard(conn, viewer_id, auth.CIRCLES_FLAG)
    target = _resolve_member_circle(conn, viewer_id, a["circle"])
    inv = _run_friends(friends_store.mint_invite, conn, viewer_id, target["id"], days=a.get("days"))
    return {
        "circle_id": target["id"],
        "circle_name": target["name"],
        "invite_id": inv["id"],
        "code": inv["code"],
        "expires_at": inv["expires_at"],
    }


TOOL_SPECS: list[dict] = [
    dict(
        name="get_friends_overview",
        description="圈子成员（家人 / 朋友）今天状态、近 7 天恢复和 5 个排行榜名次；只含对方共享给我的部分。有 nickname 就用它称呼。",
        input_schema=schema({"circle": nullable("string", "圈子 id 或名字，null=全部圈子")}),
        handler=_overview, group="body", scope="scores",
    ),
    dict(
        name="get_circle_feed",
        description="查圈子近期训练动态摘要（含 post_id、作者、日期、动作/时长、点赞和评论数）。",
        input_schema=schema({
            "circle": nullable("string", "圈子 id 或名字，null=全部"),
            "limit": nullable("integer", "1–20，默认 10"),
        }),
        handler=_circle_feed, group="circles", scope="scores",
    ),
    dict(
        name="get_circle_leaderboard",
        description="查圈子排行榜摘要（body/activity/lifestyle/recomp/longevity）。",
        input_schema=schema({
            "board": {"type": "string", "enum": list(FP.BOARDS)},
            "circle": nullable("string", "圈子 id 或名字，null=全部"),
        }),
        handler=_circle_leaderboard, group="circles", scope="scores",
    ),
    dict(
        name="like_circle_post",
        description="给圈子训练动态点 ❤️（他人可见，需确认）。",
        input_schema=schema({"post_id": {"type": "integer"}}),
        handler=_like_post, group="circles", scope="scores",
        writes=True, confirm=True, confirm_label="Like a circle workout post",
    ),
    dict(
        name="comment_circle_post",
        description="在圈子训练动态下发表评论（他人可见，需确认）。",
        input_schema=schema({
            "post_id": {"type": "integer"},
            "text": {"type": "string", "description": "≤ 300 字"},
        }),
        handler=_comment_post, group="circles", scope="scores",
        writes=True, confirm=True, confirm_label="Comment on a circle workout post",
    ),
    dict(
        name="create_circle_invite",
        description="为本人担任圈主的圈子生成邀请码（他人可用其入圈，需确认）。",
        input_schema=schema({
            "circle": {"type": "string", "description": "圈子 id 或名字"},
            "days": nullable("integer", "1/3/7/30，null=3 天"),
        }),
        handler=_create_invite, group="circles", scope="scores",
        writes=True, confirm=True, confirm_label="Create a circle invite code",
    ),
]
