"""Training cards (docs/training-cards.md, rollout flag training_cards, migration 1240): a session in two phases (warm-up +
training) built on the exercise library, usually read by the user's AI from a creator's post, picked into the weekly plan.
- A card resolves against the library when written and again when read: slugs stored, "A + B" = a superset, unknown names kept
  with candidates, a restriction set later shows.
- Into the plan: a weekday every week (replace / add, or a new weekly plan when there is none) or one date as a session of its
  own; a banned exercise is refused unless swapped; the warm-up phase is not weekly working volume.
- Self-only (tools and HTTP), 404 / FlagOff with the flag off, the two undo tools ask first.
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
from body_engine.ai import params as ai_params, playbooks
from body_engine.assistant.tools import TOOLS, run_tool
from body_engine.config import Settings
from body_engine.db import migrate
from body_engine.rollout import flags
from body_engine.training import cards, params as P, plan_start, plans

ROOT = Path(__file__).resolve().parents[2]
TEST_DB = os.environ.get("BODY_TEST_DB_NAME_TRAINING_CARDS", "body_test_training_cards")
CSRF = {"X-Body-Web": "1"}
FLAG = "training_cards"
CARD_TOOLS = {"get_training_cards", "propose_training_card", "save_training_card", "add_card_to_plan", "remove_card_from_plan",
              "delete_training_card"}


def card(title="胸 + 肱三（示例）", **over) -> dict:
    """A fictional card: a two-move warm-up, then a press, a superset and a raise."""
    return {"title": title, "creator": "示例博主", "platform": "douyin", "source_kind": "video", "focus": "胸、肱三",
            "source_url": "https://example.com/post/1",
            "warmup": [{"exercise": "cable_face_pull", "sets": 2, "rep_low": 15, "rep_high": 15},
                       {"exercise": "machine_chest_press", "sets": 2, "rep_low": 12, "rep_high": 12, "note": "轻重量"}],
            "main": [{"exercise": "machine_chest_press", "sets": 4, "rep_low": 8, "rep_high": 12},
                     {"exercise": "lat_pulldown + seated_cable_row_close", "sets": 3, "rep_low": 10, "rep_high": 12},
                     {"exercise": "dumbbell_lateral_raise", "sets": 3, "rep_low": 12, "rep_high": 15}],
            **over}


# ---------------------------------------------------------------- pure
def test_item_defaults_and_validation():
    w, m = cards._item({"exercise": " 猫牛式 "}, "warmup"), cards._item({"exercise": "x", "rep_high": 10}, "main")
    assert (w["exercise"], w["sets"], w["rest_sec"]) == ("猫牛式", P.CARD_DEFAULTS["warmup"]["sets"], P.CARD_DEFAULTS["warmup"]["rest_sec"])
    assert (m["sets"], m["rep_low"], m["rep_high"]) == (P.CARD_DEFAULTS["main"]["sets"], 10, 10)   # one rep number = both ends
    for bad in ({"exercise": ""}, {"exercise": "x", "sets": 0}, {"exercise": "x", "rep_low": 12, "rep_high": 8},
                {"exercise": "x", "sets": True}, {"exercise": "x", "note": "n" * (P.CARD_MAX_ITEM_NOTE + 1)}, "x"):
        with pytest.raises(ValueError):
            cards._item(bad, "main")
    with pytest.raises(ValueError):
        cards._items([{"exercise": "x"}] * (P.CARD_MAX_ITEMS["warmup"] + 1), "warmup")


def test_card_fields_keep_attribution_only():
    f = cards._fields({"title": "  腿（示例） ", "platform": "Xiaohongshu", "source_kind": "image_text", "source_url": " https://example.com/p/2 "})
    assert (f["title"], f["platform"], f["source_kind"], f["source_url"]) == ("腿（示例）", "xiaohongshu", "image_text", "https://example.com/p/2")
    assert cards._fields({"title": "t"})["source_kind"] == "manual"
    for bad in ({"title": ""}, {"title": "t", "platform": "nope"}, {"title": "t", "source_kind": "audio"},
                {"title": "t", "source_url": "http://example.com/a"}, {"title": "t", "source_url": "https://example.com/a b"},
                {"title": "t" * (P.CARD_MAX_TITLE + 1)}):
        with pytest.raises(ValueError):
            cards._fields(bad)


def test_warmup_phase_is_not_working_volume():
    main = {"slug": "machine_chest_press", "primary_muscles": ["chest"], "secondary_muscles": [], "sets": 4, "category": "strength"}
    day = {"day_of_week": 1, "name": "示例", "exercises": [{**main, "sets": 2, "phase": "warmup"}, {**main, "phase": "main"}]}
    assert plans.is_warmup(day["exercises"][0]) and not plans.is_warmup(day["exercises"][1])
    assert plans.volume_summary([day])["chest"]["direct_sets"] == 4
    assert plan_start.session_groups({"exercises": [{**main, "phase": "warmup"}], "name": ""}) == set()
    assert plans.card_marks({"phase": "warmup", "card_id": "7", "x": 1}) == {"phase": "warmup", "card_id": 7}
    assert plans.card_marks({"phase": "nope"}) == {} and plans.card_marks("lat_pulldown") == {}


def test_tools_playbook_and_confirm_wiring():
    by = {t.name: t for t in TOOLS}
    assert CARD_TOOLS <= set(by) and {by[n].group for n in CARD_TOOLS} == {"training_cards"}
    assert {n for n in CARD_TOOLS if by[n].writes} == CARD_TOOLS - {"get_training_cards", "propose_training_card"}
    # taking a card out of the plan and deleting one ask first, in the app and in the butler workspace; the rest run directly
    asks = json.loads((ROOT / "assistant/.claude/settings.json").read_text(encoding="utf-8"))["permissions"]["ask"]
    for name in CARD_TOOLS:
        undo = name in {"remove_card_from_plan", "delete_training_card"}
        assert (name in ai_params.ALWAYS_CONFIRM) is undo and (f"mcp__body-engine__{name}" in asks) is undo
    assert "training_cards" in ai_params.GROUPS and FLAG in flags.FLAGS
    text = playbooks.text("card_from_post")
    assert all(f"`{n}`" in text for n in CARD_TOOLS - {"get_training_cards"}) and "card_from_post" in playbooks.NAMES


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


def _ex(slug, sets=3, lo=8, hi=12):
    return {"exercise": slug, "sets": sets, "rep_low": lo, "rep_high": hi, "rest_sec": 90, "duration_sec": None, "weight_kg": None,
            "note": None}


@pytest.fixture(scope="module")
def world(dsn):
    """A has a weekly plan (two sessions) and one banned exercise; B may view A's training (a share); C has no plan."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        ids = {n: conn.execute("INSERT INTO users (display_name, role) VALUES (%s, %s) RETURNING id",
                               (n, "owner" if n == "A" else "member")).fetchone()["id"] for n in ("A", "B", "C")}
        tok = {n: auth.create_token(conn, ids[n], "web", ["read", "write"]) for n in ids}
        conn.execute("INSERT INTO shares (owner_id, viewer_id, scopes) VALUES (%s, %s, %s)", (ids["A"], ids["B"], ["training"]))
        conn.execute("""INSERT INTO exercise_meta (user_id, exercise_ref, name_zh, status, reason)
                        VALUES (%s, 'upright_row', '直立划船', 'banned', '示例原因')""", (ids["A"],))
        today = plans._user_today(conn, ids["A"])
        dow = today.isoweekday()
        plans.save_plan(conn, ids["A"], split_type="custom", name="卡片测试计划", sync_sparky=False,
                        days=[{"day_of_week": dow, "name": "上肢（示例）", "exercises": [_ex("machine_chest_press", 4)]},
                              {"day_of_week": dow % 7 + 1, "name": "下肢（示例）", "exercises": [_ex("seated_leg_extension")]}])
    return ids, tok, today


def _days(conn, uid):
    return plans._active_plan_row(conn, uid)["days"]


def _next_week_day(conn, uid, today, dow):
    wk = plans.get_week_plan(conn, uid, uid, today + timedelta(days=7), detail=False)
    return next(d for d in wk["days"] if d["day_of_week"] == dow)


def test_propose_resolves_against_the_library_and_writes_nothing(conn, world):
    ids, _, _ = world
    draft = card(warmup=[{"exercise": "face pull"}, {"exercise": "完全认不出的热身动作示例"}],
                 main=[{"exercise": "坐姿器械推胸", "sets": 4, "rep_low": 8, "rep_high": 12},
                       {"exercise": "lat_pulldown + seated_cable_row_close", "sets": 3, "rep_low": 10, "rep_high": 12},
                       {"exercise": "upright_row", "sets": 3, "rep_low": 12, "rep_high": 15}])
    out = cards.propose(conn, ids["A"], draft)
    c = out["card"]
    assert out["saved"] is False and c["id"] is None and out["ask_user_first"] == P.CARD_QUESTIONS
    assert c["platform_name"] == "抖音" and c["creator"] == "示例博主"
    # a name or an alias becomes the library's slug; a name the library does not know is kept as written
    assert c["warmup"][0]["exercise"] == "cable_face_pull" and c["main"][0]["exercise"] == "machine_chest_press"
    assert c["warmup"][1]["unresolved"] and c["warmup"][1]["exercise"] == "完全认不出的热身动作示例"
    assert out["unresolved"] == [{"phase": "warmup", "name": "完全认不出的热身动作示例", "candidates": c["warmup"][1]["candidates"]}]
    # "A + B" = a superset: two items sharing a group id of their phase, each with the prescription
    pair = [e for e in c["main"] if e.get("group")]
    assert [e["exercise"] for e in pair] == ["lat_pulldown", "seated_cable_row_close"] and {e["group"] for e in pair} == {"m-ss1"}
    assert all(e["sets_text"] == "3 × 10–12" for e in pair)
    # the user's own restriction shows, with safe alternatives, and stops the plan
    assert [b["exercise"] for b in out["banned"]] == ["upright_row"] and out["banned"][0]["reason"] == "示例原因"
    assert out["banned"][0]["alternatives"] and out["can_add_to_plan"] is False
    assert out["sets_by_group"] == {"back": 6, "chest": 4, "shoulders": 3}   # the training phase only
    assert conn.execute("SELECT count(*) AS n FROM training_cards").fetchone()["n"] == 0


def test_save_update_duplicate_and_list(conn, world):
    ids, _, _ = world
    a = ids["A"]
    saved = cards.save(conn, a, card())
    cid = saved["card"]["id"]
    assert saved["saved"] and not saved["updated"] and saved["can_add_to_plan"] and saved["card"]["created_by"] == "ai"
    row = conn.execute("SELECT * FROM training_cards WHERE id = %s", (cid,)).fetchone()
    assert row["user_id"] == a and [e["exercise"] for e in row["warmup"]] == ["cable_face_pull", "machine_chest_press"]
    assert set(row["main"][0]) == {"exercise", "sets", "rep_low", "rep_high", "rest_sec", "duration_sec", "note"}   # prescription only
    # the same post twice is an update, not a second card (title + creator, ignoring case and spaces)
    with pytest.raises(ValueError, match=str(cid)):
        cards.save(conn, a, card(title="胸 +  肱三（示例）"))
    assert cards.propose(conn, a, card())["same_name_card_id"] == cid
    other = cards.save(conn, a, card(title="腿（示例）", creator="另一位示例博主", platform="xiaohongshu", source_kind="image_text",
                                    warmup=[], main=[{"exercise": "seated_leg_extension", "sets": 3, "rep_low": 12, "rep_high": 15}]))
    conn.commit()   # updated_at is the transaction's time: the update below is a later change
    upd = cards.save(conn, a, {**card(notes="示例备注"), "card_id": cid})
    assert upd["updated"] and upd["card"]["id"] == cid and upd["card"]["notes"] == "示例备注"
    with pytest.raises(ValueError):   # renaming onto another card's title + creator
        cards.save(conn, a, {**card(title="腿（示例）", creator="另一位示例博主"), "card_id": cid})
    with pytest.raises(ValueError):   # a warm-up alone is not a card
        cards.save(conn, a, card(title="只有热身（示例）", main=[]))
    rows = cards.list_cards(conn, a)
    assert [r["id"] for r in rows] == [cid, other["card"]["id"]]   # newest change first
    assert rows[0]["warmup_count"] == 2 and rows[0]["main_count"] == 4 and rows[0]["main_names"][0] == "坐姿器械推胸"
    assert [r["id"] for r in cards.list_cards(conn, a, creator="另一位")] == [other["card"]["id"]]
    assert [r["id"] for r in cards.list_cards(conn, a, q="腿屈伸")] == [other["card"]["id"]]   # an exercise name finds the card
    assert cards.list_cards(conn, a, q="没有这个词示例") == []


def test_card_limit_per_user(conn, world, monkeypatch):
    ids, _, _ = world
    n = conn.execute("SELECT count(*) AS n FROM training_cards WHERE user_id = %s", (ids["A"],)).fetchone()["n"]
    monkeypatch.setattr(P, "CARD_MAX_PER_USER", n)
    with pytest.raises(ValueError):
        cards.save(conn, ids["A"], card(title="多出来的一张（示例）"))
    conn.rollback()


def test_a_restriction_set_later_shows_on_the_card(conn, world):
    ids, _, _ = world
    c = ids["C"]
    cid = cards.save(conn, c, card(title="肩（示例）", warmup=[], main=[{"exercise": "upright_row", "sets": 3, "rep_low": 12, "rep_high": 15}]))
    assert cid["can_add_to_plan"]   # C has no restriction yet
    conn.execute("""INSERT INTO exercise_meta (user_id, exercise_ref, name_zh, status, reason)
                    VALUES (%s, 'upright_row', '直立划船', 'banned', '示例原因')""", (c,))
    got = cards.get(conn, c, cid["card"]["id"])
    assert got["can_add_to_plan"] is False and got["card"]["main"][0]["status"] == "banned"
    conn.rollback()


def test_weekly_replace_add_and_readd(conn, world):
    ids, _, today = world
    a, dow = ids["A"], today.isoweekday()
    cid = next(r["id"] for r in cards.list_cards(conn, a) if r["title"] == "胸 + 肱三（示例）")
    res = cards.add_to_plan(conn, a, cid, day_of_week=dow, sync_sparky=False)
    assert res["added"] and res["scope"] == "weekly" and res["replaced"] == ["上肢（示例）"] and not res["created_plan"]
    days = _days(conn, a)
    assert [d["name"] for d in days if d["day_of_week"] == dow] == ["胸 + 肱三（示例）"]
    assert [d["name"] for d in days if d["day_of_week"] != dow] == ["下肢（示例）"]   # the other session is untouched
    exs = next(d for d in days if d["day_of_week"] == dow)["exercises"]
    assert [e["phase"] for e in exs] == ["warmup"] * 2 + ["main"] * 4 and {e["card_id"] for e in exs} == {cid}
    assert exs[0]["slug"] == "cable_face_pull" and exs[0]["name_zh"]   # stored like any plan item (catalog text included)
    # 4 working sets of chest: the 2 warm-up sets of the same machine are not weekly volume
    assert res["volume_by_group"]["chest"]["direct_sets"] == 4
    # every week: next week's page shows it as one session carrying the card's id and both phases
    day = _next_week_day(conn, a, today, dow)
    session = next(p for p in day["planned"] if p.get("card_id") == cid)
    assert session["name"] == "胸 + 肱三（示例）" and [e.get("phase") for e in session["exercises"]].count("warmup") == 2
    assert cards.get(conn, a, cid)["in_plan"] == [{"day_of_week": dow, "weekday": plans.WEEKDAY_ZH[dow], "session_name": "胸 + 肱三（示例）"}]
    # mode add puts a second card next to the first; adding the same card again replaces only its own session
    leg = next(r["id"] for r in cards.list_cards(conn, a) if r["title"] == "腿（示例）")
    res = cards.add_to_plan(conn, a, leg, day_of_week=dow, mode="add", sync_sparky=False)
    assert res["replaced"] == [] and [d["name"] for d in _days(conn, a) if d["day_of_week"] == dow] == ["胸 + 肱三（示例）", "腿（示例）"]
    cards.add_to_plan(conn, a, leg, day_of_week=dow, mode="add", sync_sparky=False)
    assert [d["name"] for d in _days(conn, a) if d["day_of_week"] == dow] == ["胸 + 肱三（示例）", "腿（示例）"]
    assert plans._active_plan_row(conn, a)["days_per_week"] == 2
    for bad in ({}, {"day_of_week": 1, "day": today}, {"day_of_week": 9}, {"day_of_week": 1, "mode": "merge"}):
        with pytest.raises(ValueError):
            cards.add_to_plan(conn, a, cid, sync_sparky=False, **bad)
    conn.rollback()


def test_no_plan_yet_a_card_starts_one(conn, world):
    ids, _, today = world
    c = ids["C"]
    cid = cards.save(conn, c, card(title="上肢（示例）"))["card"]["id"]
    with pytest.raises(ValueError):   # one date needs a weekly plan to sit next to
        cards.add_to_plan(conn, c, cid, day=today + timedelta(days=1))
    res = cards.add_to_plan(conn, c, cid, day_of_week=3, sync_sparky=False)
    row = plans._active_plan_row(conn, c)
    assert res["created_plan"] and res["plan_id"] == row["id"] and row["name"] == cards.PLAN_NAME_ZH and row["days_per_week"] == 1
    assert [d["name"] for d in row["days"]] == ["上肢（示例）"]
    # the plan's only session cannot be taken out (a plan has at least one training day)
    with pytest.raises(ValueError):
        cards.remove_from_plan(conn, c, cid, sync_sparky=False)


def test_banned_exercise_never_reaches_the_plan(conn, world):
    ids, _, today = world
    a, dow = ids["A"], today.isoweekday() % 7 + 1
    saved = cards.save(conn, a, card(title="肩 + 斜方（示例）", warmup=[],
                                     main=[{"exercise": "upright_row", "sets": 3, "rep_low": 12, "rep_high": 15},
                                           {"exercise": "dumbbell_lateral_raise", "sets": 3, "rep_low": 12, "rep_high": 15}]))
    cid = saved["card"]["id"]
    assert saved["saved"] and saved["can_add_to_plan"] is False   # the card may record it; the plan may not hold it
    before = json.dumps(_days(conn, a), sort_keys=True)
    for where in ({"day_of_week": dow}, {"day": today + timedelta(days=1)}):
        with pytest.raises(PermissionError, match="示例原因"):
            cards.add_to_plan(conn, a, cid, sync_sparky=False, **where)
    assert json.dumps(_days(conn, a), sort_keys=True) == before
    assert conn.execute("SELECT count(*) AS n FROM training_day_extras WHERE user_id = %s", (a,)).fetchone()["n"] == 0
    res = cards.add_to_plan(conn, a, cid, day_of_week=dow, mode="add", auto_swap_banned=True, sync_sparky=False)
    assert len(res["auto_swapped"]) == 1 and res["auto_swapped"][0]["reason"] == "示例原因"
    slugs = [e["slug"] for d in _days(conn, a) if cards._is_card_session(d, cid) for e in d["exercises"]]
    assert "upright_row" not in slugs and len(slugs) == 2
    conn.rollback()


def test_one_date_is_a_session_of_its_own_and_comes_out_again(conn, world):
    ids, _, today = world
    a = ids["A"]
    day = today + timedelta(days=7)   # the weekday that holds 上肢（示例） in the plan
    cid = next(r["id"] for r in cards.list_cards(conn, a) if r["title"] == "腿（示例）")
    res = cards.add_to_plan(conn, a, cid, day=day)
    assert res["scope"] == "day" and res["date"] == day.isoformat() and res["also_planned"] == ["上肢（示例）"]
    shown = next(d for d in plans.get_week_plan(conn, a, a, day, detail=False)["days"] if d["date"] == day)
    mine = [p for p in shown["planned"] if p.get("card_id") == cid]
    assert len(mine) == 1 and mine[0]["name"] == "腿（示例）" and mine[0]["added_for_day"]
    assert [e["slug"] for e in mine[0]["exercises"]] == ["seated_leg_extension"]
    assert _days(conn, a) == plans._active_plan_row(conn, a)["days"] and not any(cards._is_card_session(d, cid) for d in _days(conn, a))
    cards.add_to_plan(conn, a, cid, day=day)   # again: still one session, not two
    again = next(d for d in plans.get_week_plan(conn, a, a, day, detail=False)["days"] if d["date"] == day)
    assert len([p for p in again["planned"] if p.get("card_id") == cid]) == 1
    # the week before and after do not have it
    assert not [p for p in _next_week_day(conn, a, day, day.isoweekday())["planned"] if p.get("card_id") == cid]
    with pytest.raises(ValueError):   # a date outside the planning window, like any exercise added for a day
        cards.add_to_plan(conn, a, cid, day=today - timedelta(days=30))
    out = cards.remove_from_plan(conn, a, cid, day=day)
    assert out == {"removed": True, "scope": "day", "date": day.isoformat(), "card_id": cid}
    gone = next(d for d in plans.get_week_plan(conn, a, a, day, detail=False)["days"] if d["date"] == day)
    assert not [p for p in gone["planned"] if p.get("card_id") == cid]
    with pytest.raises(ValueError):
        cards.remove_from_plan(conn, a, cid, day=day)
    conn.rollback()


def test_remove_from_weekly_plan_and_delete(conn, world):
    ids, _, today = world
    a, dow = ids["A"], today.isoweekday()
    cid = next(r["id"] for r in cards.list_cards(conn, a) if r["title"] == "腿（示例）")
    cards.add_to_plan(conn, a, cid, day_of_week=dow, mode="add", sync_sparky=False)
    assert cards.in_plan(conn, a)[cid][0]["day_of_week"] == dow
    # deleting the card leaves the session that is already in the plan
    gone = cards.delete(conn, a, cid)
    assert gone["deleted"]["id"] == cid and gone["still_in_plan"][0]["day_of_week"] == dow
    assert any(cards._is_card_session(d, cid) for d in _days(conn, a))
    with pytest.raises(LookupError):
        cards.get(conn, a, cid)
    out = cards.remove_from_plan(conn, a, cid, sync_sparky=False)   # works for the deleted card's id too
    assert out["removed"] and [s["day_of_week"] for s in out["sessions"]] == [dow]
    assert not any(cards._is_card_session(d, cid) for d in _days(conn, a)) and len(_days(conn, a)) == 2
    with pytest.raises(ValueError):
        cards.remove_from_plan(conn, a, cid, sync_sparky=False)
    conn.rollback()


def test_cards_are_private(conn, world):
    ids, _, today = world
    a, b = ids["A"], ids["B"]
    cid = next(r["id"] for r in cards.list_cards(conn, a) if r["title"] == "胸 + 肱三（示例）")
    assert cards.list_cards(conn, b) == []   # even with a training share
    for call in (lambda: cards.get(conn, b, cid), lambda: cards.delete(conn, b, cid),
                 lambda: cards.save(conn, b, {**card(), "card_id": cid}),
                 lambda: cards.add_to_plan(conn, b, cid, day_of_week=1, sync_sparky=False)):
        with pytest.raises(LookupError):
            call()
    assert cards.propose(conn, b, card()).get("same_name_card_id") is None   # another user's title is not a duplicate
    assert cards.get(conn, a, cid)["card"]["title"] == "胸 + 肱三（示例）"


def set_flag(dsn, mode):
    with psycopg.connect(dsn, row_factory=dict_row) as c:
        flags.set_flag(c, FLAG, mode, actor="test")
    flags.invalidate()


def test_ai_tools_behind_the_flag(conn, world, dsn):
    ids, _, today = world
    a = ids["A"]
    set_flag(dsn, "off")
    for name in sorted(CARD_TOOLS):
        with pytest.raises(flags.FlagOff):
            run_tool(conn, a, "test", name, {"card_id": 1, **card()})
    set_flag(dsn, "all")
    try:
        draft = run_tool(conn, a, "test", "propose_training_card", card(title="背（示例）"))
        assert draft["saved"] is False and draft["can_add_to_plan"]
        saved = run_tool(conn, a, "test", "save_training_card", card(title="背（示例）"))
        cid = saved["card"]["id"]
        listed = run_tool(conn, a, "test", "get_training_cards", {"q": "背（示例）"})
        assert listed["count"] == 1 and listed["cards"][0]["id"] == cid
        assert run_tool(conn, a, "test", "get_training_cards", {"card_id": cid})["card"]["title"] == "背（示例）"
        day = (today + timedelta(days=2)).isoformat()
        out = run_tool(conn, a, "test", "add_card_to_plan", {"card_id": cid, "date": day})
        assert out["scope"] == "day" and out["date"] == day
        assert run_tool(conn, a, "test", "remove_card_from_plan", {"card_id": cid, "date": day})["removed"]
        with pytest.raises(ValueError):   # someone else's card and a missing one answer the same way
            run_tool(conn, ids["B"], "test", "get_training_cards", {"card_id": cid})
        with pytest.raises(ValueError):
            run_tool(conn, ids["B"], "test", "delete_training_card", {"card_id": cid})
        assert run_tool(conn, a, "test", "delete_training_card", {"card_id": cid})["deleted"]["id"] == cid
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
    ids, tok, today = world
    base = "/v1/users/me/training/cards"
    body = card(title="接口卡片（示例）")
    set_flag(dsn, "off")
    assert client.get(base, headers=H(tok["A"])).status_code == 404
    assert client.post(base, headers=H(tok["A"]), json=body).status_code == 404
    set_flag(dsn, "all")
    try:
        r = client.post(base, headers=H(tok["A"]), json=body)
        assert r.status_code == 200 and r.json()["saved"] and r.json()["card"]["created_by"] == "manual", r.text
        cid = r.json()["card"]["id"]
        r = client.get(base, headers=H(tok["A"], "en"))
        assert r.status_code == 200 and cid in [c["id"] for c in r.json()["cards"]]
        assert {"key": "douyin", "name": "Douyin"} in r.json()["platforms"] and r.json()["source_kinds"] == list(P.CARD_SOURCE_KINDS)
        r = client.get(f"{base}/{cid}", headers=H(tok["A"], "en"))
        assert r.status_code == 200 and r.json()["card"]["main"][0]["name"] != "坐姿器械推胸"   # English names when asked
        assert client.post(base, headers=H(tok["A"]), json=body).status_code == 422             # the same title + creator again
        assert client.post(base, headers=H(tok["A"]), json={**body, "title": "x", "main": []}).status_code == 422
        assert client.post(base, headers=H(tok["A"]), json={**body, "title": "y", "surprise": 1}).status_code == 422
        r = client.put(f"{base}/{cid}", headers=H(tok["A"]), json={**body, "notes": "示例备注"})
        assert r.status_code == 200 and r.json()["updated"] and r.json()["card"]["notes"] == "示例备注"
        # nobody else: a viewer with the training share gets 403 on every route, a stranger's id is a 404 for the owner of none
        other = f"/v1/users/{ids['A']}/training/cards"
        assert client.get(other, headers=H(tok["B"])).status_code == 403
        assert client.get(f"{other}/{cid}", headers=H(tok["B"])).status_code == 403
        assert client.post(other, headers=H(tok["B"]), json=body).status_code == 403
        assert client.delete(f"{other}/{cid}", headers=H(tok["B"])).status_code == 403
        assert client.post(f"{other}/{cid}/plan", headers=H(tok["B"]), json={"day_of_week": 1}).status_code == 403
        assert client.get(f"{base}/{cid}", headers=H(tok["B"])).status_code == 404   # B's own list has no such card
        assert client.get(base, headers=H(tok["B"])).json()["cards"] == []
        # into the plan and out again
        day = (today + timedelta(days=3)).isoformat()
        r = client.post(f"{base}/{cid}/plan", headers=H(tok["A"]), json={"day": day})
        assert r.status_code == 200 and r.json()["scope"] == "day", r.text
        assert client.post(f"{base}/{cid}/plan", headers=H(tok["A"]), json={}).status_code == 422
        assert client.post(f"{base}/{cid}/plan", headers=H(tok["A"]), json={"day_of_week": 8}).status_code == 422
        assert client.delete(f"{base}/{cid}/plan?day={day}", headers=H(tok["A"])).status_code == 200
        assert client.delete(f"{base}/{cid}/plan?day={day}", headers=H(tok["A"])).status_code == 422
        # a banned exercise: 409 with the reason, in English when asked
        r = client.post(base, headers=H(tok["A"]), json={**body, "title": "禁用（示例）", "warmup": [],
                                                         "main": [{"exercise": "upright_row", "sets": 3}]})
        bad = r.json()["card"]["id"]
        r = client.post(f"{base}/{bad}/plan", headers=H(tok["A"], "en"), json={"day": day})
        assert r.status_code == 409 and "banned" in r.json()["detail"]
        assert client.delete(f"{base}/{bad}", headers=H(tok["A"])).status_code == 200
        assert client.delete(f"{base}/{cid}", headers=H(tok["A"])).status_code == 200
        assert client.get(f"{base}/{cid}", headers=H(tok["A"])).status_code == 404
    finally:
        set_flag(dsn, "off")
