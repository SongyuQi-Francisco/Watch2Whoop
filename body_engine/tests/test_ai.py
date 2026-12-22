"""AI integration layer: provider config and encryption, isolation between users, in-page chat on the Today page (fake adapter), budget, remote MCP.

Uses a separate test database BODY_TEST_DB_NAME (default body_test_ai), dropped and recreated on every run, never touching the production DB; skipped if it cannot connect.
No paid API is called: chat swaps every provider adapter for FakeAdapter from ai/adapters/fake.py.
The master key is a temp file (BODY_AI_MASTER_KEY_FILE); secrets/ is never touched.

Users: A (anthropic_api, key KEY_A), B (openai_api, key KEY_B), C (the deployer: no API configured, subscription), D (Codex subscription).
B shares all of their data with A (all shares scopes) -- AI config and conversations are still invisible to each other.
"""
import json
import os
from datetime import timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from body_engine import api, auth, queries
from body_engine.ai import adapters, cards, context, crypto, providers
from body_engine.ai import chat as chat_mod
from body_engine.ai import params as ai_params
from body_engine.ai import playbooks
from body_engine.ai.adapters.fake import FakeAdapter
from body_engine.assistant import toolsets
from body_engine.assistant.tools import TOOLS
from body_engine.config import Settings
from body_engine.db import migrate
from body_engine.rollout import flags

TEST_DB = os.environ.get("BODY_TEST_DB_NAME", "body_test_ai")
CSRF = {"X-Body-Web": "1"}
KEY_A = "sk-ant-test-AAAA-1111-secretA"
KEY_B = "sk-test-BBBB-2222-secretB"
ALL_SCOPES = ["profile", "metrics", "sleep", "scores", "events", "memory", "journal", "nutrition", "training",
              "weight", "supplements", "labs", "exercises", "reminders"]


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


@pytest.fixture(scope="module")
def master_key(tmp_path_factory):
    path = tmp_path_factory.mktemp("ai") / "ai_master_key"
    mp = pytest.MonkeyPatch()
    mp.setenv("BODY_AI_MASTER_KEY_FILE", str(path))
    crypto.init_master_key()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    yield path
    mp.undo()


@pytest.fixture(scope="module")
def world(dsn, master_key):
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        ids = {n: conn.execute("INSERT INTO users (display_name) VALUES (%s) RETURNING id", (n,)).fetchone()["id"]
               for n in ("A", "B", "C", "D")}
        tok = {n: auth.create_token(conn, ids[n], "web", ["read", "write"]) for n in ids}
        tok["A_ro"] = auth.create_token(conn, ids["A"], "web-ro", ["read"])
        conn.execute("INSERT INTO shares (owner_id, viewer_id, scopes) VALUES (%s, %s, %s)",
                     (ids["B"], ids["A"], ALL_SCOPES))
        conn.execute("""INSERT INTO assistant_observations (user_id, text, source) VALUES
                        (%s, 'A 喜欢早上练', 'user'), (%s, 'B 乳糖不耐', 'user')""", (ids["A"], ids["B"]))
    return ids, tok


@pytest.fixture(scope="module")
def client(dsn, world):
    """Runs the full lifespan (remote MCP needs it), but the connection pool points at the test DB."""
    mp = pytest.MonkeyPatch()
    mp.setattr(api, "settings", Settings(db_name=TEST_DB))
    assert api.settings.db_name == TEST_DB
    with TestClient(api.app, base_url="https://testserver") as c:
        yield c
    mp.undo()


@pytest.fixture(autouse=True)
def fake_adapters(monkeypatch):
    for kind in ("anthropic_api", "openai_api", "gemini_api", "openai_compatible"):
        monkeypatch.setitem(adapters.ADAPTERS, kind, lambda: FakeAdapter)
    FakeAdapter.script, FakeAdapter.calls = [], []


def H(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def db(dsn):
    return psycopg.connect(dsn, row_factory=dict_row)


@pytest.fixture(scope="module")
def setup(client, world):
    ids, tok = world
    a = client.post("/v1/users/me/ai-providers", headers=H(tok["A"]),
                    json={"kind": "anthropic_api", "api_key": KEY_A, "monthly_budget_usd": 5})
    b = client.post("/v1/users/me/ai-providers", headers=H(tok["B"]),
                    json={"kind": "openai_api", "api_key": KEY_B, "model": "gpt-6.1-sol", "monthly_budget_usd": 1})
    d = client.post("/v1/users/me/ai-providers", headers=H(tok["D"]), json={"kind": "codex_plan_mcp"})
    assert a.status_code == b.status_code == d.status_code == 201, (a.text, b.text, d.text)
    return {"A": a.json(), "B": b.json(), "D": d.json()}


# ---------------------------------------------------------------- provider config and encryption
def test_provider_defaults_and_secret_never_returned(client, world, setup, dsn):
    ids, tok = world
    pa = setup["A"]
    assert pa["is_default"] and pa["model"] == "claude-opus-5-5" and pa["secret_last4"] == "retA" and pa["has_secret"]
    r = client.get("/v1/users/me/ai-providers", headers=H(tok["A"]))
    assert r.status_code == 200 and KEY_A not in r.text and "encrypted_secret" not in r.text
    body = r.json()
    assert [p["id"] for p in body["providers"]] == [pa["id"]]
    assert body["mcp"]["url"].endswith("/mcp") and "BODY_ENGINE_MCP_TOKEN" in body["mcp"]["clients"]["codex"]
    agy = body["mcp"]["clients"]["antigravity"]   # Antigravity: serverUrl + headers, token filled in by the shell
    assert agy.startswith('agy mcp add --header "Authorization: Bearer ${BODY_ENGINE_MCP_TOKEN}" body-engine ')
    assert '"serverUrl": "' + body["mcp"]["url"] + '"' in agy and "~/.gemini/config/mcp_config.json" in agy
    assert "API key" in body["mcp"]["clients"]["gemini-cli"]
    with db(dsn) as conn:
        row = conn.execute("SELECT encrypted_secret FROM ai_providers WHERE id = %s", (pa["id"],)).fetchone()
        assert KEY_A.encode() not in bytes(row["encrypted_secret"])
        assert providers.decrypt_secret(providers.get_provider(conn, ids["A"], pa["id"]), ids["A"]) == KEY_A


def test_provider_validation(client, world, setup):
    _, tok = world
    bad = [{"kind": "anthropic_api"},                                       # missing key
           {"kind": "claude_plan_mcp", "api_key": "sk-whatever-123"},       # subscription kinds take no key
           {"kind": "openai_compatible", "api_key": "x" * 10, "model": "m"},  # missing base_url
           {"kind": "openai_compatible", "api_key": "x" * 10, "model": "m", "base_url": "http://example.com/v1"},
           {"kind": "openai_compatible", "api_key": "x" * 10, "model": "m", "base_url": "https://10.0.0.5/v1"},
           {"kind": "openai_compatible", "api_key": "x" * 10, "model": "m", "base_url": "https://u:p@api.x.com/v1"},
           {"kind": "nope"}]
    for body in bad:
        r = client.post("/v1/users/me/ai-providers", headers=H(tok["C"]), json=body)
        assert r.status_code == 422, (body, r.text)
    ok = client.post("/v1/users/me/ai-providers", headers=H(tok["C"]),
                     json={"kind": "openai_compatible", "model": "qwen3", "base_url": "http://host.docker.internal:11434/v1/"})
    assert ok.status_code == 201 and ok.json()["base_url"] == "http://host.docker.internal:11434/v1" and not ok.json()["has_secret"]
    assert client.delete(f"/v1/users/me/ai-providers/{ok.json()['id']}", headers=H(tok["C"])).status_code == 204
    # a read-only token cannot modify
    assert client.post("/v1/users/me/ai-providers", headers=H(tok["A_ro"]),
                       json={"kind": "claude_plan_mcp"}).status_code == 403


def test_isolation_config(client, world, setup, dsn):
    """B shares all their data with A, but AI config is outside the sharing scope: A cannot read, change or delete B's providers."""
    ids, tok = world
    pb = setup["B"]
    assert client.get(f"/v1/users/{ids['B']}/ai-providers", headers=H(tok["A"])).status_code == 403
    assert client.get(f"/v1/users/{ids['B']}/ai-tokens", headers=H(tok["A"])).status_code == 403
    assert client.patch(f"/v1/users/me/ai-providers/{pb['id']}", headers=H(tok["A"]),
                        json={"api_key": "sk-hijack-0000000"}).status_code == 404
    assert client.patch(f"/v1/users/{ids['B']}/ai-providers/{pb['id']}", headers=H(tok["A"]),
                        json={"monthly_budget_usd": 999}).status_code == 403
    assert client.delete(f"/v1/users/me/ai-providers/{pb['id']}", headers=H(tok["A"])).status_code == 404
    with db(dsn) as conn:
        row = conn.execute("SELECT * FROM ai_providers WHERE id = %s", (pb["id"],)).fetchone()
        assert float(row["monthly_budget_usd"]) == 1 and providers.decrypt_secret(row, ids["B"]) == KEY_B
        # Ciphertext is bound to user_id: A's ciphertext copied under B cannot be decrypted; a row not owned by the current user is rejected too
        enc_a = conn.execute("SELECT encrypted_secret FROM ai_providers WHERE user_id = %s", (ids["A"],)).fetchone()
        with pytest.raises(Exception):
            crypto.decrypt(ids["B"], enc_a["encrypted_secret"])
        with pytest.raises(PermissionError):
            providers.decrypt_secret(row, ids["A"])


# ---------------------------------------------------------------- chat
def chat(client, token, message="今天怎么样", **kw):
    return client.post("/v1/assistant/chat", headers=H(token), json={"message": message, **kw})


def test_chat_uses_own_key_only(client, world, setup):
    ids, tok = world
    FakeAdapter.script = [{"text": "A 你|好"}]
    r = chat(client, tok["A"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = sse(r.text)
    assert [e for e, _ in evs][0] == "conversation" and evs[-1][0] == "done"
    assert "".join(d["delta"] for e, d in evs if e == "text") == "A 你好"
    FakeAdapter.script = [{"text": "B 好"}]
    assert chat(client, tok["B"]).status_code == 200
    call_a, call_b = FakeAdapter.calls
    assert (call_a["api_key"], call_a["model"]) == (KEY_A, "claude-opus-5-5")
    assert (call_b["api_key"], call_b["model"]) == (KEY_B, "gpt-6.1-sol")
    # Memory is per-user: A's system prompt has none of B's observation notes (even if B shared memory with A)
    assert "A 喜欢早上练" in call_a["system"] and "乳糖不耐" not in call_a["system"]
    assert "乳糖不耐" in call_b["system"] and "A 喜欢早上练" not in call_b["system"]
    assert KEY_A not in json.dumps(call_b, ensure_ascii=False, default=str)
    # Every user message is prefixed with the local time
    assert call_a["history"][-1]["content"][0]["text"].startswith("[当前本地时间")


def test_chat_read_tool_loop_and_audit(client, world, setup, dsn):
    ids, tok = world
    FakeAdapter.script = [
        {"tool_calls": [{"id": "t1", "name": "get_profile", "args": {"user": "me"}}]},
        {"text": "你是 A。"},
    ]
    evs = sse(chat(client, tok["A"], "我是谁").text)
    names = [e for e, _ in evs]
    assert ("tool", {"name": "get_profile", "status": "done"}) in evs and names[-1] == "done"
    assert names.count("usage") == 2
    second = FakeAdapter.calls[1]["history"]
    assert second[-1]["role"] == "tool" and '"display_name":"A"' in second[-1]["content"][0]["content"]
    with db(dsn) as conn:
        a = conn.execute("""SELECT channel, provider_id, model, ok FROM assistant_audit WHERE tool = 'get_profile'
                            ORDER BY id DESC LIMIT 1""").fetchone()
        assert a == {"channel": "api:anthropic_api", "provider_id": setup["A"]["id"], "model": "claude-opus-5-5", "ok": True}
        u = conn.execute("SELECT count(*) AS n, sum(cost_usd) AS c FROM ai_usage WHERE user_id = %s", (ids["A"],)).fetchone()
        assert u["n"] >= 3 and float(u["c"]) > 0


def test_chat_tool_cannot_read_unshared_or_write_others(client, world, setup, dsn):
    """Tools and MCP share one authorization: A reading D's data (not shared) errors; writes only go to oneself."""
    ids, tok = world
    FakeAdapter.script = [
        {"tool_calls": [{"id": "x1", "name": "get_profile", "args": {"user": str(ids["D"])}}]},
        {"text": "看不到。"},
    ]
    evs = sse(chat(client, tok["A"], "看看 D").text)
    assert ("tool", {"name": "get_profile", "status": "error"}) in evs
    assert "没有查看用户" in FakeAdapter.calls[1]["history"][-1]["content"][0]["content"]


def test_failed_tool_event_carries_the_validation_reason():
    """#183: a ValueError is a validation failure with a readable reason (field, excess); other errors stay a bare ✗,
    so the page can tell them from a network failure."""
    from body_engine.ai.chat import _tool_event
    zh = "蘑菇：添加糖不能多于总糖（added_sugar_g 9 g，sugar_g 5 g，超出 4 g）"
    assert _tool_event("log_food", "error", f"ValueError: {zh}")["data"] == {"name": "log_food", "status": "error", "message": zh}
    assert "message" not in _tool_event("get_profile", "error", "PermissionError: 没有查看用户 4 的权限")["data"]
    assert "message" not in _tool_event("log_food", "done", "{}")["data"]


def test_chat_write_needs_confirmation(client, world, setup, dsn, monkeypatch):
    ids, tok = world
    monkeypatch.setattr(chat_mod, "ALWAYS_CONFIRM", chat_mod.ALWAYS_CONFIRM | {"add_event"})   # exercise the confirm flow with a simple tool
    args = {"occurred_at": "2026-10-16T18:00", "title": "测试：肩响", "category": "pain", "body_part": "肩",
            "severity": 1, "note": None}
    FakeAdapter.script = [{"text": "我来记一下。", "tool_calls": [{"id": "w1", "name": "add_event", "args": args}]}]
    evs = sse(chat(client, tok["A"], "肩响了").text)
    assert evs[-1][0] == "confirm"
    pending = evs[-1][1]["calls"]
    assert len(pending) == 1 and pending[0]["tool"] == "add_event" and "测试：肩响" in pending[0]["summary"]
    conv_id = evs[-1][1]["conversation_id"]
    with db(dsn) as conn:
        assert conn.execute("SELECT count(*) AS n FROM events WHERE title = '测试：肩响'").fetchone()["n"] == 0
    # B cannot confirm A's write operation, nor see A's conversation
    assert client.post("/v1/assistant/chat/confirm", headers=H(tok["B"]),
                       json={"call_id": pending[0]["call_id"], "approve": True}).status_code == 404
    assert client.get(f"/v1/assistant/conversations/{conv_id}", headers=H(tok["B"])).status_code == 404
    assert client.get(f"/v1/assistant/conversations/{conv_id}", headers=H(tok["A"])).json()["pending"][0]["tool"] == "add_event"
    # A confirms -> written -> the model continues
    FakeAdapter.script = [{"text": "记好了。"}]
    evs = sse(client.post("/v1/assistant/chat/confirm", headers=H(tok["A"]),
                          json={"call_id": pending[0]["call_id"], "approve": True}).text)
    assert ("tool", {"name": "add_event", "status": "done", "call_id": pending[0]["call_id"]}) in evs and evs[-1][0] == "done"
    with db(dsn) as conn:
        assert conn.execute("SELECT user_id FROM events WHERE title = '测试：肩响'").fetchone()["user_id"] == ids["A"]
    # The same operation cannot be confirmed twice
    assert client.post("/v1/assistant/chat/confirm", headers=H(tok["A"]),
                       json={"call_id": pending[0]["call_id"], "approve": True}).status_code == 409


def test_chat_write_rejected_and_new_message_closes_pending(client, world, setup, dsn, monkeypatch):
    ids, tok = world
    monkeypatch.setattr(chat_mod, "ALWAYS_CONFIRM", chat_mod.ALWAYS_CONFIRM | {"add_event"})   # exercise the confirm flow with a simple tool
    args = {"occurred_at": "2026-10-16T19:00", "title": "测试：不该写", "category": None, "body_part": None,
            "severity": None, "note": None}
    FakeAdapter.script = [{"tool_calls": [{"id": "w2", "name": "add_event", "args": args}]}]
    evs = sse(chat(client, tok["A"], "记一下").text)
    call_id, conv_id = evs[-1][1]["calls"][0]["call_id"], evs[-1][1]["conversation_id"]
    FakeAdapter.script = [{"text": "好的，不记。"}]
    evs = sse(client.post("/v1/assistant/chat/confirm", headers=H(tok["A"]),
                          json={"call_id": call_id, "approve": False}).text)
    assert evs[-1][0] == "done"
    assert "用户拒绝" in FakeAdapter.calls[-1]["history"][-1]["content"][0]["content"]
    # Another pending confirmation, then ignore it and send a new message: the pending one counts as "not written", history stays intact
    FakeAdapter.script = [{"tool_calls": [{"id": "w3", "name": "add_event", "args": args}]}, {"text": "好"}]
    evs = sse(chat(client, tok["A"], "记一下", conversation_id=conv_id).text)
    assert evs[-1][0] == "confirm"
    sse(chat(client, tok["A"], "算了", conversation_id=conv_id).text)
    hist = FakeAdapter.calls[-1]["history"]
    assert [m["role"] for m in hist[-3:]] == ["assistant", "tool", "user"] and hist[-2]["content"][0]["is_error"]
    with db(dsn) as conn:
        assert conn.execute("SELECT count(*) AS n FROM events WHERE title = '测试：不该写'").fetchone()["n"] == 0


def test_logging_runs_directly_only_delete_asks(client, world, setup, dsn):
    """Owner's rule: logging writes run without confirmation; deleting / undoing still asks, and so does what others will see
    (circle likes, comments and invite codes)."""
    ids, tok = world
    args = {"occurred_at": "2026-10-16T20:00", "title": "测试：直接记", "category": None, "body_part": None,
            "severity": None, "note": None}
    FakeAdapter.script = [{"tool_calls": [{"id": "d1", "name": "add_event", "args": args}]}, {"text": "记好了"}]
    evs = sse(chat(client, tok["A"], "记一下").text)
    assert ("tool", {"name": "add_event", "status": "done"}) in evs and evs[-1][0] == "done"
    with db(dsn) as conn:
        assert conn.execute("SELECT user_id FROM events WHERE title = '测试：直接记'").fetchone()["user_id"] == ids["A"]
    FakeAdapter.script = [{"tool_calls": [{"id": "d2", "name": "delete_observation", "args": {"id": 999999}}]}]
    evs = sse(chat(client, tok["A"], "删掉那条").text)
    assert evs[-1][0] == "confirm" and evs[-1][1]["calls"][0]["tool"] == "delete_observation"
    assert chat_mod.ALWAYS_CONFIRM == {"undo_sparky_entry", "undo_meal_log", "undo_day_changes", "delete_journal_entry", "delete_lab_results", "delete_observation",
                                       "delete_supplement", "remove_product", "remove_shopping_items", "remove_staple", "delete_workout",
                                       "rollback_write", "delete_custom_exercise", "apply_memory_changes",
                                       "remove_card_from_plan", "delete_training_card", "delete_card_plan",
                                       "like_circle_post", "comment_circle_post", "create_circle_invite"}


def test_memory_writes_without_confirmation(client, world, setup, dsn):
    """Same as the body butler: observation notes are written directly without confirmation (only to oneself)."""
    ids, tok = world
    FakeAdapter.script = [{"tool_calls": [{"id": "m1", "name": "add_observation",
                                           "args": {"text": "测试：A 周三打篮球", "evidence": "用户原话"}}]}, {"text": "记住了"}]
    evs = sse(chat(client, tok["A"], "我每周三打篮球").text)
    assert ("tool", {"name": "add_observation", "status": "done"}) in evs and evs[-1][0] == "done"
    with db(dsn) as conn:
        assert conn.execute("SELECT user_id FROM assistant_observations WHERE text = '测试：A 周三打篮球'").fetchone()["user_id"] == ids["A"]


def test_read_only_login_cannot_write_via_chat(client, world, setup, dsn):
    ids, tok = world
    args = {"occurred_at": "2026-10-16T20:00", "title": "测试：只读", "category": None, "body_part": None,
            "severity": None, "note": None}
    FakeAdapter.script = [{"tool_calls": [{"id": "w4", "name": "add_event", "args": args}]}, {"text": "只读。"}]
    evs = sse(chat(client, tok["A_ro"], "记一下").text)
    assert ("tool", {"name": "add_event", "status": "error"}) in evs and evs[-1][0] == "done"


def test_images(client, world, setup):
    _, tok = world
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    FakeAdapter.script = [{"text": "看到了"}]
    r = chat(client, tok["A"], "这是什么", images=[{"media_type": "image/png", "data": png}])
    assert r.status_code == 200
    blocks = FakeAdapter.calls[-1]["history"][-1]["content"]
    assert blocks[1] == {"type": "image", "media_type": "image/png", "data": png}
    assert chat(client, tok["A"], "x", images=[{"media_type": "image/svg+xml", "data": png}]).status_code == 422
    assert chat(client, tok["A"], "x", images=[{"media_type": "image/png", "data": "@@@"}]).status_code == 422


def test_budget(client, world, setup, dsn):
    """B has a $1 monthly budget: one call (with a huge fake usage) overspends -> the loop stops before the next model call; later new messages get 402 directly."""
    ids, tok = world
    FakeAdapter.script = [{"tool_calls": [{"id": "b1", "name": "get_profile", "args": {"user": "me"}}],
                           "usage": {"input_tokens": 200_000, "output_tokens": 100_000}}]  # 0.4 + 1.0 = $1.4
    evs = sse(chat(client, tok["B"], "贵的问题").text)
    assert evs[-1][0] == "error" and evs[-1][1]["code"] == "budget"
    r = chat(client, tok["B"], "再问")
    assert r.status_code == 402 and r.json()["detail"]["code"] == "budget"
    # A's budget is unaffected (budget is per user + provider)
    FakeAdapter.script = [{"text": "ok"}]
    assert chat(client, tok["A"]).status_code == 200
    # Raising the budget lets it continue
    assert client.patch(f"/v1/users/me/ai-providers/{setup['B']['id']}", headers=H(tok["B"]),
                        json={"monthly_budget_usd": 50}).status_code == 200
    FakeAdapter.script = [{"text": "ok"}]
    assert chat(client, tok["B"]).status_code == 200


def test_long_conversation_folds_instead_of_too_long(client, world, setup, dsn, monkeypatch):
    """#53: no "start a new conversation" any more. Past the budget the older turns become a stored summary the model
    gets in the system prompt; tool calls keep working after the fold; the fold call is billed; the user still sees everything."""
    ids, tok = world
    monkeypatch.setattr(context, "MAX_MESSAGES", 6)
    monkeypatch.setattr(context, "KEEP_TURNS", 2)
    conv = None
    for i in range(3):   # 6 messages: fits, no fold
        FakeAdapter.script = [{"text": f"答{i}"}]
        evs = sse(chat(client, tok["A"], f"问{i}", **({"conversation_id": conv} if conv else {})).text)
        conv = evs[0][1]["id"]
        assert evs[-1][0] == "done"
    assert all(c["system"] != context.FOLD_SYSTEM for c in FakeAdapter.calls)
    FakeAdapter.calls = []
    # 4th message: 7 messages > 6 -> turns 0–1 are folded, then a tool round
    FakeAdapter.script = [{"text": "- 用户问过问0、问1", "usage": {"input_tokens": 3000, "output_tokens": 200}},
                          {"tool_calls": [{"id": "f1", "name": "get_profile", "args": {"user": "me"}}]},
                          {"text": "你是 A。"}]
    r = chat(client, tok["A"], "问3", conversation_id=conv)
    assert r.status_code == 200
    evs = sse(r.text)
    assert evs[-1][0] == "done" and ("tool", {"name": "get_profile", "status": "done"}) in evs
    assert [e for e, _ in evs].count("usage") == 3   # fold + 2 rounds
    fold, first, second = FakeAdapter.calls
    assert fold["system"] == context.FOLD_SYSTEM and fold["tools"] == []
    assert "问0" in fold["history"][0]["content"][0]["text"] and "问2" not in fold["history"][0]["content"][0]["text"]
    for call in (first, second):
        assert call["system"].endswith("- 用户问过问0、问1") and call["tools"]
        assert call["history"][0]["role"] == "user" and "问2" in call["history"][0]["content"][0]["text"]
        assert not any("问0" in json.dumps(m["content"], ensure_ascii=False) for m in call["history"])
    assert second["history"][-1]["role"] == "tool" and second["history"][-2]["content"][0]["name"] == "get_profile"
    with db(dsn) as c:
        row = c.execute("SELECT summary, summary_upto FROM ai_conversations WHERE id = %s", (conv,)).fetchone()
        a1 = c.execute("""SELECT id FROM ai_messages WHERE conversation_id = %s AND role = 'assistant' ORDER BY id
                          OFFSET 1 LIMIT 1""", (conv,)).fetchone()["id"]
        assert row == {"summary": "- 用户问过问0、问1", "summary_upto": a1}
        u = c.execute("""SELECT purpose, input_tokens, cost_usd FROM ai_usage WHERE conversation_id = %s AND purpose = 'compact'""",
                      (conv,)).fetchall()
        assert len(u) == 1 and u[0]["input_tokens"] == 3000 and float(u[0]["cost_usd"]) > 0
    # The user still sees the whole conversation
    view = client.get(f"/v1/assistant/conversations/{conv}", headers=H(tok["A"])).json()
    assert [m["text"] for m in view["messages"] if m["role"] == "user"] == ["问0", "问1", "问2", "问3"]
    # Next message: still over -> the old summary is folded into the new one together with the next turns
    FakeAdapter.calls = []
    FakeAdapter.script = [{"text": "- 合并后的摘要"}, {"text": "好"}]
    evs = sse(chat(client, tok["A"], "问4", conversation_id=conv).text)
    assert evs[-1][0] == "done"
    fold, answer = FakeAdapter.calls
    assert fold["history"][0]["content"][0]["text"].startswith("之前的摘要：\n- 用户问过问0、问1")
    assert answer["system"].endswith("- 合并后的摘要") and "问4" in answer["history"][-1]["content"][0]["text"]
    # Within the budget again: the stored summary is reused, no fold call
    FakeAdapter.calls = []
    FakeAdapter.script = [{"text": "好"}]
    sse(chat(client, tok["A"], "问5", conversation_id=conv).text)
    assert len(FakeAdapter.calls) == 1 and FakeAdapter.calls[0]["system"].endswith("- 合并后的摘要")


def test_failed_fold_still_answers_with_the_recent_turns(client, world, setup, dsn, monkeypatch):
    ids, tok = world
    monkeypatch.setattr(context, "MAX_MESSAGES", 4)
    monkeypatch.setattr(context, "KEEP_TURNS", 1)
    conv = None
    for i in range(2):
        FakeAdapter.script = [{"text": f"答{i}"}]
        conv = sse(chat(client, tok["A"], f"问{i}", **({"conversation_id": conv} if conv else {})).text)[0][1]["id"]
    real = FakeAdapter.stream_turn

    def flaky(self, system, history, tools):
        if system == context.FOLD_SYSTEM:
            raise adapters.AdapterError("boom", "unavailable")
        yield from real(self, system, history, tools)
    monkeypatch.setattr(FakeAdapter, "stream_turn", flaky)
    FakeAdapter.calls, FakeAdapter.script = [], [{"text": "好"}]
    evs = sse(chat(client, tok["A"], "问2", conversation_id=conv).text)
    assert evs[-1][0] == "done"
    assert [m["role"] for m in FakeAdapter.calls[0]["history"]] == ["user"]
    with db(dsn) as c:
        assert c.execute("SELECT summary FROM ai_conversations WHERE id = %s", (conv,)).fetchone()["summary"] is None


# ---------------------------------------------------------------- cards (ai/cards.py, flag jarvis_rich, #53)
@pytest.fixture
def rich(dsn):
    with db(dsn) as c:
        flags.set_flag(c, cards.FLAG, "all", actor="test")
    yield
    with db(dsn) as c:
        flags.set_flag(c, cards.FLAG, "off", actor="test")


def SC(**a):
    return {"type": None, "date": None, "metric": None, "days": None, "buttons": None, **a}


def test_cards_need_the_flag(client, world, setup):
    ids, tok = world
    FakeAdapter.script = [{"tool_calls": [{"id": "x1", "name": "show_card", "args": SC(type="metric", metric="recovery")}]},
                          {"text": "好"}]
    evs = sse(chat(client, tok["A"], "恢复怎么样").text)
    assert "card" not in [e for e, _ in evs] and evs[-1][0] == "done"
    first = FakeAdapter.calls[0]
    assert cards.NAME not in first["tools"] and cards.PROMPT not in first["system"]
    assert FakeAdapter.calls[1]["history"][-1]["content"][0]["is_error"]   # an unknown tool for this user


def test_show_card_metric_actions_and_reopen(client, world, setup, dsn, rich):
    ids, tok = world
    with db(dsn) as c:
        today = queries.local_today(c, ids["A"])
        for k in range(3):
            c.execute("""INSERT INTO daily_scores (user_id, date, recovery, algo_version) VALUES (%s, %s, %s, 'test')
                         ON CONFLICT (user_id, date) DO UPDATE SET recovery = EXCLUDED.recovery""",
                      (ids["A"], today - timedelta(days=k), 60 + k))
    FakeAdapter.script = [
        {"text": "看图", "tool_calls": [
            {"id": "s1", "name": "show_card", "args": SC(type="metric", metric="recovery", days=7)},
            {"id": "s2", "name": "show_card", "args": SC(type="actions", buttons=[{"label": "看睡眠", "text": "昨晚睡得怎么样"}])},
            {"id": "s3", "name": "show_card", "args": SC(type="html")}]},
        {"text": "就这样"}]
    evs = sse(chat(client, tok["A"], "恢复趋势").text)
    assert evs[-1][0] == "done"
    first = FakeAdapter.calls[0]
    assert first["tools"][-1] == cards.NAME and f"{cards.PROMPT}\n\n## 用户\n" in first["system"]
    got = [d for e, d in evs if e == "card"]
    assert [c["card"]["type"] for c in got] == ["metric", "actions"]
    m = got[0]["card"]
    assert m["v"] == 1 and len(m["dates"]) == 7 and m["values"][-3:] == [62, 61, 60] and m["latest"] == 60
    assert {"kind": "open", "page": "trends"} in m["actions"]
    assert got[1]["card"]["actions"] == [{"kind": "send", "label": "看睡眠", "text": "昨晚睡得怎么样"}]
    assert ("tool", {"name": "show_card", "status": "error"}) in evs
    results = {r["id"]: r for r in FakeAdapter.calls[1]["history"][-1]["content"]}
    assert results["s1"]["content"].startswith("已显示 recovery") and not results["s1"]["is_error"]
    assert results["s3"]["is_error"]
    conv = evs[0][1]["id"]
    with db(dsn) as c:
        rows = c.execute("SELECT call_id, card IS NOT NULL AS has FROM ai_tool_calls WHERE conversation_id = %s ORDER BY id",
                         (conv,)).fetchall()
        assert [(r["call_id"], r["has"]) for r in rows] == [("s1", True), ("s2", True), ("s3", False)]
    view = client.get(f"/v1/assistant/conversations/{conv}", headers=H(tok["A"])).json()
    asst = next(m for m in view["messages"] if m["role"] == "assistant" and m["cards"])
    assert [c["type"] for c in asst["cards"]] == ["metric", "actions"]


def test_training_and_meal_cards(client, world, setup, monkeypatch, rich):
    ids, tok = world
    from body_engine.nutrition import daily
    monkeypatch.setattr(daily, "nutrition", lambda conn, uid, start, end, include_entries=True: {
        "days": [{"date": start.isoformat(), "logged": True, "calories": 1500.0, "protein_g": 90.0, "carbs_g": 150.0,
                  "fat_g": 50.0, "goal": {"calories": 2000, "protein_g": 150}}],
        "entries": [{"id": "e1", "time": "12:30", "meal_type": "lunch", "food": "鸡胸肉", "quantity": 200, "unit": "g",
                     "calories": 330.0, "protein_g": 62.0, "source": "x", "notes": "不发给页面"}]})
    FakeAdapter.script = [{"tool_calls": [{"id": "t1", "name": "show_card", "args": SC(type="training", date="2026-10-20")},
                                          {"id": "t2", "name": "show_card", "args": SC(type="meal")}]},
                          {"text": "好"}]
    evs = sse(chat(client, tok["A"], "今天练什么吃什么").text)
    got = {d["card"]["type"]: d["card"] for e, d in evs if e == "card"}
    assert set(got) == {"training", "meal"}, evs
    t = got["training"]
    assert t["date"] == "2026-10-20" and isinstance(t["exercises"], list)
    meal = got["meal"]
    assert meal["totals"]["calories"] == 1500.0 and meal["goal"] == {"calories": 2000, "protein_g": 150, "carbs_g": None, "fat_g": None}
    assert meal["entries"] == [{"id": "e1", "time": "12:30", "meal_type": "lunch", "food": "鸡胸肉", "quantity": 200,
                                "unit": "g", "calories": 330.0, "protein_g": 62.0}]
    assert {"kind": "open", "page": "food"} in meal["actions"] and {"kind": "send", "key": "next_meal"} in meal["actions"]


def test_auto_card_after_writes_once_per_day(client, world, setup, dsn, monkeypatch, rich):
    ids, tok = world
    monkeypatch.setattr(cards, "auto_spec", lambda name, a, *_: {"type": "metric", "date": a["occurred_at"][:10], "metric": "recovery",
                                                              "days": 7} if name == "add_event" else None)

    def ev(i, day):
        return {"id": f"a{i}", "name": "add_event", "args": {"occurred_at": f"{day}T08:00", "title": f"测试：膝盖{i}",
                                                             "category": "pain", "body_part": "膝", "severity": 2, "note": None}}
    FakeAdapter.script = [{"tool_calls": [ev(1, "2026-10-19"), ev(2, "2026-10-19"), ev(3, "2026-10-18")]}, {"text": "记好了"}]
    evs = sse(chat(client, tok["A"], "膝盖疼了两天").text)
    got = [d for e, d in evs if e == "card"]
    assert [g["card"]["dates"][-1] for g in got] == ["2026-10-19", "2026-10-18"]
    names = [e for e, _ in evs]
    assert names.index("card") > max(i for i, (e, d) in enumerate(evs) if e == "tool")   # after all writes ran
    with db(dsn) as c:
        rows = c.execute("""SELECT call_id, card IS NOT NULL AS has FROM ai_tool_calls WHERE conversation_id = %s
                            ORDER BY id""", (evs[0][1]["id"],)).fetchall()
        assert [(r["call_id"], r["has"]) for r in rows] == [("a1", True), ("a2", False), ("a3", True)]


# ---------------------------------------------------------------- cards v2 (ai/cards_food.py, flag jarvis_cards_v2)
@pytest.fixture
def v2(dsn, rich):
    with db(dsn) as c:
        flags.set_flag(c, cards.FLAG_V2, "all", actor="test")
    yield
    with db(dsn) as c:
        flags.set_flag(c, cards.FLAG_V2, "off", actor="test")


def _fake_day(monkeypatch, entries=True):
    from body_engine.nutrition import daily
    monkeypatch.setattr(daily, "nutrition", lambda conn, uid, start, end, include_entries=True, client=None: {
        "days": [{"date": start.isoformat(), "logged": True, "calories": 1500.0, "protein_g": 90.0, "carbs_g": 150.0,
                  "fat_g": 50.0, "saturated_fat_g": 12.0, "added_sugar_g": 8.0, "fiber_g": 20.0,
                  "goal": {"name": "训练日", "day_type": "training", "calories": 2000, "protein_g": 150, "carbs_g": 200,
                           "fat_g": 60, "sat_fat_max_g": 20, "added_sugar_max_g": 25, "fiber_min_g": None}}],
        **({"entries": [{"id": "e1", "time": "12:30", "meal_type": "lunch", "food": "鸡胸肉", "quantity": 200, "unit": "g",
                         "calories": 330.0, "protein_g": 62.0}]} if entries else {})})


def test_v2_types_need_the_second_flag(client, world, setup, monkeypatch, rich):
    ids, tok = world
    _fake_day(monkeypatch)
    FakeAdapter.script = [{"tool_calls": [{"id": "g1", "name": "show_card", "args": SC(type="goals")},
                                          {"id": "m1", "name": "show_card", "args": SC(type="meal")}]}, {"text": "好"}]
    evs = sse(chat(client, tok["A"], "还差多少").text)
    first = FakeAdapter.calls[0]
    assert f"{cards.PROMPT}\n\n## 用户\n" in first["system"] and cards.PROMPT_V2 not in first["system"]
    got = [d["card"] for e, d in evs if e == "card"]
    assert [c["type"] for c in got] == ["meal"] and "entry_actions" not in got[0]   # exactly as before
    assert ("tool", {"name": "show_card", "status": "error"}) in evs


def test_v2_diet_cards(client, world, setup, dsn, monkeypatch, v2):
    ids, tok = world
    from body_engine.assistant import meals, recipe_seed, recipes
    _fake_day(monkeypatch)
    monkeypatch.setattr(chat_mod, "MAX_CARDS_PER_TURN", 10)   # exercise all 5 diet card builders in one turn
    with db(dsn) as c:
        r = recipes.create_recipe(c, ids["A"], {
            "name": "测试鸡胸饭", "slots": ["lunch"], "tags": ["鸡肉"], "prep_min": 10, "cook_min": 15, "servings": 2,
            "steps": ["煎鸡胸", "装盘"], "ingredients": [recipe_seed.ingredient("鸡胸肉", 300), recipe_seed.ingredient("米（生）", 180)]},
            sync=False)
        c.execute("UPDATE recipe_meta SET image = 'https://example.com/x.jpg', last_cooked_on = '2026-10-20' WHERE id = %s",
                  (r["id"],))
        meals.create_template(c, ids["A"], "测试早餐", "breakfast", meals.FIXED_BREAKFAST["items"], False)
    brief = {**{k: r[k] for k in ("id", "name", "favorite", "prep_min", "cook_min")}, "meal_kcal": 600, "meal_protein_g": 50,
             "with_staple": True, "labels": [{"label": "常吃", "tone": "neutral"}], "image": "/app/x.webp"}
    monkeypatch.setattr(recipes, "suggest", lambda conn, uid, day, slot: {
        "date": day.isoformat(), "slot": slot or "lunch", "remaining": {"kcal": 500, "protein_g": 60},
        "meal_target": {"kcal": 500, "protein_g": 60}, "suggestions": [brief]})
    FakeAdapter.script = [{"tool_calls": [
        {"id": "c1", "name": "show_card", "args": SC(type="goals")},
        {"id": "c2", "name": "show_card", "args": SC(type="suggest", slot="lunch")},
        {"id": "c3", "name": "show_card", "args": SC(type="recipe", id=r["id"])},
        {"id": "c4", "name": "show_card", "args": SC(type="templates")},
        {"id": "c5", "name": "show_card", "args": SC(type="recipe", id=999999)},
        {"id": "c6", "name": "show_card", "args": SC(type="meal")}]}, {"text": "好"}]
    evs = sse(chat(client, tok["A"], "吃什么").text)
    first = FakeAdapter.calls[0]
    assert cards.PROMPT_V2 in first["system"] and FakeAdapter.calls[0]["tools"][-1] == cards.NAME
    got = {d["card"]["type"]: d["card"] for e, d in evs if e == "card"}
    assert set(got) == {"goals", "suggest", "recipe", "templates", "meal"}, evs
    g = got["goals"]
    assert g["totals"]["calories"] == 1500.0 and g["goal"]["calories"] == 2000 and g["name"] == "训练日"
    sg = got["suggest"]["slots"][0]
    assert sg["slot"] == "lunch" and sg["items"][0]["kcal"] == 600 and sg["items"][0]["image"] == "/app/x.webp"
    assert {"kind": "send", "key": "more_meals"} in got["suggest"]["actions"]
    rc = got["recipe"]
    assert rc["id"] == r["id"] and rc["image"] is None   # a third-party image never reaches a card
    assert rc["last_cooked_on"] == "2026-10-20"   # stored as jsonb: dates become ISO strings
    assert rc["steps"] == 2 and [i["grams"] for i in rc["ingredients"]] == [150, 90]   # per serving
    assert {"kind": "open", "page": "recipe"} in rc["actions"] and {"kind": "send", "key": "log_recipe"} in rc["actions"]
    t = got["templates"]
    assert t["items"][0]["name"] == "测试早餐" and t["items"][0]["logged"] is False
    m = got["meal"]
    assert m["entry_actions"] == ["portion", "delete"] and {"kind": "send", "key": "undo_meal"} not in m["actions"]
    results = {x["id"]: x for x in FakeAdapter.calls[1]["history"][-1]["content"]}
    assert results["c5"]["is_error"] and results["c3"]["content"].startswith("已显示食谱卡")
    for a in [a for c in got.values() for a in c["actions"]]:   # only known pages and keys
        assert (a["kind"] == "open" and a["page"] in cards.OPEN_PAGES) or (a["kind"] == "send" and a["key"] in cards.SEND_KEYS)


def test_v2_shopping_card_and_auto_after_write(client, world, setup, dsn, v2):
    ids, tok = world
    FakeAdapter.script = [{"tool_calls": [{"id": "w1", "name": "add_shopping_items", "args": {
        "week": None, "items": [{"name": "测试鸡蛋", "product_id": None, "qty": 12, "unit": "pcs", "note": None}]}}]},
        {"text": "加好了"}]
    evs = sse(chat(client, tok["A"], "清单加一盒鸡蛋").text)
    got = [d["card"] for e, d in evs if e == "card"]
    assert [c["type"] for c in got] == ["shopping"], evs
    s = got[0]
    assert s["progress"]["total"] >= 1 and any(i["name"] == "测试鸡蛋" and not i["bought"] for i in s["items"])
    assert {"kind": "open", "page": "food.shopping"} in s["actions"]


def test_v2_read_auto_cards_only_for_the_fallback(dsn, world, monkeypatch, v2):
    ids, _ = world
    from body_engine.ai import chat as chat_mod
    _fake_day(monkeypatch)
    reads = [(None, "get_nutrition_goals", {"date": None}), (None, "get_nutrition_goals", {"date": None}),
             (None, "get_nutrition", {"start": "2026-10-01", "end": "2026-10-07"})]
    with db(dsn) as c:
        assert list(chat_mod._auto_cards(c, ids["A"], reads, v2=True, reads=False)) == []
        got = list(chat_mod._auto_cards(c, ids["A"], reads, v2=True, reads=True))
        assert [e["data"]["card"]["type"] for e in got] == ["goals"]   # once; a week of nutrition gets no card
        seen = {cards.spec_key({"type": "goals", "date": None})}   # already shown by the model this turn
        assert list(chat_mod._auto_cards(c, ids["A"], reads, v2=True, reads=True, seen=seen)) == []
        assert list(chat_mod._auto_cards(c, ids["A"], reads, v2=False, reads=True)) == []   # v2 off: as before


def test_v2_meal_card_after_a_log_can_undo(dsn, world, monkeypatch, v2):
    ids, _ = world
    from body_engine.ai import chat as chat_mod
    _fake_day(monkeypatch)
    with db(dsn) as c:
        got = list(chat_mod._auto_cards(c, ids["A"], [(0, "log_food", {"items": [{"date": None}]})], v2=True))
        assert {"kind": "send", "key": "undo_meal"} in got[0]["data"]["card"]["actions"]
        assert "written" not in got[0]["data"]["card"]   # no result given: as before
        # issue #445: two food writes of one turn -> one card carrying both writes' ids (the app undoes them itself)
        writes = [(0, "log_food", {"items": [{"date": None}]}, {"created": [{"id": "e1", "date": "2026-10-20"}]}),
                  (0, "log_meal_template", {"date": None}, {"log_id": 5, "date": "2026-10-20", "entries": [{"id": "e2"}]})]
        got = list(chat_mod._auto_cards(c, ids["A"], writes, v2=True))
        assert len(got) == 1 and got[0]["data"]["card"]["written"] == [
            {"tool": "log_food", "date": "2026-10-20", "entry_ids": ["e1"], "log_id": None, "meal": None, "foods": [],
             "calories": None, "protein_g": None},
            {"tool": "log_meal_template", "date": "2026-10-20", "entry_ids": ["e2"], "log_id": 5, "meal": None, "foods": [],
             "calories": None, "protein_g": None}]
        got = list(chat_mod._auto_cards(c, ids["A"], [(0, "undo_sparky_entry", {"kind": "food", "date": None})], v2=True))
        card = got[0]["data"]["card"]
        assert card["type"] == "meal" and {"kind": "send", "key": "undo_meal"} not in card["actions"]


# ---------------------------------------------------------------- product card (FB-12, flag product_card; ai/cards_product.py)
@pytest.fixture
def product_card(dsn, v2):
    with db(dsn) as c:
        flags.set_flag(c, cards.FLAG_PRODUCT, "all", actor="test")
    yield
    with db(dsn) as c:
        flags.set_flag(c, cards.FLAG_PRODUCT, "off", actor="test")


def _save_product_args(**kw):
    nutrition = {"kcal": 97, "protein_g": 9, "carbs_g": 4, "fat_g": 5, "sat_fat_g": None, "sugar_g": None, "sodium_mg": None}
    return {"product_id": None, "name": "测试希腊酸奶", "brand": "Chobani", "store": None, "category": "dairy_eggs",
            "package_size": 500, "package_unit": "g", "piece_g": None, "price": None, "currency": None, "nutrition": nutrition,
            "purine_level": None, "red_meat": None, "barcode": None, "matches": None, "note": None, "product_url": None,
            "nutrition_source": None, **kw}


def test_product_card_needs_its_own_flag(client, world, setup, v2):
    ids, tok = world
    FakeAdapter.script = [{"tool_calls": [{"id": "sp", "name": "save_product", "args": _save_product_args()},
                                          {"id": "p1", "name": "show_card", "args": SC(type="product", metric="测试希腊酸奶")}]},
                          {"text": "好"}]
    evs = sse(chat(client, tok["A"], "存一下这个酸奶").text)
    first = FakeAdapter.calls[0]
    assert cards.PROMPT_PRODUCT not in first["system"] and f"{cards.PROMPT_V2}\n\n## 用户\n" in first["system"]   # exactly as before
    assert "card" not in [e for e, _ in evs] and ("tool", {"name": "save_product", "status": "done"}) in evs
    results = {r["id"]: r for r in FakeAdapter.calls[1]["history"][-1]["content"]}
    assert results["p1"]["is_error"] and "还没有对这个用户开放" in results["p1"]["content"]


def test_product_card_after_save_product_and_on_request(client, world, setup, dsn, product_card):
    ids, tok = world
    FakeAdapter.script = [{"tool_calls": [{"id": "sp", "name": "save_product", "args": _save_product_args(name="测试希腊酸奶二号")}]},
                          {"text": "存好了"}]
    evs = sse(chat(client, tok["A"], "存一下这个酸奶").text)
    conv_id = evs[0][1]["id"]
    first = FakeAdapter.calls[0]
    assert f"{cards.PROMPT_PRODUCT}\n\n## 用户\n" in first["system"] and first["tools"][-1] == cards.NAME
    FakeAdapter.script = [{"tool_calls": [{"id": "p1", "name": "show_card", "args": SC(type="product", metric="测试希腊酸奶二号")}]},
                          {"text": "好"}]
    evs2 = sse(chat(client, tok["A"], "再给我看看这个酸奶", conversation_id=conv_id).text)
    got = [d["card"] for e, d in (*evs, *evs2) if e == "card"]
    assert [c["type"] for c in got] == ["product", "product"]            # after the save, and the one the model asked for
    for c in got:
        assert c["name"] == "测试希腊酸奶二号" and c["nutrition"]["per100"]["kcal"] == 97 and c["nutrition"]["serving"]["kind"] == "pack"
        assert c["stores"] == [] and c["history"] is None and c["pantry"] == []          # nothing recorded: the blocks are not there
        assert {"kind": "send", "key": "record_price"} in c["actions"] and {"kind": "send", "key": "log_product"} in c["actions"]
    last = {r["id"]: r for r in FakeAdapter.calls[-1]["history"][-1]["content"]}["p1"]
    assert last["content"].startswith("已显示商品卡「测试希腊酸奶二号」") and "拍价签或小票" in last["content"] and not last["is_error"]
    with db(dsn) as c:
        rows = c.execute("SELECT tool, card IS NOT NULL AS has FROM ai_tool_calls WHERE conversation_id = %s ORDER BY id",
                         (conv_id,)).fetchall()
    assert [(r["tool"], r["has"]) for r in rows] == [("save_product", True), ("show_card", True)]   # stored: a reopened chat draws them


def test_product_card_for_the_fallback_after_a_lookup(dsn, world, product_card):
    from body_engine.grocery import store
    ids, _ = world
    from body_engine.ai import chat as chat_mod
    with db(dsn) as c:
        store.save_product(c, ids["A"], _save_product_args(name="Lookup Yoghurt", brand="X", nutrition={"kcal": 60, "protein_g": 5}))
        reads = [(0, "find_products", {"q": "lookup yoghurt", "category": None}), (0, "find_products", {"q": None, "category": "snacks"})]
        assert list(chat_mod._auto_cards(c, ids["A"], reads, v2=True, reads=False)) == []
        got = list(chat_mod._auto_cards(c, ids["A"], reads, v2=True, reads=True))
        assert [e["data"]["card"]["type"] for e in got] == ["product"] and got[0]["data"]["card"]["name"] == "Lookup Yoghurt"


def test_v2_body_cards_build_without_data(dsn, world, v2):
    """Every body card builds for a user with (almost) no data, or fails with a ValueError the model can read."""
    ids, _ = world
    with db(dsn) as c:
        today = queries.local_today(c, ids["A"])
        c.execute("""INSERT INTO daily_scores (user_id, date, recovery, strain, algo_version) VALUES (%s, %s, 71, 9.5, 'test')
                     ON CONFLICT (user_id, date) DO UPDATE SET recovery = 71, strain = 9.5""", (ids["A"], today))
        with pytest.raises(ValueError):   # its own flag is off
            cards.build(c, ids["A"], {"type": "data_status"}, v2=True)
        flags.set_flag(c, "data_status", "all", actor="test")
        built = {}
        for t in cards.BODY_TYPES + ("sleep",):
            a = {"type": t, "date": None, "metric": {"trend": "hrv", "lab": "uric_acid"}.get(t), "days": None, "range": None}
            try:
                built[t] = cards.build(c, ids["A"], a, v2=True)
            except ValueError as e:
                built[t] = str(e)
        assert isinstance(built["lab"], str) and isinstance(built["water"], str), built   # no readings; water flag off
        for t in set(cards.BODY_TYPES) - {"lab", "water"}:
            card = built[t]
            assert isinstance(card, dict) and card["type"] == t, (t, card)
            assert json.loads(json.dumps(card)) == card   # plain JSON
            assert cards.summary(card).startswith("已显示"), t
            assert all(a["kind"] == "send" and a["key"] in cards.SEND_KEYS or a["kind"] == "open" and a["page"] in cards.OPEN_PAGES
                       for a in card["actions"]), t
        assert built["recovery"]["recovery"] == 71 and built["recovery"]["trend"]["series"]["recovery"]["values"][-1] == 71
        assert built["strain"]["trend"]["series"]["strain"]["values"][-1] == 9.5
        assert not {t["key"] for t in built["data_status"]["types"]} & {"ecg", "heartbeats"}
        with pytest.raises(ValueError):
            cards.build(c, ids["A"], {"type": "trend", "metric": "not_a_metric"}, v2=True)
        with pytest.raises(ValueError):
            cards.build(c, ids["A"], {"type": "recovery"})   # v2 off
        flags.set_flag(c, "data_status", "off", actor="test")
        v1 = cards.build(c, ids["A"], {"type": "sleep"})   # v1 sleep card: exactly the old fields
        assert not {"more", "parts", "avg7"} & set(v1) and {"more", "parts", "avg7"} <= set(built["sleep"])


def test_subscription_users_get_redirect(client, world, setup, monkeypatch):
    ids, tok = world
    monkeypatch.setenv("BODY_ASSISTANT_USER_ID", str(ids["C"]))
    monkeypatch.setenv("BODY_ASSISTANT_URL", "https://claude.ai/code/session_owner")
    r = chat(client, tok["C"])  # The deployer: no API configured -> go to the Claude app
    assert r.status_code == 409 and r.json()["detail"] == {
        "code": "subscription", "message": "请在 Claude app 中使用身体管家", "assistant_url": "https://claude.ai/code/session_owner"}
    r = chat(client, tok["D"])  # Codex subscription -> use it in Codex, no access to someone else's butler link
    assert r.status_code == 409 and r.json()["detail"]["code"] == "subscription"
    assert r.json()["detail"]["assistant_url"] is None and "Codex" in r.json()["detail"]["message"]
    assert FakeAdapter.calls == []
    # /v1/web/me: how "Ask the butler" works
    for who, mode, url in (("A", "api", None), ("C", "butler", "https://claude.ai/code/session_owner"), ("D", "mcp", None)):
        client.cookies.clear()
        client.post("/v1/web/login", json={"token": tok[who]})
        me = client.get("/v1/web/me").json()
        assert me["ai"]["mode"] == mode and me["assistant_url"] == url, who
    client.cookies.clear()


def test_cookie_chat_needs_csrf_header(client, world, setup):
    _, tok = world
    client.cookies.clear()
    client.post("/v1/web/login", json={"token": tok["A"]})
    assert client.post("/v1/assistant/chat", json={"message": "hi"}).status_code == 403
    FakeAdapter.script = [{"text": "hi"}]
    assert client.post("/v1/assistant/chat", json={"message": "hi"}, headers=CSRF).status_code == 200
    client.cookies.clear()


# ---------------------------------------------------------------- remote MCP
MCP_H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
         "MCP-Protocol-Version": "2025-06-18"}


def rpc(client, token, method, params=None, id_=1):
    body = {"jsonrpc": "2.0", "id": id_, "method": method, "params": params or {}}
    headers = {**MCP_H, **({"Authorization": f"Bearer {token}"} if token else {})}
    return client.post("/mcp", headers=headers, json=body)


def test_mcp_token_scope(client, world, setup):
    """An AI token only works on /mcp; ordinary tokens and cookies cannot be used on /mcp."""
    ids, tok = world
    r = client.post("/v1/users/me/ai-tokens", headers=H(tok["A"]), json={"client": "claude-code"})
    assert r.status_code == 201 and r.json()["name"] == "mcp:claude-code"
    mcp_tok = r.json()["token"]
    assert client.get("/v1/me", headers=H(mcp_tok)).status_code == 401
    assert client.get("/v1/users/me/ai-providers", headers=H(mcp_tok)).status_code == 401
    assert client.post("/v1/web/login", json={"token": mcp_tok}).status_code == 401
    assert rpc(client, None, "tools/list").status_code == 401
    assert rpc(client, tok["A"], "tools/list").status_code == 401
    assert client.post("/v1/users/me/ai-tokens", headers=H(tok["A"]), json={"client": "Bad Name!"}).status_code == 422
    assert client.post(f"/v1/users/{ids['A']}/ai-tokens", headers=H(tok["B"]), json={"client": "x"}).status_code == 403
    world[1]["A_mcp"] = mcp_tok


def test_mcp_tools_own_data_and_audit(client, world, setup, dsn):
    ids, tok = world
    t = tok["A_mcp"]
    init = rpc(client, t, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "pytest", "version": "1"}})
    assert init.status_code == 200, init.text
    assert init.json()["result"]["serverInfo"]["name"] == "body-engine"
    tools = rpc(client, t, "tools/list", id_=2).json()["result"]["tools"]
    by = {x["name"]: x for x in tools}
    assert "get_briefing" in by and by["add_event"]["annotations"]["readOnlyHint"] is False
    assert "get_profile" not in by and by["find_tools"]["annotations"]["readOnlyHint"] is True   # not core (#99): still callable
    res = rpc(client, t, "tools/call", {"name": "get_profile", "arguments": {"user": "me"}}, id_=3).json()["result"]
    assert not res.get("isError") and json.loads(res["content"][0]["text"])["display_name"] == "A"
    res = rpc(client, t, "tools/call", {"name": "get_profile", "arguments": {"user": str(ids["D"])}}, id_=4).json()["result"]
    assert res["isError"] and "没有查看用户" in res["content"][0]["text"]
    prompts = rpc(client, t, "prompts/list", id_=5).json()["result"]["prompts"]
    assert prompts[0]["name"] == "butler"
    p = rpc(client, t, "prompts/get", {"name": "butler"}, id_=6).json()["result"]
    assert "身体管家" in p["messages"][0]["content"]["text"]
    with db(dsn) as conn:
        a = conn.execute("""SELECT user_id, channel, ok FROM assistant_audit WHERE tool = 'get_profile'
                            ORDER BY id DESC LIMIT 2""").fetchall()
        assert a == [{"user_id": ids["A"], "channel": "mcp:claude-code", "ok": False},
                     {"user_id": ids["A"], "channel": "mcp:claude-code", "ok": True}]


def test_mcp_relaxed_schema_and_briefing(client, world, setup):
    """tools/list carries the relaxed schemas (nullable / defaulted args optional), omitted args are filled in server-side,
    results are compact JSON; get_briefing only shows the caller's own data unless shared."""
    ids, tok = world
    t = tok["A_mcp"]
    by = {x["name"]: x for x in rpc(client, t, "tools/list").json()["result"]["tools"]}
    assert "user" not in by["get_briefing"]["inputSchema"].get("required", [])
    food = by["log_food"]["inputSchema"]["properties"]["items"]["items"]
    assert "time" not in food["required"] and "calories" in food["required"] and "additionalProperties" not in food
    res = rpc(client, t, "tools/call", {"name": "get_profile", "arguments": {}}).json()["result"]
    assert not res.get("isError") and json.loads(res["content"][0]["text"])["display_name"] == "A"
    res = rpc(client, t, "tools/call", {"name": "get_briefing", "arguments": {}}).json()["result"]
    text = res["content"][0]["text"]
    assert not res.get("isError") and '":' in text and '": ' not in text
    b = json.loads(text)
    assert b["me"]["display_name"] == "A" and "now" in b
    assert "A 喜欢早上练" in text and "乳糖" not in text           # B shared everything with A, but "me" is A
    res = rpc(client, t, "tools/call", {"name": "get_briefing", "arguments": {"user": str(ids["D"])}}).json()["result"]
    assert res["isError"] and "没有查看用户" in res["content"][0]["text"]


def test_mcp_read_only_and_revoke(client, world, setup):
    ids, tok = world
    r = client.post("/v1/users/me/ai-tokens", headers=H(tok["B"]), json={"client": "codex", "read_only": True}).json()
    ro = r["token"]
    names = {x["name"] for x in rpc(client, ro, "tools/list").json()["result"]["tools"]}
    assert "get_briefing" in names and "add_event" not in names and "log_food" not in names
    assert "find_tools" in names and "run_read_tool" in names and "run_write_tool" not in names
    res = rpc(client, ro, "tools/call", {"name": "add_event", "arguments": {
        "occurred_at": "2026-10-16T10:00", "title": "x", "category": None, "body_part": None, "severity": None,
        "note": None}}).json()["result"]
    assert res["isError"] and "只读" in res["content"][0]["text"]
    # B's token only represents B (only what A shared with B is visible; here A shared nothing with B)
    res = rpc(client, ro, "tools/call", {"name": "get_profile", "arguments": {"user": str(ids["A"])}}).json()["result"]
    assert res["isError"]
    listed = client.get("/v1/users/me/ai-tokens", headers=H(tok["B"])).json()["tokens"]
    assert [x["name"] for x in listed] == ["mcp:codex"] and "token" not in listed[0]
    # A cannot revoke B's token
    assert client.delete(f"/v1/users/me/ai-tokens/{r['id']}", headers=H(tok["A"])).status_code == 404
    assert client.delete(f"/v1/users/me/ai-tokens/{r['id']}", headers=H(tok["B"])).status_code == 204
    assert rpc(client, ro, "tools/list").status_code == 401


# ---------------------------------------------------------------- tool groups and meta tools (#99)
def _ev_args(title):
    return {"occurred_at": "2026-10-16T21:00", "title": title, "category": None, "body_part": None, "severity": None, "note": None}


def test_chat_page_groups_and_meta_tools(client, world, setup, dsn, monkeypatch):
    """The page picks the groups sent besides the core and stays with the conversation; find_tools + run_read_tool reach
    any other tool, and the audit / tool-call row carry the real tool name; read and write never mix."""
    ids, tok = world
    FakeAdapter.script = [
        {"tool_calls": [{"id": "f1", "name": "find_tools", "args": {"group": "records", "query": None}}]},
        {"tool_calls": [{"id": "r1", "name": "run_read_tool", "args": {"name": "get_profile", "args": {}}}]},
        {"text": "你是 A。"},
    ]
    evs = sse(chat(client, tok["A"], "我是谁", page="food.shopping").text)
    sent = [t.name for t in toolsets.for_page(TOOLS, "food.shopping")]
    assert all(c["tools"] == sent for c in FakeAdapter.calls) and len(FakeAdapter.calls) == 3
    assert "get_shopping_list" in sent and "get_profile" not in sent and sent[-1] == "run_write_tool"
    assert ("tool", {"name": "find_tools", "status": "done"}) in evs and ("tool", {"name": "get_profile", "status": "done"}) in evs
    hist = FakeAdapter.calls[1]["history"][-1]["content"][0]
    assert hist["name"] == "find_tools" and "get_lab_history" in hist["content"] and "run_read_tool" in hist["content"]
    assert '"display_name":"A"' in FakeAdapter.calls[2]["history"][-1]["content"][0]["content"]
    conv_id = next(d for e, d in evs if e == "conversation")["id"]
    with db(dsn) as conn:
        assert conn.execute("SELECT pages FROM ai_conversations WHERE id = %s", (conv_id,)).fetchone()["pages"] == ["food.shopping"]
        rows = conn.execute("SELECT call_id, tool, status FROM ai_tool_calls WHERE conversation_id = %s ORDER BY id",
                            (conv_id,)).fetchall()
        assert [(r["call_id"], r["tool"], r["status"]) for r in rows] == [("f1", "find_tools", "done"), ("r1", "get_profile", "done")]
        a = conn.execute("SELECT tool, channel, ok FROM assistant_audit ORDER BY id DESC LIMIT 1").fetchone()
        assert a == {"tool": "get_profile", "channel": "api:anthropic_api", "ok": True}
        assert conn.execute("SELECT count(*) AS n FROM assistant_audit WHERE tool IN ('find_tools', 'run_read_tool')").fetchone()["n"] == 0
    # The next message from the same page (or with no page) keeps exactly the same tools: stable cached prefix
    for again in ("food.shopping", None):
        FakeAdapter.calls.clear()
        FakeAdapter.script = [{"text": "好"}]
        sse(chat(client, tok["A"], "再问", conversation_id=conv_id, **({"page": again} if again else {})).text)
        assert FakeAdapter.calls[0]["tools"] == sent
    # No page = core only; read / write tools behind the wrong meta tool are refused and nothing is written
    FakeAdapter.calls.clear()
    FakeAdapter.script = [{"tool_calls": [
        {"id": "x1", "name": "run_read_tool", "args": {"name": "add_event", "args": _ev_args("测试：读写混用")}},
        {"id": "x2", "name": "run_write_tool", "args": {"name": "get_profile", "args": {}}},
        {"id": "x3", "name": "run_read_tool", "args": {"name": "no_such_tool", "args": {}}}]}, {"text": "好"}]
    evs = sse(chat(client, tok["A"], "记一下").text)
    assert FakeAdapter.calls[0]["tools"] == [t.name for t in toolsets.for_page(TOOLS, None)]
    assert [d for e, d in evs if e == "tool"] == [{"name": "run_read_tool", "status": "error"},
                                                  {"name": "run_write_tool", "status": "error"},
                                                  {"name": "run_read_tool", "status": "error"}]
    results = FakeAdapter.calls[1]["history"][-1]["content"]
    assert "run_write_tool" in results[0]["content"] and "run_read_tool" in results[1]["content"] and results[2]["is_error"]
    with db(dsn) as conn:
        assert conn.execute("SELECT count(*) AS n FROM events WHERE title = '测试：读写混用'").fetchone()["n"] == 0


def test_chat_new_page_adds_its_groups(client, world, setup, dsn):
    """Owner's decision on #107, capped after review: a page new to the conversation adds its groups (TOOLS order, the tools
    already sent keep their relative order); while core + all the pages' groups fit PAGE_BUDGET_CHARS they accumulate,
    beyond it the oldest pages' groups are dropped (the current page always stays; find_tools still reaches the rest)."""
    ids, tok = world
    names = lambda pages: [t.name for t in toolsets.for_page(TOOLS, pages)]

    def send(text, conv_id, page, script=None):
        FakeAdapter.calls.clear()
        FakeAdapter.script = script or [{"text": "好"}]
        evs = sse(chat(client, tok["A"], text, page=page, **({"conversation_id": conv_id} if conv_id else {})).text)
        return evs, next(d for e, d in evs if e == "conversation")["id"]

    def pages_of(conv_id):
        with db(dsn) as conn:
            return conn.execute("SELECT pages FROM ai_conversations WHERE id = %s", (conv_id,)).fetchone()["pages"]

    # the owner's case: started on today, a message from food.shopping -> the grocery group is sent from then on
    _, conv_id = send("今天适合练吗", None, "today")
    before = FakeAdapter.calls[0]["tools"]
    assert before == names(["today"]) and "get_shopping_list" not in before
    evs, _ = send("按下周菜单列清单", conv_id, "food.shopping",
                  [{"tool_calls": [{"id": "g1", "name": "get_shopping_list", "args": {}}]}, {"text": "好"}])
    after = FakeAdapter.calls[0]["tools"]
    assert {t.name for t in TOOLS if t.group == "grocery"} <= set(after) and FakeAdapter.calls[1]["tools"] == after
    assert [n for n in before if n in after] == [n for n in after if n in before]       # relative order unchanged
    assert after[-3:] == ["find_tools", "run_read_tool", "run_write_tool"]
    assert ("tool", {"name": "get_shopping_list", "status": "done"}) in evs             # called directly, no find_tools round
    # today + food.shopping together are over the cap, so today's groups made way (core stays)
    assert toolsets.definition_chars(toolsets.for_page(TOOLS, ["today", "food.shopping"])) > ai_params.PAGE_BUDGET_CHARS
    assert pages_of(conv_id) == ["food.shopping"] and after == names(["food.shopping"])
    # pages that fit together accumulate; re-visiting or an unknown page id changes nothing
    _, conv2 = send("记日记", None, "record.journal")
    _, _ = send("你记得我什么", conv2, "me")
    both = FakeAdapter.calls[0]["tools"]
    assert both == names(["record.journal", "me"]) and set(names(["record.journal"])) < set(both)
    for page in ("record.journal", "no-such-page"):
        send("再问", conv2, page)
        assert FakeAdapter.calls[0]["tools"] == both
    assert pages_of(conv2) == ["me", "record.journal"]

def test_chat_run_write_tool_keeps_confirm_and_read_only(client, world, setup, dsn, monkeypatch):
    """ALWAYS_CONFIRM goes by the real name behind run_write_tool; a read-only login cannot write through it."""
    ids, tok = world
    FakeAdapter.script = [{"tool_calls": [{"id": "c1", "name": "run_write_tool",
                                           "args": {"name": "delete_observation", "args": {"observation_id": 999999}}}]}]
    evs = sse(chat(client, tok["A"], "删掉那条").text)
    assert evs[-1][0] == "confirm" and evs[-1][1]["calls"][0]["tool"] == "delete_observation"
    # wrong arguments are refused against the real schema before any confirm card
    FakeAdapter.script = [{"tool_calls": [{"id": "c0", "name": "run_write_tool",
                                           "args": {"name": "delete_observation", "args": {"id": 999999}}}]}, {"text": "好"}]
    evs = sse(chat(client, tok["A"], "删掉那条").text)
    assert ("tool", {"name": "run_write_tool", "status": "error"}) in evs and not any(e == "confirm" for e, _ in evs)
    assert "observation_id" in FakeAdapter.calls[-1]["history"][-1]["content"][0]["content"]
    # a plain write through run_write_tool runs directly, audited under its own name
    FakeAdapter.script = [{"tool_calls": [{"id": "c2", "name": "run_write_tool",
                                           "args": {"name": "add_event", "args": _ev_args("测试：经元工具写")}}]}, {"text": "记好了"}]
    evs = sse(chat(client, tok["A"], "记一下").text)
    assert ("tool", {"name": "add_event", "status": "done"}) in evs
    with db(dsn) as conn:
        assert conn.execute("SELECT user_id FROM events WHERE title = '测试：经元工具写'").fetchone()["user_id"] == ids["A"]
        assert conn.execute("SELECT tool FROM assistant_audit ORDER BY id DESC LIMIT 1").fetchone()["tool"] == "add_event"
    FakeAdapter.script = [{"tool_calls": [{"id": "c3", "name": "run_write_tool",
                                           "args": {"name": "add_event", "args": _ev_args("测试：只读经元工具")}}]}, {"text": "只读"}]
    evs = sse(chat(client, tok["A_ro"], "记一下").text)
    assert ("tool", {"name": "run_write_tool", "status": "error"}) in evs
    assert "只读" in FakeAdapter.calls[-1]["history"][-1]["content"][0]["content"]
    with db(dsn) as conn:
        assert conn.execute("SELECT count(*) AS n FROM events WHERE title = '测试：只读经元工具'").fetchone()["n"] == 0


def test_mcp_core_list_and_meta_tools(client, world, setup, dsn):
    """tools/list = core + delete / undo tools + meta (≤ 35k); everything else is found and run through the meta tools with
    the same authorization and an audit under the real name; deletes must be called by their own name."""
    ids, tok = world
    t = tok["A_mcp"]
    tools = rpc(client, t, "tools/list").json()["result"]["tools"]
    assert [x["name"] for x in tools] == [x.name for x in toolsets.for_mcp(True)]
    size = sum(len(json.dumps({"name": x["name"], "description": x["description"], "input_schema": x["inputSchema"]},
                              ensure_ascii=False)) for x in tools)
    assert size <= ai_params.MCP_LIST_BUDGET_CHARS, size
    by = {x["name"]: x for x in tools}
    assert by["run_read_tool"]["annotations"]["readOnlyHint"] is True and by["run_write_tool"]["annotations"]["readOnlyHint"] is False
    assert "args" not in by["run_read_tool"]["inputSchema"].get("required", [])

    def call(name, arguments):
        return rpc(client, t, "tools/call", {"name": name, "arguments": arguments}).json()["result"]

    found = call("find_tools", {"query": "化验 趋势"})
    assert not found.get("isError") and "get_lab_history" in found["content"][0]["text"]
    res = call("run_read_tool", {"name": "get_profile", "args": {}})
    assert not res.get("isError") and json.loads(res["content"][0]["text"])["display_name"] == "A"
    res = call("run_read_tool", {"name": "get_profile", "args": {"user": str(ids["D"])}})
    assert res["isError"] and "没有查看用户" in res["content"][0]["text"]       # same shares check as a direct call
    res = call("run_read_tool", {"name": "add_event", "args": _ev_args("测试：MCP 混用")})
    assert res["isError"] and "run_write_tool" in res["content"][0]["text"]
    res = call("run_write_tool", {"name": "delete_observation", "args": {"id": 1}})
    assert res["isError"] and "直接调用" in res["content"][0]["text"]
    res = call("run_write_tool", {"name": "add_event", "args": _ev_args("测试：MCP 元工具写")})
    assert not res.get("isError"), res
    with db(dsn) as conn:
        assert conn.execute("SELECT user_id FROM events WHERE title = '测试：MCP 元工具写'").fetchone()["user_id"] == ids["A"]
        assert conn.execute("SELECT count(*) AS n FROM events WHERE title = '测试：MCP 混用'").fetchone()["n"] == 0
        a = conn.execute("SELECT tool, channel, ok FROM assistant_audit ORDER BY id DESC LIMIT 3").fetchall()
        assert a[0] == {"tool": "add_event", "channel": "mcp:claude-code", "ok": True}
        assert {r["tool"] for r in a} <= {"add_event", "get_profile"}
    # a read-only token sees no write tool, no run_write_tool, and cannot write through it
    ro = client.post("/v1/users/me/ai-tokens", headers=H(tok["B"]), json={"client": "ro-meta", "read_only": True}).json()["token"]
    names = [x["name"] for x in rpc(client, ro, "tools/list").json()["result"]["tools"]]
    assert names == [x.name for x in toolsets.for_mcp(False)] and "run_write_tool" not in names
    res = rpc(client, ro, "tools/call", {"name": "run_write_tool", "arguments": {"name": "add_event", "args": _ev_args("测试：MCP 只读")}}).json()["result"]
    assert res["isError"] and "只读" in res["content"][0]["text"]
    found = rpc(client, ro, "tools/call", {"name": "find_tools", "arguments": {"group": "records"}}).json()["result"]
    assert "add_event" not in found["content"][0]["text"] and "list_events" in found["content"][0]["text"]



def test_mcp_playbook_prompts(client, world, setup):
    """#100: every playbook is an MCP prompt next to butler, and get_playbook returns the very same text."""
    ids, tok = world
    t = tok["A_mcp"]
    prompts = rpc(client, t, "prompts/list").json()["result"]["prompts"]
    assert [p["name"] for p in prompts] == ["butler", *playbooks.NAMES]
    assert all(p["title"] and p["description"] for p in prompts)
    for name in playbooks.NAMES:
        got = rpc(client, t, "prompts/get", {"name": name}).json()["result"]
        text = got["messages"][0]["content"]["text"]
        assert text == playbooks.text(name) and got["description"] == playbooks.title(name)
        res = rpc(client, t, "tools/call", {"name": "get_playbook", "arguments": {"name": name}}).json()["result"]
        assert not res.get("isError") and json.loads(res["content"][0]["text"])["text"] == text
    assert "error" in rpc(client, t, "prompts/get", {"name": "nope"}).json()
    names = {x["name"] for x in rpc(client, t, "tools/list").json()["result"]["tools"]}
    assert {"get_playbook", "get_training_context", "get_week_review_context"} <= names   # in the core group

# ---------------------------------------------------------------- Gemini Plan & Gemini CLI
def test_gemini_plan_mcp_and_redirect(client, world):
    ids, tok = world
    r = client.post("/v1/users/me/ai-providers", headers=H(tok["D"]), json={"kind": "gemini_plan_mcp", "is_default": True})
    assert r.status_code == 201
    pid = r.json()["id"]
    assert r.json()["kind"] == "gemini_plan_mcp" and "Google AI Pro / Ultra 订阅" in r.json()["label"]
    # When default provider is gemini_plan_mcp, chat redirects to Antigravity (Gemini CLI dropped subscriptions on 2026-06-18)
    r_chat = chat(client, tok["D"])
    assert r_chat.status_code == 409
    detail = r_chat.json()["detail"]
    assert detail["code"] == "subscription"
    assert "Antigravity" in detail["message"] and "Gemini CLI" not in detail["message"]
    # Clean up
    client.delete(f"/v1/users/me/ai-providers/{pid}", headers=H(tok["D"]))


def test_retired_gemini_cli_row_can_only_be_deleted(client, world, dsn):
    """The server-side Gemini CLI (kind gemini_cli) was retired (migration 460): it is gone from the catalog, can't be created,
    an old row shows as retired, can't be changed, turned on or chatted with, Jarvis falls back, and the row can be deleted."""
    ids, tok = world
    cat = client.get("/v1/users/me/ai-providers", headers=H(tok["C"])).json()["kinds"]
    assert not any(k["kind"] == "gemini_cli" for k in cat)
    assert client.post("/v1/users/me/ai-providers", headers=H(tok["C"]), json={"kind": "gemini_cli"}).status_code == 422
    with psycopg.connect(dsn, row_factory=dict_row) as conn:   # a row from before the retirement, as migration 460 leaves it
        pid = conn.execute("""INSERT INTO ai_providers (user_id, kind, display_name, model, status, is_default)
                              VALUES (%s, 'gemini_cli', 'Google AI 订阅（服务端 Gemini CLI）', 'gemini-2.5-flash', 'disabled', false)
                              RETURNING id""", (ids["C"],)).fetchone()["id"]
    try:
        row = next(p for p in client.get("/v1/users/me/ai-providers", headers=H(tok["C"])).json()["providers"] if p["id"] == pid)
        assert row["retired"] and row["status"] == "disabled" and "已下线" in row["display_name"]
        r = client.patch(f"/v1/users/me/ai-providers/{pid}", headers=H(tok["C"]), json={"status": "active"})
        assert r.status_code == 422 and "下线" in r.json()["detail"]
        from body_engine.ai import catalog, choice
        assert not catalog.kind_allowed("gemini_cli") and "gemini_cli" not in adapters.ADAPTERS
        with psycopg.connect(dsn, row_factory=dict_row) as conn:   # even if it were still on and the default, Jarvis can't use it
            r0 = conn.execute("SELECT * FROM ai_providers WHERE id = %s", (pid,)).fetchone()
            assert not choice.usable(conn, {**r0, "status": "active", "is_default": True})
    finally:
        assert client.delete(f"/v1/users/me/ai-providers/{pid}", headers=H(tok["C"])).status_code in (200, 204)


def test_free_tier_budget_zero_price(client, world):
    """Free Tier configuration (price_in=0, price_out=0) is marked free and not blocked by monthly_budget_usd=0."""
    ids, tok = world
    r = client.post("/v1/users/me/ai-providers", headers=H(tok["A"]), json={
        "kind": "gemini_api",
        "api_key": "AIzaSyFakeKeyForTest",
        "model": "gemini-3.6-flash",
        "monthly_budget_usd": 0,
        "price_in_per_mtok": 0.0,
        "price_out_per_mtok": 0.0,
    })
    assert r.status_code == 201
    pid = r.json()["id"]
    # Chat loop does not block with 402 budget error
    FakeAdapter.script = [{"text": "Free tier ok"}]
    r_chat = chat(client, tok["A"], "test free tier")
    assert r_chat.status_code == 200
    # Clean up
    client.delete(f"/v1/users/me/ai-providers/{pid}", headers=H(tok["A"]))


def test_gemini_api_adapter_cached_tokens():
    from unittest.mock import MagicMock
    from body_engine.ai.adapters.gemini_api import GeminiAdapter
    adapter = GeminiAdapter("gemini-2.5-flash", "AIzaTest")
    meta = MagicMock()
    meta.prompt_token_count = 1000
    meta.cached_content_token_count = 600
    meta.candidates_token_count = 200
    meta.thoughts_token_count = 0
    usage = adapter._extract_usage(meta)
    assert usage["input_tokens"] == 400
    assert usage["cache_read_tokens"] == 600
    assert usage["output_tokens"] == 200


def test_confirm_undo_emits_auto_card(client, world, setup, dsn, monkeypatch, v2):
    """B2: confirming an undo tool listed in AUTO_V2 emits its automatic card and stores it on ai_tool_calls."""
    ids, tok = world
    _fake_day(monkeypatch)
    monkeypatch.setattr(chat_mod, "run_tool", lambda conn, uid, ch, name, args, **kw: {"undone": True})
    FakeAdapter.script = [{"tool_calls": [{"id": "u1", "name": "undo_meal_log", "args": {"log_id": 1}}]}]
    evs = sse(chat(client, tok["A"], "撤销刚才那餐").text)
    assert evs[-1][0] == "confirm"
    call_id = evs[-1][1]["calls"][0]["call_id"]
    FakeAdapter.script = [{"text": "已撤销。"}]
    evs2 = sse(client.post("/v1/assistant/chat/confirm", headers=H(tok["A"]),
                           json={"call_id": call_id, "approve": True}).text)
    got = [d["card"] for e, d in evs2 if e == "card"]
    assert [c["type"] for c in got] == ["meal"], evs2
    with db(dsn) as c:
        row = c.execute("SELECT card FROM ai_tool_calls WHERE id = %s", (call_id,)).fetchone()
    assert row["card"] and row["card"]["type"] == "meal"


def test_chat_version_gate_for_new_open_pages(client, world, setup, v2):
    """iOS native 2.1.1+ gets the 6 new OPEN_PAGES; 2.1.0, web and headerless requests stay on the 14 legacy pages."""
    _, tok = world
    action_call = [{"tool_calls": [{"id": "a1", "name": "show_card",
                                    "args": {"type": "actions", "buttons": [{"page": "sync_center"}]}}]},
                   {"text": "好"}]

    # Headerless -> blocked
    FakeAdapter.script = list(action_call)
    evs_none = sse(client.post("/v1/assistant/chat", headers=H(tok["A"]), json={"message": "看同步"}).text)
    assert cards.PROMPT_PAGES_211 not in FakeAdapter.calls[-2]["system"]
    assert not [d for e, d in evs_none if e == "card"]

    # iOS 2.1.0 -> blocked
    FakeAdapter.script = list(action_call)
    h210 = {**H(tok["A"]), "X-App-Client": "ios-native", "X-App-Version": "2.1.0", "X-App-Build": "12"}
    evs_210 = sse(client.post("/v1/assistant/chat", headers=h210, json={"message": "看同步"}).text)
    assert cards.PROMPT_PAGES_211 not in FakeAdapter.calls[-2]["system"]
    assert not [d for e, d in evs_210 if e == "card"]

    # Web cookie session -> blocked
    client.cookies.clear()
    client.post("/v1/web/login", json={"token": tok["A"]})
    FakeAdapter.script = list(action_call)
    evs_web = sse(client.post("/v1/assistant/chat", headers={"X-Body-Web": "1"}, json={"message": "看同步"}).text)
    client.cookies.clear()
    assert cards.PROMPT_PAGES_211 not in FakeAdapter.calls[-2]["system"]
    assert not [d for e, d in evs_web if e == "card"]

    # iOS 2.1.1 -> allowed
    FakeAdapter.script = list(action_call)
    h211 = {**H(tok["A"]), "X-App-Client": "ios-native", "X-App-Version": "2.1.1", "X-App-Build": "13"}
    evs_211 = sse(client.post("/v1/assistant/chat", headers=h211, json={"message": "看同步"}).text)
    assert cards.PROMPT_PAGES_211 in FakeAdapter.calls[-2]["system"]
    got = [d["card"] for e, d in evs_211 if e == "card"]
    assert len(got) == 1 and got[0]["actions"] == [{"kind": "open", "page": "sync_center"}]


def test_api_provider_triggers_read_auto_and_caps_at_two_cards(client, world, setup, monkeypatch, v2):
    """READ_AUTO fires for own API providers too, and a turn emits at most MAX_CARDS_PER_TURN (2) cards."""
    _, tok = world
    _fake_day(monkeypatch)
    monkeypatch.setattr(chat_mod, "run_tool", lambda conn, uid, ch, name, args, **kw: {"ok": True})
    FakeAdapter.script = [
        {"tool_calls": [
            {"id": "r1", "name": "get_nutrition_goals", "args": {"date": None}},
            {"id": "r2", "name": "get_meal_templates", "args": {}},
            {"id": "r3", "name": "list_recipes", "args": {"slot": None}},
        ]},
        {"text": "好"},
    ]
    evs = sse(chat(client, tok["A"], "看看饮食目标模板和菜谱").text)
    got = [d["card"]["type"] for e, d in evs if e == "card"]
    assert got == ["goals", "templates"] and len(got) == chat_mod.MAX_CARDS_PER_TURN == 2


@pytest.mark.parametrize("approve", [True, False])
def test_one_page_jump_per_user_message_across_a_confirmation(client, world, setup, dsn, monkeypatch, approve):
    """The app opens at most one page per user message: answering a confirmation goes on with the same turn, so the jump made
    before it still counts. The next message starts again, and a jump that was refused never used up the one allowed."""
    _, tok = world
    monkeypatch.setattr(chat_mod, "ALWAYS_CONFIRM", chat_mod.ALWAYS_CONFIRM | {"add_event"})
    head = {**H(tok["A"]), "X-App-Client": "ios-native", "X-App-Version": "2.2.0", "X-App-Build": "20"}
    asked = iter(range(100))

    def go(target):
        return {"id": f"n{next(asked)}", "name": "navigate_app", "args": {"target": target, "params": None}}

    def write():
        return {"id": f"w{next(asked)}", "name": "add_event", "args": {
            "occurred_at": "2026-10-16T21:00", "title": "测试：跳转", "category": None, "body_part": None, "severity": None, "note": None}}

    def say(text, conv=None):
        r = client.post("/v1/assistant/chat", headers=head, json={"message": text, "conversation_id": conv})
        return sse(r.text)

    def decide(evs):
        assert evs[-1][0] == "confirm"
        r = client.post("/v1/assistant/chat/confirm", headers=head,
                        json={"call_id": evs[-1][1]["calls"][0]["call_id"], "approve": approve})
        return sse(r.text)

    def jumps(evs):
        return [d["target"] for e, d in evs if e == "navigate"]

    with db(dsn) as c:
        flags.set_flag(c, "jarvis_actions", "all", actor="test")
    try:
        # a jump, a write that waits, and after the answer another try to jump
        FakeAdapter.script = [{"tool_calls": [go("page.today"), write()]}]
        first = say("打开今天页，再记一下")
        conv = first[-1][1]["conversation_id"]
        FakeAdapter.script = [{"tool_calls": [go("page.food"), go("page.body_all")]}, {"text": "好了"}]
        after = decide(first)
        assert after[-1][0] == "done"
        assert jumps(first) == ["page.today"] and jumps(after) == []
        assert "达到上限" in FakeAdapter.calls[-1]["history"][-1]["content"][0]["content"]   # the model is told, so it just answers

        # two confirmations in one turn: still one
        FakeAdapter.script = [{"tool_calls": [write()]}]
        a = say("再记一条", conv)
        FakeAdapter.script = [{"tool_calls": [go("page.food"), write()]}]
        b = decide(a)
        FakeAdapter.script = [{"tool_calls": [go("page.body_all")]}, {"text": "好了"}]
        assert (jumps(a), jumps(b), jumps(decide(b))) == ([], ["page.food"], [])

        # a refused jump before the confirmation does not count, the one after it goes through
        FakeAdapter.script = [{"tool_calls": [go("page.nowhere"), write()]}]
        a = say("打开那个页面", conv)
        FakeAdapter.script = [{"tool_calls": [go("page.body_all")]}, {"text": "好了"}]
        assert (jumps(a), jumps(decide(a))) == ([], ["page.body_all"])

        # the next message has its own jump, also when the last one was left at its confirmation
        FakeAdapter.script = [{"tool_calls": [go("page.today"), write()]}]
        assert jumps(say("回今天，记一下", conv)) == ["page.today"]
        FakeAdapter.script = [{"tool_calls": [go("page.food")]}, {"text": "好"}]
        assert jumps(say("算了，看饮食", conv)) == ["page.food"]
    finally:
        with db(dsn) as c:
            flags.set_flag(c, "jarvis_actions", "off", actor="test")
