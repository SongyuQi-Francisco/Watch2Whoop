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
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from body_engine import api, auth
from body_engine.ai import adapters, chat, crypto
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
    # the user's AI cannot reach the card tools (the built-in AI without ai_parity): refused before anything is kept
    with monkeypatch.context() as m:
        m.setattr(chat, "reaches", lambda *a: False)
        r = client.post(f"{BASE}/card-imports/{iid}/items", headers=H(tok["B"]), json={"source_kind": "video", "images": frames()})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "import_needs_own_ai"
    assert client.get(f"{BASE}/card-imports/{iid}", headers=H(tok["B"])).json()["import"]["items"] == []
    # a read-only login cannot import
    assert client.post(f"{BASE}/card-imports", headers=H(tok["A_ro"]), json={}).status_code == 403
    # the model saved the card although told not to: the item shows as saved, with the card
    done = turn(client, tok["B"], iid, [{"tool_calls": [{"id": "s1", "name": "save_training_card",
                                                         "args": {**card("腿（示例）", creator="示例博主 D", platform="xiaohongshu"), "card_id": None}}]},
                                        {"text": "存好了。"}])
    assert done["status"] == "saved" and done["card_id"] and done["title"] == "腿（示例）"
    # a proposal the library refuses (no training exercise) -> the tool errors, nothing proposed -> failed with the model's words
    bad = turn(client, tok["B"], iid, [propose(card("空（示例）", main=[])), {"text": "没认出训练动作。"}])
    assert bad["status"] == "failed" and bad["error"].endswith("没认出训练动作。")
    # a draft can be discarded; a discarded batch closes and drops its drafts, the saved card stays
    d = turn(client, tok["B"], iid, [propose(card("背（示例）")), {"text": "好"}])
    assert client.delete(f"{BASE}/card-imports/{iid}/items/{d['id']}", headers=H(tok["B"])).json()["import"]["counts"]["discarded"] == 1
    assert client.delete(f"{BASE}/card-imports/{iid}/items/{done['id']}", headers=H(tok["B"])).status_code == 422
    e = turn(client, tok["B"], iid, [propose(card("手臂（示例）")), {"text": "好"}])
    out = client.delete(f"{BASE}/card-imports/{iid}", headers=H(tok["B"])).json()["import"]
    assert out["state"] == "closed" and out["counts"] == {"reading": 0, "draft": 0, "failed": 0, "saved": 1, "discarded": 3}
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
