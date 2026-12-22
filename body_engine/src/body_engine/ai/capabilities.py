"""Single-source Jarvis App Capability Registry and client version negotiation (docs/jarvis-actions-design.md §2–§4).

Every in-app navigation destination (`kind="page"`) and executable client/hybrid action (`kind="action"`) lives here.
- `ai/cards.py` derives `OPEN_PAGES_BASE`, `OPEN_PAGES_IOS_211`, `OPEN_PAGES` and `allowed_open_pages` from `CAPABILITIES`.
- Three safety tiers (`direct` / `confirm` / `navigate_only`) are enforced by code, never by prompt alone:
  * `navigate_only` destinations never bind a `writes=True` tool and can never be emitted as `kind="do"`.
  * `confirm` actions always force `confirm=True` and align with `dl_app.APP.confirm`.
- Version negotiation reads `X-App-Client`, `X-App-Version`, `X-App-Build` (via `client/policy.py`) plus the optional
  `X-App-Capabilities` header (`v2;rev=<hex>`). Older iOS versions (2.0.0 / 2.1.0 / 2.1.1), frozen web and headerless
  clients never see `navigate_app` or `kind="do"` buttons; `do` buttons automatically degrade to `open(fallback_page)`.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Literal

import psycopg

from ..client import policy as client_policy
from ..datalayer.spec import Tool
from ..rollout import flags
from ..toolspec import nullable, schema

SafetyTier = Literal["direct", "confirm", "navigate_only"]
CapKind = Literal["page", "action"]

FLAG = "jarvis_actions"
NAVIGATE_NAME = "navigate_app"
MAX_NAVIGATES_PER_TURN = 1
PROTOCOL_VERSION = 2
MIN_IOS_EXTENDED_PAGES = "2.1.1"
MIN_IOS_ACTIONS = "2.2.0"

_EMPTY_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
_DATE_RE = r"^\d{4}-\d{2}-\d{2}$"
_HHMM_RE = r"^([01]\d|2[0-3]):[0-5]\d$"
_KEY_RE = r"^[a-z0-9_.\-]{1,64}$"
_URL_SCHEME_RE = re.compile(r"\b(?:https?|javascript|data|file|ftp|watch2whoop)://|\bjavascript:", re.I)


@dataclass(frozen=True)
class Capability:
    id: str
    kind: CapKind
    module: str
    min_ios: str | None
    ios_route: str | None
    action_handler: str | None
    tool: str | tuple[str, ...] | None
    safety: SafetyTier
    params_schema: dict[str, Any]
    fallback_page: str
    label_zh: str
    label_en: str
    rollout_flag: str | None = None
    legacy_page: str | None = None
    phase: str = "2a"


def _obj(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        out["required"] = list(required)
    return out


# Single source of truth covering all 18 iOS modules (§2.3) and the first 10 `do` actions (§3.1).
# The first 14 entries (`min_ios="2.0.0"`, `legacy_page` set) preserve the exact order of OPEN_PAGES_BASE;
# the next 6 entries (`min_ios="2.1.1"`, `legacy_page` set) preserve the exact order of OPEN_PAGES_IOS_211.
CAPABILITIES: tuple[Capability, ...] = (
    # ---- 14 legacy base pages (frozen web + iOS 2.0.0 / 2.1.0+) ----
    Capability(
        id="page.today", kind="page", module="today", min_ios="2.0.0",
        ios_route="AppTab.today", action_handler=None,
        tool=("get_briefing", "get_scores", "get_reminders", "dismiss_reminder"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="today", label_zh="打开今天", label_en="Open Today",
        legacy_page="today", phase="0",
    ),
    Capability(
        id="page.body_all", kind="page", module="body", min_ios="2.0.0",
        ios_route="LevelRoute.all(.metrics)", action_handler=None,
        tool=("list_metrics", "get_hr_zones", "get_vo2max", "log_metric_snapshot"),
        safety="direct",
        params_schema=_obj({"end": {"type": ["string", "null"], "pattern": _DATE_RE}}),
        fallback_page="trends", label_zh="打开身体趋势", label_en="Open Body trends",
        legacy_page="trends", phase="0",
    ),
    Capability(
        id="page.training_today", kind="page", module="training", min_ios="2.0.0",
        ios_route="AppTab.record", action_handler=None,
        tool=("get_week_plan", "get_training_day", "get_training_context", "log_workout", "update_workout",
              "update_training_set", "start_workout_session"),
        safety="direct",
        params_schema=_obj({"date": {"type": ["string", "null"], "pattern": _DATE_RE}}),
        fallback_page="record.training", label_zh="打开今日训练", label_en="Open Training",
        legacy_page="record.training", phase="0",
    ),
    Capability(
        id="page.food", kind="page", module="nutrition", min_ios="2.0.0",
        ios_route="JarvisPageLink.FoodPage.diet", action_handler=None,
        tool=("get_nutrition", "get_nutrition_goals", "get_meal_templates", "get_diet_profile",
              "get_diet_constraints", "log_food", "update_food_entry", "combine_food_entries",
              "set_nutrition_goals", "create_meal_template", "update_meal_template", "log_meal_template",
              "update_diet_profile", "set_diet_constraint", "end_diet_constraint"),
        safety="direct",
        params_schema=_obj({"date": {"type": ["string", "null"], "pattern": _DATE_RE}}),
        fallback_page="food", label_zh="打开饮食", label_en="Open Food",
        legacy_page="food", phase="0",
    ),
    Capability(
        id="page.sleep_night", kind="page", module="sleep", min_ios="2.0.0",
        ios_route="JarvisDetail.sleep", action_handler=None,
        tool=("get_sleep", "get_sleep_details"),
        safety="direct",
        params_schema=_obj({"date": {"type": ["string", "null"], "pattern": _DATE_RE}}),
        fallback_page="sleep", label_zh="打开睡眠详情", label_en="Open Sleep detail",
        legacy_page="sleep", phase="0",
    ),
    Capability(
        id="page.profile", kind="page", module="profile", min_ios="2.0.0",
        ios_route="JarvisDetail.profile", action_handler=None,
        tool=("get_profile", "update_profile_basics"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开个人资料", label_en="Open Profile",
        legacy_page="profile", phase="0",
    ),
    Capability(
        id="page.food_recipes", kind="page", module="grocery", min_ios="2.0.0",
        ios_route="JarvisPageLink.FoodPage.recipes", action_handler=None,
        tool=("list_recipes", "suggest_meals", "create_recipe", "update_recipe", "log_recipe"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="food.recipes", label_zh="打开食谱", label_en="Open Recipes",
        legacy_page="food.recipes", phase="0",
    ),
    Capability(
        id="page.food_shopping", kind="page", module="grocery", min_ios="2.0.0",
        ios_route="JarvisPageLink.FoodPage.shopping", action_handler=None,
        tool=("get_shopping_list", "get_shopping_context", "find_products", "lookup_barcode",
              "get_price_history", "generate_shopping_list", "add_shopping_items", "mark_bought",
              "save_product", "record_store_prices"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="food.shopping", label_zh="打开采购清单", label_en="Open Shopping",
        legacy_page="food.shopping", phase="0",
    ),
    Capability(
        id="page.recipe_detail", kind="page", module="grocery", min_ios="2.0.0",
        ios_route="JarvisPageLink.FoodPage.recipe", action_handler=None,
        tool="get_recipe",
        safety="direct",
        params_schema=_obj({"id": {"type": ["integer", "null"], "minimum": 1}}),
        fallback_page="recipe", label_zh="打开食谱详情", label_en="Open Recipe detail",
        legacy_page="recipe", phase="0",
    ),
    Capability(
        id="page.body_age", kind="page", module="body", min_ios="2.0.0",
        ios_route="JarvisDetail.bodyAge", action_handler=None,
        tool="get_healthspan",
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="healthspan", label_zh="打开身体年龄", label_en="Open Body age",
        legacy_page="healthspan", phase="0",
    ),
    Capability(
        id="page.lab_detail", kind="page", module="records", min_ios="2.0.0",
        ios_route="JarvisDetail.lab", action_handler=None,
        tool=("get_lab_results", "get_lab_history", "add_lab_results"),
        safety="direct",
        params_schema=_obj({"test_key": {"type": ["string", "null"], "pattern": _KEY_RE}}),
        fallback_page="lab", label_zh="打开化验记录", label_en="Open Lab results",
        legacy_page="lab", phase="0",
    ),
    Capability(
        id="page.body_report", kind="page", module="body", min_ios="2.0.0",
        ios_route="LevelRoute.all(.report)", action_handler=None,
        tool="get_report",
        safety="direct",
        params_schema=_obj({"period": {"type": ["string", "null"], "enum": ["week", "month", None]}}),
        fallback_page="trends.report", label_zh="打开周期报告", label_en="Open Report",
        legacy_page="trends.report", phase="0",
    ),
    Capability(
        id="page.supplements", kind="page", module="records", min_ios="2.0.0",
        ios_route="JarvisDetail.supplements", action_handler=None,
        tool=("list_supplements", "add_supplement", "update_supplement"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="supplements", label_zh="打开补剂", label_en="Open Supplements",
        legacy_page="supplements", phase="0",
    ),
    Capability(
        id="page.data_status", kind="page", module="sync", min_ios="2.0.0",
        ios_route="JarvisDetail.dataStatus", action_handler=None,
        tool="get_sync_status",
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="data_status", label_zh="打开数据状态", label_en="Open Data status",
        legacy_page="data_status", phase="0",
    ),
    # ---- 6 iOS 2.1.1+ pages ----
    Capability(
        id="page.journal", kind="page", module="records", min_ios="2.1.1",
        ios_route="AppModel.Route.journal", action_handler=None,
        tool=("list_journal_items", "get_journal", "analyze_journal", "log_journal"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="today", label_zh="打开日记", label_en="Open Journal",
        legacy_page="journal", phase="0",
    ),
    Capability(
        id="page.circles", kind="page", module="circles", min_ios="2.1.1",
        ios_route="AppModel.Route.circles", action_handler=None,
        tool=("get_friends_overview", "get_circle_feed", "get_circle_leaderboard"),
        safety="direct",
        params_schema=_obj({
            "circle_id": {"type": ["integer", "null"], "minimum": 1},
            "post_id": {"type": ["integer", "null"], "minimum": 1},
        }),
        fallback_page="today", label_zh="打开圈子", label_en="Open Circles",
        rollout_flag="friends", legacy_page="circles", phase="0",
    ),
    Capability(
        id="page.me", kind="page", module="profile", min_ios="2.1.1",
        ios_route="AppTab.me", action_handler=None,
        tool=None, safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开「我」页", label_en="Open Me",
        legacy_page="me", phase="0",
    ),
    Capability(
        id="page.sync_center", kind="page", module="sync", min_ios="2.1.1",
        ios_route="AppModel.Route.syncCenter", action_handler=None,
        tool="get_sync_status",
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="data_status", label_zh="打开同步中心", label_en="Open Sync center",
        rollout_flag="sync_center", legacy_page="sync_center", phase="0",
    ),
    Capability(
        id="page.inbox", kind="page", module="notifications", min_ios="2.1.1",
        ios_route="AppModel.Route.inbox", action_handler=None,
        tool="get_inbox_summary",
        safety="direct",
        params_schema=_obj({"item": {"type": ["string", "null"], "maxLength": 64}}),
        fallback_page="today", label_zh="打开消息中心", label_en="Open Messages",
        rollout_flag="inbox", legacy_page="inbox", phase="0",
    ),
    Capability(
        id="page.whats_new", kind="page", module="notifications", min_ios="2.1.1",
        ios_route="AppModel.Route.whatsNew", action_handler=None,
        tool=None, safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="today", label_zh="打开更新记录", label_en="Open What's new",
        legacy_page="whats_new", phase="0",
    ),
    # ---- Additional iOS 2.2.0 module destinations (§2.3 full 18-module matrix) ----
    Capability(
        id="page.today_detail", kind="page", module="today", min_ios="2.2.0",
        ios_route="LevelRoute.day", action_handler=None,
        tool=("get_daily_metrics", "get_health_monitor", "get_stress", "set_home"),
        safety="direct",
        params_schema=_obj({"anchor": {"type": ["string", "null"], "enum": ["attention", "vitals", None]}}),
        fallback_page="today", label_zh="打开今日详情", label_en="Open Today detail",
    ),
    Capability(
        id="page.metric_detail", kind="page", module="body", min_ios="2.2.0",
        ios_route="LevelRoute.metric", action_handler=None,
        tool=("list_metrics", "get_daily_metrics", "get_hr_zones", "get_vo2max"),
        safety="direct",
        params_schema=_obj({
            "metric": {"type": "string", "pattern": _KEY_RE},
            "end": {"type": ["string", "null"], "pattern": _DATE_RE},
            "days": {"type": ["integer", "null"], "minimum": 7, "maximum": 90},
        }, required=("metric",)),
        fallback_page="trends", label_zh="打开指标趋势", label_en="Open Metric trend",
    ),
    Capability(
        id="page.body_sleep", kind="page", module="sleep", min_ios="2.2.0",
        ios_route="LevelRoute.all(.sleep)", action_handler=None,
        tool="get_sleep", safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="sleep", label_zh="打开睡眠列表", label_en="Open Sleep history",
    ),
    Capability(
        id="page.sleep_coach", kind="page", module="sleep", min_ios="2.2.0",
        ios_route="TodayDetail.sleepCoach", action_handler=None,
        tool="get_sleep_coach", safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="sleep", label_zh="打开睡眠教练", label_en="Open Sleep coach",
    ),
    Capability(
        id="page.bedtime_goal", kind="page", module="sleep", min_ios="2.2.0",
        ios_route="TodayDetail.bedtimeGoal", action_handler=None,
        tool=("get_sleep_goal", "set_sleep_goal"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="sleep", label_zh="打开入睡目标", label_en="Open Bedtime goal",
    ),
    Capability(
        id="page.training_session", kind="page", module="training", min_ios="2.2.0",
        ios_route="RecordRoute.session", action_handler=None,
        tool="start_workout_session",
        safety="direct",
        params_schema=_obj({"date": {"type": ["string", "null"], "pattern": _DATE_RE}}),
        fallback_page="record.training", label_zh="打开训练会话", label_en="Open Workout session",
    ),
    Capability(
        id="page.training_week", kind="page", module="training", min_ios="2.2.0",
        ios_route="RecordRoute.week", action_handler=None,
        tool=("get_week_plan", "propose_plan", "save_plan", "reschedule_day", "swap_days", "replan_week"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="record.training", label_zh="打开周训练计划", label_en="Open Week plan",
    ),
    Capability(
        id="page.training_muscles", kind="page", module="training", min_ios="2.2.0",
        ios_route="RecordRoute.muscles", action_handler=None,
        tool="get_muscle_load", safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="record.training", label_zh="打开肌肉负荷", label_en="Open Muscle load",
        rollout_flag="muscle_load",
    ),
    Capability(
        id="page.training_history", kind="page", module="training", min_ios="2.2.0",
        ios_route="RecordRoute.history", action_handler=None,
        tool=("get_training_calendar", "get_training_log"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="record.training", label_zh="打开训练历史", label_en="Open Training history",
    ),
    Capability(
        id="page.exercise_library", kind="page", module="training", min_ios="2.2.0",
        ios_route="RecordRoute.library", action_handler=None,
        tool=("search_exercises", "get_exercise", "get_exercise_rules", "add_custom_exercise", "set_exercise_rule"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="record.training", label_zh="打开动作库", label_en="Open Exercise library",
    ),
    Capability(
        id="page.training_settings", kind="page", module="training", min_ios="2.2.0",
        ios_route="MeItem.trainingSettings", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="record.training", label_zh="打开训练设置", label_en="Open Training settings",
    ),
    Capability(
        id="page.food_templates", kind="page", module="nutrition", min_ios="2.2.0",
        ios_route="JarvisPageLink.FoodPage.diet", action_handler=None,
        tool="get_meal_templates", safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="food", label_zh="打开快捷记餐", label_en="Open Quick meals",
    ),
    Capability(
        id="page.weight_trend", kind="page", module="records", min_ios="2.2.0",
        ios_route="LevelRoute.metric(weight)", action_handler=None,
        tool=("get_weight", "log_weight"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="trends", label_zh="打开体重趋势", label_en="Open Weight trend",
    ),
    Capability(
        id="page.water", kind="page", module="records", min_ios="2.2.0",
        ios_route="JarvisPageLink.FoodPage.diet", action_handler=None,
        tool=("get_water", "log_water"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="food", label_zh="打开饮水记录", label_en="Open Water log",
        rollout_flag="water",
    ),
    Capability(
        id="page.events", kind="page", module="records", min_ios="2.2.0",
        ios_route="MeItem.events", action_handler=None,
        tool=("list_events", "add_event"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="today", label_zh="打开身体事件", label_en="Open Body events",
    ),
    Capability(
        id="page.circle_invite", kind="page", module="circles", min_ios="2.2.0",
        ios_route="MeItem.invite", action_handler=None,
        tool=None, safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="today", label_zh="打开邀请好友", label_en="Open Invite friends",
        rollout_flag="friends", legacy_page="circles",
    ),
    Capability(
        id="page.memory", kind="page", module="memory", min_ios="2.2.0",
        ios_route="MeItem.memory", action_handler=None,
        tool=("get_memory", "get_memory_review", "get_write_log", "update_profile_card",
              "add_observation", "set_status_items"),
        safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开长期记忆", label_en="Open Memory",
    ),
    # ---- navigate_only pages: AI never executes writes, only guides the user there ----
    Capability(
        id="page.appearance", kind="page", module="profile", min_ios="2.2.0",
        ios_route="MeItem.appearance", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开外观设置", label_en="Open Appearance",
    ),
    Capability(
        id="page.language", kind="page", module="profile", min_ios="2.2.0",
        ios_route="MeItem.language", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开语言设置", label_en="Open Language",
    ),
    Capability(
        id="page.notifications_settings", kind="page", module="notifications", min_ios="2.2.0",
        ios_route="MeItem.notifications", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="today", label_zh="打开通知设置", label_en="Open Notifications",
    ),
    Capability(
        id="page.sharing_audience", kind="page", module="sharing", min_ios="2.2.0",
        ios_route="MeView.openAudience", action_handler=None,
        tool="get_sharing_summary", safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开共享权限", label_en="Open Sharing settings",
    ),
    Capability(
        id="page.shared_with_me", kind="page", module="sharing", min_ios="2.2.0",
        ios_route="MePage.shared", action_handler=None,
        tool="get_sharing_summary", safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开共享给我的", label_en="Open Shared with me",
    ),
    Capability(
        id="page.ai_settings", kind="page", module="ai_settings", min_ios="2.2.0",
        ios_route="MeItem.ai", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开 AI 设置", label_en="Open AI settings",
    ),
    Capability(
        id="page.backfill", kind="page", module="sync", min_ios="2.2.0",
        ios_route="AppModel.Route.history", action_handler=None,
        tool=None, safety="navigate_only",
        params_schema=_obj({"days": {"type": ["integer", "null"], "enum": [0, 30, 90, None]}}),
        fallback_page="data_status", label_zh="打开补全历史", label_en="Open Backfill history",
    ),
    Capability(
        id="page.hevy_import", kind="page", module="sync", min_ios="2.2.0",
        ios_route="MeItem.hevy", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="record.training", label_zh="打开 Hevy 导入", label_en="Open Hevy import",
        rollout_flag="hevy_import",
    ),
    Capability(
        id="page.account", kind="page", module="account", min_ios="2.2.0",
        ios_route="MePage.account", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开账号设置", label_en="Open Account",
    ),
    Capability(
        id="page.sign_in_methods", kind="page", module="account", min_ios="2.2.0",
        ios_route="MeItem.signIn", action_handler=None,
        tool=None, safety="navigate_only", params_schema=_EMPTY_SCHEMA,
        fallback_page="profile", label_zh="打开登录方式", label_en="Open Sign-in methods",
    ),
    # ---- First-batch 10 built-in `do` actions (§3.1) ----
    Capability(
        id="action.workout.start", kind="action", module="training", min_ios="2.2.0",
        ios_route="RecordRoute.session", action_handler="workout.start",
        tool="start_workout_session", safety="direct",
        params_schema=_obj({
            "date": {"type": ["string", "null"], "pattern": _DATE_RE},
            "plan_day_id": {"type": ["integer", "null"], "minimum": 1},
        }),
        fallback_page="record.training", label_zh="开始今日训练", label_en="Start today's workout",
        legacy_page="record.training",
    ),
    Capability(
        id="action.sync.start", kind="action", module="sync", min_ios="2.2.0",
        ios_route="AppModel.Route.syncCenter", action_handler="sync.start",
        tool="get_sync_status", safety="direct",
        params_schema=_obj({"reason": {"type": ["string", "null"], "maxLength": 64}}),
        fallback_page="data_status", label_zh="立即同步", label_en="Sync now",
        legacy_page="sync_center",
    ),
    Capability(
        id="action.circle.open", kind="action", module="circles", min_ios="2.2.0",
        ios_route="AppModel.Route.circles", action_handler="circle.open",
        tool="get_circle_feed", safety="direct",
        params_schema=_obj({
            "circle_id": {"type": ["integer", "null"], "minimum": 1},
            "post_id": {"type": ["integer", "null"], "minimum": 1},
        }),
        fallback_page="today", label_zh="查看圈子动态", label_en="Open circle post",
        rollout_flag="friends", legacy_page="circles",
    ),
    Capability(
        id="action.circle.like", kind="action", module="circles", min_ios="2.2.0",
        ios_route="AppModel.Route.circles", action_handler="circle.like",
        tool="like_circle_post", safety="confirm",
        params_schema=_obj({"post_id": {"type": "integer", "minimum": 1}}, required=("post_id",)),
        fallback_page="today", label_zh="给动态点赞", label_en="Like post",
        rollout_flag="circle_feed", legacy_page="circles",
    ),
    Capability(
        id="action.circle.comment", kind="action", module="circles", min_ios="2.2.0",
        ios_route="AppModel.Route.circles", action_handler="circle.comment",
        tool="comment_circle_post", safety="confirm",
        params_schema=_obj({
            "post_id": {"type": "integer", "minimum": 1},
            "text": {"type": "string", "minLength": 1, "maxLength": 300},
        }, required=("post_id", "text")),
        fallback_page="today", label_zh="发表评论", label_en="Post comment",
        rollout_flag="circle_feed", legacy_page="circles",
    ),
    Capability(
        id="action.metric.open", kind="action", module="body", min_ios="2.2.0",
        ios_route="LevelRoute.metric", action_handler="metric.open",
        tool="list_metrics", safety="direct",
        params_schema=_obj({
            "metric": {"type": "string", "pattern": _KEY_RE},
            "end": {"type": ["string", "null"], "pattern": _DATE_RE},
            "days": {"type": ["integer", "null"], "minimum": 7, "maximum": 90},
        }, required=("metric",)),
        fallback_page="trends", label_zh="查看指标趋势", label_en="View metric trend",
        legacy_page="trends",
    ),
    Capability(
        id="action.bedtime_goal.set", kind="action", module="sleep", min_ios="2.2.0",
        ios_route="TodayDetail.bedtimeGoal", action_handler="bedtime_goal.set",
        tool="set_sleep_goal", safety="direct",
        params_schema=_obj({
            "target_bedtime": {"type": "string", "pattern": _HHMM_RE},
            "target_wake": {"type": ["string", "null"], "pattern": _HHMM_RE},
        }, required=("target_bedtime",)),
        fallback_page="today", label_zh="更新入睡目标", label_en="Set bedtime goal",
        legacy_page="sleep",
    ),
    Capability(
        id="action.reminder.dismiss", kind="action", module="today", min_ios="2.2.0",
        ios_route="AppTab.today", action_handler="reminder.dismiss",
        tool="dismiss_reminder", safety="direct",
        params_schema=_obj({"reminder_id": {"type": "integer", "minimum": 1}}, required=("reminder_id",)),
        fallback_page="today", label_zh="关闭提醒", label_en="Dismiss reminder",
        legacy_page="today",
    ),
    Capability(
        id="action.food.scan_photo", kind="action", module="nutrition", min_ios="2.2.0",
        ios_route="JarvisRouter.scanMeal", action_handler="food.scan_photo",
        tool="log_food", safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="food", label_zh="拍照记餐", label_en="Scan meal photo",
        legacy_page="food",
    ),
    Capability(
        id="action.grocery.scan_receipt", kind="action", module="grocery", min_ios="2.2.0",
        ios_route="JarvisRouter.scanPrices", action_handler="grocery.scan_receipt",
        tool="record_store_prices", safety="direct", params_schema=_EMPTY_SCHEMA,
        fallback_page="food.shopping", label_zh="一键小票", label_en="Scan receipt",
        legacy_page="food.shopping",
    ),
)

# Static / non-AI routes that intentionally do not appear in CAPABILITIES (consumed by CI check_jarvis_capabilities.py in 2d).
AI_EXEMPT_ROUTES: dict[str, str] = {
    "MeItem.version": "Static app version display only; no AI navigation or tool needed",
    "MeItem.privacy": "Static legal privacy policy page",
    "MeItem.terms": "Static legal terms of service page",
    "MeItem.licences": "Static open-source licence attributions",
    "MeItem.handbook": "Static user guide link",
    "MeItem.unsent": "Local device offline-queue retry sheet managed by sync",
    "MeItem.lateInvite": "Post-signup referral code redemption flow",
    "MeItem.signOut": "Account sign-out flow reached only via navigate_only page.account",
    "MeItem.deleteAccount": "Account deletion flow reached only via navigate_only page.account",
    "TodayDetail.sleepHelp": "Static watch sleep-tracking setup guide",
    "AppModel.Route.circleJoin": "Deep-link invite redemption sheet opened via watch2whoop://circle",
}

BY_ID: dict[str, Capability] = {c.id: c for c in CAPABILITIES}
BY_ACTION: dict[str, Capability] = {c.action_handler: c for c in CAPABILITIES if c.kind == "action" and c.action_handler}
BY_LEGACY_PAGE: dict[str, Capability] = {
    c.legacy_page: c for c in CAPABILITIES if c.kind == "page" and c.legacy_page and c.min_ios in ("2.0.0", "2.1.1")
}

OPEN_PAGES_BASE: tuple[str, ...] = tuple(
    c.legacy_page for c in CAPABILITIES if c.kind == "page" and c.legacy_page and c.min_ios == "2.0.0"
)
OPEN_PAGES_IOS_211: tuple[str, ...] = tuple(
    c.legacy_page for c in CAPABILITIES if c.kind == "page" and c.legacy_page and c.min_ios == "2.1.1"
)
OPEN_PAGES: tuple[str, ...] = (*OPEN_PAGES_BASE, *OPEN_PAGES_IOS_211)


def _manifest_rev() -> str:
    payload = [
        {"id": c.id, "kind": c.kind, "min_ios": c.min_ios, "action": c.action_handler, "safety": c.safety}
        for c in CAPABILITIES
    ]
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()[:8]


MANIFEST_REV = _manifest_rev()


# ---------------------------------------------------------------- version negotiation
def parse_cap_header(header: str | None) -> dict[str, Any]:
    """Parse optional `X-App-Capabilities` header.
    Accepts both `v2;rev=8a3f1c2e;actions=workout.start,sync.start` and compact `v2.2:actions,navigate`."""
    out: dict[str, Any] = {"protocol": None, "rev": None, "actions": None, "features": None}
    if not header or not isinstance(header, str):
        return out
    for part in header.split(";"):
        token = part.strip()
        if not token:
            continue
        # Compact form: `v2.2:actions,navigate` or `v2:actions,navigate`
        if ":" in token and "=" not in token:
            head, _, tail = token.partition(":")
            m = re.fullmatch(r"v(\d+)(?:\.\d+)*", head.strip(), re.I)
            if m:
                out["protocol"] = int(m.group(1))
                feats = {x.strip().lower() for x in tail.split(",") if x.strip()}
                if feats:
                    out["features"] = feats
                continue
        m = re.fullmatch(r"v(\d+)(?:\.\d+)*", token, re.I)
        if m:
            out["protocol"] = int(m.group(1))
        elif "=" in token:
            k, _, v = token.partition("=")
            k, v = k.strip().lower(), v.strip()
            if k == "rev" and re.fullmatch(r"[0-9a-fA-F]{6,64}", v):
                out["rev"] = v.lower()
            elif k == "actions" and v:
                out["actions"] = {x.strip() for x in v.split(",") if x.strip()}
            elif k == "features" and v:
                out["features"] = {x.strip().lower() for x in v.split(",") if x.strip()}
    return out


def supports_extended_pages(client: client_policy.Client | None) -> bool:
    """iOS native 2.1.1+ understands the 6 extended legacy pages (OPEN_PAGES_IOS_211)."""
    return bool(client and client.platform == "ios-native"
                and client_policy.meets(client.version, client.build, MIN_IOS_EXTENDED_PAGES))


def supports_actions(client: client_policy.Client | None, cap_header: str | None = None) -> bool:
    """iOS native 2.2.0+ (or an ios-native build explicitly advertising `X-App-Capabilities: v2`) supports
    `navigate_app`, `event: navigate`, and `kind="do"` buttons."""
    if not client or client.platform != "ios-native":
        return False
    if client_policy.meets(client.version, client.build, MIN_IOS_ACTIONS):
        return True
    parsed = parse_cap_header(cap_header)
    return bool(parsed["protocol"] is not None and parsed["protocol"] >= PROTOCOL_VERSION
                and client_policy.vtuple(client.version) is not None)


def _flag_allowed(cap: Capability, enabled_flags: set[str] | frozenset[str] | None) -> bool:
    if cap.rollout_flag is None:
        return True
    if enabled_flags is None:
        return False
    return cap.rollout_flag in enabled_flags


def client_capabilities(client: client_policy.Client | None,
                        enabled_flags: set[str] | frozenset[str] | None = None,
                        cap_header: str | None = None) -> tuple[Capability, ...]:
    """Pure negotiation: filter CAPABILITIES for `client`, `enabled_flags`, and optional `X-App-Capabilities`."""
    flags_set = set(enabled_flags) if enabled_flags is not None else set()
    actions_flag_on = FLAG in flags_set
    can_act = actions_flag_on and supports_actions(client, cap_header)
    can_ext = supports_extended_pages(client) or can_act
    parsed = parse_cap_header(cap_header)
    explicit_actions = parsed["actions"]

    out: list[Capability] = []
    for cap in CAPABILITIES:
        if cap.kind == "action":
            if not can_act:
                continue
            if not _flag_allowed(cap, flags_set):
                continue
            if explicit_actions is not None and cap.action_handler not in explicit_actions:
                continue
            out.append(cap)
            continue

        # kind == "page"
        if cap.min_ios == "2.0.0":
            if _flag_allowed(cap, flags_set):
                out.append(cap)
        elif cap.min_ios == "2.1.1":
            if can_ext and (not actions_flag_on or _flag_allowed(cap, flags_set)):
                out.append(cap)
        else:
            if not can_act:
                continue
            if cap.min_ios is None or (client and client_policy.meets(client.version, client.build, cap.min_ios)) \
                    or (parsed["protocol"] is not None and parsed["protocol"] >= PROTOCOL_VERSION):
                if _flag_allowed(cap, flags_set):
                    out.append(cap)
    return tuple(out)


def _active_flags(conn: psycopg.Connection, user_id: int) -> set[str]:
    """Collect the flags referenced by CAPABILITIES (plus jarvis_actions) via flags.enabled so unit tests
    patching flags.enabled work without a database."""
    needed = {FLAG, *(c.rollout_flag for c in CAPABILITIES if c.rollout_flag)}
    return {k for k in needed if flags.enabled(conn, user_id, k)}


def negotiated_caps(conn: psycopg.Connection, user_id: int, client: client_policy.Client | None,
                    cap_header: str | None = None) -> tuple[Capability, ...]:
    return client_capabilities(client, _active_flags(conn, user_id), cap_header)


def enabled(conn: psycopg.Connection, user_id: int) -> bool:
    return flags.enabled(conn, user_id, FLAG)


def allowed_open_pages_for(client: client_policy.Client | None) -> tuple[str, ...]:
    return OPEN_PAGES if supports_extended_pages(client) else OPEN_PAGES_BASE


def best_fallback_page(cap: Capability, allowed_pages: tuple[str, ...] = OPEN_PAGES_BASE) -> str | None:
    """Pick the most specific supported legacy page for `cap` (2.1.1 legacy_page if allowed, else fallback_page)."""
    if cap.legacy_page and cap.legacy_page in allowed_pages:
        return cap.legacy_page
    if cap.fallback_page in allowed_pages:
        return cap.fallback_page
    return None


def me_summary(conn: psycopg.Connection, user_id: int, client: client_policy.Client | None,
               cap_header: str | None = None) -> dict[str, Any] | None:
    """Lightweight capability summary for GET /v1/web/me when `jarvis_actions` is enabled for the user."""
    if not enabled(conn, user_id):
        return None
    caps = negotiated_caps(conn, user_id, client, cap_header)
    return {
        "version": PROTOCOL_VERSION,
        "rev": MANIFEST_REV,
        "pages": [c.id for c in caps if c.kind == "page"],
        "actions": [c.action_handler for c in caps if c.kind == "action" and c.action_handler],
    }


# ---------------------------------------------------------------- param validation & navigate_app tool
def _check_value(name: str, val: Any, prop: dict[str, Any]) -> Any:
    t = prop.get("type")
    allowed_types = t if isinstance(t, list) else ([t] if t else [])
    if val is None:
        if "null" in allowed_types:
            return None
        raise ValueError(f"参数 {name} 不能为空")
    if "boolean" in allowed_types and isinstance(val, bool):
        pass
    elif "integer" in allowed_types and isinstance(val, int) and not isinstance(val, bool):
        if "minimum" in prop and val < prop["minimum"]:
            raise ValueError(f"参数 {name} 不能小于 {prop['minimum']}")
        if "maximum" in prop and val > prop["maximum"]:
            raise ValueError(f"参数 {name} 不能大于 {prop['maximum']}")
    elif "number" in allowed_types and isinstance(val, (int, float)) and not isinstance(val, bool):
        if "minimum" in prop and val < prop["minimum"]:
            raise ValueError(f"参数 {name} 不能小于 {prop['minimum']}")
        if "maximum" in prop and val > prop["maximum"]:
            raise ValueError(f"参数 {name} 不能大于 {prop['maximum']}")
    elif "string" in allowed_types and isinstance(val, str):
        val = val.strip()
        if _URL_SCHEME_RE.search(val):
            raise ValueError(f"参数 {name} 不能包含链接或协议地址")
        if "minLength" in prop and len(val) < prop["minLength"]:
            raise ValueError(f"参数 {name} 不能为空")
        if "maxLength" in prop and len(val) > prop["maxLength"]:
            raise ValueError(f"参数 {name} 长度不能超过 {prop['maxLength']}")
        if "pattern" in prop and not re.fullmatch(prop["pattern"], val):
            raise ValueError(f"参数 {name} 格式不正确")
    else:
        raise ValueError(f"参数 {name} 类型不正确")
    if "enum" in prop and val not in prop["enum"]:
        raise ValueError(f"参数 {name} 取值不合法")
    return val


def validate_params(cap: Capability, params: Any) -> dict[str, Any]:
    """Validate and sanitize `params` strictly against `cap.params_schema`."""
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("params 必须是对象")
    props = cap.params_schema.get("properties") or {}
    required = cap.params_schema.get("required") or ()
    unknown = [k for k in params if k not in props]
    if unknown:
        raise ValueError(f"不支持的参数：{', '.join(sorted(unknown))}")
    out: dict[str, Any] = {}
    for req in required:
        if req not in params or params[req] is None:
            raise ValueError(f"缺少必填参数：{req}")
    for k, v in params.items():
        clean = _check_value(k, v, props[k])
        if clean is not None:
            out[k] = clean
    return out


def navigate_tool(caps: tuple[Capability, ...]) -> Tool | None:
    """In-app-only navigation tool; returned only when negotiated `caps` includes 2.2.0 action/navigation support."""
    has_v2 = any(c.kind == "action" or c.min_ios == MIN_IOS_ACTIONS for c in caps)
    page_ids = [c.id for c in caps if c.kind == "page"]
    if not has_v2 or not page_ids:
        return None
    return Tool(
        name=NAVIGATE_NAME,
        description="引导 app 跳转到指定页面（仅在用户明确要求打开某页，或某设置需用户亲自操作时调用；每轮最多 1 次）。",
        input_schema=schema({
            "target": {"type": "string", "enum": page_ids},
            "params": nullable("object", "可选页面参数，如 metric / date / post_id"),
        }),
        handler=lambda conn, uid, a: None,
        scope="", group="ui", strict=False,
    )


def prompt_note(caps: tuple[Capability, ...]) -> str:
    """Compact Chinese prompt note appended only when `jarvis_actions` + 2.2.0+ client are active."""
    nav_pages = [c.id for c in caps if c.kind == "page"]
    actions = [c.action_handler for c in caps if c.kind == "action" and c.action_handler]
    if not actions and not any(c.min_ios == MIN_IOS_ACTIONS for c in caps):
        return ""
    parts = [
        f"页面直达：用户要打开某页或修改账号/共享/AI设置/导入导出时，调 navigate_app（每轮最多 1 次）；目标：{', '.join(nav_pages)}。"
    ]
    if actions:
        parts.append(f"卡片动作按钮（show_card actions 的 buttons 可传 action+params）：{', '.join(actions)}。")
    return "\n".join(parts)


def export_schema() -> dict[str, Any]:
    """Read-only JSON-serializable manifest for iOS reference and CI checks."""
    return {
        "protocol": PROTOCOL_VERSION,
        "rev": MANIFEST_REV,
        "capabilities": [
            {
                "id": c.id, "kind": c.kind, "module": c.module, "min_ios": c.min_ios,
                "ios_route": c.ios_route, "action_handler": c.action_handler,
                "tool": list(c.tool) if isinstance(c.tool, tuple) else c.tool,
                "safety": c.safety, "params_schema": c.params_schema,
                "fallback_page": c.fallback_page, "label_zh": c.label_zh, "label_en": c.label_en,
                "rollout_flag": c.rollout_flag, "legacy_page": c.legacy_page, "phase": c.phase,
            }
            for c in CAPABILITIES
        ],
        "exempt_routes": dict(AI_EXEMPT_ROUTES),
    }
