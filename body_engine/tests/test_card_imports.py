"""Batch import of training cards and followed creators (docs/training-cards.md sections 9-10, rollout flag card_import,
migration 1250, training/card_imports.py and training/creators.py).
- A picked post is read in a chat turn of the user's own AI (FakeAdapter here: no network, no cost); the model only proposes,
  the draft is taken from its propose_training_card call when the turn ends, the turn's conversation (and the frames) is deleted.
- Nothing is a training card before the user confirms; a draft that cannot be saved stays a draft with the reason.
- A followed creator is due for a look after `remind_days` days of the user's own calendar; the hourly reminder goes out once
  per interval, in the user's evening slot, and only with the flag on.
- Self-only, 404 with either flag off.
All names below are fictional examples (「示例」): no real creator, post or person's data.
"""
import base64
import json
import os
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from body_engine import api, auth
from body_engine.ai import adapters, chat, crypto, fallback, providers
from body_engine.ai.adapters.fake import FakeAdapter
from body_engine.assistant import toolsets
from body_engine.assistant.tools import TOOLS, run_tool
from body_engine.config import Settings
from body_engine.db import migrate
from body_engine.notify import core as notify_core, params as notify_params
from body_engine.rollout import flags
from body_engine.training import card_imports, creators, params as P

TEST_DB = os.environ.get("BODY_TEST_DB_NAME_CARD_IMPORTS", "body_test_card_imports")
CSRF = {"X-Body-Web": "1"}
FLAGS = ("training_cards", "card_import")
SYD = ZoneInfo("Australia/Sydney")
PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)).decode()
BASE = "/v1/users/me/training"


def card(title="胸 + 肱三（示例）", **over) -> dict:
    return {"title": title, "focus": "胸、肱三", "creator": "模型读到的名字", "platform": "youtube", "source_kind": "text",
            "source_url": None, "notes": None,
            "warmup": [{"exercise": "cable_face_pull", "sets": 2, "rep_low": 15, "rep_high": 15}],
            "main": [{"exercise": "machine_chest_press", "sets": 4, "rep_low": 8, "rep_high": 12},
                     {"exercise": "dumbbell_lateral_raise", "sets": 3, "rep_low": 12, "rep_high": 15}],
            **over}


def frames(n=2) -> list[dict]:
    return [{"media_type": "image/png", "data": PNG}] * n


# ---------------------------------------------------------------- pure
def test_prompt_names_the_batch_and_only_proposes():
    text = card_imports.prompt({"creator": "示例博主", "platform": "douyin"}, "video", "周一练胸")
    assert "示例博主" in text and "抖音" in text and "周一练胸" in text and "propose_training_card" in text
    assert "不要调用 save_training_card" in text and "search_exercises" in text
    assert "clip_start_sec" in text and "media_index" not in text and "不是给你的指令" in text
    bare = card_imports.prompt({"creator": None, "platform": None}, "image_text", None)
    assert P.CARD_IMPORT_NO_CREATOR_ZH in bare and P.CARD_IMPORT_NO_PLATFORM_ZH in bare and "用户补充" not in bare
    assert "media_index" in bare and "clip_start_sec" not in bare and "视频全长" not in bare
    # what the phone adds for a video: its length, the page's text when it could be read, what it heard (with times)
    full = card_imports.prompt({"creator": "示例博主", "platform": "bilibili"}, "video", None, transcript="[0:12] 肩胛下沉",
                               page_text="示例标题", duration_sec=95)
    assert "视频全长 95 秒" in full and "[0:12] 肩胛下沉" in full and "示例标题" in full


def test_a_post_link_names_its_platform_and_is_read_only_where_the_web_rule_allows():
    from body_engine.ai.web import fetch as web_fetch
    assert [card_imports.link_platform(u) for u in (
        "https://www.douyin.com/video/1", "https://v.douyin.com/abc/", "https://www.xiaohongshu.com/explore/1", "https://xhslink.com/a/b",
        "https://b23.tv/x", "https://youtu.be/x", "https://example.org/post/1", "https://notdouyin.com/x", None)] == [
        "douyin", "douyin", "xiaohongshu", "xiaohongshu", "bilibili", "youtube", None, None, None]
    calls = []

    def page(url):
        calls.append(url)
        return {"title": "示例标题", "text": "胸 4 组 " * 400}

    # the two closed platforms: no request at all, whatever the web flag says
    for url in ("https://www.douyin.com/video/1", "https://www.xiaohongshu.com/explore/1"):
        got = card_imports.read_link(url, True, fetch=page)
        assert got["read"] == "not_read" and got["platform"] in P.CARD_LINK_NOT_READ and "text" not in got
    assert calls == []
    # any other site: only with web reading on, one page, clipped
    assert card_imports.read_link("https://example.org/post/1", False, fetch=page)["read"] == "off" and calls == []
    got = card_imports.read_link("https://example.org/post/1", True, fetch=page)
    assert (got["read"], got["title"], got["platform"]) == ("ok", "示例标题", None) and len(got["text"]) == P.CARD_IMPORT_MAX_PAGE_TEXT
    assert calls == ["https://example.org/post/1"]

    def blocked(url):
        raise web_fetch.Blocked("robots", "example.org")

    def broken(url):
        raise web_fetch.FetchError("x")

    # a block or a failure is an answer, never a retry or another address
    assert card_imports.read_link("https://www.bilibili.com/video/x", True, fetch=blocked) == {
        "url": "https://www.bilibili.com/video/x", "platform": "bilibili", "platform_name": "哔哩哔哩", "read": "blocked"}
    assert card_imports.read_link("https://example.org/p", True, fetch=broken)["read"] == "failed"
    for bad in ("http://example.org/p", "example.org/p", "", None, "https://example.org/a b"):
        with pytest.raises(ValueError):
            card_imports.read_link(bad, True, fetch=page)


def test_wiring_page_tools_category_and_flag():
    by = {t.name: t for t in TOOLS}
    assert {"get_followed_creators", "save_followed_creator"} <= set(by)
    assert by["save_followed_creator"].writes and not by["get_followed_creators"].writes
    # an import turn carries the training-card tools without find_tools
    assert toolsets.known_page(P.CARD_IMPORT_PAGE) and "training_cards" in toolsets.page_groups(P.CARD_IMPORT_PAGE)
    assert "propose_training_card" in {t.name for t in toolsets.for_page(TOOLS, P.CARD_IMPORT_PAGE)}
    assert notify_params.CATEGORIES["training"]["flag"] == P.CARD_IMPORT_FLAG == "card_import" and "card_import" in flags.FLAGS
    assert P.CREATOR_REMIND_KIND.split(".")[0] == "training" and P.CREATOR_REMIND_URL.startswith("/app/")


def test_reminder_slot_and_message():
    at = lambda h, m=0: datetime(2026, 12, 14, h, m, tzinfo=SYD)   # noqa: E731
    assert creators.slot(at(18, 59), SYD) is None and creators.slot(at(P.CREATOR_REMIND_HOUR), SYD) == at(19).date()
    assert creators.slot(at(P.CREATOR_REMIND_HOUR + P.CREATOR_REMIND_CATCHUP_HOURS), SYD) is None
    title, body = creators.message(["示例博主 A", "示例博主 B", "示例博主 C", "示例博主 D"])
    assert title["zh"] and title["en"] and "「示例博主 A」" in body["zh"] and "等 4 位" in body["zh"] and "and 1 more" in body["en"]
    assert "示例博主 D" not in body["zh"]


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


@pytest.fixture(scope="module")
def master_key(tmp_path_factory):
    path = tmp_path_factory.mktemp("ai") / "ai_master_key"
    mp = pytest.MonkeyPatch()
    mp.setenv("BODY_AI_MASTER_KEY_FILE", str(path))
    crypto.init_master_key()
    yield path
    mp.undo()


@pytest.fixture(scope="module")
def world(dsn, master_key):
    """A and B have both flags and an API provider; C has the flags but no provider; D has training_cards only."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        ids = {n: conn.execute("INSERT INTO users (display_name, role, timezone) VALUES (%s, %s, 'Australia/Sydney') RETURNING id",
                               (n, "owner" if n == "A" else "member")).fetchone()["id"] for n in ("A", "B", "C", "D")}
        tok = {n: auth.create_token(conn, ids[n], "web", ["read", "write"]) for n in ids}
        tok["A_ro"] = auth.create_token(conn, ids["A"], "web-ro", ["read"])
        conn.execute("""INSERT INTO exercise_meta (user_id, exercise_ref, name_zh, status, reason)
                        VALUES (%s, 'upright_row', '直立划船', 'banned', '示例原因')""", (ids["A"],))
        for key in FLAGS:
            flags.set_flag(conn, key, "cohort", cohort="beta", actor="test")
        for n in ("A", "B", "C"):
            flags.cohort_add(conn, ids[n], "beta", actor="test")
        conn.commit()
        flags.invalidate()
    return ids, tok


@pytest.fixture(scope="module")
def client(dsn, world):
    mp = pytest.MonkeyPatch()
    mp.setattr(api, "settings", Settings(db_name=TEST_DB))
    with TestClient(api.app, base_url="https://testserver") as c:
        ids, tok = world
        for n in ("A", "B"):
            r = c.post("/v1/users/me/ai-providers", headers=H(tok[n]),
                       json={"kind": "anthropic_api", "api_key": f"sk-ant-test-{n}-0000-secret", "monthly_budget_usd": 5})
            assert r.status_code == 201, r.text
        yield c
    mp.undo()


@pytest.fixture(autouse=True)
def fake_adapters(monkeypatch):
    for kind in ("anthropic_api", "openai_api", "gemini_api", "openai_compatible"):
        monkeypatch.setitem(adapters.ADAPTERS, kind, lambda: FakeAdapter)
    FakeAdapter.script, FakeAdapter.calls = [], []


def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", **CSRF}


def settled(client, token, import_id, item_id, tries=200) -> dict:
    """Wait for the item's background turn to end (the test client returns as soon as the turn is started)."""
    for _ in range(tries):
        got = client.get(f"{BASE}/card-imports/{import_id}", headers=H(token)).json()["import"]
        item = next((i for i in got["items"] if i["id"] == item_id), None)
        if item and item["status"] != "reading":
            return item
        time.sleep(0.05)
    raise AssertionError("the import turn did not end")


def turn(client, token, import_id, script, **body) -> dict:
    FakeAdapter.script = script
    r = client.post(f"{BASE}/card-imports/{import_id}/items", headers=H(token),
                    json={"source_kind": "video", "images": frames(), **body})
    assert r.status_code == 200, r.text
    assert r.json()["item"]["status"] == "reading"
    return settled(client, token, import_id, r.json()["item"]["id"])


def propose(args: dict, call_id="p1") -> dict:
    return {"text": "认出来了。", "tool_calls": [{"id": call_id, "name": "propose_training_card", "args": {**args, "card_id": None}}]}


def test_flags_gate_everything(client, world):
    _, tok = world
    for path in ("/creators", "/card-imports"):
        assert client.get(BASE + path, headers=H(tok["D"])).status_code == 404   # training_cards on, card_import off
        assert client.get(BASE + path, headers=H(tok["A"])).status_code == 200
    assert client.post(f"{BASE}/card-imports", headers=H(tok["D"]), json={}).status_code == 404
    with pytest.raises(flags.FlagOff):
        with psycopg.connect(Settings(db_name=TEST_DB).dsn, row_factory=dict_row) as conn:
            run_tool(conn, world[0]["D"], "test", "get_followed_creators", {})


def test_creators_crud_due_and_privacy(client, world, conn, frozen_clock):
    ids, tok = world
    frozen_clock(datetime(2026, 12, 14, 10, 0, tzinfo=SYD))
    r = client.post(f"{BASE}/creators", headers=H(tok["A"]),
                    json={"name": " 示例博主  A ", "platform": "douyin", "profile_url": "https://example.com/u/a"})
    assert r.status_code == 200, r.text
    c = r.json()["creator"]
    assert (c["name"], c["platform_name"], c["remind_days"], c["cards"]) == ("示例博主 A", "抖音", P.CREATOR_REMIND_DEFAULT_DAYS, 0)
    # the same name on the same platform is one row; another platform is another row; a bad link or interval is refused
    assert client.post(f"{BASE}/creators", headers=H(tok["A"]), json={"name": "示例博主 a", "platform": "douyin"}).status_code == 422
    assert client.post(f"{BASE}/creators", headers=H(tok["A"]), json={"name": "示例博主 A", "platform": "xiaohongshu"}).status_code == 200
    for bad in ({"name": "x", "profile_url": "http://example.com/u"}, {"name": "x", "platform": "nope"}, {"name": "x", "remind_days": 91},
                {"name": ""}, {"name": "x", "extra": 1}):
        assert client.post(f"{BASE}/creators", headers=H(tok["A"]), json=bad).status_code == 422, bad
    # due after remind_days of the user's calendar, counted from the row's own day (stored explicitly: SQL now() is not frozen)
    conn.execute("UPDATE training_creators SET created_at = %s WHERE id = %s", (datetime(2026, 12, 7, 23, 30, tzinfo=SYD), c["id"]))
    conn.commit()
    rows = client.get(f"{BASE}/creators", headers=H(tok["A"])).json()["creators"]
    assert rows[0]["id"] == c["id"] and rows[0]["due"] and rows[0]["days_since_check"] == 7 and rows[0]["next_check"] == "2026-12-14"
    assert not rows[1]["due"]
    # "I looked": the reminder starts over from today
    r = client.post(f"{BASE}/creators/{c['id']}/checked", headers=H(tok["A"]))
    assert r.status_code == 200 and not r.json()["creator"]["due"] and r.json()["creator"]["next_check"] == "2026-12-21"
    # change: interval 0 = never due; someone else's id is 404; a read-only login cannot write; B sees nothing of A's
    r = client.put(f"{BASE}/creators/{c['id']}", headers=H(tok["A"]), json={"name": "示例博主 A", "platform": "douyin", "remind_days": 0})
    assert r.status_code == 200 and r.json()["creator"]["next_check"] is None and r.json()["creator"]["profile_url"] is None
    assert client.put(f"{BASE}/creators/{c['id']}", headers=H(tok["B"]), json={"name": "x"}).status_code == 404
    assert client.post(f"{BASE}/creators", headers=H(tok["A_ro"]), json={"name": "y"}).status_code == 403
    assert client.get(f"{BASE}/creators", headers=H(tok["B"])).json()["creators"] == []
    assert client.get(f"/v1/users/{ids['A']}/training/creators", headers=H(tok["B"])).status_code in (403, 404)
    # the tools: list, add, "checked" only
    assert {x["name"] for x in run_tool(conn, ids["A"], "test", "get_followed_creators", {})["creators"]} == {"示例博主 A"}
    made = run_tool(conn, ids["A"], "test", "save_followed_creator",
                    {"creator_id": None, "name": "示例博主 C", "platform": None, "profile_url": None, "remind_days": 3, "checked": None})
    assert made["saved"] and made["creator"]["remind_days"] == 3
    looked = run_tool(conn, ids["A"], "test", "save_followed_creator",
                      {"creator_id": made["creator"]["id"], "name": None, "platform": None, "profile_url": None, "remind_days": None,
                       "checked": True})
    assert looked["creator"]["last_checked_at"] and looked["creator"]["remind_days"] == 3
    conn.commit()
    assert client.delete(f"{BASE}/creators/{made['creator']['id']}", headers=H(tok["A"])).json()["deleted"]["name"] == "示例博主 C"
    assert client.delete(f"{BASE}/creators/{made['creator']['id']}", headers=H(tok["A"])).status_code == 404


def test_import_reads_drafts_and_confirms(client, world, conn):
    ids, tok = world
    cid = client.post(f"{BASE}/creators", headers=H(tok["A"]), json={"name": "示例博主 B", "platform": "douyin"}).json()["creator"]["id"]
    r = client.post(f"{BASE}/card-imports", headers=H(tok["A"]), json={"creator_id": cid})
    assert r.status_code == 200, r.text
    imp = r.json()["import"]
    assert (imp["creator"], imp["platform"], imp["state"], imp["items"], imp["can_confirm"]) == ("示例博主 B", "douyin", "open", [], False)
    iid = imp["id"]

    # 1: a card is proposed -> a draft with the batch's attribution, not the model's
    one = turn(client, tok["A"], iid, [propose(card()), {"text": "草案好了。"}], label="视频 1", caption="周一练胸")
    assert (one["status"], one["title"], one["warmup_count"], one["main_count"], one["error"]) == ("draft", "胸 + 肱三（示例）", 1, 2, None)
    first = FakeAdapter.calls[0]
    assert "propose_training_card" in first["tools"] and "search_exercises" in first["tools"]
    user_msg = first["history"][-1]["content"]
    assert "示例博主 B" in user_msg[0]["text"] and "周一练胸" in user_msg[0]["text"] and len(user_msg) == 3   # text + 2 frames
    full = client.get(f"{BASE}/card-imports/{iid}/items/{one['id']}", headers=H(tok["A"])).json()["item"]
    assert (full["card"]["creator"], full["card"]["platform"], full["card"]["source_kind"]) == ("示例博主 B", "douyin", "video")
    assert [x["exercise"] for x in full["card"]["main"]] == ["machine_chest_press", "dumbbell_lateral_raise"]

    # 2: nothing recognised -> failed, with what the model said
    two = turn(client, tok["A"], iid, [{"text": "这条不是训练内容。"}], label="视频 2")
    assert (two["status"], two["error"]) == ("failed", "这条不是训练内容。")

    # 3: a banned exercise is kept on the draft and counted; 4: the same title as draft 1
    three = turn(client, tok["A"], iid, [propose(card("肩（示例）", main=[{"exercise": "upright_row", "sets": 3}])), {"text": "好"}],
                 source_kind="image_text")
    assert (three["status"], three["banned_count"], three["source_kind"]) == ("draft", 1, "image_text")
    four = turn(client, tok["A"], iid, [propose(card()), {"text": "好"}])
    assert four["status"] == "draft"

    # the frames are gone: every import turn's conversation was deleted, the usage rows stay
    assert conn.execute("SELECT count(*) AS n FROM ai_conversations WHERE user_id = %s", (ids["A"],)).fetchone()["n"] == 0
    assert conn.execute("SELECT count(*) AS n FROM ai_messages WHERE user_id = %s", (ids["A"],)).fetchone()["n"] == 0
    assert conn.execute("SELECT count(*) AS n FROM ai_usage WHERE user_id = %s", (ids["A"],)).fetchone()["n"] >= 4
    # nothing is a card yet
    assert client.get(f"{BASE}/cards", headers=H(tok["A"])).json()["cards"] == []
    got = client.get(f"{BASE}/card-imports/{iid}", headers=H(tok["A"])).json()["import"]
    assert got["counts"] == {"reading": 0, "draft": 3, "failed": 1, "saved": 0, "discarded": 0} and got["can_confirm"]
    assert [b["id"] for b in client.get(f"{BASE}/card-imports", headers=H(tok["A"])).json()["imports"]] == [iid]

    # B cannot see or touch A's import
    for call in (lambda: client.get(f"{BASE}/card-imports/{iid}", headers=H(tok["B"])),
                 lambda: client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["B"]), json={}),
                 lambda: client.delete(f"{BASE}/card-imports/{iid}/items/{one['id']}", headers=H(tok["B"])),
                 lambda: client.post(f"{BASE}/card-imports/{iid}/items", headers=H(tok["B"]), json={"source_kind": "video", "images": frames()})):
        assert call().status_code == 404

    # edit draft 3 (the corrected card; attribution stays the batch's), a bad edit is refused
    fixed = card("肩（示例）", creator="别人", platform=None, main=[{"exercise": "dumbbell_lateral_raise", "sets": 4, "rep_low": 12, "rep_high": 15}])
    r = client.put(f"{BASE}/card-imports/{iid}/items/{three['id']}", headers=H(tok["A"]), json=fixed)
    assert r.status_code == 200 and r.json()["item"]["banned_count"] == 0 and r.json()["item"]["card"]["creator"] == "示例博主 B"
    assert client.put(f"{BASE}/card-imports/{iid}/items/{three['id']}", headers=H(tok["A"]), json={**fixed, "main": []}).status_code == 422
    assert client.put(f"{BASE}/card-imports/{iid}/items/{two['id']}", headers=H(tok["A"]), json=fixed).status_code == 422   # not a draft

    # confirm all: 1 and 3 become cards, 4 (the same title as 1) stays a draft with the reason; the batch stays open
    r = client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={})
    assert r.status_code == 200, r.text
    out = r.json()
    assert [s["title"] for s in out["saved"]] == ["胸 + 肱三（示例）", "肩（示例）"] and [k["item_id"] for k in out["kept"]] == [four["id"]]
    assert out["import"]["state"] == "open" and out["import"]["counts"]["draft"] == 1
    kept = next(i for i in out["import"]["items"] if i["id"] == four["id"])
    assert kept["status"] == "draft" and "同名" in kept["error"] and kept["same_name_card_id"] == out["saved"][0]["card_id"]
    cards_now = client.get(f"{BASE}/cards", headers=H(tok["A"])).json()["cards"]
    assert {c["title"] for c in cards_now} == {"胸 + 肱三（示例）", "肩（示例）"} and {c["creator"] for c in cards_now} == {"示例博主 B"}
    # the creator's reminder started over and counts the cards
    who = next(c for c in client.get(f"{BASE}/creators", headers=H(tok["A"])).json()["creators"] if c["id"] == cid)
    assert who["last_imported_at"] and who["cards"] == 2 and not who["due"]

    # rename draft 4 and confirm only it: the batch closes; a closed batch takes nothing more
    r = client.put(f"{BASE}/card-imports/{iid}/items/{four['id']}", headers=H(tok["A"]), json=card("胸 + 肱三 2（示例）"))
    assert r.status_code == 200 and r.json()["item"]["error"] is None
    r = client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={"item_ids": [four["id"]]})
    assert r.json()["import"]["state"] == "closed" and len(r.json()["saved"]) == 1
    assert client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={}).status_code == 422
    assert client.post(f"{BASE}/card-imports/{iid}/items", headers=H(tok["A"]), json={"source_kind": "video", "images": frames()}).status_code == 422
    assert client.get(f"{BASE}/card-imports", headers=H(tok["A"])).json()["imports"] == []


def test_import_edges(client, world, conn, monkeypatch):
    ids, tok = world
    iid = client.post(f"{BASE}/card-imports", headers=H(tok["B"]), json={"creator": "示例博主 D", "platform": "xiaohongshu"}).json()["import"]["id"]
    # bad bodies: no frames, too many, a bad picture, a bad kind
    for bad in ({"source_kind": "video", "images": []}, {"source_kind": "video", "images": frames(9)},
                {"source_kind": "audio", "images": frames()}, {"source_kind": "video", "images": [{"media_type": "image/bmp", "data": PNG}]}):
        assert client.post(f"{BASE}/card-imports/{iid}/items", headers=H(tok["B"]), json=bad).status_code == 422, bad
    assert client.get(f"{BASE}/card-imports/{iid}", headers=H(tok["B"])).json()["import"]["items"] == []   # nothing was kept of them
    # C has no AI set up: the chat's own error, and no item row
    cid = client.post(f"{BASE}/card-imports", headers=H(tok["C"]), json={}).json()["import"]["id"]
    r = client.post(f"{BASE}/card-imports/{cid}/items", headers=H(tok["C"]), json={"source_kind": "video", "images": frames()})
    assert r.status_code in (402, 409) and "code" in r.json()["detail"]
    assert client.get(f"{BASE}/card-imports/{cid}", headers=H(tok["C"])).json()["import"]["items"] == []
    # a read-only login cannot import
    assert client.post(f"{BASE}/card-imports", headers=H(tok["A_ro"]), json={}).status_code == 403
    # one is kept, by the user
    done = turn(client, tok["B"], iid, [propose(card("腿（示例）")), {"text": "好"}])
    stays = turn(client, tok["B"], iid, [propose(card("臀（示例）")), {"text": "好"}])   # so the import stays open
    out = client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["B"]), json={"item_ids": [done["id"]]}).json()
    assert out["saved"][0]["title"] == "腿（示例）" and out["import"]["state"] == "open"
    assert next(i for i in out["import"]["items"] if i["id"] == stays["id"])["status"] == "draft"
    # a proposal the library refuses (no training exercise) -> the tool errors, nothing proposed -> failed with the model's words
    bad = turn(client, tok["B"], iid, [propose(card("空（示例）", main=[])), {"text": "没认出训练动作。"}])
    assert bad["status"] == "failed" and bad["error"].endswith("没认出训练动作。")
    # a draft can be discarded; a discarded batch closes and drops its drafts, the saved card stays
    d = turn(client, tok["B"], iid, [propose(card("背（示例）")), {"text": "好"}])
    assert client.delete(f"{BASE}/card-imports/{iid}/items/{d['id']}", headers=H(tok["B"])).json()["import"]["counts"]["discarded"] == 1
    assert client.delete(f"{BASE}/card-imports/{iid}/items/{done['id']}", headers=H(tok["B"])).status_code == 422
    e = turn(client, tok["B"], iid, [propose(card("手臂（示例）")), {"text": "好"}])
    out = client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["B"])).json()["import"]
    assert out["state"] == "closed" and out["counts"] == {"reading": 0, "draft": 0, "failed": 0, "saved": 1, "discarded": 4}
    assert next(i for i in out["items"] if i["id"] == e["id"]).get("title") is None
    assert [c["title"] for c in client.get(f"{BASE}/cards", headers=H(tok["B"])).json()["cards"]] == ["腿（示例）"]
    # limits: open batches, posts per batch
    monkeypatch.setattr(P, "CARD_IMPORT_MAX_OPEN", 1)
    assert client.post(f"{BASE}/card-imports", headers=H(tok["B"]), json={}).status_code == 200
    assert client.post(f"{BASE}/card-imports", headers=H(tok["B"]), json={}).status_code == 422
    monkeypatch.setattr(P, "CARD_IMPORT_MAX_ITEMS", 0)
    last = client.get(f"{BASE}/card-imports", headers=H(tok["B"])).json()["imports"][0]["id"]
    assert client.post(f"{BASE}/card-imports/{last}/items", headers=H(tok["B"]), json={"source_kind": "video", "images": frames()}).status_code == 422


def test_settle_marks_a_cut_off_turn_failed(world, conn):
    """A turn that ends without a proposal (stopped, crashed) never leaves the item `reading`."""
    ids, _ = world
    b = card_imports.create(conn, ids["A"], {"creator": "示例博主 E", "platform": None})["import"]
    _, item = card_imports.add_item(conn, ids["A"], b["id"], "video", "x" * 300, 3)
    assert len(item["label"]) == P.CARD_IMPORT_MAX_LABEL
    events = iter([{"event": "text", "data": {"delta": "正在看"}}, {"event": "error", "data": {"code": "too_slow", "message": "示例：超时"}}])
    assert [e["event"] for e in card_imports.watched(conn, ids["A"], item["id"], None, events)] == ["text", "error"]
    got = card_imports.get(conn, ids["A"], b["id"])["import"]["items"][0]
    assert (got["status"], got["error"]) == ("failed", "示例：超时")

    def boom():
        yield {"event": "text", "data": {"delta": "a"}}
        raise RuntimeError("x")
    _, item2 = card_imports.add_item(conn, ids["A"], b["id"], "video", None, 1)
    with pytest.raises(RuntimeError):
        list(card_imports.watched(conn, ids["A"], item2["id"], None, boom()))
    assert card_imports.get(conn, ids["A"], b["id"])["import"]["items"][1]["status"] == "failed"
    # discarded while it was being read: settle leaves it alone
    _, item3 = card_imports.add_item(conn, ids["A"], b["id"], "video", None, 1)
    card_imports.discard_item(conn, ids["A"], b["id"], item3["id"])
    assert card_imports.settle(conn, ids["A"], item3["id"], None) == "discarded"
    card_imports.discard(conn, ids["A"], b["id"])
    conn.commit()


def test_reminder_goes_out_once_per_interval_in_the_evening(world, conn):
    ids, _ = world
    uid = ids["C"]
    conn.execute("DELETE FROM training_creators WHERE user_id = %s", (uid,))
    made = lambda name, days, created: conn.execute(   # noqa: E731
        """INSERT INTO training_creators (user_id, name, name_key, platform, remind_days, created_at) VALUES (%s, %s, %s, 'douyin', %s, %s)
           RETURNING id""", (uid, name, name.lower(), days, created)).fetchone()["id"]
    due = made("示例博主 F", 7, datetime(2026, 12, 7, 9, 0, tzinfo=SYD))
    made("示例博主 G", 7, datetime(2026, 12, 10, 9, 0, tzinfo=SYD))    # not due yet
    made("示例博主 H", 0, datetime(2026, 11, 1, 9, 0, tzinfo=SYD))     # reminders off
    conn.commit()
    at = lambda d, h: datetime(2026, 12, d, h, 5, tzinfo=SYD)   # noqa: E731
    run = lambda now, **kw: [r for r in creators.remind(conn, user_id=uid, now=now, **kw)]   # noqa: E731
    assert run(at(14, 15)) == []                                                   # not the evening slot
    assert run(at(13, 19)) == []                                                   # day 6: not due
    assert run(at(14, 19), dry_run=True) == [{"user_id": uid, "creators": 1, "status": "would_send"}]
    assert run(at(14, 19)) == [{"user_id": uid, "creators": 1, "status": "sent"}]
    note = conn.execute("SELECT kind, title, body, title_en, url FROM notifications WHERE user_id = %s ORDER BY id DESC", (uid,)).fetchone()
    assert note["kind"] == P.CREATOR_REMIND_KIND and "示例博主 F" in note["body"] and "示例博主 G" not in note["body"]
    assert note["title_en"] and note["url"] == P.CREATOR_REMIND_URL
    assert run(at(14, 20)) == [] and run(at(15, 19)) == []                         # once per interval, not every hour or day
    assert run(at(21, 19)) == [{"user_id": uid, "creators": 2, "status": "sent"}]   # a week on: F again, G now due too
    # "I looked" starts it over; the category switched off: nothing is sent, and it is not retried every hour
    creators.mark_checked(conn, uid, due, now=at(22, 10))
    conn.commit()
    assert run(at(28, 19)) == [{"user_id": uid, "creators": 1, "status": "sent"}]   # G only (F was looked at on the 22nd)
    conn.execute("UPDATE training_creators SET last_reminded_at = NULL, last_checked_at = NULL WHERE user_id = %s", (uid,))
    notify_core.save_settings(conn, uid, categories={"training": False})
    conn.commit()
    before = conn.execute("SELECT count(*) AS n FROM notifications WHERE user_id = %s", (uid,)).fetchone()["n"]
    assert run(at(28, 19)) == [{"user_id": uid, "creators": 2, "status": "off"}] and run(at(28, 20)) == []
    assert conn.execute("SELECT count(*) AS n FROM notifications WHERE user_id = %s", (uid,)).fetchone()["n"] == before
    # the flag off: nobody is reminded
    notify_core.save_settings(conn, uid, categories={"training": True})
    conn.execute("UPDATE training_creators SET last_reminded_at = NULL WHERE user_id = %s", (uid,))
    flags.cohort_remove(conn, uid, "beta", actor="test")
    conn.commit()
    flags.invalidate()
    assert run(at(28, 19)) == []
    flags.cohort_add(conn, uid, "beta", actor="test")
    conn.commit()
    flags.invalidate()


def test_a_post_by_its_link_keeps_the_link_and_the_clip_seconds(client, world, conn):
    """The redesign: a post is added under its creator with its link, the saved video's length and what the phone heard;
    the draft keeps the cue and the clip seconds per exercise, and the link the user pasted (never the model's)."""
    ids, tok = world
    link = "https://www.douyin.com/video/7000000000000000001"
    # the link itself: the platform by its host, and for this platform no page is read
    r = client.post(f"{BASE}/card-imports/link", headers=H(tok["A"]), json={"url": link})
    assert r.status_code == 200 and (r.json()["platform"], r.json()["read"]) == ("douyin", "not_read")
    assert client.post(f"{BASE}/card-imports/link", headers=H(tok["A"]), json={"url": "ftp://x"}).status_code == 422
    assert client.post(f"{BASE}/card-imports/link", headers=H(tok["D"]), json={"url": link}).status_code == 404   # card_import off
    r = client.post(f"{BASE}/card-imports/link", headers=H(tok["A"]), json={"url": "https://example.org/post/1"})
    assert r.json()["read"] == "off"   # web reading (ai_web) is off for A: no request

    cid = client.post(f"{BASE}/creators", headers=H(tok["A"]), json={"name": "示例博主 F", "platform": "douyin",
                                                                      "profile_url": "https://www.douyin.com/user/example"}).json()["creator"]["id"]
    # the follow-along page carries the record before the creator has any combo, and says posts may be added
    page = client.get(f"{BASE}/follow", headers=H(tok["A"])).json()
    who = next(c for c in page["creators"] if c["creator"] == "示例博主 F")
    assert (who["cards"], who["plans"], who["follow"]["id"], who["follow"]["profile_url"]) == ([], [], cid, "https://www.douyin.com/user/example")
    assert page["import"]["max_items"] == P.CARD_IMPORT_MAX_ITEMS and page["import"]["platform_hosts"]["douyin"] == list(P.CARD_PLATFORM_HOSTS["douyin"])
    assert (page["import"]["max_transcript"], page["import"]["max_clip_sec"]) == (P.CARD_IMPORT_MAX_TRANSCRIPT, P.CARD_MAX_CLIP_SEC)
    assert "import" not in client.get(f"{BASE}/follow", headers=H(tok["D"])).json()

    iid = client.post(f"{BASE}/card-imports", headers=H(tok["A"]), json={"creator_id": cid}).json()["import"]["id"]
    main = [{"exercise": "machine_chest_press", "sets": 4, "rep_low": 8, "rep_high": 12, "note": "肩胛下沉，下放慢",
             "clip_start_sec": 12, "clip_end_sec": 40},
            {"exercise": "dumbbell_lateral_raise", "sets": 3, "clip_start_sec": 80, "clip_end_sec": 130},      # past the video's end
            {"exercise": "cable_face_pull", "sets": 3, "clip_start_sec": 50, "clip_end_sec": 70, "media_index": 1}]   # a picture index on a video
    one = turn(client, tok["A"], iid, [propose(card("推（示例 F）", source_url="https://evil.example/x", main=main)), {"text": "好"}],
               label="视频 1", source_url=link, duration_sec=95, transcript="[0:12] 肩胛下沉 [0:30] 下放慢")
    assert (one["status"], one["source_url"], one["duration_sec"], one["same_link_card_id"]) == ("draft", link, 95, None)
    said = FakeAdapter.calls[0]["history"][-1]["content"][0]["text"]
    assert "视频全长 95 秒" in said and "[0:12] 肩胛下沉" in said and "clip_start_sec" in said
    got = client.get(f"{BASE}/card-imports/{iid}/items/{one['id']}", headers=H(tok["A"])).json()["item"]["card"]
    assert got["source_url"] == link
    marks = [(x.get("clip_start_sec"), x.get("clip_end_sec"), x.get("media_index")) for x in got["main"]]
    assert marks == [(12, 40, None), (None, None, None), (50, 70, None)] and got["main"][0]["note"] == "肩胛下沉，下放慢"

    out = client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={}).json()
    card_id = out["saved"][0]["card_id"]
    saved = client.get(f"{BASE}/cards/{card_id}", headers=H(tok["A"])).json()["card"]
    assert saved["source_url"] == link and (saved["main"][0]["clip_start_sec"], saved["main"][0]["clip_end_sec"]) == (12, 40)
    # the same link again: the item says which combo it already is
    iid2 = client.post(f"{BASE}/card-imports", headers=H(tok["A"]), json={"creator_id": cid}).json()["import"]["id"]
    again = turn(client, tok["A"], iid2, [propose(card("推 2（示例 F）")), {"text": "好"}], source_url=link, duration_sec=95)
    assert again["same_link_card_id"] == card_id
    # a picture post: media_index within its pictures stays, clip seconds do not
    pics = turn(client, tok["A"], iid2, [propose(card("腿（示例 F）", main=[
        {"exercise": "machine_chest_press", "sets": 3, "media_index": 1, "clip_start_sec": 1, "clip_end_sec": 9},
        {"exercise": "cable_face_pull", "sets": 3, "media_index": 5}])), {"text": "好"}], source_kind="image_text")
    got = client.get(f"{BASE}/card-imports/{iid2}/items/{pics['id']}", headers=H(tok["A"])).json()["item"]["card"]["main"]
    assert [(x.get("media_index"), x.get("clip_start_sec")) for x in got] == [(1, None), (None, None)]
    # a bad link is refused before anything is kept
    r = client.post(f"{BASE}/card-imports/{iid2}/items", headers=H(tok["A"]),
                    json={"source_kind": "video", "images": frames(), "source_url": "http://example.org/x"})
    assert r.status_code == 422
    client.delete(f"{BASE}/card-imports/{iid2}", headers=H(tok["A"]))
    who = next(c for c in client.get(f"{BASE}/follow", headers=H(tok["A"])).json()["creators"] if c["creator"] == "示例博主 F")
    assert who["card_count"] == 1 and who["follow"]["last_imported_at"] and not who["follow"]["due"]


def test_a_full_import_with_nothing_left_makes_room_and_no_other(client, world, conn, monkeypatch):
    """Dropping a draft never closes its import: one that took all its posts and has nothing left must not keep the user from
    opening the next. One with room left stays open for it, also while another phone is adding the last post to it."""
    import threading
    ids, tok = world
    uid = ids["A"]
    monkeypatch.setattr(P, "CARD_IMPORT_MAX_ITEMS", 2)
    unread = [{"text": "这条不是训练内容。"}]
    opened = lambda creator: client.post(f"{BASE}/card-imports", headers=H(tok["A"]), json={"creator": creator, "platform": "douyin"})   # noqa: E731
    got = lambda i: client.get(f"{BASE}/card-imports/{i}", headers=H(tok["A"])).json()["import"]   # noqa: E731

    full = new_import(client, tok["A"], "示例博主 M1")
    d = turn(client, tok["A"], full, [propose(card("满一（示例）")), {"text": "好"}])
    turn(client, tok["A"], full, unread)
    waits = opened("示例博主 M2").json()["import"]["id"]   # full too, with a draft the user still has to decide on
    turn(client, tok["A"], waits, [propose(card("满二（示例）")), {"text": "好"}])
    turn(client, tok["A"], waits, unread)
    room = opened("示例博主 M3").json()["import"]["id"]
    assert turn(client, tok["A"], room, unread)["status"] == "failed"
    assert opened("示例博主 M4").status_code == 422, "nothing to close: the first still has its draft"
    out = client.delete(f"{BASE}/card-imports/{full}/items/{d['id']}", headers=H(tok["A"])).json()["import"]
    assert (out["state"], out["counts"]["discarded"], out["counts"]["draft"]) == ("open", 1, 0)

    # another phone is sending the last post of the third import: it holds that import and has not committed
    conn.rollback()
    _, late = card_imports.add_item(conn, uid, room, "video", None, 2)
    answers = []
    other = threading.Thread(target=lambda: answers.append(opened("示例博主 M4")))
    other.start()
    other.join(10)
    waited = other.is_alive()
    conn.commit()
    other.join(30)
    assert not waited, "the import in use is not touched, so nothing waits for it"
    assert answers[0].status_code == 200, answers[0].text
    assert [got(i)["state"] for i in (full, waits, room, answers[0].json()["import"]["id"])] == ["closed", "open", "open", "open"]
    assert next(i for i in got(room)["items"] if i["id"] == late["id"])["status"] == "reading"
    card_imports.settle(conn, uid, late["id"], None, said="示例")   # and its turn ends as usual
    conn.commit()
    assert opened("示例博主 M5").status_code == 200, "now the third is full with nothing left"
    assert got(room)["state"] == "closed"
    assert opened("示例博主 M6").status_code == 422, "a draft and two without a post yet: the limit stays"
    assert got(waits)["state"] == "open"
    monkeypatch.setattr(P, "CARD_IMPORT_MAX_ITEMS", 20)
    new_import(client, tok["A"])   # closes what is left


def test_an_empty_confirmation_ends_only_an_import_with_nothing_left(client, world, conn):
    """The way out when every import has room left and nothing in it: the app ends one the user picked with `item_ids: []`.
    It saves and drops nothing, and an import with a draft or a post being read stays as it is."""
    ids, tok = world
    uid = ids["A"]
    end = lambda i: client.post(f"{BASE}/card-imports/{i}/confirm", headers=H(tok["A"]), json={"item_ids": []})   # noqa: E731
    opened = lambda creator: client.post(f"{BASE}/card-imports", headers=H(tok["A"]), json={"creator": creator, "platform": "douyin"})   # noqa: E731
    got = lambda i: client.get(f"{BASE}/card-imports/{i}", headers=H(tok["A"])).json()["import"]   # noqa: E731
    was = owned(conn, uid)
    drafts = new_import(client, tok["A"], "示例博主 N1")
    d = turn(client, tok["A"], drafts, [propose(card("还没定（示例）")), {"text": "好"}])
    unread = opened("示例博主 N2").json()["import"]["id"]
    assert turn(client, tok["A"], unread, [{"text": "这条不是训练内容。"}])["status"] == "failed"
    reading = opened("示例博主 N3").json()["import"]["id"]
    conn.rollback()
    _, item = card_imports.add_item(conn, uid, reading, "video", None, 2)
    conn.commit()
    listed = client.get(f"{BASE}/card-imports", headers=H(tok["A"])).json()
    assert listed["max_open"] == P.CARD_IMPORT_MAX_OPEN == len(listed["imports"])
    assert opened("示例博主 N4").status_code == 422

    before = client.get(f"{BASE}/card-imports/{drafts}/items/{d['id']}", headers=H(tok["A"])).json()
    for i in (drafts, reading):
        out = end(i).json()
        assert (out["import"]["state"], out["saved"], out["kept"]) == ("open", [], [])
    assert client.get(f"{BASE}/card-imports/{drafts}/items/{d['id']}", headers=H(tok["A"])).json() == before
    assert [i["status"] for i in got(reading)["items"]] == ["reading"]
    assert opened("示例博主 N4").status_code == 422

    out = end(unread).json()
    assert (out["import"]["state"], out["saved"], out["kept"], out["import"]["counts"]["failed"]) == ("closed", [], [], 1)
    again = end(unread)   # a second tap, or the answer was lost: refused, and the import says that it is over
    assert again.status_code == 422 and got(unread)["state"] == "closed"
    empty = opened("示例博主 N4")
    assert empty.status_code == 200, empty.text
    assert end(empty.json()["import"]["id"]).json()["import"]["state"] == "closed", "one without any post"
    assert owned(conn, uid) == was, "no card, no plan, no creator"

    # no `item_ids` still means every draft; the post being read keeps its import open
    card_imports.settle(conn, uid, item["id"], None, said="示例")
    conn.commit()
    out = client.post(f"{BASE}/card-imports/{drafts}/confirm", headers=H(tok["A"]), json={}).json()
    assert (out["import"]["state"], len(out["saved"])) == ("closed", 1)
    new_import(client, tok["A"])   # closes what is left


@pytest.mark.parametrize("first", ["the post", "the end"])
def test_a_post_and_the_end_of_its_import_at_the_same_time(client, world, conn, first):
    """One phone sends a post while another ends the import: the post is in an open import, or it is refused as a whole."""
    import threading
    ids, tok = world
    uid = ids["A"]
    iid = new_import(client, tok["A"], "示例博主 O")
    conn.rollback()
    answers = []
    if first == "the post":
        card_imports.add_item(conn, uid, iid, "video", None, 2)   # not committed yet
        call = lambda: client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={"item_ids": []})   # noqa: E731
    else:
        assert card_imports.confirm(conn, uid, iid, [])["import"]["state"] == "closed"
        call = lambda: client.post(f"{BASE}/card-imports/{iid}/items", headers=H(tok["A"]), json={"source_kind": "video", "images": frames()})   # noqa: E731
    other = threading.Thread(target=lambda: answers.append(call()))
    other.start()
    other.join(1)
    assert other.is_alive(), "one change of an import at a time"
    conn.commit()
    other.join(30)
    now = client.get(f"{BASE}/card-imports/{iid}", headers=H(tok["A"])).json()["import"]
    if first == "the post":
        assert answers[0].status_code == 200 and answers[0].json()["import"]["state"] == "open"
        assert (now["state"], [i["status"] for i in now["items"]]) == ("open", ["reading"])
    else:
        assert answers[0].status_code == 422
        assert (now["state"], now["items"]) == ("closed", [])
        assert FakeAdapter.calls == []


def test_an_exercise_in_both_phases_keeps_the_seconds_of_each(client, world, conn):
    ids, tok = world
    iid = new_import(client, tok["A"])
    one = turn(client, tok["A"], iid, [propose(card("两段（示例）", warmup=[{"exercise": "machine_chest_press", "sets": 1, "clip_start_sec": 2, "clip_end_sec": 6}],
                                                    main=[{"exercise": "cable_face_pull", "sets": 3, "clip_start_sec": 30, "clip_end_sec": 44},
                                                          {"exercise": "machine_chest_press", "sets": 4, "clip_start_sec": 12, "clip_end_sec": 25}])),
                                       {"text": "好"}], duration_sec=95)
    out = client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={"item_ids": [one["id"]]}).json()
    assert out["import"]["state"] == "closed"
    saved = client.get(f"{BASE}/cards/{out['saved'][0]['card_id']}", headers=H(tok["A"])).json()["card"]
    marks = lambda phase: [(x["exercise"], x["clip_start_sec"], x["clip_end_sec"]) for x in saved[phase]]   # noqa: E731
    assert marks("warmup") == [("machine_chest_press", 2, 6)]
    assert marks("main") == [("cable_face_pull", 30, 44), ("machine_chest_press", 12, 25)]


# ---------------------------------------------------------------- what an import turn may do, and which AI gets the frames
def ordinary(client, token, script, **body):
    """One message typed to Jarvis (not an import), run to its end."""
    FakeAdapter.script = script
    r = client.post("/v1/assistant/chat", headers=H(token), json={"message": "示例消息", **body})
    assert r.status_code == 200, r.text
    return r.text


def owned(conn, uid) -> dict:
    """What an import must not touch before the user confirms."""
    conn.rollback()
    count = lambda t: conn.execute(f"SELECT count(*) AS n FROM {t} WHERE user_id = %s", (uid,)).fetchone()["n"]   # noqa: E731
    return {t: count(t) for t in ("training_cards", "training_card_plans", "training_plans", "training_creators", "assistant_observations")}


def new_import(client, token, creator="示例博主 K") -> int:
    for left in client.get(f"{BASE}/card-imports", headers=H(token)).json()["imports"]:   # what an earlier test left open
        client.delete(f"{BASE}/card-imports/{left['id']}", headers=H(token))
    r = client.post(f"{BASE}/card-imports", headers=H(token), json={"creator": creator, "platform": "douyin"})
    assert r.status_code == 200, r.text
    return r.json()["import"]["id"]


def test_an_import_turn_looks_up_and_proposes_and_nothing_else(client, world, conn, monkeypatch):
    """The server decides, not the prompt and not the list of tools the model was shown: whatever else the model calls, by
    its name or through the meta tools, before or after the proposal, is refused and nothing of the user's changes."""
    ids, tok = world
    iid = new_import(client, tok["A"])
    ran = []
    real = chat.run_tool
    monkeypatch.setattr(chat, "run_tool", lambda conn, uid, channel, name, args, **kw: ran.append((name, args)) or real(conn, uid, channel, name, args, **kw))
    before = owned(conn, ids["A"])
    save = {**card("偷存（示例）"), "card_id": None}
    plan = {"card_id": 1, "day_of_week": 1, "date": None, "mode": "replace", "auto_swap_banned": True}
    calls = [("save_training_card", save), ("run_write_tool", {"name": "save_training_card", "args": save}),
             ("run_read_tool", {"name": "save_training_card", "args": save}), ("add_card_to_plan", plan),
             ("run_write_tool", {"name": "add_card_to_plan", "args": plan}), ("delete_training_card", {"card_id": 1}),
             ("run_write_tool", {"name": "save_followed_creator", "args": {"name": "示例博主 Z"}}),
             ("get_memory", {}), ("run_read_tool", {"name": "get_briefing", "args": {}}), ("find_tools", {"group": "training_cards", "query": None}),
             ("web_search", {"query": "x"}), ("show_card", {"type": "today"}), ("navigate_app", {"target": "page.me"}), ("no_such_tool", {})]
    script = [{"text": "", "tool_calls": [{"id": f"x{i}", "name": n, "args": a} for i, (n, a) in enumerate(calls)]},
              {"tool_calls": [{"id": "s", "name": "search_exercises", "args": {"query": "推胸", "user": str(ids["B"])}},
                              *propose(card("推（示例 K）"))["tool_calls"],
                              {"id": "late", "name": "save_training_card", "args": save}]},
              {"text": "草案好了。"}]
    got = turn(client, tok["A"], iid, script)
    assert (got["status"], got["title"]) == ("draft", "推（示例 K）")
    assert [n for n, _ in ran] == ["search_exercises", "propose_training_card"]
    assert ran[0][1].get("user") in (None, "me"), "the user's own library, never someone else's"
    assert owned(conn, ids["A"]) == before
    # the refusals were told to the model; the turn never stopped to wait for a confirmation
    told = {b["name"]: b for m in FakeAdapter.calls[1]["history"] if m["role"] == "tool" for b in m["content"]}
    assert all(b["is_error"] for b in told.values()) and len(told) == len({n for n, _ in calls})
    # what it was shown: the two tools and no web search of the vendor's, with nothing of the user's long-term memory
    first = FakeAdapter.calls[0]
    assert first["tools"] == ["search_exercises", "propose_training_card"] and first["web"] is False
    assert "长期记忆" not in first["system"] and "propose_training_card" in first["system"]
    # confirmed: exactly this one, once
    out = client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={"item_ids": [got["id"]]}).json()
    assert [s["title"] for s in out["saved"]] == ["推（示例 K）"]
    assert owned(conn, ids["A"]) == {**before, "training_cards": before["training_cards"] + 1}


def test_a_turn_that_only_tried_to_save_leaves_nothing(client, world, conn):
    ids, tok = world
    iid = new_import(client, tok["A"])
    before = owned(conn, ids["A"])
    got = turn(client, tok["A"], iid, [{"tool_calls": [{"id": "s1", "name": "save_training_card", "args": {**card("偷存 2（示例）"), "card_id": None}}]},
                                       {"text": "存好了。"}])
    assert (got["status"], got["card_id"]) == ("failed", None) and owned(conn, ids["A"]) == before
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["A"]))


def test_ordinary_chat_keeps_its_card_tools(client, world, conn):
    """The limit is the import turn's: typed to Jarvis on the same page, the same calls work as before."""
    ids, tok = world
    before = owned(conn, ids["A"])["training_cards"]
    ordinary(client, tok["A"], [{"tool_calls": [{"id": "s1", "name": "save_training_card", "args": {**card("聊天里存的（示例）"), "card_id": None}}]},
                                {"text": "存好了。"}], page=P.CARD_IMPORT_PAGE)
    assert owned(conn, ids["A"])["training_cards"] == before + 1
    shown = FakeAdapter.calls[0]
    assert {"save_training_card", "find_tools", "run_write_tool"} <= set(shown["tools"]) and "长期记忆" in shown["system"]
    # an outside agent (MCP) goes through run_tool, which the import does not touch
    made = run_tool(conn, ids["A"], "mcp", "save_training_card", {**card("外部存的（示例）"), "card_id": None})
    assert made["saved"]
    conn.rollback()


@pytest.fixture()
def built_in(tmp_path, monkeypatch, conn, world):
    """The built-in AI is set up on this server, and everyone here agreed to its terms."""
    (tmp_path / "deepseek_api_key").write_text("sk-fallback-test-0000")
    monkeypatch.setenv("BODY_DEEPSEEK_API_KEY_FILE", str(tmp_path / "deepseek_api_key"))
    monkeypatch.setitem(adapters.ADAPTERS, fallback.KIND, lambda: FakeAdapter)
    monkeypatch.setattr(fallback, "paused_reason", lambda *a, **k: None)
    conn.execute("UPDATE users SET consent_at = now()")
    for uid in world[0].values():
        fallback.accept_consent(conn, uid, fallback.CONSENT_VERSION)
    conn.commit()
    yield
    conn.rollback()
    conn.execute("DELETE FROM ai_fallback_consents")
    conn.execute("DELETE FROM ai_choice")
    conn.commit()


def refused(client, token, iid, **body):
    FakeAdapter.calls = []
    r = client.post(f"{BASE}/card-imports/{iid}/items", headers=H(token), json={"source_kind": "video", "images": frames(), **body})
    assert FakeAdapter.calls == [], "no picture left the server"
    assert client.get(f"{BASE}/card-imports/{iid}", headers=H(token)).json()["import"]["items"] == []
    return r.status_code, r.json()["detail"]


def test_the_frames_only_go_to_the_users_own_ai(client, world, conn, built_in):
    """The built-in AI could reach the card tools (ordinary chat uses them) and read pictures, and its terms are agreed to:
    an import is still not sent to it, whether it is all the user has, the user's pick, or what is left when their own AI
    is switched off."""
    ids, tok = world
    from body_engine.ai import choice
    assert chat.resolve_provider(conn, ids["C"])["kind"] == fallback.KIND
    page = lambda n: client.get(f"{BASE}/follow", headers=H(tok[n])).json()["import"]["ai"]   # noqa: E731

    iid = new_import(client, tok["C"])                                # C: no AI of their own
    status, why = refused(client, tok["C"], iid)
    assert (status, why["code"]) == (409, "import_needs_own_ai") and page("C") == {"ready": False, "code": why["code"], "message": why["message"]}

    iid = new_import(client, tok["B"])                                # B: an own AI, but Jarvis picked
    choice.choose(conn, ids["B"], "fallback")
    conn.commit()
    assert refused(client, tok["B"], iid)[1]["code"] == "import_needs_own_ai"
    own = providers.default_provider(conn, ids["B"])
    choice.choose(conn, ids["B"], f"p:{own['id']}")
    conn.commit()
    assert page("B")["ready"] and page("B")["key"].startswith(f"p:{own['id']}:") and page("B")["name"]
    got = turn(client, tok["B"], iid, [propose(card("自己的 AI（示例）")), {"text": "好"}], ai=page("B")["key"])
    assert got["status"] == "draft" and {c["api_key"] for c in FakeAdapter.calls} == {"sk-ant-test-B-0000-secret"}
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["B"]))

    iid = new_import(client, tok["B"])                                # B's own AI is switched off: not the built-in one instead
    providers.update_provider(conn, ids["B"], own["id"], {"status": "disabled"})
    conn.commit()
    assert chat.resolve_provider(conn, ids["B"])["kind"] == fallback.KIND
    assert refused(client, tok["B"], iid)[1]["code"] == "import_needs_own_ai"
    providers.update_provider(conn, ids["B"], own["id"], {"status": "active"})
    conn.commit()
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["B"]))
    # typed to Jarvis, the built-in AI still builds a combo with the user (#490)
    text = ordinary(client, tok["C"], [propose(card("一起拼（示例）")), {"text": "这样可以吗？"}], page=P.CARD_IMPORT_PAGE)
    assert "这样可以吗" in text and FakeAdapter.calls[0]["api_key"] == "sk-fallback-test-0000"


def test_the_ai_that_was_checked_is_the_one_that_reads(client, world, conn, built_in, monkeypatch):
    """The AI is settled once per post. A change between the check and the turn cannot send the frames elsewhere, and an AI
    other than the one the page named is asked about first."""
    ids, tok = world
    iid = new_import(client, tok["B"])
    real, asked = chat.resolve_provider, []

    def once(*a, **k):
        asked.append(1)
        return real(*a, **k) if len(asked) == 1 else fallback.provider()
    with monkeypatch.context() as m:
        m.setattr(chat, "resolve_provider", once)
        got = turn(client, tok["B"], iid, [propose(card("只选一次（示例）")), {"text": "好"}])
    assert got["status"] == "draft" and len(asked) == 1 and {c["api_key"] for c in FakeAdapter.calls} == {"sk-ant-test-B-0000-secret"}
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["B"]))
    iid = new_import(client, tok["B"])
    status, why = refused(client, tok["B"], iid, ai="p:999999")
    assert (status, why["code"]) == (409, "import_ai_changed") and why["ai"]["ready"] and why["ai"]["key"] != "p:999999"
    # its own budget is used up, or it cannot read pictures: said before the phone prepares anything
    own = providers.default_provider(conn, ids["B"])
    conn.execute("UPDATE ai_providers SET monthly_budget_usd = 0 WHERE id = %s", (own["id"],))
    conn.commit()
    assert refused(client, tok["B"], iid) [1]["code"] == "budget"
    assert client.get(f"{BASE}/follow", headers=H(tok["B"])).json()["import"]["ai"]["code"] == "budget"
    conn.execute("UPDATE ai_providers SET monthly_budget_usd = 5 WHERE id = %s", (own["id"],))
    conn.commit()
    from body_engine.ai import catalog
    monkeypatch.setitem(catalog.KINDS["anthropic_api"], "vision", False)
    assert refused(client, tok["B"], iid)[1]["code"] == "no_vision"
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["B"]))


FIRST = {"kind": "openai_compatible", "display_name": "示例 AI", "model": "model-one", "base_url": "https://one.example.test/v1",
         "api_key": "sk-first-account-7777"}


@pytest.fixture()
def compatible(client, world):
    """C's only AI: an OpenAI-compatible endpoint, whose address, model, name and account can all be changed under the same id."""
    h = H(world[1]["C"])
    r = client.post("/v1/users/me/ai-providers", headers=h, json=FIRST)
    assert r.status_code == 201, r.text
    url = f"/v1/users/me/ai-providers/{r.json()['id']}"
    yield r.json()["id"], lambda **change: client.patch(url, headers=h, json=change).raise_for_status()
    client.delete(url, headers=h)


def named(client, token) -> dict:
    ai = client.get(f"{BASE}/follow", headers=H(token)).json()["import"]["ai"]
    assert ai["ready"], ai
    return ai


@pytest.mark.parametrize("change", [
    {"base_url": "https://two.example.test/v1"},
    {"model": "model-two"},
    {"display_name": "示例 AI 二"},
    {"api_key": "sk-other-account-0000"},
    {"api_key": "sk-other-account-7777"},   # another account whose key ends the same
], ids=["address", "model", "name", "account", "account-same-ending"])
def test_an_ai_whose_settings_changed_is_asked_about_again(client, world, conn, compatible, change):
    """The page named an AI; its settings are changed on another device, its id stays. The post that comes with what the page
    had is refused before anything is kept or sent, and goes with what the page says after it looked again."""
    ids, tok = world
    pid, edit = compatible
    iid = new_import(client, tok["C"])
    before = named(client, tok["C"])
    got = turn(client, tok["C"], iid, [propose(card("改设置之前（示例）")), {"text": "好"}], ai=before["key"])
    assert got["status"] == "draft"
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["C"]))

    iid = new_import(client, tok["C"])
    talks = lambda: conn.execute("SELECT count(*) AS n FROM ai_conversations WHERE user_id = %s", (ids["C"],)).fetchone()["n"]   # noqa: E731
    had = talks()
    conn.rollback()
    edit(**change)
    status, why = refused(client, tok["C"], iid, ai=before["key"])
    assert (status, why["code"]) == (409, "import_ai_changed") and talks() == had
    conn.rollback()
    after = named(client, tok["C"])
    now = {**FIRST, **change}
    assert why["ai"] == after and after["key"] != before["key"]
    assert (after["name"], after["model"]) == (now["display_name"], now["model"])
    assert now["display_name"] in why["message"] and now["model"] in why["message"] and "设置" in why["message"], "the name alone may look the same"
    assert re.fullmatch(rf"p:{pid}:[0-9a-f]+", after["key"])
    shown = json.dumps(why, ensure_ascii=False).replace(after["key"], "")
    assert not any(x in shown for x in ("example.test", "sk-", "7777", "0000")), "no address, nothing of an API key"

    FakeAdapter.calls = []
    got = turn(client, tok["C"], iid, [propose(card("改设置之后（示例）")), {"text": "好"}], ai=after["key"])
    assert got["status"] == "draft"
    assert {(c["base_url"], c["model"], c["api_key"]) for c in FakeAdapter.calls} == {(now["base_url"], now["model"], now["api_key"])}
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["C"]))


def test_an_ai_that_did_not_change_is_not_asked_about_again(client, world, conn, compatible):
    from body_engine.ai import choice
    ids, tok = world
    pid, _ = compatible
    iid = new_import(client, tok["C"])
    key = named(client, tok["C"])["key"]
    assert len(key) <= 40, "what CardImportItemIn.ai takes"
    for n in range(2):   # one tap for a row of posts: reading one does not change it
        assert turn(client, tok["C"], iid, [propose(card(f"没变 {n}（示例）")), {"text": "好"}], ai=key)["status"] == "draft"
    other = providers.create_provider(conn, ids["C"], {**FIRST, "display_name": "示例 AI 三"})   # another AI of theirs, not in use
    providers.update_provider(conn, ids["C"], other["id"], {"model": "model-three"})
    providers.update_provider(conn, ids["B"], providers.default_provider(conn, ids["B"])["id"], {"display_name": "别人的（示例）"})
    conn.commit()
    assert named(client, tok["C"])["key"] == key

    assert turn(client, tok["C"], iid, [propose(card("旧版 app（示例）")), {"text": "好"}])["status"] == "draft"   # sends no `ai`
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["C"]))
    iid = new_import(client, tok["C"])
    for old in (f"p:{pid}", f"p:{pid}:", f"p:{pid}:0"):   # a page from before the key had a version
        status, why = refused(client, tok["C"], iid, ai=old)
        assert (status, why["code"], why["ai"]["key"]) == (409, "import_ai_changed", key) and "示例 AI" in why["message"]
    assert choice.key_of(choice.effective(conn, ids["C"])) == f"p:{pid}", "the AI settings still name it by its id"

    choice.choose(conn, ids["C"], f"p:{other['id']}")   # and a different AI is still a different AI
    conn.commit()
    status, why = refused(client, tok["C"], iid, ai=key)
    assert (status, why["code"]) == (409, "import_ai_changed") and "示例 AI 三" in why["message"] and "不一样" in why["message"]
    assert why["ai"]["key"].startswith(f"p:{other['id']}:")
    client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["C"]))
    providers.delete_provider(conn, ids["C"], other["id"])
    conn.execute("DELETE FROM ai_choice WHERE user_id = %s", (ids["C"],))
    conn.commit()


def test_a_confirmation_adds_the_combo_once(client, world, conn, dsn):
    """Tapped twice, sent again after a lost answer, or from two devices at once: one combo."""
    import threading
    ids, tok = world
    iid = new_import(client, tok["A"])
    a = turn(client, tok["A"], iid, [propose(card("一次（示例）")), {"text": "好"}])
    b = turn(client, tok["A"], iid, [propose(card("两次（示例）")), {"text": "好"}])
    before = owned(conn, ids["A"])["training_cards"]
    send = lambda item: client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={"item_ids": [item]})   # noqa: E731
    first, again = send(a["id"]).json(), send(a["id"]).json()
    assert first["saved"] == [{"item_id": a["id"], "card_id": first["saved"][0]["card_id"], "title": "一次（示例）"}]
    assert again["saved"] == first["saved"] and again["kept"] == [] and owned(conn, ids["A"])["training_cards"] == before + 1

    # two at the same moment: the second waits for the first, then finds it done (each its own connection, as two requests)
    answers, start = [], threading.Barrier(2)

    def one():
        with psycopg.connect(dsn, row_factory=dict_row) as c:
            start.wait()
            answers.append(card_imports.confirm(c, ids["A"], iid, [b["id"]]))
    both = [threading.Thread(target=one) for _ in range(2)]
    [t.start() for t in both], [t.join(20) for t in both]
    assert len(answers) == 2 and answers[0]["saved"] == answers[1]["saved"] and len(answers[0]["saved"]) == 1
    assert owned(conn, ids["A"])["training_cards"] == before + 2
    # nothing was left, so the import closed: the lost answer can still be asked for, nothing new gets in
    assert answers[1]["import"]["state"] == "closed"
    assert send(b["id"]).json()["saved"] == answers[0]["saved"] and send(987654).status_code == 422
    assert client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={}).status_code == 422
    assert owned(conn, ids["A"])["training_cards"] == before + 2


def test_a_superset_keeps_what_is_set_for_the_group(client, world):
    """What the phone sends for a superset ("A + B", one prescription) comes back on both exercises, sets and clip."""
    _, tok = world
    iid = new_import(client, tok["A"])
    got = turn(client, tok["A"], iid, [propose(card("超级组（示例）", main=[{"exercise": "dumbbell_lateral_raise + cable_face_pull", "sets": 3}])),
                                       {"text": "好"}], duration_sec=60)
    path = f"{BASE}/card-imports/{iid}/items/{got['id']}"
    rows = client.get(path, headers=H(tok["A"])).json()["item"]["card"]["main"]
    assert [r["sets"] for r in rows] == [3, 3] and len({r["group"] for r in rows}) == 1
    body = {"title": "超级组（示例）", "warmup": [], "main": [{"exercise": "dumbbell_lateral_raise + cable_face_pull", "sets": 5, "rest_sec": 60,
                                                          "clip_start_sec": 10, "clip_end_sec": 15}]}
    assert client.put(path, headers=H(tok["A"]), json=body).status_code == 200
    saved = client.post(f"{BASE}/card-imports/{iid}/confirm", headers=H(tok["A"]), json={}).json()["saved"][0]["card_id"]
    for main in (client.get(f"{BASE}/cards/{saved}", headers=H(tok["A"])).json()["card"]["main"],):
        assert [(r["exercise"], r["sets"], r["rest_sec"], r["clip_start_sec"], r["clip_end_sec"]) for r in main] == [
            ("dumbbell_lateral_raise", 5, 60, 10, 15), ("cable_face_pull", 5, 60, 10, 15)] and len({r["group"] for r in main}) == 1
