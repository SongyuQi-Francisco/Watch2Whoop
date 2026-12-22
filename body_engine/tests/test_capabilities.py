"""Jarvis Stage 2a capability registry, version negotiation, do/navigate protocols, and tool boundaries (no Postgres)."""
from __future__ import annotations

import json
import re
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from body_engine.ai import capabilities as caps_mod
from body_engine.ai import cards, cards_body, chat as chat_mod, fallback, params as P, scope_guard, watch
from body_engine.assistant import toolsets
from body_engine.assistant.tools import TOOLS, TOOLS_BY_NAME
from body_engine.client import policy as client_policy
from body_engine.dl_app import APP
from body_engine.friends import store as friends_store
from body_engine.friends import tools as friends_tools
from body_engine.inbox import tools as inbox_tools
from body_engine.profile import tools as profile_tools
from body_engine.rollout import flags
from body_engine.rollout.registry import FLAGS
from body_engine.sync import tools as sync_tools
from body_engine.training import tools as training_tools
from body_engine.water import tools as water_tools

CJK = re.compile(r"[\u4e00-\u9fff]")

EXPECTED_ACTIONS = {
    "workout.start", "sync.start", "circle.open", "circle.like", "circle.comment",
    "metric.open", "bedtime_goal.set", "reminder.dismiss", "food.scan_photo", "grocery.scan_receipt",
}
NEW_TOOLS = {
    "get_water", "get_sync_status", "get_inbox_summary", "get_sharing_summary",
    "get_circle_feed", "get_circle_leaderboard", "update_profile_basics", "start_workout_session",
    "like_circle_post", "comment_circle_post", "create_circle_invite",
}
NEW_CONFIRM_TOOLS = {"like_circle_post", "comment_circle_post", "create_circle_invite"}


# ---------------------------------------------------------------- 1. Capability registry & safety tiers
def test_registry_integrity_bilingual_and_derived_open_pages():
    ids = [c.id for c in caps_mod.CAPABILITIES]
    assert len(ids) == len(set(ids)), "duplicate capability id"
    actions = [c.action_handler for c in caps_mod.CAPABILITIES if c.kind == "action"]
    assert len(actions) == len(set(actions))
    assert set(actions) == EXPECTED_ACTIONS

    # cards.py derives OPEN_PAGES_BASE / OPEN_PAGES_IOS_211 / OPEN_PAGES from capabilities.py
    assert cards.OPEN_PAGES_BASE is caps_mod.OPEN_PAGES_BASE and len(cards.OPEN_PAGES_BASE) == 14
    assert cards.OPEN_PAGES_IOS_211 is caps_mod.OPEN_PAGES_IOS_211 and len(cards.OPEN_PAGES_IOS_211) == 6
    assert cards.OPEN_PAGES == (*caps_mod.OPEN_PAGES_BASE, *caps_mod.OPEN_PAGES_IOS_211)

    # All 18 iOS module areas are represented in CAPABILITIES
    modules = {c.module for c in caps_mod.CAPABILITIES}
    assert {"today", "body", "sleep", "training", "nutrition", "grocery", "records", "circles",
            "profile", "notifications", "sharing", "ai_settings", "sync", "account", "memory"} <= modules

    # Bilingual labels, semver, rollout flags, fallback_page in OPEN_PAGES_BASE
    for cap in caps_mod.CAPABILITIES:
        assert cap.label_zh and len(cap.label_zh) <= 10, (cap.id, cap.label_zh)
        assert cap.label_en and len(cap.label_en) <= 24 and not CJK.search(cap.label_en), (cap.id, cap.label_en)
        assert cap.fallback_page in caps_mod.OPEN_PAGES_BASE, (cap.id, cap.fallback_page)
        if cap.min_ios is not None:
            assert client_policy.vtuple(cap.min_ios) is not None, (cap.id, cap.min_ios)
        if cap.rollout_flag is not None:
            assert cap.rollout_flag in FLAGS, (cap.id, cap.rollout_flag)

    # Exempt routes have non-empty reasons and schema export is valid JSON
    assert caps_mod.AI_EXEMPT_ROUTES and all(isinstance(v, str) and v.strip() for v in caps_mod.AI_EXEMPT_ROUTES.values())
    exported = json.loads(json.dumps(caps_mod.export_schema()))
    assert exported["protocol"] == caps_mod.PROTOCOL_VERSION and exported["rev"] == caps_mod.MANIFEST_REV
    assert len(exported["capabilities"]) == len(caps_mod.CAPABILITIES)


def test_three_tier_safety_constraints_and_butler_alignment():
    assert caps_mod.FLAG in FLAGS
    # navigate_app is in-app only: never registered in dl_app / TOOLS_BY_NAME / MCP
    assert caps_mod.NAVIGATE_NAME not in TOOLS_BY_NAME
    assert caps_mod.NAVIGATE_NAME not in {t.name for t in toolsets.for_mcp(True)}

    for cap in caps_mod.CAPABILITIES:
        tool_names = () if cap.tool is None else ((cap.tool,) if isinstance(cap.tool, str) else cap.tool)
        for name in tool_names:
            assert name in TOOLS_BY_NAME, (cap.id, name)
            t = TOOLS_BY_NAME[name]
            if cap.safety == "navigate_only":
                assert not t.writes, f"navigate_only capability {cap.id} must never bind write tool {name}"
            if cap.safety == "confirm":
                assert t.writes and t.confirm, f"confirm capability {cap.id} must bind confirm=True write tool {name}"

    # High-risk areas are strictly navigate_only with zero write tools in the registry
    for nav_only_id in ("page.account", "page.sign_in_methods", "page.ai_settings",
                        "page.sharing_audience", "page.shared_with_me", "page.hevy_import",
                        "page.notifications_settings", "page.appearance", "page.language"):
        assert caps_mod.BY_ID[nav_only_id].safety == "navigate_only", nav_only_id

    # All new confirm tools match APP.confirm and assistant/.claude/settings.json
    assert NEW_CONFIRM_TOOLS <= APP.confirm
    cfg = json.loads((Path(__file__).resolve().parents[2] / "assistant/.claude/settings.json").read_text())
    ask = {r.removeprefix("mcp__body-engine__") for r in cfg["permissions"]["ask"]}
    assert NEW_CONFIRM_TOOLS <= ask and ask == APP.confirm


# ---------------------------------------------------------------- 2. Version negotiation & /v1/web/me summary
def test_version_negotiation_and_legacy_downgrade():
    web = client_policy.Client("web")
    ios_200 = client_policy.Client("ios-native", "2.0.0", "1")
    ios_210 = client_policy.Client("ios-native", "2.1.0", "12")
    ios_211 = client_policy.Client("ios-native", "2.1.1", "15")
    ios_220 = client_policy.Client("ios-native", "2.2.0", "20")
    all_flags = {caps_mod.FLAG, "friends", "circle_feed", "sync_center", "inbox", "muscle_load", "water", "hevy_import"}

    # Legacy clients (None, web, 2.0.0, 2.1.0): only 14 base pages, no actions, no navigate_app
    for c in (None, web, ios_200, ios_210):
        assert not caps_mod.supports_extended_pages(c)
        assert not caps_mod.supports_actions(c)
        got = caps_mod.client_capabilities(c, all_flags)
        assert all(x.kind == "page" and x.legacy_page in caps_mod.OPEN_PAGES_BASE for x in got)
        assert caps_mod.navigate_tool(got) is None

    # iOS 2.1.1: 20 pages, still no actions or navigate_app
    assert caps_mod.supports_extended_pages(ios_211)
    assert not caps_mod.supports_actions(ios_211)
    got_211 = caps_mod.client_capabilities(ios_211, all_flags)
    assert not any(x.kind == "action" for x in got_211)
    assert caps_mod.navigate_tool(got_211) is None

    # iOS 2.2.0 with jarvis_actions OFF: no actions or navigate_app
    got_off = caps_mod.client_capabilities(ios_220, all_flags - {caps_mod.FLAG})
    assert not any(x.kind == "action" for x in got_off)
    assert caps_mod.navigate_tool(got_off) is None

    # iOS 2.2.0 with jarvis_actions ON: full pages + 10 actions + navigate_app
    assert caps_mod.supports_actions(ios_220)
    got_220 = caps_mod.client_capabilities(ios_220, all_flags)
    assert {x.action_handler for x in got_220 if x.kind == "action"} == EXPECTED_ACTIONS
    nav = caps_mod.navigate_tool(got_220)
    assert nav is not None and nav.name == caps_mod.NAVIGATE_NAME
    assert "page.account" in nav.input_schema["properties"]["target"]["enum"]

    # X-App-Capabilities header allows explicit v2 negotiation & action allowlist filtering
    assert caps_mod.supports_actions(ios_211, "v2;rev=deadbeef")
    filtered = caps_mod.client_capabilities(ios_220, all_flags, "v2;actions=workout.start,sync.start")
    assert {x.action_handler for x in filtered if x.kind == "action"} == {"workout.start", "sync.start"}
    assert not caps_mod.supports_actions(web, "v2;rev=deadbeef")   # web never gets iOS actions


def test_me_summary_respects_flag_and_client(monkeypatch):
    ios_220 = client_policy.Client("ios-native", "2.2.0", "20")
    monkeypatch.setattr(flags, "enabled", lambda conn, uid, key: False)
    assert caps_mod.me_summary(None, 1, ios_220) is None

    monkeypatch.setattr(flags, "enabled", lambda conn, uid, key: key in {caps_mod.FLAG, "friends", "sync_center"})
    s = caps_mod.me_summary(None, 1, ios_220)
    assert s is not None and s["version"] == 2 and s["rev"] == caps_mod.MANIFEST_REV
    assert "workout.start" in s["actions"] and "page.account" in s["pages"]
    assert "circle.like" not in s["actions"]   # circle_feed flag is off


# ---------------------------------------------------------------- 3. `do` button validation & downgrade
def test_do_button_validation_safety_and_downgrade():
    # Confirm action forces confirm=True even when caller passes confirm=False
    btn = cards.validate_do_action(
        "circle.like", {"post_id": 42}, confirm=False,
        allowed_actions={"circle.like"}, allowed_pages=cards.OPEN_PAGES,
    )
    assert btn["kind"] == "do" and btn["action"] == "circle.like" and btn["confirm"] is True
    assert btn["params"] == {"post_id": 42} and btn["fallback_page"] == "circles"

    # navigate_only capability forcibly becomes open(fallback_page), never `do`
    nav_only_btn = cards.validate_do_action(
        "page.account", {}, allowed_actions=EXPECTED_ACTIONS, allowed_pages=cards.OPEN_PAGES,
    )
    assert nav_only_btn == {"kind": "open", "page": "profile"}

    # Old client (allowed_actions=None) downgrades `do` to `open(fallback_page)`
    card = {
        "type": "training",
        "actions": [
            {"kind": "do", "action": "workout.start", "params": {"date": "2026-04-12"}, "confirm": False,
             "label_zh": "开始今日训练", "label_en": "Start today's workout", "fallback_page": "record.training"},
            {"kind": "do", "action": "sync.start", "params": {}, "confirm": False,
             "label_zh": "立即同步", "label_en": "Sync now", "fallback_page": "data_status"},
            {"kind": "do", "action": "circle.open", "params": {"post_id": 7}, "confirm": False,
             "label_zh": "查看圈子动态", "label_en": "Open circle post", "fallback_page": "today"},
        ],
    }
    # 2.0.0 / 2.1.0 / web: falls back to OPEN_PAGES_BASE
    down_200 = cards.sanitize_actions(card, cards.OPEN_PAGES_BASE, allowed_actions=None)
    assert down_200["actions"] == [
        {"kind": "open", "page": "record.training"},
        {"kind": "open", "page": "data_status"},
        {"kind": "open", "page": "today"},
    ]
    # 2.1.1: falls back to 2.1.1 legacy_page when supported
    down_211 = cards.sanitize_actions(card, cards.OPEN_PAGES, allowed_actions=None)
    assert down_211["actions"] == [
        {"kind": "open", "page": "record.training"},
        {"kind": "open", "page": "sync_center"},
        {"kind": "open", "page": "circles"},
    ]
    # 2.2.0: keeps `do` actions intact
    kept_220 = cards.sanitize_actions(card, cards.OPEN_PAGES, allowed_actions=EXPECTED_ACTIONS)
    assert [a["kind"] for a in kept_220["actions"]] == ["do", "do", "do"]

    # Unknown actions & raw URLs / bad params are rejected
    with pytest.raises(ValueError):
        cards.validate_do_action("https://evil.example/x", {}, allowed_actions=EXPECTED_ACTIONS)
    with pytest.raises(ValueError):
        cards.validate_do_action("circle.comment", {"post_id": 1, "text": "https://evil.example"}, allowed_actions=EXPECTED_ACTIONS)
    with pytest.raises(ValueError):
        cards.validate_do_action("metric.open", {}, allowed_actions=EXPECTED_ACTIONS)   # missing required metric
    with pytest.raises(ValueError):
        cards.validate_do_action("workout.start", {"date": "not-a-date"}, allowed_actions=EXPECTED_ACTIONS)


def test_auto_cards_for_sleep_goal_memory_and_start_workout(monkeypatch):
    assert cards.auto_spec("set_sleep_goal", {}, v2=True) == {"type": "sleep_goal", "date": None}
    assert cards.auto_spec("update_profile_card", {}, v2=True) == {"type": "memory", "date": None}
    assert cards.auto_spec("add_observation", {}, v2=True) == {"type": "memory", "date": None}
    assert cards.auto_spec("set_status_items", {}, v2=True) == {"type": "memory", "date": None}
    assert cards.auto_spec("start_workout_session", {"date": "2026-04-12"}, v2=True) == {
        "type": "training", "date": "2026-04-12",
    }
    assert cards.auto_spec("get_water", {"date": "2026-04-12"}, v2=True, reads=True) == {
        "type": "water", "date": "2026-04-12",
    }
    assert cards.auto_spec("get_sync_status", {}, v2=True, reads=True) == {"type": "data_status", "date": None}
    assert cards.auto_spec("get_memory", {}, v2=True, reads=True) == {"type": "memory", "date": None}
    assert cards.auto_spec("get_sleep_goal", {}, v2=True, reads=True) == {"type": "sleep_goal", "date": None}

    # Builder & summary for sleep_goal and memory cards
    from body_engine.goals import store as goals_store
    from body_engine.assistant import memory as mem_store, status as status_store
    monkeypatch.setattr(goals_store, "view", lambda c, u: {
        "status": "active", "target_bedtime": "23:00", "target_wake": "07:00",
        "tonight_target_bedtime": "23:15", "tonight_target_wake": "07:15",
        "progress": {"on_target_nights": 5}, "recent_nights": [],
    })
    sg_card = cards.build(None, 1, {"type": "sleep_goal"}, v2=True)
    assert sg_card["type"] == "sleep_goal" and sg_card["target_bedtime"] == "23:00"
    assert "23:00" in cards.summary(sg_card)

    monkeypatch.setattr(mem_store, "get_memory", lambda c, u: {
        "profile_card": [{"key": "goals", "label": "目标", "value": "示例目标"}],
        "observations": [{"id": 1, "text": "示例观察", "kind": "fact"}],
    })
    monkeypatch.setattr(status_store, "list_status", lambda c, u, v: [
        {"key": "phase", "label": "阶段", "value": "示例", "unit": None},
    ])
    mem_card = cards.build(None, 1, {"type": "memory"}, v2=True)
    assert mem_card["type"] == "memory" and mem_card["profile_count"] == 1 and mem_card["observation_count"] == 1
    assert "档案 1 项" in cards.summary(mem_card)


# ---------------------------------------------------------------- 4. `navigate_app` + `event: navigate` cap = 1/turn
class _FakeConn:
    def __init__(self):
        self.next_id = 500
        self.rows: list[dict] = []

    def transaction(self):
        return nullcontext()

    def commit(self):
        pass

    def execute(self, sql: str, params=()):
        s = " ".join(sql.split())
        if s.startswith("INSERT INTO ai_messages"):
            self.next_id += 1
            return self._res([{"id": self.next_id}])
        if s.startswith("INSERT INTO ai_tool_calls"):
            self.next_id += 1
            self.rows.append({"id": self.next_id, "call_id": params[3], "tool": params[4], "status": params[6], "result": params[7]})
            return self._res([{"id": self.next_id}])
        if s.startswith("SELECT call_id, status, result FROM ai_tool_calls"):
            return self._res(self.rows)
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


def test_navigate_event_emitted_at_most_once_per_turn_and_gated_by_client(monkeypatch):
    viewer = {"id": 1, "token_scopes": ["read", "write"]}
    provider = {"id": 10, "kind": "anthropic_api", "model": "claude-sonnet-4-6",
                "monthly_budget_usd": 10.0, "price_in_per_mtok": 0.0, "price_out_per_mtok": 0.0}
    conv = {"id": 7, "user_id": 1, "pages": ["today"], "own_only": True, "system_prompt": "sys"}
    ios_220 = client_policy.Client("ios-native", "2.2.0", "20")
    ios_211 = client_policy.Client("ios-native", "2.1.1", "15")

    monkeypatch.setattr(cards, "enabled", lambda c, u: True)
    monkeypatch.setattr(cards, "v2_enabled", lambda c, u: True)
    monkeypatch.setattr(cards, "product_enabled", lambda c, u: False)
    monkeypatch.setattr(flags, "enabled", lambda c, u, k: k in {caps_mod.FLAG, "sync_center", "friends"})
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

        def __init__(self, script):
            self.script = list(script)
            self.calls = []

        def stream_turn(self, system, history, tools):
            self.calls.append({"system": system, "tool_names": [t.name for t in tools]})
            step = self.script.pop(0)
            yield "result", SimpleNamespace(text=step.get("text", ""), tool_calls=step.get("tool_calls", []),
                                            usage={"input_tokens": 1, "output_tokens": 1}, native=None, stop="end_turn")

    # 2.2.0 + jarvis_actions ON: calling navigate_app twice emits ONLY 1 `event: navigate`
    ad_220 = _Adapter([
        {"tool_calls": [
            {"id": "n1", "name": "navigate_app", "args": {"target": "page.metric_detail", "params": {"metric": "hrv", "days": 30}}},
            {"id": "n2", "name": "navigate_app", "args": {"target": "page.sync_center", "params": None}},
        ]},
        {"text": "已打开 HRV 趋势。"},
    ])
    evs = list(chat_mod._turns(_FakeConn(), viewer, provider, conv, ad_220, False, client=ios_220))
    assert caps_mod.NAVIGATE_NAME in ad_220.calls[0]["tool_names"]
    nav_evs = [e for e in evs if e["event"] == "navigate"]
    assert len(nav_evs) == 1
    nav_data = nav_evs[0]["data"]
    assert nav_data["target"] == "page.metric_detail" and nav_data["params"] == {"metric": "hrv", "days": 30}
    assert nav_data["fallback_page"] == "trends" and nav_data["auto"] is True
    assert nav_data["label_zh"] and nav_data["label_en"] and isinstance(nav_data["call_id"], int)
    # _scrub_event leaves navigate event untouched
    assert chat_mod._scrub_event(nav_evs[0]) == nav_evs[0]

    # 2.1.1 client: navigate_app is NOT injected
    ad_211 = _Adapter([{"text": "ok"}])
    list(chat_mod._turns(_FakeConn(), viewer, provider, conv, ad_211, False, client=ios_211))
    assert caps_mod.NAVIGATE_NAME not in ad_211.calls[0]["tool_names"]


# ---------------------------------------------------------------- 5. New tools: permissions & read-only rejection
def test_new_tools_registered_strict_and_readonly_blocked():
    assert NEW_TOOLS <= set(TOOLS_BY_NAME)
    for name in NEW_TOOLS:
        t = TOOLS_BY_NAME[name]
        assert t.input_schema["additionalProperties"] is False
        assert set(t.input_schema["required"]) == set(t.input_schema["properties"])

    # Fallback consent exclusion covers all 5 new circle tools and the two others that carry other people's names or words
    for cname in ("get_circle_feed", "get_circle_leaderboard", "like_circle_post",
                  "comment_circle_post", "create_circle_invite", "get_inbox_summary", "get_sharing_summary"):
        assert cname in fallback.CONSENT_EXCLUDED

    # Read-only access rejects every new write tool via run_write_tool
    ro = toolsets.Access(TOOLS_BY_NAME, can_write=False)
    for wname in ("update_profile_basics", "start_workout_session",
                  "like_circle_post", "comment_circle_post", "create_circle_invite"):
        assert TOOLS_BY_NAME[wname].writes
        with pytest.raises(PermissionError, match="只读"):
            toolsets.resolve(ro, toolsets.RUN_WRITE, {"name": wname, "args": {}})


def test_new_tool_handlers_enforce_self_only_and_permissions(monkeypatch):
    other_ctx = SimpleNamespace(conn=None, owner_id=2, viewer_id=1, channel="test", writelog=None)
    self_ctx = SimpleNamespace(conn=None, owner_id=1, viewer_id=1, channel="test", writelog=None)

    # Own-only tools reject cross-user access
    with pytest.raises(PermissionError):
        sync_tools._sync_status(other_ctx, {})
    with pytest.raises(PermissionError):
        inbox_tools._inbox_summary(other_ctx, {"limit": 5})
    with pytest.raises(PermissionError):
        profile_tools._sharing_summary(other_ctx, {})
    with pytest.raises(PermissionError):
        profile_tools._update_profile_basics(other_ctx, {"display_name": "示例"})
    for fn in (friends_tools._circle_feed, friends_tools._circle_leaderboard,
               friends_tools._like_post, friends_tools._comment_post, friends_tools._create_invite):
        with pytest.raises(PermissionError):
            fn(None, 2, {"_viewer_id": 1})

    # update_profile_basics rejects empty update and never touches account/email/password/consent/language
    with pytest.raises(ValueError, match="至少提供"):
        profile_tools._update_profile_basics(self_ctx, {k: None for k in (*profile_tools.BASIC_PROFILE_FIELDS, "target_bedtime")})
    assert not ({"email", "password", "consent", "account", "language"} & set(TOOLS_BY_NAME["update_profile_basics"].input_schema["properties"]))

    # get_sync_status strips ecg and heartbeats
    from body_engine.sync import missing_days, overview
    monkeypatch.setattr(overview, "collect", lambda conn, uid, in_app=True, persist=True: {
        "state": "ok", "label": "同步正常", "engine": "app", "last_sync_at": "2026-04-12T08:00:00+10:00",
        "minutes_ago": 5, "issue": None,
        "types": [
            {"key": "heart_rate", "status": "ok", "last_date": "2026-04-12", "days": 7},
            {"key": "ecg", "status": "ok", "last_date": "2026-04-12", "days": 1},
            {"key": "heartbeats", "status": "ok", "last_date": "2026-04-12", "days": 7},
        ],
    })
    monkeypatch.setattr(missing_days, "collect", lambda conn, uid: {"window_days": 30, "count": 0, "days": []})
    st = sync_tools._sync_status(self_ctx, {})
    assert [t["key"] for t in st["types"]] == ["heart_rate"]

    # create_circle_invite denies non-owner (FriendsError 403 -> PermissionError) and non-member (ValueError)
    monkeypatch.setattr(flags, "guard", lambda conn, uid, k: None)
    monkeypatch.setattr(friends_tools.friend_cards, "circle_list", lambda conn, uid: [{"id": 9, "name": "示例圈"}])
    with pytest.raises(ValueError):
        friends_tools._create_invite(None, 1, {"_viewer_id": 1, "circle": "别人的圈", "days": 3})

    def _deny_owner(*a, **kw):
        raise friends_store.FriendsError(403, "只有圈主能这样做")

    monkeypatch.setattr(friends_store, "mint_invite", _deny_owner)
    with pytest.raises(PermissionError, match="只有圈主"):
        friends_tools._create_invite(None, 1, {"_viewer_id": 1, "circle": "示例圈", "days": 3})

    # like_circle_post / comment_circle_post deny unreachable posts (FriendsError 404 -> ValueError)
    def _no_post(*a, **kw):
        raise friends_store.FriendsError(404, "没有这条动态")

    monkeypatch.setattr(friends_tools.feed, "like", _no_post)
    monkeypatch.setattr(friends_tools.feed, "add_comment", _no_post)
    monkeypatch.setattr(friends_tools.feed, "same_comment", lambda *a, **kw: None)
    with pytest.raises(ValueError, match="没有这条动态"):
        friends_tools._like_post(None, 1, {"_viewer_id": 1, "post_id": 999})
    with pytest.raises(ValueError, match="没有这条动态"):
        friends_tools._comment_post(None, 1, {"_viewer_id": 1, "post_id": 999, "text": "示例评论"})

    # start_workout_session prepares today's session and includes workout.start action hint
    from body_engine.training import session_log
    monkeypatch.setattr(session_log, "view", lambda conn, v, o, d: {
        "is_today": True, "can_log": True, "plan": {"name": "示例计划"}, "rest_day": False,
        "sessions": [{"name": "示例训练", "exercises": [
            {"slug": "bench_press", "name_zh": "卧推", "target": {"sets": 3, "reps": 8, "weight_kg": 60}},
        ]}],
    })
    res = training_tools._start_workout_session(None, 1, {"date": "2026-04-12"})
    assert res["date"] == "2026-04-12" and res["exercise_count"] == 1
    assert res["action"] == {"kind": "do", "action": "workout.start", "params": {"date": "2026-04-12"}}

    # get_water returns compact summary
    from body_engine.water import store as water_store
    monkeypatch.setattr(water_store, "day_view", lambda conn, uid, day: {
        "date": "2026-04-12", "total_ml": 1500, "goal": {"ml": 2500}, "percent": 60,
        "entries": [{"at": "2026-04-12T09:00", "ml": 500, "source": "ai"}],
    })
    w = water_tools._get(None, 1, {"_viewer_id": 1, "date": "2026-04-12"})
    assert w["total_ml"] == 1500 and w["goal_ml"] == 2500 and len(w["entries"]) == 1


def test_compact_capability_header_from_ios_2b():
    from body_engine.client.policy import Client
    parsed = caps_mod.parse_cap_header("v2.2:actions,navigate")
    assert parsed["protocol"] == 2
    assert parsed["features"] == {"actions", "navigate"}
    c_dev = Client("ios-native", "2.1.0", "12")
    assert caps_mod.supports_actions(c_dev, "v2.2:actions,navigate") is True
    assert caps_mod.supports_actions(c_dev, None) is False
    negotiated = caps_mod.client_capabilities(c_dev, enabled_flags={caps_mod.FLAG}, cap_header="v2.2:actions,navigate")
    ids = {x.id for x in negotiated}
    assert "action.workout.start" in ids
    assert "page.journal" in ids
