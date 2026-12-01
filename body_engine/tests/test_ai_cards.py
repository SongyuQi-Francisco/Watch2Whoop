"""Cards in the in-page chat (ai/cards.py, issue #53, flag jarvis_rich): pure parts, no database.
The chat-level tests (events, storage, flag on / off, automatic cards) are in test_ai.py."""
import pytest

from body_engine.ai import cards
from body_engine.ai import params as P
from body_engine.assistant import toolsets
from body_engine.assistant.tools import TOOLS, TOOLS_BY_NAME
from body_engine.rollout.registry import FLAGS


def test_tool_is_small_and_in_page_only():
    assert cards.FLAG in FLAGS
    assert toolsets.definition_chars([cards.TOOL]) <= 900, toolsets.definition_chars([cards.TOOL])
    for page in P.PAGE_GROUPS:   # still fits the in-page budget with the card tool added
        assert toolsets.definition_chars([*toolsets.for_page(TOOLS, page), cards.TOOL]) <= P.PAGE_BUDGET_CHARS, page
    # Remote MCP clients never get it: not a registered tool, not in tools/list
    assert cards.NAME not in TOOLS_BY_NAME
    assert cards.NAME not in {t.name for t in toolsets.for_mcp(True)}


def test_auto_cards_only_for_known_write_tools():
    assert set(cards.AUTO) <= {t.name for t in TOOLS if t.writes}
    assert cards.auto_spec("log_food", {"items": [{"date": "2026-10-20", "name": "米饭"}]}) == {"type": "meal", "date": "2026-10-20"}
    assert cards.auto_spec("log_food", {"items": []}) == {"type": "meal", "date": None}
    assert cards.auto_spec("log_weight", {"date": None}) == {"type": "metric", "date": None, "metric": "weight", "days": 30}
    assert cards.auto_spec("get_scores", {}) is None


def test_written_ids_of_food_writes():
    """issue #445: the meal card after an AI food write carries what was written, so the app undoes it itself."""
    res = {"created": [{"id": "e1", "date": "2026-10-20", "meal": "lunch", "food": "米饭", "calories": 230, "protein_g": 4.3},
                       {"id": 7, "date": "2026-10-20", "meal": "lunch", "food": "蛋", "calories": 78, "protein_g": 6.3}],
           "skipped_duplicates": [], "warnings": []}
    # + what the Apple Watch's receipt shows (docs/watch-app-plan.md 2.2, M3): the slot, the names, this meal's totals
    assert cards.written("log_food", res) == {"tool": "log_food", "date": "2026-10-20", "entry_ids": ["e1", "7"],
                                              "log_id": None, "meal": "lunch", "foods": ["米饭", "蛋"],
                                              "calories": 308.0, "protein_g": 10.6}
    two = {"created": [{**res["created"][0]}, {**res["created"][1], "meal": "dinner", "calories": None}]}
    w = cards.written("log_food", two)
    assert w["meal"] is None and w["calories"] == 230.0   # two slots: no single one; an unknown value is left out
    meal = {"log_id": 12, "date": "2026-10-21", "meal": "breakfast", "name": "燕麦碗", "entries": [{"id": "e3", "food": "燕麦"}],
            "totals": {"kcal": 420, "protein_g": 18.5}}
    assert cards.written("log_meal_template", meal) == {"tool": "log_meal_template", "date": "2026-10-21",
                                                        "entry_ids": ["e3"], "log_id": 12, "meal": "breakfast",
                                                        "foods": ["燕麦碗"], "calories": 420.0, "protein_g": 18.5}
    assert cards.written("log_recipe", {**meal, "log_id": 13})["log_id"] == 13
    assert cards.written("log_food", {"created": [], "skipped_duplicates": [{"food": "米饭"}]}) is None   # nothing written
    assert cards.written("log_weight", {"date": "2026-10-20"}) is None
    assert cards.written("log_food", None) is None and cards.written("log_food", "text") is None
    assert set(cards.WRITTEN) <= set(cards.AUTO)


def test_actions_are_sanitized():
    card = cards.build(None, 1, {"type": "actions", "buttons": [
        {"label": "x" * 50, "text": "y" * 500}, {"label": "", "text": "空的不要"}, {"label": "b", "text": "c"},
        {"label": "d", "text": "e"}, {"label": "f", "text": "g"}, {"label": "h", "text": "i"}]})
    acts = card["actions"]
    assert card["v"] == 1 and len(acts) == 3   # at most 4 given, the empty one dropped
    assert all(a["kind"] == "send" and set(a) == {"kind", "label", "text"} for a in acts)
    assert len(acts[0]["label"]) == cards.MAX_LABEL and len(acts[0]["text"]) == cards.MAX_TEXT
    with pytest.raises(ValueError):
        cards.build(None, 1, {"type": "actions", "buttons": None})
    with pytest.raises(ValueError):
        cards.build(None, 1, {"type": "html"})


def test_fixed_actions_are_known_keys_and_pages():
    for a in [{"kind": "open", "page": p} for p in cards.OPEN_PAGES] + [{"kind": "send", "key": k} for k in cards.SEND_KEYS]:
        assert set(a) <= {"kind", "page", "key"}


def test_summary_is_short_and_does_not_repeat_the_data():
    meal = {"type": "meal", "date": "2026-10-22", "totals": {"calories": 1850.0, "protein_g": 120.5},
            "goal": {"calories": 2000}, "entries": [{}] * 5}
    s = cards.summary(meal)
    assert "1850" in s and "目标 2000" in s and "不要用文字复述" in s and len(s) < 120
    metric = {"type": "metric", "metric": "hrv", "unit": "ms", "dates": ["d"] * 14, "latest": 52, "avg": 48}
    assert "近 14 天" in cards.summary(metric)


# ---------------------------------------------------------------- v2 (flag jarvis_cards_v2, ai/cards_food.py)
def test_v2_tool_fits_and_is_in_page_only():
    assert cards.FLAG_V2 in FLAGS
    assert toolsets.definition_chars([cards.TOOL_V2]) <= 1100, toolsets.definition_chars([cards.TOOL_V2])
    for page in P.PAGE_GROUPS:
        assert toolsets.definition_chars([*toolsets.for_page(TOOLS, page), cards.TOOL_V2]) <= P.PAGE_BUDGET_CHARS, page
    assert cards.tool(False) is cards.TOOL and cards.tool(True) is cards.TOOL_V2
    assert cards.prompt(False) == cards.PROMPT and cards.prompt(True).startswith(cards.PROMPT)
    assert set(cards.TOOL_V2.input_schema["properties"]["type"]["enum"]) == {*cards.TYPES, *cards.TYPES_V2}


def test_v2_types_are_refused_without_the_flag():
    for t in cards.TYPES_V2:
        with pytest.raises(ValueError):
            cards.build(None, 1, {"type": t})


def test_v2_auto_maps():
    writes = {t.name for t in TOOLS if t.writes}
    reads = {t.name for t in TOOLS if not t.writes}
    assert set(cards.AUTO_V2) <= writes and set(cards.READ_AUTO) <= reads
    assert cards.auto_spec("set_nutrition_goals", {}) is None   # v2 off: exactly the old map
    assert cards.auto_spec("set_nutrition_goals", {}, v2=True) == {"type": "goals", "date": None}
    assert cards.auto_spec("undo_sparky_entry", {"kind": "set", "date": "2026-10-20"}, v2=True) is None
    assert cards.auto_spec("get_nutrition_goals", {"date": "2026-10-20"}, v2=True) is None   # reads: fallback only
    assert cards.auto_spec("get_nutrition_goals", {"date": "2026-10-20"}, v2=True, reads=True) == {"type": "goals", "date": "2026-10-20"}
    assert cards.auto_spec("get_nutrition", {"start": "2026-10-14", "end": "2026-10-20"}, v2=True, reads=True) is None
    assert cards.auto_spec("get_recipe", {"recipe_id": 7}, v2=True, reads=True) == {"type": "recipe", "date": None, "id": 7}
    assert cards.auto_spec("log_food", {"items": []}, v2=True, reads=True) == {"type": "meal", "date": None}


def test_v2_summaries_are_short():
    cs = [{"type": "goals", "date": "2026-10-22", "name": "训练日", "totals": {"calories": 1500, "protein_g": 90},
           "goal": {"calories": 2000, "protein_g": 150}},
          {"type": "suggest", "slots": [{"slot": "lunch", "items": [{"id": 3, "name": "鸡胸饭"}]}]},
          {"type": "recipe", "id": 3, "name": "鸡胸饭", "kcal": 600, "protein_g": 50, "ingredients": [{}] * 3, "steps": 4},
          {"type": "recipes", "total": 12, "items": [{"id": 3, "name": "鸡胸饭"}]},
          {"type": "templates", "items": [{"id": 1, "name": "早餐", "logged": True}]},
          {"type": "shopping", "week_start": "2026-10-19", "progress": {"bought": 2, "total": 9}}]
    for c in cs:
        s = cards.summary(c)
        assert s.startswith("已显示") and len(s) < 160, s


def test_every_card_action_is_drawn_by_the_page():
    """Each legacy open page / send key has its label in frozen web ai.js and route in app.js;
    all OPEN_PAGES (including iOS 2.1.1+ pages) have bilingual openLabel and route cases in the native iOS app."""
    from pathlib import Path
    static = Path(cards.__file__).parent.parent / "web" / "static"
    ai_js, app_js = (static / "ai.js").read_text(encoding="utf-8"), (static / "app.js").read_text(encoding="utf-8")
    for key in cards.SEND_KEYS:
        assert f"    {key}: " in ai_js, key
    for page in cards.OPEN_PAGES_BASE:
        assert f'"{page}": tr(' in ai_js or f"{page}: tr(" in ai_js, page
        tab = page.split(".")[0]
        assert f'page === "{page}"' in app_js or f'"{tab}"' in app_js, page
    ios_jarvis = Path(cards.__file__).parents[3] / "apps" / "ios" / "Watch2Whoop" / "Features" / "Jarvis"
    if ios_jarvis.is_dir():
        ios_cards = (ios_jarvis / "JarvisCards.swift").read_text(encoding="utf-8")
        ios_router = (ios_jarvis / "JarvisRouter.swift").read_text(encoding="utf-8")
        for page in cards.OPEN_PAGES:
            assert f'case "{page}":' in ios_cards, page
            assert f'case "{page}":' in ios_router, page


def test_v2_read_auto_covers_the_common_reads_and_no_ecg():
    for tool in ("get_sleep", "get_scores", "get_healthspan", "get_weight", "get_lab_history", "get_report",
                 "get_health_monitor", "get_vo2max", "get_hr_zones", "get_stress", "list_supplements", "analyze_journal"):
        assert tool in cards.READ_AUTO, tool
    assert not {t for t in cards.READ_AUTO if "ecg" in t or "cardio" in t or "heartbeat" in t}
    assert cards.auto_spec("get_lab_history", {"test": "尿酸"}, v2=True, reads=True) == {"type": "lab", "date": None, "metric": "尿酸"}
    assert cards.auto_spec("get_report", {"period": "month", "end": None}, v2=True, reads=True)["range"] == "month"
    assert cards.auto_spec("add_lab_results", {"results": [{"test": "尿酸", "test_key": "uric_acid"}]}, v2=True) == \
        {"type": "lab", "date": None, "metric": "uric_acid"}
    assert "ecg" not in cards.TYPES_V2 and "cardio" not in cards.TYPES_V2


# ---------------------------------------------------------------- P0 fixes: B3, version-gated pages, B2 confirm auto cards, READ_AUTO + cap
def test_circles_tab_is_in_page_groups_and_gets_body_tools():
    """B3: every iOS AppTab rawValue (today / trends / circles / food / record / me) maps to tool groups in PAGE_GROUPS."""
    for tab in ("today", "trends", "circles", "food", "record", "me"):
        assert tab in P.PAGE_GROUPS, tab
        assert toolsets.known_page(tab), tab
    assert toolsets.page_groups("circles") == ("body", "circles")
    circle_tools = {t.name for t in toolsets.for_page(TOOLS, "circles")}
    assert {"get_friends_overview", "get_circle_feed", "get_circle_leaderboard"} <= circle_tools
    assert "get_friends_overview" not in {t.name for t in toolsets.for_page(TOOLS, None)}


def test_extended_open_pages_version_gate():
    """New 6 iOS pages are gated behind ios-native >= 2.1.1; 2.1.0, web and headerless clients only see the 14 legacy pages."""
    from starlette.requests import Request
    from body_engine.client import policy as client_policy

    def req(headers: dict[str, str]):
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        return Request({"type": "http", "method": "POST", "path": "/v1/assistant/chat", "headers": raw})

    assert set(cards.OPEN_PAGES_IOS_211) == {"journal", "circles", "me", "sync_center", "inbox", "whats_new"}
    assert len(cards.OPEN_PAGES_BASE) == 14 and len(cards.OPEN_PAGES) == 20

    # Headerless / web / old iOS (2.0.0, 2.1.0) -> False
    assert not cards.supports_extended_pages(client_policy.client_of(req({}), {"auth": "token"}))
    assert not cards.supports_extended_pages(client_policy.client_of(req({}), {"auth": "session"}))
    assert not cards.supports_extended_pages(client_policy.client_of(
        req({"X-App-Client": "ios-native", "X-App-Version": "2.0.0"}), {"auth": "token"}))
    assert not cards.supports_extended_pages(client_policy.client_of(
        req({"X-App-Client": "ios-native", "X-App-Version": "2.1.0", "X-App-Build": "12"}), {"auth": "token"}))
    # iOS 2.1.1+ -> True
    assert cards.supports_extended_pages(client_policy.client_of(
        req({"X-App-Client": "ios-native", "X-App-Version": "2.1.1", "X-App-Build": "13"}), {"auth": "token"}))
    assert cards.supports_extended_pages(client_policy.client_of(
        req({"X-App-Client": "ios-native", "X-App-Version": "2.2.0"}), {"auth": "token"}))

    # Prompt and tool schema respect the gate
    assert cards.PROMPT_PAGES_211 not in cards.prompt(True, False, extended_pages=False)
    assert cards.PROMPT_PAGES_211 in cards.prompt(True, False, extended_pages=True)
    for page in cards.OPEN_PAGES_IOS_211:
        assert page in cards.prompt(True, False, extended_pages=True)
    ext_buttons = cards.tool(True, False, extended_pages=True).input_schema["properties"]["buttons"]["items"]["properties"]
    assert set(cards.OPEN_PAGES_IOS_211) <= set(ext_buttons["page"]["enum"])
    assert "page" not in cards.tool(True, False, extended_pages=False).input_schema["properties"]["buttons"]["items"]["properties"]

    # Card builder rejects new pages for older clients and accepts them for 2.1.1+
    for page in cards.OPEN_PAGES_IOS_211:
        with pytest.raises(ValueError):
            cards.build(None, 1, {"type": "actions", "buttons": [{"page": page}]}, extended_pages=False)
        card = cards.build(None, 1, {"type": "actions", "buttons": [{"page": page}]}, extended_pages=True)
        assert card["actions"] == [{"kind": "open", "page": page}]

    # Sanitizer strips disallowed open actions while keeping allowed ones
    mixed = {"type": "test", "actions": [{"kind": "open", "page": "today"}, {"kind": "open", "page": "sync_center"},
                                         {"kind": "send", "key": "next_meal"}]}
    assert cards._sanitize_open_actions(mixed, cards.OPEN_PAGES_BASE)["actions"] == [
        {"kind": "open", "page": "today"}, {"kind": "send", "key": "next_meal"}]
    assert cards._sanitize_open_actions(mixed, cards.OPEN_PAGES)["actions"] == mixed["actions"]


class _FakeConn:
    """Minimal DB stub for unit-testing ai/chat card flows without Postgres."""

    def __init__(self):
        self.next_id = 100
        self.stored_cards: list[tuple[int, dict]] = []
        self.messages: list[dict] = []
        self.tool_rows: dict[int, dict] = {}

    def transaction(self):
        from contextlib import nullcontext
        return nullcontext()

    def commit(self):
        pass

    def execute(self, sql: str, params=()):
        s = " ".join(sql.split())
        if s.startswith("UPDATE ai_tool_calls SET card ="):
            card_val, row_id, _ = params
            self.stored_cards.append((row_id, card_val.obj if hasattr(card_val, "obj") else card_val))
            return self._res([])
        if s.startswith("INSERT INTO ai_messages"):
            self.next_id += 1
            self.messages.append({"id": self.next_id, "role": params[2], "content": params[3].obj})
            return self._res([{"id": self.next_id}])
        if s.startswith("INSERT INTO ai_tool_calls"):
            self.next_id += 1
            self.tool_rows[self.next_id] = {"call_id": params[3], "tool": params[4], "status": params[6], "result": params[7]}
            return self._res([{"id": self.next_id}])
        if s.startswith("SELECT id, tool, args FROM ai_tool_calls"):
            return self._res([])
        if s.startswith("SELECT content FROM ai_messages"):
            return self._res([{"content": [{"type": "tool_call", "id": "c1", "name": "undo_meal_log", "args": {}}]}])
        if s.startswith("SELECT call_id, status, result FROM ai_tool_calls"):
            return self._res(list(self.tool_rows.values()))
        return self._res([])

    @staticmethod
    def _res(rows):
        class _R:
            def __init__(self, xs):
                self._xs = xs

            def fetchone(self):
                return self._xs[0] if self._xs else None

            def fetchall(self):
                return list(self._xs)

            def __iter__(self):
                return iter(self._xs)

        return _R(rows)


def test_confirm_events_emits_auto_card_and_dedups_across_continuation(monkeypatch):
    """B2: approving a confirmed undo tool emits its AUTO_V2 card and passes `shown` to the follow-up turn."""
    from body_engine.ai import chat as chat_mod, parity, posture

    conn = _FakeConn()
    viewer = {"id": 1, "token_scopes": ["read", "write"]}
    provider = {"id": 10, "kind": "anthropic", "model": "claude-sonnet-4-6"}
    conv = {"id": 7, "user_id": 1, "pages": ["food"], "own_only": True, "system_prompt": "sys"}
    row = {"id": 42, "conversation_id": 7, "message_id": 5, "tool": "undo_meal_log", "args": {"log_id": 9}}
    captured_turns: dict = {}

    monkeypatch.setattr(cards, "enabled", lambda c, u: True)
    monkeypatch.setattr(cards, "v2_enabled", lambda c, u: True)
    monkeypatch.setattr(parity, "on", lambda c, u: False)
    monkeypatch.setattr(posture, "finish_turn", lambda c, cid, uid: None)
    monkeypatch.setattr(chat_mod, "_exec_raw", lambda c, v, p, rid, name, args: ("done", '{"undone":true}', {"undone": True}))
    monkeypatch.setattr(cards, "build", lambda c, u, spec, v2=False, auto=False, extended_pages=False: {
        "v": 1, "type": spec["type"], "date": "2026-10-20", "actions": [{"kind": "open", "page": "food"}]})
    monkeypatch.setattr(cards, "summary", lambda card: f"已显示 {card['type']} 卡")

    def fake_turns(c, v, p, cv, ad, sc, *, extended_pages=False, shown=None):
        captured_turns["shown"] = set(shown or set())
        captured_turns["extended_pages"] = extended_pages
        yield chat_mod.ev("done", conversation_id=cv["id"])

    monkeypatch.setattr(chat_mod, "_turns", fake_turns)

    evs = list(chat_mod._confirm_events(conn, viewer, row, conv, provider, None, approve=True, extended_pages=True))
    card_evs = [e for e in evs if e["event"] == "card"]
    assert len(card_evs) == 1
    assert card_evs[0]["data"]["call_id"] == 42 and card_evs[0]["data"]["card"]["type"] == "meal"
    assert conn.stored_cards == [(42, card_evs[0]["data"]["card"])]
    assert cards.spec_key({"type": "meal", "date": None}) in captured_turns["shown"]
    assert captured_turns["extended_pages"] is True

    # Declining emits no card
    conn_rej = _FakeConn()
    evs_rej = list(chat_mod._confirm_events(conn_rej, viewer, row, conv, provider, None, approve=False))
    assert not [e for e in evs_rej if e["event"] == "card"]


def test_api_model_triggers_read_auto_and_enforces_max_cards_per_turn(monkeypatch):
    """READ_AUTO fires for non-fallback API providers too, and every turn is hard-capped at MAX_CARDS_PER_TURN=2."""
    from types import SimpleNamespace
    from body_engine.ai import chat as chat_mod, fallback, scope_guard, watch

    viewer = {"id": 1, "token_scopes": ["read", "write"]}
    provider = {"id": 10, "kind": "anthropic", "model": "claude-sonnet-4-6",
                "monthly_budget_usd": 10.0, "price_in_per_mtok": 0.0, "price_out_per_mtok": 0.0}
    conv = {"id": 7, "user_id": 1, "pages": ["today"], "own_only": True, "system_prompt": "sys"}

    monkeypatch.setattr(cards, "enabled", lambda c, u: True)
    monkeypatch.setattr(cards, "v2_enabled", lambda c, u: True)
    monkeypatch.setattr(cards, "product_enabled", lambda c, u: False)
    monkeypatch.setattr(scope_guard, "on", lambda c, u: False)
    monkeypatch.setattr(watch, "short", lambda v: False)
    monkeypatch.setattr(watch, "client_of", lambda v: None)
    monkeypatch.setattr(chat_mod, "check_budget", lambda c, u, p: (0.0, 10.0))
    monkeypatch.setattr(chat_mod, "_record_usage", lambda *a, **kw: 0.0)
    monkeypatch.setattr(chat_mod, "_tool_sets", lambda c, u, p, o=False: (TOOLS, []))
    monkeypatch.setattr(chat_mod, "_exec_raw", lambda c, v, p, rid, name, args: ("done", "{}", {"ok": True}))
    monkeypatch.setattr(cards, "build", lambda c, u, spec, v2=False, auto=False, extended_pages=False: {
        "v": 1, "type": spec["type"], "date": spec.get("date") or "2026-10-20", "actions": []})
    monkeypatch.setattr(cards, "summary", lambda card: f"已显示 {card['type']} 卡")
    assert not fallback.is_fallback(provider)

    def _ctx(c, v, p, cv, ad):
        if False:
            yield
        return "sys", []

    monkeypatch.setattr(chat_mod, "_context", _ctx)

    class _ScriptAdapter:
        key = "fake"
        shorten_history = False
        no_tool_calls = False

        def __init__(self, script):
            self.script = list(script)
            self.calls = []

        def stream_turn(self, system, history, tools):
            self.calls.append({"system": system, "tools": tools})
            step = self.script.pop(0)
            res = SimpleNamespace(text=step.get("text", ""), tool_calls=step.get("tool_calls", []),
                                  usage={"input_tokens": 1, "output_tokens": 1}, native=None, stop="end_turn")
            if res.text:
                yield "text", res.text
            yield "result", res

    # Case 1: API model calls 3 read tools in READ_AUTO -> emits cards, hard-capped at 2
    ad1 = _ScriptAdapter([
        {"tool_calls": [
            {"id": "r1", "name": "get_scores", "args": {"end": "2026-10-20"}},
            {"id": "r2", "name": "get_sleep", "args": {"end": "2026-10-20"}},
            {"id": "r3", "name": "get_weight", "args": {"end": "2026-10-20"}},
        ]},
        {"text": "ok"},
    ])
    evs1 = list(chat_mod._turns(_FakeConn(), viewer, provider, conv, ad1, False))
    got1 = [e["data"]["card"]["type"] for e in evs1 if e["event"] == "card"]
    assert got1 == ["recovery", "sleep"] and len(got1) == chat_mod.MAX_CARDS_PER_TURN == 2

    # Case 2: write auto card takes precedence over read auto cards under the 2-card cap
    ad2 = _ScriptAdapter([
        {"tool_calls": [
            {"id": "r1", "name": "get_scores", "args": {"end": "2026-10-20"}},
            {"id": "r2", "name": "get_sleep", "args": {"end": "2026-10-20"}},
            {"id": "w1", "name": "log_food", "args": {"items": [{"date": "2026-10-20"}]}},
        ]},
        {"text": "ok"},
    ])
    evs2 = list(chat_mod._turns(_FakeConn(), viewer, provider, conv, ad2, False))
    got2 = [e["data"]["card"]["type"] for e in evs2 if e["event"] == "card"]
    assert got2 == ["meal", "recovery"]

    # Case 3: show_card deduplicates identical cards and caps total cards (show_card + auto) at 2
    ad3 = _ScriptAdapter([
        {"tool_calls": [
            {"id": "s1", "name": "show_card", "args": {"type": "recovery", "date": "2026-10-20"}},
            {"id": "s2", "name": "show_card", "args": {"type": "recovery", "date": "2026-10-20"}},   # duplicate
            {"id": "s3", "name": "show_card", "args": {"type": "sleep", "date": "2026-10-20"}},      # 2nd distinct
            {"id": "s4", "name": "show_card", "args": {"type": "weight", "date": "2026-10-20"}},     # over cap
            {"id": "r1", "name": "get_healthspan", "args": {}},                                       # read auto also capped
        ]},
        {"text": "ok"},
    ])
    evs3 = list(chat_mod._turns(_FakeConn(), viewer, provider, conv, ad3, False))
    got3 = [e["data"]["card"]["type"] for e in evs3 if e["event"] == "card"]
    assert got3 == ["recovery", "sleep"]


def test_turns_version_gate_controls_extended_open_pages(monkeypatch):
    """_turns exposes OPEN_PAGES_IOS_211 in prompt/schema/validation only when extended_pages=True."""
    from types import SimpleNamespace
    from body_engine.ai import chat as chat_mod, scope_guard, watch

    viewer = {"id": 1, "token_scopes": ["read", "write"]}
    provider = {"id": 10, "kind": "anthropic", "model": "claude-sonnet-4-6",
                "monthly_budget_usd": 10.0, "price_in_per_mtok": 0.0, "price_out_per_mtok": 0.0}
    conv = {"id": 7, "user_id": 1, "pages": ["today"], "own_only": True, "system_prompt": "sys"}

    monkeypatch.setattr(cards, "enabled", lambda c, u: True)
    monkeypatch.setattr(cards, "v2_enabled", lambda c, u: True)
    monkeypatch.setattr(cards, "product_enabled", lambda c, u: False)
    monkeypatch.setattr(scope_guard, "on", lambda c, u: False)
    monkeypatch.setattr(watch, "short", lambda v: False)
    monkeypatch.setattr(watch, "client_of", lambda v: None)
    monkeypatch.setattr(chat_mod, "check_budget", lambda c, u, p: (0.0, 10.0))
    monkeypatch.setattr(chat_mod, "_record_usage", lambda *a, **kw: 0.0)
    monkeypatch.setattr(chat_mod, "_tool_sets", lambda c, u, p, o=False: (TOOLS, []))

    def _ctx(c, v, p, cv, ad):
        if False:
            yield
        return "sys", []

    monkeypatch.setattr(chat_mod, "_context", _ctx)

    class _Adapter:
        key = "fake"
        shorten_history = False
        no_tool_calls = False

        def __init__(self):
            self.calls = []
            self.script = [
                {"tool_calls": [{"id": "a1", "name": "show_card",
                                 "args": {"type": "actions", "buttons": [{"page": "sync_center"}]}}]},
                {"text": "ok"},
            ]

        def stream_turn(self, system, history, tools):
            self.calls.append({"system": system, "tools": tools})
            step = self.script.pop(0)
            yield "result", SimpleNamespace(text=step.get("text", ""), tool_calls=step.get("tool_calls", []),
                                            usage={"input_tokens": 1, "output_tokens": 1}, native=None, stop="end_turn")

    ad_old = _Adapter()
    evs_old = list(chat_mod._turns(_FakeConn(), viewer, provider, conv, ad_old, False, extended_pages=False))
    assert cards.PROMPT_PAGES_211 not in ad_old.calls[0]["system"]
    assert not [e for e in evs_old if e["event"] == "card"]
    assert any(e["event"] == "tool" and e["data"]["name"] == "show_card" and e["data"]["status"] == "error" for e in evs_old)

    ad_new = _Adapter()
    evs_new = list(chat_mod._turns(_FakeConn(), viewer, provider, conv, ad_new, False, extended_pages=True))
    assert cards.PROMPT_PAGES_211 in ad_new.calls[0]["system"]
    got_cards = [e["data"]["card"] for e in evs_new if e["event"] == "card"]
    assert len(got_cards) == 1 and got_cards[0]["actions"] == [{"kind": "open", "page": "sync_center"}]
