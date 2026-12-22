"""A conversation held with the user's own AI goes on with the fallback AI (ai/handover.py): what the fallback's consent keeps
from it (family and circle data, ECG, beat-to-beat heart data) does not reach it through the history either: not the stored
tool results, not answers or summaries made from them, whether the user switched, the own AI stopped working, the history was
folded, or a write was waiting for its confirmation. Nothing stored changes: the user still reads all of it, and their own AI too.

Separate test database BODY_TEST_DB_NAME_HANDOVER (default body_test_ai_handover), dropped and recreated every run; skipped
without Postgres. No paid API: every kind is FakeAdapter, whose recorded requests are what these tests read. All data is made up.
"""
import json
import os
from datetime import datetime, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from body_engine import api, auth
from body_engine.ai import adapters, chat, context, crypto, fallback, handover
from body_engine.ai import fallback_params as fp
from body_engine.ai.adapters.fake import FakeAdapter
from body_engine.config import Settings
from body_engine.db import migrate

TEST_DB = os.environ.get("BODY_TEST_DB_NAME_HANDOVER", "body_test_ai_handover")
SECRET = "圈友密语"      # part of everything that must not reach the fallback
OWN = "本人数据"         # part of what is the user's own and may
OUTSIDE = set(fallback.CONSENT_EXCLUDED)


@pytest.fixture(scope="module")
def dsn():
    if TEST_DB in ("body", ""):
        pytest.exit("the test DB must not be the production DB")
    try:
        admin = psycopg.connect(Settings(db_name="postgres").dsn, autocommit=True)
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"cannot connect to Postgres: {e}")
    with admin:
        admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        admin.execute(f'CREATE DATABASE "{TEST_DB}"')
    dsn = Settings(db_name=TEST_DB).dsn
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        migrate(conn)
    return dsn


@pytest.fixture(scope="module")
def client(dsn, tmp_path_factory):
    d = tmp_path_factory.mktemp("handover")
    mp = pytest.MonkeyPatch()
    mp.setenv("BODY_AI_MASTER_KEY_FILE", str(d / "ai_master_key"))
    crypto.init_master_key()
    (d / "deepseek_api_key").write_text("test-fallback-key-not-real\n")
    mp.setenv("BODY_DEEPSEEK_API_KEY_FILE", str(d / "deepseek_api_key"))
    mp.setattr(api, "settings", Settings(db_name=TEST_DB))
    with TestClient(api.app, base_url="https://testserver") as c:
        yield c
    mp.undo()


class Person:
    """A member with an AI of their own who has also agreed to the fallback, and one conversation."""

    def __init__(self, client, dsn):
        self.client, self.dsn, self.conv = client, dsn, None
        with self.db() as c:
            self.id = c.execute("INSERT INTO users (display_name, role, consent_at, timezone) VALUES ('示例', 'member', %s, %s) RETURNING id",
                                (datetime.now(timezone.utc), "Australia/Sydney")).fetchone()["id"]
            self.other = c.execute("INSERT INTO users (display_name, role, timezone) VALUES ('示例二', 'member', 'Australia/Sydney') RETURNING id"
                                   ).fetchone()["id"]
            c.execute("INSERT INTO shares (owner_id, viewer_id, scopes) VALUES (%s, %s, %s)", (self.other, self.id, ["sleep", "scores"]))
            self.head = {"Authorization": f"Bearer {auth.create_token(c, self.id, 'web', ['read', 'write'])}"}
        self.provider = self.ok(client.post("/v1/users/me/ai-providers", headers=self.head, json={
            "kind": "anthropic_api", "api_key": f"sk-ant-test-not-real-{self.id}", "monthly_budget_usd": 5, "is_default": True}))["id"]
        v = client.get("/v1/users/me/ai-fallback", headers=self.head).json()["consent_version"]
        self.ok(client.post("/v1/users/me/ai-fallback/consent", headers=self.head, json={"version": v, "agree": True}))

    @staticmethod
    def ok(r):
        assert r.status_code < 300, r.text
        return r.json()

    def db(self):
        return psycopg.connect(self.dsn, row_factory=dict_row)

    def use(self, how):
        """fallback: picked by hand; broken: the own AI is turned off, so the fallback takes over by itself; own: back again."""
        if how == "broken":
            self.ok(self.client.patch(f"/v1/users/me/ai-providers/{self.provider}", headers=self.head, json={"status": "disabled"}))
        else:
            self.ok(self.client.patch(f"/v1/users/me/ai-providers/{self.provider}", headers=self.head, json={"status": "active"}))
            key = "fallback" if how == "fallback" else f"p:{self.provider}"
            self.ok(self.client.put("/v1/users/me/ai-choice", headers=self.head, json={"key": key}))

    def events(self, r):
        assert r.status_code == 200, r.text
        out = []
        for block in r.text.strip().split("\n\n"):
            lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
            if "event" in lines:
                out.append((lines["event"], json.loads(lines["data"])))
        assert out and not [e for e in out if e[0] == "error"], out
        return out

    def say(self, text, *script):
        """One message, answered by `script` (a text, or a list of (tool, args) calls). Returns the requests the AI got."""
        start = len(FakeAdapter.calls)
        FakeAdapter.script = [{"text": s} if isinstance(s, str) else
                              {"text": "", "tool_calls": [{"id": f"c{i}-{start}-{k}", "name": n, "args": a} for k, (n, a) in enumerate(s)]}
                              for i, s in enumerate(script)]
        self.last = self.events(self.client.post("/v1/assistant/chat", headers=self.head, json={"message": text, "conversation_id": self.conv}))
        with self.db() as c:
            self.conv = c.execute("SELECT max(id) AS id FROM ai_conversations WHERE user_id = %s", (self.id,)).fetchone()["id"]
        return FakeAdapter.calls[start:]

    def decide(self, approve, *script):
        start = len(FakeAdapter.calls)
        FakeAdapter.script = [{"text": s} for s in script]
        with self.db() as c:
            call = c.execute("SELECT id FROM ai_tool_calls WHERE user_id = %s AND status = 'pending'", (self.id,)).fetchone()["id"]
        self.last = self.events(self.client.post("/v1/assistant/chat/confirm", headers=self.head, json={"call_id": call, "approve": approve}))
        return FakeAdapter.calls[start:]

    def state(self):
        with self.db() as c:
            return c.execute("SELECT * FROM ai_conversations WHERE id = %s", (self.conv,)).fetchone()

    def seen_by_user(self):
        return json.dumps(self.ok(self.client.get(f"/v1/assistant/conversations/{self.conv}", headers=self.head)), ensure_ascii=False)


@pytest.fixture
def me(client, dsn, monkeypatch):
    for kind in ("anthropic_api", "system_fallback"):
        monkeypatch.setitem(adapters.ADAPTERS, kind, lambda: FakeAdapter)
    FakeAdapter.script, FakeAdapter.calls = [], []
    monkeypatch.setattr(fallback, "fetch_balance", lambda key, timeout=8: 50.0)
    ran = []

    def run_tool(conn, uid, channel, name, args, **kw):   # the handlers are not the point here: only what they return
        ran.append(name)
        foreign = name in OUTSIDE or str(args.get("user") or "me") not in ("me", str(uid))
        return {"note": f"{SECRET}·{name}" if foreign else f"{OWN}·{name}", "text": args.get("text")}

    monkeypatch.setattr(chat, "run_tool", run_tool)
    p = Person(client, dsn)
    p.ran = ran
    return p


def sent(calls) -> str:
    """Everything the requests hold: system prompts, messages, tool calls and results."""
    assert calls
    return json.dumps([[c["system"], c["history"]] for c in calls], ensure_ascii=False)


def well_formed(calls):
    """What every vendor asks for: the user speaks first, and each tool call is followed by its result."""
    for c in calls:
        h = c["history"]
        assert h[0]["role"] == "user" and h[-1]["role"] in ("user", "tool")
        assert not any(a["role"] == b["role"] == "user" for a, b in zip(h, h[1:]))
        for i, m in enumerate(h):
            ids = [b["id"] for b in m["content"] if b["type"] == "tool_call"]
            if ids:
                assert [b["id"] for b in h[i + 1]["content"] if b["type"] == "tool_result"] == ids
            if m["role"] == "tool":
                assert any(b["type"] == "tool_call" for b in h[i - 1]["content"])


@pytest.mark.parametrize("how", ["fallback", "broken"])
@pytest.mark.parametrize("tool", [*sorted(t for t in OUTSIDE if t.startswith("get_")), "shared"])
def test_what_the_own_ai_looked_up_does_not_follow(me, how, tool):
    call = ("get_sleep", {"user": str(me.other)}) if tool == "shared" else (tool, {})
    me.say("我睡得怎么样", [("get_sleep", {"user": "me"})], f"睡得不错，{OWN}结论")
    me.say(f"{SECRET}今天怎么样", [call], f"他说{SECRET}")
    me.say("那我也试试", f"可以学{SECRET}")   # nothing looked up here, but the answer builds on the turn before
    me.use(how)
    calls = me.say("我今天练什么", [("get_sleep", {})], "练腿")
    out = sent(calls)
    assert len(calls) == 2 and SECRET not in out
    assert f"{OWN}·get_sleep" in out and f"{OWN}结论" in out and "我今天练什么" in out   # the user's own part stays
    assert handover.NOTE in out
    well_formed(calls)
    again = me.say("好的", "不客气")
    assert SECRET not in sent(again) and "练腿" in sent(again)   # the fallback's own turns go on as usual
    well_formed(again)
    assert SECRET in me.seen_by_user()                           # the user still reads the whole conversation


def test_an_ordinary_conversation_moves_over_whole(me):
    me.say("我睡得怎么样", [("get_sleep", {"user": str(me.id)})], f"睡得不错，{OWN}结论")
    me.use("fallback")
    out = sent(me.say("那今天呢", "也不错"))
    assert f"{OWN}·get_sleep" in out and f"{OWN}结论" in out and handover.NOTE not in out


def test_the_fallback_gets_its_own_system_prompt_after_a_move(me):
    first = me.say("你好", "你好")[0]["system"]
    me.use("fallback")
    moved = me.say("在吗", "在")[0]["system"]
    fresh = Person(me.client, me.dsn)
    fresh.use("fallback")
    assert moved.split("## 用户")[0] == fresh.say("你好", "你好")[0]["system"].split("## 用户")[0] != first.split("## 用户")[0]
    me.use("own")
    assert me.say("回来了", "欢迎")[0]["system"] == first   # the stored prompt is untouched


def test_a_summary_made_from_it_does_not_follow(me, monkeypatch):
    me.say("看看圈子", [("get_circle_feed", {})], f"他说{SECRET}")
    monkeypatch.setattr(context, "MAX_MESSAGES", 4)
    for i in range(3):
        me.say(f"问{i}", f"- 摘要：{SECRET}", f"答{i}")   # the first answer goes to the fold call when one is due
    assert SECRET in (me.state()["summary"] or "")
    stored = me.state()["summary"]
    me.use("fallback")
    calls = me.say("我今天练什么", "练腿")
    assert SECRET not in sent(calls) and handover.NOTE in sent(calls)
    well_formed(calls)
    assert me.state()["summary"] == stored   # still there for the user's own AI
    me.use("own")
    assert SECRET in sent(me.say("继续", "好"))


def test_the_fallbacks_own_fold_leaves_it_out_and_is_reused(me, monkeypatch):
    me.say("看看圈子", [("get_circle_feed", {})], f"他说{SECRET}")
    me.use("fallback")
    monkeypatch.setattr(fp, "CONTEXT_MAX_MESSAGES", 6)
    monkeypatch.setattr(context, "FOLD_SYSTEM", "折叠")
    folds = 0
    for i in range(6):
        start = len(FakeAdapter.calls)
        FakeAdapter.script = []
        me.events(me.client.post("/v1/assistant/chat", headers=me.head, json={"message": f"第{i}句", "conversation_id": me.conv}))
        calls = FakeAdapter.calls[start:]
        assert SECRET not in sent(calls)
        folds += sum(c["system"] == "折叠" for c in calls)
    st = me.state()
    assert st["summary"] == "好的。" and 1 <= folds <= 3   # a stored fold is used again, not made anew for every message
    assert context.SUMMARY_HEADER in FakeAdapter.calls[-1]["system"]
    me.use("own")   # the own AI reads the original again, not the fallback's summary with the gap in it
    assert SECRET in sent(me.say("回来了", "欢迎"))


@pytest.mark.parametrize("how", ["fallback", "broken"])
@pytest.mark.parametrize("end", ["approve", "reject", "ignore"])
def test_a_waiting_confirmation_is_finished_by_the_fallback(me, how, end):
    me.say("我睡得怎么样", f"{OWN}结论")
    me.say(f"{SECRET}说得好，回他一句", [("get_circle_feed", {}), ("comment_circle_post", {"post_id": 3, "text": f"回{SECRET}"})])
    assert me.last[-1][0] == "confirm" and "comment_circle_post" not in me.ran
    me.use(how)
    if end == "ignore":
        calls = me.say("算了，我今天练什么", "练腿")
    else:
        calls = me.decide(end == "approve", "好了")
    out = sent(calls)
    assert SECRET not in out and f"{OWN}结论" in out and handover.NOTE in out
    assert ("comment_circle_post" in me.ran) == (end == "approve")                    # only the user's yes runs it
    assert f"comment_circle_post：{'已完成' if end == 'approve' else '没有执行'}" in out   # the fallback can say how it ended
    well_formed(calls)
    later = me.say("谢谢", "不客气")
    assert SECRET not in sent(later)
    well_formed(later)
    assert SECRET in me.seen_by_user()


def test_back_and_forth(me):
    me.say("看看圈子", [("get_circle_feed", {})], f"他说{SECRET}")
    me.use("fallback")
    me.say("我今天练什么", "练腿")
    me.use("own")
    assert SECRET in sent(me.say("圈子里还说了什么", f"还说{SECRET}"))   # the own AI has everything
    me.use("fallback")
    calls = me.say("明天呢", "休息")
    assert SECRET not in sent(calls)
    well_formed(calls)
