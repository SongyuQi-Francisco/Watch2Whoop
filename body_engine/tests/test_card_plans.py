"""Following a creator (docs/training-cards.md sections 4, 5 and 8, rollout flag training_cards, migration 1245): what sits on
top of the training cards of tests/test_training_cards.py.
- An exercise on a card can carry the creator's explanation: the cue (`note`), where its clip is in the video (seconds; the clip
  itself only lives on the phone) and, in the user's own combo, the card it was taken from (`from_card_id`, shown as credit).
- A creator's plan lists the user's cards in order; following it writes a new weekly plan with each combo on its weekday, and
  it reads as followed only while that weekly plan is the active one.
- The follow-along page groups the cards by creator and keeps the user's own combos apart.
- Self-only (tools and HTTP), 404 / FlagOff with the flag off, deleting a plan asks first; the built-in AI reaches the card
  tools only while the flag is on for the user.
All names below are fictional examples (「示例」): no real creator, post or person's data.
"""
import json
import os
from datetime import timedelta
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from body_engine import api, auth
from body_engine.ai import chat, fallback, params as ai_params
from body_engine.assistant.tools import TOOLS, run_tool
from body_engine.config import Settings
from body_engine.db import migrate
from body_engine.rollout import flags
from body_engine.training import card_plans, card_tools, cards, params as P, plans, session_log

ROOT = Path(__file__).resolve().parents[2]
TEST_DB = os.environ.get("BODY_TEST_DB_NAME_CARD_PLANS", "body_test_card_plans")
CSRF = {"X-Body-Web": "1"}
FLAG = "training_cards"
PLAN_TOOLS = {"save_card_plan", "follow_card_plan", "delete_card_plan"}
CREATOR = "示例博主 A"


def card(title, creator=CREATOR, main=None, **over) -> dict:
    """A fictional combo: one warm-up move and two training moves, the first with the creator's explanation."""
    return {"title": title, **({"creator": creator, "platform": "douyin", "source_kind": "video"} if creator else {}),
            "warmup": [{"exercise": "cable_face_pull", "sets": 2, "rep_low": 15, "rep_high": 15}],
            "main": main or [{"exercise": "machine_chest_press", "sets": 4, "rep_low": 8, "rep_high": 12, "note": "肩胛收紧（示例要点）",
                              "clip_start_sec": 30, "clip_end_sec": 75, "media_index": 0},
                             {"exercise": "dumbbell_lateral_raise", "sets": 3, "rep_low": 12, "rep_high": 15}],
            **over}


# ---------------------------------------------------------------- pure
def test_explanation_fields_are_validated():
    ok = cards._item({"exercise": "x", "clip_start_sec": 0, "clip_end_sec": 40, "media_index": 2, "from_card_id": 7}, "main")
    assert (ok["clip_start_sec"], ok["clip_end_sec"], ok["media_index"], ok["from_card_id"]) == (0, 40, 2, 7)
    assert not {"clip_start_sec", "clip_end_sec", "media_index", "from_card_id"} & set(cards._item({"exercise": "x"}, "main"))
    for bad in ({"clip_start_sec": 10}, {"clip_end_sec": 10},                               # both ends or neither
                {"clip_start_sec": 40, "clip_end_sec": 40}, {"clip_start_sec": 50, "clip_end_sec": 40},
                {"clip_start_sec": 0, "clip_end_sec": P.CARD_MAX_CLIP_SEC + 1},              # one explanation, not the whole video
                {"clip_start_sec": P.CARD_MAX_CLIP_AT_SEC, "clip_end_sec": P.CARD_MAX_CLIP_AT_SEC + 5},
                {"media_index": P.CARD_MAX_MEDIA}, {"media_index": -1}, {"from_card_id": 0}, {"from_card_id": True}):
        with pytest.raises(ValueError):
            cards._item({"exercise": "x", **bad}, "main")


def test_plan_items_keep_the_explanation_marks():
    raw = {"phase": "main", "card_id": 3, "from_card_id": 9, "clip_start_sec": 5, "clip_end_sec": 20, "media_index": 1, "x": 1}
    assert plans.card_marks(raw) == {k: v for k, v in raw.items() if k != "x"}
    assert plans.card_marks({"from_card_id": True, "clip_start_sec": "5"}) == {}


def test_default_weekdays_spread_over_the_week():
    days = [{"card_id": i} for i in range(1, 4)]
    assert card_plans.weekdays(days) == list(P.CARD_PLAN_WEEKDAYS[3])
    assert card_plans.weekdays([{"card_id": 1, "day_of_week": 3}, {"card_id": 2}, {"card_id": 3}]) == [3, 1, 5]   # a given day stays
    assert card_plans.weekdays(days, [2, 4, 6]) == [2, 4, 6]
    for bad in ([1, 2], [1, 1, 2], [0, 1, 2], [1, 2, 8]):
        with pytest.raises(ValueError):
            card_plans.weekdays(days, bad)
    for n, on in P.CARD_PLAN_WEEKDAYS.items():   # the table itself: n different weekdays for n training days
        assert len(on) == n == len(set(on)) and set(on) <= set(range(1, 8))


def test_tools_and_confirm_wiring():
    by = {t.name: t for t in TOOLS}
    assert PLAN_TOOLS <= set(by) and {by[n].group for n in PLAN_TOOLS} == {"training_cards"} and all(by[n].writes for n in PLAN_TOOLS)
    asks = json.loads((ROOT / "assistant/.claude/settings.json").read_text(encoding="utf-8"))["permissions"]["ask"]
    for name in PLAN_TOOLS:   # deleting a plan asks first, in the app and in the butler workspace; saving and following run
        undo = name == "delete_card_plan"
        assert (name in ai_params.ALWAYS_CONFIRM) is undo and (f"mcp__body-engine__{name}" in asks) is undo
    # the built-in AI: every card tool, none of them in its own whitelist (they come only with the flag)
    group = {t.name for t in TOOLS if t.group == "training_cards"}
    assert set(card_tools.BUILT_IN_AI) == group - set(card_tools.CREATOR_TOOLS) and set(card_tools.CREATOR_TOOLS) <= group
    assert not set(card_tools.BUILT_IN_AI) & set(fallback.TOOL_NAMES)
    reach = {t.name for t in fallback.tools(card_tools.BUILT_IN_AI)}
    assert reach == set(fallback.TOOL_NAMES) | set(card_tools.BUILT_IN_AI)


# ---------------------------------------------------------------- server
@pytest.fixture(scope="module")
def dsn():
    if TEST_DB in ("body", ""):
        pytest.exit("the test DB must not be the production DB")
    try:
        admin = psycopg.connect(Settings(db_name="postgres").dsn, autocommit=True)
    except Exception as e:
        pytest.skip(f"cannot connect to Postgres: {e}")
    with admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        admin.execute(f'CREATE DATABASE "{TEST_DB}"')
    dsn = Settings(db_name=TEST_DB).dsn
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        migrate(conn)
    return dsn


@pytest.fixture()
def conn(dsn):
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        yield c


def _ex(slug, sets=3):
    return {"exercise": slug, "sets": sets, "rep_low": 8, "rep_high": 12, "rest_sec": 90, "duration_sec": None, "weight_kg": None,
            "note": None}


@pytest.fixture(scope="module")
def world(dsn):
    """A has a weekly plan of their own, one banned exercise and three combos of a creator (chest, back, legs); B may view A's
    training (a share) and has nothing."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        ids = {n: conn.execute("INSERT INTO users (display_name, role) VALUES (%s, %s) RETURNING id",
                               (n, "owner" if n == "A" else "member")).fetchone()["id"] for n in ("A", "B")}
        tok = {n: auth.create_token(conn, ids[n], "web", ["read", "write"]) for n in ids}
        conn.execute("INSERT INTO shares (owner_id, viewer_id, scopes) VALUES (%s, %s, %s)", (ids["A"], ids["B"], ["training"]))
        conn.execute("""INSERT INTO exercise_meta (user_id, exercise_ref, name_zh, status, reason)
                        VALUES (%s, 'upright_row', '直立划船', 'banned', '示例原因')""", (ids["A"],))
        plans.save_plan(conn, ids["A"], split_type="custom", name="自己的计划（示例）", sync_sparky=False,
                        days=[{"day_of_week": 2, "name": "上肢（示例）", "exercises": [_ex("machine_chest_press", 4)]}])
        cid = {}
        cid["chest"] = cards.save(conn, ids["A"], card("胸（示例）"))["card"]["id"]
        cid["back"] = cards.save(conn, ids["A"], card("背（示例）", main=[{"exercise": "lat_pulldown", "sets": 4, "note": "先沉肩（示例要点）"},
                                                                          {"exercise": "seated_cable_row_close", "sets": 3}]))["card"]["id"]
        cid["legs"] = cards.save(conn, ids["A"], card("腿（示例）", main=[{"exercise": "seated_leg_extension", "sets": 4}]))["card"]["id"]
    return ids, tok, cid


def _plan(conn, uid, cid, name="三分化（示例）", **over):
    return card_plans.save(conn, uid, {"name": name, "creator": CREATOR, "platform": "douyin",
                                       "days": [{"card_id": cid["chest"]}, {"card_id": cid["back"]}, {"card_id": cid["legs"]}], **over})


def _active(conn, uid):
    return plans._active_plan_row(conn, uid)


def test_card_keeps_the_explanation_and_lists_its_body_parts(conn, world):
    ids, _, cid = world
    got = cards.get(conn, ids["A"], cid["chest"])["card"]
    press = got["main"][0]
    assert (press["note"], press["clip_start_sec"], press["clip_end_sec"], press["media_index"]) == ("肩胛收紧（示例要点）", 30, 75, 0)
    assert "clip_start_sec" not in got["main"][1] and "from" not in press
    rows = {r["title"]: r for r in cards.list_cards(conn, ids["A"])}
    assert rows["胸（示例）"]["groups"][0] == "chest" and rows["背（示例）"]["groups"] == ["back"] and rows["腿（示例）"]["groups"] == ["legs"]
    assert "from_creators" not in rows["胸（示例）"]


def test_my_combo_credits_the_cards_its_exercises_came_from(conn, world):
    ids, _, cid = world
    a = ids["A"]
    mine = card("我的胸背（示例）", creator=None, main=[
        {"exercise": "machine_chest_press", "sets": 4, "from_card_id": cid["chest"], "clip_start_sec": 30, "clip_end_sec": 75},
        {"exercise": "lat_pulldown", "sets": 4, "from_card_id": cid["back"]},
        {"exercise": "dumbbell_lateral_raise", "sets": 3}])
    with pytest.raises(ValueError, match="from_card_id"):   # an unknown card, and another user's, answer the same way
        cards.save(conn, a, {**mine, "main": [{"exercise": "lat_pulldown", "from_card_id": 999999}]})
    with pytest.raises(ValueError, match="from_card_id"):
        cards.save(conn, ids["B"], mine)
    saved = cards.save(conn, a, mine)["card"]
    assert saved["creator"] is None
    first, second, third = saved["main"]
    assert first["from"] == {"card_id": cid["chest"], "title": "胸（示例）", "creator": CREATOR, "platform": "douyin"}
    assert second["from"]["card_id"] == cid["back"] and "from" not in third
    row = next(r for r in cards.list_cards(conn, a) if r["id"] == saved["id"])
    assert row["from_creators"] == [CREATOR] and row["creator"] is None
    # into the weekly plan: each exercise still says which card its explanation belongs to
    cards.add_to_plan(conn, a, saved["id"], day_of_week=6, sync_sparky=False)
    day = next(d for d in _active(conn, a)["days"] if d["day_of_week"] == 6)
    marks = [(x.get("card_id"), x.get("from_card_id")) for x in day["exercises"] if x.get("phase") == "main"]
    assert marks == [(saved["id"], cid["chest"]), (saved["id"], cid["back"]), (saved["id"], None)]
    # the source card is deleted later: the combo stays, the credit goes
    extra = cards.save(conn, a, card("临时来源（示例）"))["card"]["id"]
    combo = cards.save(conn, a, card("临时组合（示例）", creator=None, main=[{"exercise": "lat_pulldown", "from_card_id": extra}]))["card"]["id"]
    cards.delete(conn, a, extra)
    assert "from" not in cards.get(conn, a, combo)["card"]["main"][0]
    conn.rollback()


def test_save_a_creators_plan(conn, world):
    ids, _, cid = world
    a = ids["A"]
    out = _plan(conn, a, cid)
    plan = out["plan"]
    assert out["saved"] and not out["updated"] and plan["per_week"] == 3 and plan["following"] is False
    assert [(d["card_id"], d["title"], d["day_of_week"]) for d in plan["days"]] == [
        (cid["chest"], "胸（示例）", 1), (cid["back"], "背（示例）", 3), (cid["legs"], "腿（示例）", 5)]   # the default spread
    with pytest.raises(ValueError, match="同名"):
        _plan(conn, a, cid)
    again = _plan(conn, a, cid, plan_id=plan["id"], notes="示例备注", days=[{"card_id": cid["legs"], "day_of_week": 6}])
    assert again["updated"] and again["plan"]["id"] == plan["id"] and again["plan"]["per_week"] == 1 and again["plan"]["days"][0]["day_of_week"] == 6
    assert [p["id"] for p in card_plans.list_plans(conn, a, creator="示例博主")] == [plan["id"]]
    assert card_plans.list_plans(conn, a, creator="没有这位") == [] and card_plans.list_plans(conn, ids["B"]) == []
    for bad in ({"days": []}, {"days": [{"card_id": cid["chest"]}] * 8}, {"days": [{"card_id": 999999}]}, {"name": ""}, {"creator": ""},
                {"platform": "nope"}, {"days": [{"card_id": cid["chest"], "day_of_week": 2}, {"card_id": cid["back"], "day_of_week": 2}]}):
        with pytest.raises(ValueError):
            _plan(conn, a, cid, **{"name": "另一套（示例）", **bad})
    with pytest.raises(ValueError):   # B has no such cards
        _plan(conn, ids["B"], cid)
    with pytest.raises(LookupError):  # and cannot touch A's plan
        card_plans.delete(conn, ids["B"], plan["id"])
    conn.rollback()


def test_plan_limit_per_user(conn, world, monkeypatch):
    ids, _, cid = world
    monkeypatch.setattr(P, "CARD_PLAN_MAX_PER_USER", 1)
    _plan(conn, ids["A"], cid)
    with pytest.raises(ValueError, match="最多"):
        _plan(conn, ids["A"], cid, name="第二套（示例）")
    conn.rollback()


def test_follow_writes_the_weekly_plan_and_ends_with_it(conn, world):
    ids, _, cid = world
    a = ids["A"]
    before = _active(conn, a)["id"]
    pid = _plan(conn, a, cid)["plan"]["id"]
    out = card_plans.follow(conn, a, pid, sync_sparky=False)
    week = _active(conn, a)
    assert out["followed"] and out["weekly_plan_id"] == week["id"] != before and out["plan"]["following"] is True
    assert week["name"] == f"{CREATOR} · 三分化（示例）" and [d["day_of_week"] for d in week["days"]] == [1, 3, 5]
    assert [d["name"] for d in week["days"]] == ["胸（示例）", "背（示例）", "腿（示例）"] and len(out["rest_days"]) == 4
    chest = week["days"][0]["exercises"]
    assert [x.get("phase") for x in chest] == ["warmup", "main", "main"] and {x["card_id"] for x in chest} == {cid["chest"]}
    assert out["volume_by_group"]["chest"]["direct_sets"] == 4   # the warm-up is not working volume
    # the day's session (what the phone's training page reads) says which card each exercise came from
    monday = plans._user_today(conn, a) + timedelta(days=(8 - plans._user_today(conn, a).isoweekday()) % 7 or 7)
    rows = [x for p in session_log.view(conn, a, a, monday)["sessions"] for x in p["exercises"]]
    assert rows and {x["card_id"] for x in rows} == {cid["chest"]} and [x["phase"] for x in rows] == ["warmup", "main", "main"]
    page = card_plans.overview(conn, a)
    creator = page["creators"][0]
    assert (creator["creator"], creator["following"], creator["per_week"], creator["card_count"]) == (CREATOR, True, 3, 3)
    assert set(creator["groups"]) >= {"chest", "back", "legs"} and creator["plans"][0]["following"] and page["mine"] == []
    assert {c["title"]: [p["day_of_week"] for p in c["in_plan"]] for c in creator["cards"]} == {"胸（示例）": [1], "背（示例）": [3], "腿（示例）": [5]}
    # the user's own weekdays for this follow are remembered by the plan
    out = card_plans.follow(conn, a, pid, on=[2, 4, 6], sync_sparky=False)
    assert [d["day_of_week"] for d in out["plan"]["days"]] == [2, 4, 6] == [d["day_of_week"] for d in _active(conn, a)["days"]]
    assert [d["day_of_week"] for d in card_plans.get(conn, a, pid)["days"]] == [2, 4, 6]
    with pytest.raises(ValueError):
        card_plans.follow(conn, a, pid, on=[2, 2, 6], sync_sparky=False)
    # a second plan of the same creator takes over; then any other weekly plan ends the follow without touching the plans
    other = _plan(conn, a, cid, name="两天版（示例）", days=[{"card_id": cid["chest"]}, {"card_id": cid["back"]}])["plan"]["id"]
    card_plans.follow(conn, a, other, sync_sparky=False)
    state = {p["id"]: p["following"] for p in card_plans.list_plans(conn, a)}
    assert state == {pid: False, other: True} and [d["day_of_week"] for d in _active(conn, a)["days"]] == list(P.CARD_PLAN_WEEKDAYS[2])
    plans.save_plan(conn, a, split_type="custom", name="换回自己的（示例）", sync_sparky=False,
                    days=[{"day_of_week": 2, "name": "上肢（示例）", "exercises": [_ex("machine_chest_press", 4)]}])
    assert not any(p["following"] for p in card_plans.list_plans(conn, a)) and not card_plans.overview(conn, a)["creators"][0]["following"]
    with pytest.raises(LookupError):
        card_plans.follow(conn, ids["B"], pid, sync_sparky=False)
    conn.rollback()


def test_a_banned_exercise_stops_the_follow_before_anything_is_written(conn, world):
    ids, _, cid = world
    a = ids["A"]
    bad = cards.save(conn, a, card("肩（示例）", main=[{"exercise": "upright_row", "sets": 3}]))["card"]["id"]
    pid = _plan(conn, a, cid, name="带禁用（示例）", days=[{"card_id": cid["chest"]}, {"card_id": bad}])["plan"]["id"]
    before = _active(conn, a)["id"]
    with pytest.raises(PermissionError, match="直立划船"):
        card_plans.follow(conn, a, pid, sync_sparky=False)
    assert _active(conn, a)["id"] == before and card_plans.get(conn, a, pid)["following"] is False
    out = card_plans.follow(conn, a, pid, auto_swap_banned=True, sync_sparky=False)
    assert out["followed"] and out["auto_swapped"][0]["card"] == "肩（示例）"
    slugs = [x["slug"] for d in _active(conn, a)["days"] for x in d["exercises"]]
    assert "upright_row" not in slugs
    conn.rollback()


def test_a_deleted_combo_leaves_its_plans(conn, world):
    ids, _, cid = world
    a = ids["A"]
    extra = cards.save(conn, a, card("手臂（示例）", main=[{"exercise": "dumbbell_lateral_raise", "sets": 3}]))["card"]["id"]
    both = _plan(conn, a, cid, name="两张（示例）", days=[{"card_id": cid["chest"]}, {"card_id": extra}])["plan"]["id"]
    only = _plan(conn, a, cid, name="一张（示例）", days=[{"card_id": extra}])["plan"]["id"]
    cards.delete(conn, a, extra)
    assert [d["card_id"] for d in card_plans.get(conn, a, both)["days"]] == [cid["chest"]]
    with pytest.raises(LookupError):   # a plan without a combo is no plan
        card_plans.get(conn, a, only)
    assert card_plans.delete(conn, a, both)["deleted"]["id"] == both
    conn.rollback()


def set_flag(dsn, mode):
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        flags.set_flag(c, FLAG, mode, actor="test")
    flags.invalidate()


def test_ai_tools_behind_the_flag_and_the_built_in_ai(conn, world, dsn):
    ids, _, cid = world
    a = ids["A"]
    set_flag(dsn, "off")
    for name in sorted(PLAN_TOOLS):
        with pytest.raises(flags.FlagOff):
            run_tool(conn, a, "test", name, {"plan_id": 1, "name": "x", "creator": "y", "days": [{"card_id": cid["chest"]}]})
    assert card_tools.built_in_extra(conn, a) == ()
    reach = {t.name for t in chat._tool_sets(conn, a, {"kind": fallback.KIND, "id": None})[0]}
    assert not reach & set(card_tools.BUILT_IN_AI)                       # flag off: the built-in AI has no card tool
    set_flag(dsn, "all")
    try:
        reach = {t.name for t in chat._tool_sets(conn, a, {"kind": fallback.KIND, "id": None})[0]}
        assert set(card_tools.BUILT_IN_AI) <= reach and "get_ecg_list" not in reach   # the card tools, nothing else new
        saved = run_tool(conn, a, "test", "save_card_plan", {"name": "三分化（示例）", "creator": CREATOR, "platform": "douyin",
                                                              "days": [{"card_id": cid["chest"]}, {"card_id": cid["back"]}]})
        pid = saved["plan"]["id"]
        listed = run_tool(conn, a, "test", "get_training_cards", {"creator": CREATOR})
        assert [p["id"] for p in listed["plans"]] == [pid] and listed["count"] == 3
        out = run_tool(conn, a, "test", "follow_card_plan", {"plan_id": pid, "weekdays": [2, 5]})
        assert out["followed"] and [d["day_of_week"] for d in out["plan"]["days"]] == [2, 5]
        with pytest.raises(ValueError):   # someone else's plan and a missing one answer the same way
            run_tool(conn, ids["B"], "test", "follow_card_plan", {"plan_id": pid})
        with pytest.raises(ValueError):
            run_tool(conn, ids["B"], "test", "delete_card_plan", {"plan_id": pid})
        assert run_tool(conn, a, "test", "delete_card_plan", {"plan_id": pid})["deleted"]["id"] == pid
    finally:
        set_flag(dsn, "off")
    conn.rollback()


# ---------------------------------------------------------------- HTTP
@pytest.fixture(scope="module")
def client(dsn):
    api.pool = ConnectionPool(dsn, kwargs={"row_factory": dict_row}, min_size=1, max_size=3, open=True)
    yield TestClient(api.app, base_url="https://testserver")
    api.pool.close()


def H(token: str, lang: str = "zh") -> dict:
    return {"Authorization": f"Bearer {token}", "X-Body-Lang": lang, **CSRF}


def test_http_behind_flag_self_only(client, world, dsn):
    ids, tok, cid = world
    base = "/v1/users/me/training"
    body = {"name": "接口计划（示例）", "creator": CREATOR, "platform": "douyin",
            "days": [{"card_id": cid["chest"]}, {"card_id": cid["back"], "day_of_week": 4}]}
    set_flag(dsn, "off")
    assert client.get(f"{base}/follow", headers=H(tok["A"])).status_code == 404
    assert client.post(f"{base}/card-plans", headers=H(tok["A"]), json=body).status_code == 404
    set_flag(dsn, "all")
    try:
        r = client.post(f"{base}/card-plans", headers=H(tok["A"]), json=body)
        assert r.status_code == 200 and r.json()["saved"], r.text
        pid = r.json()["plan"]["id"]
        assert client.post(f"{base}/card-plans", headers=H(tok["A"]), json=body).status_code == 422                 # the same name again
        assert client.post(f"{base}/card-plans", headers=H(tok["A"]), json={**body, "name": "x", "days": []}).status_code == 422
        assert client.post(f"{base}/card-plans", headers=H(tok["A"]), json={**body, "name": "y", "surprise": 1}).status_code == 422
        r = client.put(f"{base}/card-plans/{pid}", headers=H(tok["A"]), json={**body, "notes": "示例备注"})
        assert r.status_code == 200 and r.json()["updated"] and r.json()["plan"]["notes"] == "示例备注"
        page = client.get(f"{base}/follow", headers=H(tok["A"], "en")).json()
        creator = page["creators"][0]
        assert creator["creator"] == CREATOR and creator["platform_name"] == "Douyin" and creator["per_week"] == 2 and not creator["following"]
        assert creator["plans"][0]["days"][1]["weekday"].startswith("Thu") and {"key": "douyin", "name": "Douyin"} in page["platforms"]
        # the explanation fields come back over HTTP too
        r = client.get(f"{base}/cards/{cid['chest']}", headers=H(tok["A"]))
        assert r.json()["card"]["main"][0]["clip_end_sec"] == 75
        # follow: 422 for weekdays that do not fit, then the week follows the plan
        assert client.post(f"{base}/card-plans/{pid}/follow", headers=H(tok["A"]), json={"weekdays": [1]}).status_code == 422
        r = client.post(f"{base}/card-plans/{pid}/follow", headers=H(tok["A"]), json={"weekdays": [2, 6], "sync_sparky": False})
        assert r.status_code == 200 and r.json()["plan"]["following"], r.text
        assert client.get(f"{base}/follow", headers=H(tok["A"])).json()["creators"][0]["following"] is True
        # nobody else: a viewer with the training share gets 403 on every route; in their own space the plan does not exist
        other = f"/v1/users/{ids['A']}/training"
        assert client.get(f"{other}/follow", headers=H(tok["B"])).status_code == 403
        assert client.post(f"{other}/card-plans", headers=H(tok["B"]), json=body).status_code == 403
        assert client.put(f"{other}/card-plans/{pid}", headers=H(tok["B"]), json=body).status_code == 403
        assert client.post(f"{other}/card-plans/{pid}/follow", headers=H(tok["B"]), json={}).status_code == 403
        assert client.delete(f"{other}/card-plans/{pid}", headers=H(tok["B"])).status_code == 403
        assert client.post(f"{base}/card-plans/{pid}/follow", headers=H(tok["B"]), json={}).status_code == 404
        assert client.get(f"{base}/follow", headers=H(tok["B"])).json()["creators"] == []
        # a banned exercise in one of the combos: 409 with the reason, in English when asked
        r = client.post(f"{base}/cards", headers=H(tok["A"]), json={"title": "禁用（示例）", "creator": CREATOR, "warmup": [],
                                                                    "main": [{"exercise": "upright_row", "sets": 3}]})
        bad = r.json()["card"]["id"]
        r = client.post(f"{base}/card-plans", headers=H(tok["A"]), json={**body, "name": "带禁用（示例）", "days": [{"card_id": bad}]})
        r = client.post(f"{base}/card-plans/{r.json()['plan']['id']}/follow", headers=H(tok["A"], "en"), json={"sync_sparky": False})
        assert r.status_code == 409 and "banned" in r.json()["detail"]
        assert client.delete(f"{base}/cards/{bad}", headers=H(tok["A"])).status_code == 200    # its one-combo plan goes with it
        assert client.delete(f"{base}/card-plans/{pid}", headers=H(tok["A"])).status_code == 200
        assert client.delete(f"{base}/card-plans/{pid}", headers=H(tok["A"])).status_code == 404
    finally:
        set_flag(dsn, "off")
