# Jarvis App 控制与卡片收件箱设计（方案 B · 阶段 1）

> **状态**：已定稿（2026-12-02 负责人选定 **UI 方案 1**，覆盖阶段 2a–2d 的服务端、iOS 端、MCP 与 CI 守门规范）
> **基线代码**：`origin/main`（已完成阶段 0 `jarvis-fix-p0`：修复弹层挂载、撤销类自动卡、`circles` 工具组与 `OPEN_PAGES_IOS_211` 6 个页面）
> **数据声明**：本文档与配套视觉方案图中所有数值、时间、昵称均为**虚构示例数据**，不代表任何真实个人健康记录。
> **关联文档**：[`docs/ai-assistant-plan.md`](ai-assistant-plan.md)（§9.19 互动卡片）、[`docs/datalayer-design.md`](datalayer-design.md)（§3.2 工具注册）、[`docs/ios-native-app.md`](ios-native-app.md)、[`CONTRIBUTING.md`](../CONTRIBUTING.md)（双语与可达性规范）

---

## 1. 目标、范围与决策基线（待确认点置顶）

### 1.1 背景与目标

阶段 0 修复了已知卡片与路由缺口（弹层在座舱下挂载、`READ_AUTO` 全模型生效、补齐 `OPEN_PAGES_IOS_211` 等），但当前架构仍存在四类结构性缺口：

1. **缺少单一来源的能力清单**：服务端页面白名单（`ai/cards.py::OPEN_PAGES`、`ai/params.py::PAGE_GROUPS`）、工具注册表（`dl_app.py`）与 iOS 原生路由（`AppTab`、`AppModel.Route`、`LevelRoute`、`RecordRoute`、`MeItem`）各自维护，新增页面容易漏接 AI 入口。
2. **协议停留在「打开页面 + 发一句话」**：卡片按钮只有 `open` 与 `send`，SSE 没有导航事件，AI 无法触发客户端原地动作（如开始今日训练、触发同步、跳到指定指标第三层或某条圈子动态）。
3. **模块工具不均衡**：现有 122 个 AI 工具偏重数据记录，圈子互动、通知消息、个人资料基础项、开始训练、同步触发、长期记忆卡片等入口缺失或未闭环。
4. **卡片只活在单轮对话里**：没有独立于对话轮次的「卡片收件箱（Card Inbox）」，既无法由规则/同步事件主动推卡，也让使用远程 MCP（Claude / Codex / Antigravity / Muse 等）的订阅用户完全看不到 app 内卡片。

本设计落地**方案 B（能力清单 + `do`/`navigate` 协议 + 卡片收件箱 + CI 守门）**，使阶段 2a–2d 可直接按本文档并行编码。

### 1.2 决策基线（评审时仅需对有异议项批注）

| 编号 | 决策项 | 当前基线（默认采用） | 状态 |
|---|---|---|---|
| **D1** | 总体方案 | 采用**方案 B**（服务端能力清单 + 版本协商 + `do`/`navigate` + 卡片收件箱 + CI 守门），为未来 App Intents（方案 C）保留演进接口 | 已确定 |
| **D2** | AI 权限三档（原 Q2） | **`direct`**（个人记录/目标/开始训练/开始同步/跳转直接做）；**`confirm`**（对他人可见的圈子互动 + 删除/撤销类先确认）；**`navigate_only`**（账号、共享授权、AI 设置与密钥、导出/导入永远不做，只带去页面） | 已定稿 |
| **D3** | 主动推卡范围与上限（原 Q3） | 回答自动附卡 + **第一批纯规则主动推卡**（今日首次同步完成、训练结束入库、规则提醒到期）；默认每天上限 **3 张**、同类合并、设置页可一键关闭；**零 LLM 成本**。调模型的「晨报」放阶段 3（上线前需核对同意书） | 已定稿 |
| **D4** | 外部订阅 AI / MCP 通道（原 Q4） | 远程 `/mcp` 新增工具 `push_card_to_app`，经服务端校验写入卡片收件箱；外部 AI 客户端内嵌卡片渲染（如 MCP Apps 扩展）留阶段 3 调研 | 已定稿 |
| **D5** | 卡片收件箱 UI 方案 | **已选定方案 1（座舱 5 颗卫星 + 上方原版 `CockpitCardFrame` 悬浮卡同屏）**；**已锁定约束**：Jarvis 原版倒三角弧形核心与 5 颗卫星键造型保持当前 2.1.0 不变，仅在原核心右上角叠加轻量数字未读微标 | **已改（2026-12-22）**：座舱整个去掉，Jarvis 只有一个键，点一下直接进整屏对话（图标不变）；收件箱要有新的承载方式，做到 2c 时另定，不加回键旁的入口 |
| **D6** | 灰度开关与退出约定 | 拆分为两个开关：`jarvis_actions`（能力清单 + `do`/`navigate`）与 `card_inbox`（收件箱 + 规则主动卡 + MCP 推卡），每个开关开立对应退出 issue | 遵循仓库规范 |

---

## 2. 能力清单（App Capability Registry）与版本协商

### 2.1 单一来源注册表结构

新增单一来源模块 `body_engine/src/body_engine/ai/capabilities.py`（并配套导出只读 JSON Schema，供 iOS 端参考及 CI 校验脚本静态消费）。现有 `ai/cards.py::OPEN_PAGES` 与 `ai/params.py::PAGE_GROUPS` 在阶段 2a 迁移为由 `capabilities.py` 派生，不再手工维护两份名单。

#### Python 数据模型草案（`ai/capabilities.py`）

```python
from dataclasses import dataclass, field
from typing import Literal

SafetyTier = Literal["direct", "confirm", "navigate_only"]
CapKind = Literal["page", "action"]

@dataclass(frozen=True)
class Capability:
    id: str                             # 全局稳定 ID，如 "page.metric_detail" / "action.workout.start"
    kind: CapKind                       # "page"（导航目的地）| "action"（可执行客户端/混合动作）
    module: str                         # 领域模块：today/body/training/nutrition/grocery/records/sleep/circles/profile/notifications/sharing/ai_settings/sync/account/memory
    min_ios: str | None                 # 最低支持的 iOS 原生语义版本，如 "2.0.0" / "2.1.1" / "2.2.0"；None 表示仅服务端
    ios_route: str | None               # Swift 路由标识，如 "LevelRoute.metric" / "AppModel.Route.syncCenter" / "MeItem.ai"
    action_handler: str | None          # kind="action" 时对应 iOS JarvisActionExecutor 的处理键，如 "workout.start"
    tool: str | tuple[str, ...] | None  # 关联 dl_app.py 工具名（或元组）；None 表示纯导航目的地
    safety: SafetyTier                  # "direct" | "confirm" | "navigate_only"
    params_schema: dict                 # JSON Schema（object），描述允许的参数及类型约束
    fallback_page: str                  # 降级回退页（必为 OPEN_PAGES_BASE 之一，确保旧版可落点）
    label_zh: str                       # 中文短按钮文案（≤ 10 字）
    label_en: str                       # 英文短按钮文案（≤ 24 chars）
    rollout_flag: str | None = None     # 依赖灰度开关，如 "friends" / "water" / "card_inbox"
    legacy_page: str | None = None      # 兼容旧版 open.page 名称（如 "trends" / "record.training"）
    phase: str = "2a"                   # 落地阶段标注（"0" / "2a" / "2b" / "2c"）
```

#### 单条注册项 JSON 示例（示例）

```json
{
  "id": "action.workout.start",
  "kind": "action",
  "module": "training",
  "min_ios": "2.2.0",
  "ios_route": "RecordRoute.session",
  "action_handler": "workout.start",
  "tool": "start_workout_session",
  "safety": "direct",
  "params_schema": {
    "type": "object",
    "properties": {
      "date": { "type": ["string", "null"], "pattern": "^\\d{4}-\\d{2}-\\d{2}$" },
      "plan_day_id": { "type": ["integer", "null"] }
    },
    "additionalProperties": false
  },
  "fallback_page": "record.training",
  "label_zh": "开始今日训练",
  "label_en": "Start today's workout",
  "rollout_flag": null,
  "legacy_page": "record.training"
}
```

### 2.2 版本协商协议（旧版零破坏）

复用现有 `APIClient.swift` 已发送的请求头与服务端 `client/policy.py` 版本比较能力，不引入破坏性握手：

| 请求头 | 发送方 | 示例值 | 用途 |
|---|---|---|---|
| `X-App-Client` | iOS 2.0.0+（已有） | `ios-native` | 区分原生 iOS、冻结网页版与无头脚本 |
| `X-App-Version` | iOS 2.0.0+（已有） | `2.2.0` | 通过 `client_policy.meets(ver, build, cap.min_ios)` 过滤可用能力 |
| `X-App-Build` | iOS 2.0.0+（已有） | `142` | 同一版本号内的精确构建号判断 |
| `X-App-Capabilities` | iOS 2.2.0+（新增可选） | `v2;rev=8a3f1c2e` | 客户端内置清单协议版与摘要；服务端据此识别测试构建是否支持特定新 `do` 动作；缺省时回退到 `X-App-Version` |

#### 服务端自动裁剪规则（每轮对话 & 收件箱读取统一执行）

1. **计算协商集合 `negotiated_caps(conn, user_id, client, cap_header)`**：
   - 仅保留满足 `client_policy.meets(client.version, client.build, cap.min_ios)` 且（`cap.rollout_flag is None` 或 `flags.enabled(conn, user_id, cap.rollout_flag)`）的能力。
   - 若为冻结网页版（`client.platform == "web"`）或旧版 iOS `< 2.1.1`，只暴露 `min_ios <= "2.0.0"` 的 14 个基础页，**不暴露 `navigate_app` 工具、不发 `event: navigate`、不发 `kind="do"` 动作**。
2. **工具与 Prompt 动态生成**：
   - `navigate_app` 工具的 `target` 枚举值由协商集合中 `kind == "page"` 的 `id` 动态生成；
   - `show_card` 按钮中允许的 `do` 动作名由协商集合中 `kind == "action"` 的 `action_handler` 动态生成；
   - 系统提示附注（取代写死的 `PROMPT_PAGES_211`）由协商集合动态拼接，确保模型看不到旧版 app 不认识的目标，同时受 `ai/params.py` 字符预算测试约束。
3. **卡片按钮自动降级**：
   - 若卡片构造器（包括收件箱历史卡片）产出了 `kind="do"` 按钮，而当前请求客户端版本低于该能力的 `min_ios`，服务端在序列化响应前将其自动降级为 `{"kind": "open", "page": cap.fallback_page}`（若连 `fallback_page` 也不支持则移除该按钮）。
4. **启动元数据复用**：
   - `GET /v1/web/me` 响应增加轻量字段：
     ```json
     "jarvis_capabilities": { "rev": "8a3f1c2e", "protocol": 2 },
     "card_inbox": { "enabled": true, "unread": 2 }
     ```
   - 零额外启动请求，iOS 端在 `AppModel.refreshMe` 中一并更新未读角标。

### 2.3 完整模块覆盖矩阵（全部 iOS 现有模块）

「已有」= 当前 `dl_app.py` / `cards.py` 已实现；「新增」= 本方案按阶段补齐；「—」= 按安全级别或业务边界明确不提供。

| # | 模块 | 现有 / 新增读工具 | 现有 / 新增写工具 | `do` 动作 | `open` / `navigate` 目标（`ios_route`） | 安全级别 | 所属阶段 |
|---|---|---|---|---|---|---|---|
| 1 | **今天（首屏）** | `get_briefing` / `get_scores` / `get_reminders`（已有） | `dismiss_reminder`（已有） | `reminder.dismiss`（新增） | `page.today`（`AppTab.today`） | `direct` | 2a / 2b |
| 2 | **今日详情** | `get_daily_metrics` / `get_health_monitor` / `get_stress`（已有） | `set_home`（已有） | — | `page.today_detail`（`LevelRoute.day(anchor)`） | `direct` | 2a / 2b |
| 3 | **身体第三层指标页** | `list_metrics` / `get_hr_zones` / `get_vo2max` / `get_report` / `get_healthspan`（已有） | `log_metric_snapshot`（已有） | `metric.open`（新增，带 `metric`+`end`） | `page.metric_detail`（`LevelRoute.metric`）、`page.body_all`（`LevelRoute.all(.metrics)`）、`page.body_report`（`LevelRoute.all(.report)`）、`page.body_age`（`JarvisDetail.bodyAge`） | `direct` | 2a / 2b |
| 4 | **身体 · 睡眠模式** | `get_sleep` / `get_sleep_details` / `get_sleep_coach`（已有） | — | — | `page.body_sleep`（`LevelRoute.all(.sleep)`）、`page.sleep_night`（`LevelRoute.night` / `JarvisDetail.sleep`）、`page.sleep_coach`（`TodayDetail.sleepCoach`） | `direct` | 2a / 2b |
| 5 | **训练计划与开始训练** | `get_week_plan` / `get_training_day` / `get_training_context` / `get_muscle_load`（已有） | `propose_plan` / `save_plan` / `swap_exercise` / `reschedule_day` / `swap_days` / `replan_week` / `log_workout` / `update_workout` / `update_training_set`（已有）；**新增 `start_workout_session`**；`delete_workout` / `undo_day_changes`（已有，confirm） | `workout.start`（新增）、`workout.log_set`（新增） | `page.training_today`（`AppTab.record`+`.training`）、`page.training_session`（`RecordRoute.session`）、`page.training_week`（`RecordRoute.week`）、`page.training_muscles`（`RecordRoute.muscles`） | 记录/开始 `direct`；删/撤 `confirm` | 2a / 2b |
| 6 | **训练历史、动作库与设置** | `get_training_calendar` / `get_training_log` / `search_exercises` / `get_exercise` / `get_exercise_rules`（已有） | `add_custom_exercise` / `set_exercise_rule`（已有）；`delete_custom_exercise`（已有，confirm） | — | `page.training_history`（`RecordRoute.history`）、`page.exercise_library`（`RecordRoute.library`）、`page.training_settings`（`MeItem.trainingSettings`） | 读/增 `direct`；删 `confirm` | 2a / 2b |
| 7 | **饮食与快捷餐** | `get_nutrition` / `get_nutrition_goals` / `get_meal_templates` / `get_diet_profile` / `get_diet_constraints`（已有） | `log_food` / `update_food_entry` / `combine_food_entries` / `set_nutrition_goals` / `create/update/log_meal_template` / `update_diet_profile` / `set/end_diet_constraint`（已有）；`undo_meal_log` / `undo_sparky_entry`（已有，confirm） | `food.scan_photo`（新增，拉起拍照记餐） | `page.food`（`JarvisPageLink.FoodPage.diet`）、`page.food_templates`（`JarvisRouter.Sheet.templates`） | 记/改 `direct`；撤/删 `confirm` | 2a / 2b |
| 8 | **食谱、采购与商品** | `list_recipes` / `get_recipe` / `suggest_meals` / `get_shopping_list` / `get_shopping_context` / `find_products` / `lookup_barcode` / `get_price_history`（已有） | `create/update/log_recipe` / `generate_shopping_list` / `add_shopping_items` / `mark_bought` / `save_product` / `record_store_prices` / `set_pantry*`（已有）；`remove_*`（已有，confirm） | `grocery.scan_receipt`（新增，调用 `JarvisRouter.scanPrices()`） | `page.food_recipes`（`.recipes`）、`page.recipe_detail`（`.recipe(id)`）、`page.food_shopping`（`.shopping`） | 记/改 `direct`；删 `confirm` | 2a / 2b |
| 9 | **体重、饮水、补剂、化验、日记** | `get_weight` / `list_supplements` / `get_lab_results` / `get_lab_history` / `list_journal_items` / `get_journal` / `analyze_journal` / `list_events`（已有）；**新增 `get_water`** | `log_weight` / `log_water` / `add/update_supplement` / `add_lab_results` / `log_journal` / `add/update_event`（已有）；`delete_*`（已有，confirm） | `weight.open_log`（新增，弹 `TodaySheet.weight`） | `page.weight_trend`（`LevelRoute.metric("weight")`）、`page.supplements`（`JarvisDetail.supplements`）、`page.lab_detail`（`JarvisDetail.lab`）、`page.journal`（`AppModel.Route.journal`）、`page.events`（`MeItem.events`） | 记/改 `direct`；删 `confirm` | 2a / 2b |
| 10 | **入睡目标** | `get_sleep_goal`（已有） | `set_sleep_goal`（已有，补自动卡 `sleep_goal`） | `bedtime_goal.set`（新增，刷新本地显示并可选打开设置页） | `page.bedtime_goal`（`TodayDetail.bedtimeGoal` / `MeItem.bedtimeGoal`） | `direct` | 2a / 2b |
| 11 | **圈子（动态/评论/点赞/邀请/排行）** | `get_friends_overview`（已有，放宽至非托底/含权限检查）；**新增 `get_circle_feed` / `get_circle_leaderboard`** | **新增 `like_circle_post`、`comment_circle_post`、`create_circle_invite`**（全部 `confirm=True`） | `circle.open`（`direct`，跳指定圈子或 `post_id`）；`circle.like` / `circle.comment`（`confirm=True`） | `page.circles`（`AppModel.Route.circles(post)`）、`page.circle_invite`（`MeItem.invite`） | 读/打开 `direct`；点赞/评论/邀请 **`confirm`** | 2a / 2b |
| 12 | **个人资料与外观偏好** | `get_profile`（已有） | **新增 `update_profile_basics`**（仅限性别、出生年份、身高、单位、昵称等非安全字段） | — | `page.profile`（`JarvisDetail.profile`）、`page.appearance`（`MeItem.appearance`）、`page.language`（`MeItem.language`） | 基础资料 `direct`；外观/语言 `navigate_only` | 2a / 2b |
| 13 | **通知与消息中心** | **新增 `get_inbox_summary`**（只读消息摘要与未读数） | —（通知总开关/免打扰不经模型直接改，或仅读） | `inbox.open`（打开消息中心指定条目） | `page.inbox`（`AppModel.Route.inbox(item)`）、`page.notifications_settings`（`MeItem.notifications`）、`page.whats_new`（`AppModel.Route.whatsNew`） | 读/打开 `direct`；改通知设置 `navigate_only` | 2a / 2b / 2c |
| 14 | **共享授权（「谁能看我」）** | **新增 `get_sharing_summary`**（只读：回答「我的数据共享给了谁」） | —（AI 永远不改授权开关） | — | `page.sharing_audience`（`MeView.openAudience`）、`page.shared_with_me`（`MePage.shared`） | 读 `direct`；改授权 **`navigate_only`** | 2a / 2b |
| 15 | **AI 设置与 MCP 连接** | —（不向模型暴露密钥或连接配置写接口） | — | — | `page.ai_settings`（`MeItem.ai`） | **`navigate_only`** | 2b |
| 16 | **同步中心、补历史与 Hevy 导入** | **新增 `get_sync_status`**（复用 `sync/data_status` + 设备同步状态） | — | `sync.start`（新增，`direct`，触发前台 `HealthSyncService` 同步） | `page.sync_center`（`AppModel.Route.syncCenter`）、`page.data_status`（`JarvisDetail.dataStatus`）、`page.backfill`（`AppModel.Route.history`）、`page.hevy_import`（`MeItem.hevy`） | 查状态/同步 `direct`；Hevy 导入/补全历史 **`navigate_only`** | 2a / 2b |
| 17 | **账号（登出、登录方式、删除账号）** | — | — | — | `page.account`（`MePage.account`）、`page.sign_in_methods`（`MeItem.signIn`） | **`navigate_only`**（AI 永远不做） | 2b |
| 18 | **长期记忆** | `get_memory` / `get_memory_review` / `get_write_log`（已有） | `update_profile_card` / `add_observation` / `set_status_items`（已有，新增 `memory` 自动卡）；`apply_memory_changes` / `delete_observation` / `rollback_write`（已有，confirm） | — | `page.memory`（`MeItem.memory`） | 增/改单条 `direct`；批量改/删/回滚 `confirm` | 2a / 2b |

---

## 3. `do` 动作与 `navigate` SSE 事件协议

### 3.1 卡片 `do` 动作协议

在现有 `ai/cards.py` 卡片 JSON（`{"v": 1, "type": ..., "actions": [...]}`）中向后兼容地扩展第三种按钮类型 `kind: "do"`（旧版 `open` 与 `send` 完全不变）：

```json
{
  "kind": "do",
  "action": "workout.start",
  "params": {
    "date": "2026-04-12",
    "plan_day_id": 108
  },
  "confirm": false,
  "confirm_text_zh": null,
  "confirm_text_en": null,
  "label_zh": "开始今日训练",
  "label_en": "Start today's workout",
  "fallback_page": "record.training"
}
```

#### 第一批内置 `do` 动作清单

| `action` | 参数 `params` | `confirm` | 客户端执行行为 | 降级 `fallback_page` |
|---|---|---|---|---|
| `workout.start` | `{date?, plan_day_id?}` | `false` | 切换到 `记录 → 训练`，打开 `RecordRoute.session` 并启动当日会话计时器 | `record.training` |
| `sync.start` | `{reason?}` | `false` | 调用 `HealthSyncService.shared.syncNowOutcome()`，按真实结果提示（完成 / 传了一部分 / 没开启 / 没权限 / 断网 …），完成后刷新 `session.sync.refresh(.changes)` | `data_status` |
| `circle.open` | `{circle_id?, post_id?}` | `false` | 路由到 `AppModel.Route.circles(post: post_id)` 并定位对应圈子/动态 | `circles` |
| `circle.like` | `{post_id}` | **`true`** | 先读动态，确认框写明是谁、哪天、哪一条；同意后 `PUT …/like`。已赞过不动（不会取消）；服务器回 `mine: true` 才算成功 | `circles` |
| `circle.comment` | `{post_id, text}` | **`true`** | 同上，确认框再给评论全文（和服务器存的一样）；自己已有同样的评论就不发；一次确认一个 `client_id` | `circles` |
| `metric.open` | `{metric, end?, days?}` | `false` | 切至 `身体` tab 并直接 push `LevelRoute.metric(metric)`（携带截止日期） | `trends` |
| `bedtime_goal.set` | `{target_bedtime, target_wake?}` | `false` | 本机先改、经离线队列 `PUT` 目标；卡片没写的起床时间和调整步长保持用户原来的 | `today` |
| `reminder.dismiss` | `{reminder_id}` | `false` | 调用关闭提醒 API 并同步更新今日详情列表 | `today` |
| `food.scan_photo` | `{}` | `false` | 调用 `JarvisRouter.scanMeal()`：相机盖在对话上，拍完在同一段对话里记 | `food` |
| `grocery.scan_receipt` | `{}` | `false` | 调用 `JarvisRouter.scanPrices()` 打开一键小票 | `food.shopping` |

> **规则**：模型永远不能手写任意 URL、Shell 指令或任意 HTTP 路径；`action` 必须命中 `capabilities.py` 中 `kind="action"` 的已注册项，且 `params` 由服务端按 `params_schema` 严格校验后才下发。

### 3.2 服务端 SSE 新增事件：`event: navigate`

当用户在对话中表达明确跳转意图（如「带我去同步中心」「打开 HRV 30 天趋势」「我要删账号」），模型无需回复「请你去我 → 账号里点」，而是调用新增页内导航工具 `navigate_app(target, params)`：

```python
# Tool registered ONLY for in-app chat when negotiated_caps contains >= 1 navigate target
NAVIGATE_TOOL = Tool(
    name="navigate_app",
    description="直接引导 app 跳转到指定页面（仅当用户明确要求打开某页，或某操作需用户在设置页亲自完成时调用；每轮最多调用 1 次）。",
    input_schema=schema({
        "target": {"type": "string", "enum": dynamic_page_ids},
        "params": nullable("object", "可选页面参数，如 metric / date / post_id"),
    }),
    scope="",
    group="ui",
)
```

服务端校验 `target` 在协商能力集内、参数合法后：
1. 在 `ai_tool_calls` 落库审计记录（`tool="navigate_app"`）；
2. 向 SSE 流发射编号事件 `event: navigate`（经 `ai/runs.py` 编号，与 `text` / `card` / `confirm` 同级）：

```text
id: 14
event: navigate
data: {"target":"page.metric_detail","params":{"metric":"hrv","days":30},"label_zh":"打开 HRV 趋势","label_en":"Open HRV trend","auto":true,"fallback_page":"trends","call_id":981}
```

3. 返回给模型一句短结果（如「已向 app 发送打开 HRV 趋势页指令」），避免模型重复说教。

#### 防误跳与输入保护策略（iOS 端硬约束）

| 场景 | 行为策略 |
|---|---|
| **用户正在输入 / 语音录制中**（`composerFocused \|\| !chat.draft.isEmpty \|\| recording`） | **禁止自动跳走**；把 `navigate` 渲染为一条可点胶囊条（`已准备好前往 HRV 趋势 · [立即打开]`） |
| **存在待确认卡（`confirm`）** | 禁止自动跳走；等待用户确认完成后再展示跳转按钮 |
| **完整对话页流式阅读中** | 等到本轮 `done` 事件后，弹出 **2.5 秒可取消的顶部过渡条**（`正在前往同步中心 · [留在这里]`），用户点击「留在这里」或滚动消息列表立即取消自动跳转，只保留内联按钮 |
| **断线重连 / 历史对话重播（`resync` / `conversation_view`）** | 强制把 `auto` 视为 `false`，**绝不**在重开旧对话时突然跳页，仅渲染为普通可点按钮 |
| **单轮频次上限** | 服务端硬上限 `MAX_NAVIGATES_PER_TURN = 1`，防止模型单轮连续发多个跳转事件 |

### 3.3 iOS 端 `JarvisActionExecutor` 执行模型与降级策略

```swift
@MainActor
final class JarvisActionExecutor {
  enum Outcome: Equatable {
    case succeeded(toast: String?)
    case cancelled
    case notRun(message: String)              // nothing was carried out (a page may have been opened instead)
    case unsupported(fallbackOpened: Bool)
    case failed(message: String)
  }

  /// `replayed`: the card is from an earlier conversation.
  func run(_ action: JarvisDoAction, card: JSONValue?, replayed: Bool) async -> Outcome
  func leave()                                // the conversation is gone: what was not answered with a yes is off
  func navigate(_ event: JarvisNavigateEvent, allowAuto: Bool) -> Outcome
}
```

#### 执行生命周期

1. **校验与分发**：按 `action.action` 查找强类型处理器枚举 `JarvisActionKind`；校验必填参数。
2. **二次确认拦截**：若 `action.confirm == true`，先弹出原生确认 Alert（展示操作摘要与影响对象），用户取消则返回 `.cancelled` 且不发起任何写请求。点赞和评论不管卡片带没带 `confirm` 都要确认，且确认前先读到目标动态，读不到就不执行。
   - **一次一个**：需要确认的动作从点下到回答（包括确认前的查询）独占名额，期间别的动作不执行，问题不会互相顶掉。
   - **离开即作废**：关掉对话、换对话、打开盖在上面的页面，都算「不」；还在查询、没弹出来的问题也不会晚些时候再弹。
   - **重播的卡片**：重新打开的历史对话里，点赞 / 评论不执行，只打开动态；改自己数据的先确认；开始训练不计时。
3. **执行与状态刷新**：
   - 调用目标 Store（`TrainingStore` / `HealthSyncService` / `CirclesStore` / `GoalStore`）或路由（`JarvisRouter` / `AppModel.route` / `LevelRoute`）。
   - 成功后触发轻触觉反馈（`JarvisHaptics`）并广播 `JarvisRouter.wroteNotification` 刷新页面数据。
4. **回执上报**：
   - 来自卡片收件箱的动作，异步回传 `POST /v1/users/me/cards/inbox/{id}/act`，标记卡片状态为 `acted` 并记录执行结果；
   - 来自对话卡片的动作，用一条短提示说真实结果；同一个动作还在跑时再点不生效。
5. **未知动作降级（零静默丢弃）**：
   - 若遇到本地尚未实现的 `action`（例如服务端灰度先于本地构建）：
     1. 通过 `os.Logger(subsystem: "org.watch2whoop.native", category: "JarvisActions")` 记录结构化 debug/warning 日志（不含个人健康数值）；
     2. 若提供合法 `fallback_page`，自动回退到 `router.open(page: fallback_page)` 并给用户轻提示（如「已为你打开对应页面」）；
     3. 否则提示「请升级 Watch2Whoop 以使用此快捷操作」。

---

## 4. 安全与权限三档模型

所有 AI 工具（`dl_app.py`）与 app 能力（`capabilities.py`）统一受三档安全模型约束，与现有 `confirm=True` / `ALWAYS_CONFIRM` 及 `assistant/.claude/settings.json` 合并为**同一真相源**。

| 档位 | 定义 | 允许范围 | 交互与强制约束 |
|---|---|---|---|
| **`direct`** | 直接执行 | 个人数据记录（饮食/训练/体重/饮水/补剂/化验/日记/事件）、个人目标与计划（入睡目标、营养目标、训练调整、提醒关闭、基础个人资料）、客户端安全动作（开始训练、开始同步、页面跳转、打开指标/动态） | 服务端直接执行并落审计日志；写入后尽量自动附带结果卡（含撤销入口） |
| **`confirm`** | 必须显式确认 | ① 全部删除、撤销、回滚与批量记忆修改（现有 14 个 `ALWAYS_CONFIRM` 工具，零放宽）；② 全部**对他人可见 / 社交副作用**操作（圈子点赞、评论、发出/撤回邀请、发布动态） | 页内对话：中断执行并发出 `event: confirm`，用户点「批准」后才执行；卡片收件箱：按钮强制 `"confirm": true`，弹出原生确认框；MCP：`read_only_hint=False` + 明确要求客户端弹窗确认 |
| **`navigate_only`** | AI 永远不做，只带用户去页面 | 账号登出、删除账号、登录方式管理、共享授权开关（「谁能看我」/家庭共享）、AI 提供商设置与 API Key / MCP Token 管理、Hevy 导入与数据导出、通知总开关与隐私同意书 | **服务端根本不注册对应写工具**（架构级隔离，而非仅靠 Prompt 约束）；模型只能调用 `navigate_app` 带用户前往该设置页由本人操作 |

### 纵深防御红线

- **只读登录保护**：`token_scopes` 不含 `write` 时，所有 `writes=True` 工具、修改状态的 `do` 动作以及 MCP `push_card_to_app` 一律返回 `403`。
- **本人隔离**：`{user}` 路径参数一律经 `deps.require_self` 校验；家庭共享（`shares`）永远不授予对他人执行 `do` 动作或向他人收件箱推卡的权限。
- **审计统一**：页内对话写操作、收件箱 `act` 回执、MCP 推卡统一写入 `assistant_audit`（记录 `channel = in_app | inbox_action | mcp:<client>`、`tool`、`status`、`created_at`）。

---

## 5. 卡片收件箱（Card Inbox）数据模型与接口

### 5.1 数据库迁移草案（`1230_jarvis_card_inbox.sql`）

核对当前 `body_engine/src/body_engine/migrations/` 最大编号为 `1220_muse_plan_mcp.sql`（且 `1110_inbox.sql` 已用表名 `inbox_item_state` 服务于「我 → 消息」）。为避免冲突与语义混淆，卡片收件箱独立建表，规划为 **`1230_jarvis_card_inbox.sql`**（不授予 `grafana_ro`）：

```sql
-- 1230_jarvis_card_inbox.sql
-- Jarvis Card Inbox: proactive & MCP-pushed interactive cards decoupled from chat turns.
-- Distinct from inbox_item_state (1110_inbox.sql, Me -> Messages). Not granted to grafana_ro.

CREATE TABLE jarvis_card_inbox (
  id            BIGSERIAL PRIMARY KEY,
  user_id       INT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source        TEXT NOT NULL CHECK (source IN ('rule', 'sync', 'mcp', 'briefing')),
  source_ref    TEXT NOT NULL DEFAULT '' CHECK (length(source_ref) <= 80),
  dedupe_key    TEXT NOT NULL CHECK (length(dedupe_key) BETWEEN 1 AND 120),
  card          JSONB NOT NULL,
  priority      SMALLINT NOT NULL DEFAULT 50 CHECK (priority BETWEEN 0 AND 100),
  status        TEXT NOT NULL DEFAULT 'unread'
                CHECK (status IN ('unread', 'seen', 'acted', 'dismissed', 'expired')),
  acted_action  TEXT CHECK (acted_action IS NULL OR length(acted_action) <= 64),
  expires_at    TIMESTAMPTZ NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  seen_at       TIMESTAMPTZ,
  acted_at      TIMESTAMPTZ,
  dismissed_at  TIMESTAMPTZ,
  UNIQUE (user_id, dedupe_key)
);

CREATE INDEX idx_jarvis_card_inbox_active
  ON jarvis_card_inbox (user_id, status, priority DESC, created_at DESC)
  WHERE status IN ('unread', 'seen');

CREATE INDEX idx_jarvis_card_inbox_expires
  ON jarvis_card_inbox (expires_at)
  WHERE status IN ('unread', 'seen');

CREATE TABLE jarvis_card_inbox_settings (
  user_id       INT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  enabled       BOOLEAN NOT NULL DEFAULT TRUE,
  daily_limit   SMALLINT NOT NULL DEFAULT 3 CHECK (daily_limit BETWEEN 0 AND 10),
  allow_mcp     BOOLEAN NOT NULL DEFAULT TRUE,
  push_enabled  BOOLEAN NOT NULL DEFAULT FALSE,
  quiet_enabled BOOLEAN NOT NULL DEFAULT TRUE,
  quiet_start   TIME NOT NULL DEFAULT TIME '23:00',
  quiet_end     TIME NOT NULL DEFAULT TIME '07:00',
  muted_sources TEXT[] NOT NULL DEFAULT '{}',
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE jarvis_card_inbox IS
  'Proactive and external-AI (MCP) interactive cards waiting for user action in the app (ai/card_inbox.py)';
COMMENT ON TABLE jarvis_card_inbox_settings IS
  'Per-user controls for Jarvis Card Inbox: master toggle, daily cap (default 3), MCP toggle, quiet hours';
```

### 5.2 REST 接口规范（本人鉴权，挂载 `card_inbox` 开关）

全部端点通过 `deps.require_self` 鉴权，自动根据请求头 `X-App-Client` / `X-App-Version` 对返回卡片中的 `do`/`open` 按钮做能力裁剪，并按 `X-Body-Lang` 返回对应双语文案。

| 方法与路径 | 说明 | 请求体 / 查询参数 | 响应摘要 |
|---|---|---|---|
| `GET /v1/users/{user}/cards/inbox` | 拉取当前有效卡片与设置 | `?status=active\|all&limit=20`（默认 `active` = `unread`+`seen` 且未过期） | `{enabled, unread_count, daily_used, daily_limit, items: [InboxCard], settings}` |
| `POST /v1/users/{user}/cards/inbox/{id}/seen` | 标记单张已浏览（或支持 `/seen-all`） | `{}` | `{id, status: "seen", unread_count}` |
| `POST /v1/users/{user}/cards/inbox/{id}/dismiss` | 忽略/滑走卡片（幂等） | `{reason?: "swipe"\|"button"}` | `{id, status: "dismissed", unread_count}` |
| `POST /v1/users/{user}/cards/inbox/{id}/act` | 回报卡片动作执行结果 | `{action: "workout.start", outcome: "succeeded"\|"cancelled"\|"failed"}` | `{id, status: "acted"\|"seen", unread_count}` |
| `PATCH /v1/users/{user}/cards/inbox/settings` | 更新收件箱开关、每日上限与免打扰 | `{enabled?, daily_limit?, allow_mcp?, push_enabled?, quiet_enabled?, quiet_start?, quiet_end?, muted_sources?}` | 更新后的 `settings` 对象 |

#### `GET /v1/users/me/cards/inbox` 响应示例（示例）

```json
{
  "enabled": true,
  "unread_count": 2,
  "daily_used": 1,
  "daily_limit": 3,
  "settings": {
    "enabled": true,
    "daily_limit": 3,
    "allow_mcp": true,
    "push_enabled": false,
    "quiet_enabled": true,
    "quiet_start": "23:00",
    "quiet_end": "07:00",
    "muted_sources": []
  },
  "items": [
    {
      "id": 401,
      "source": "sync",
      "source_ref": "sync:morning",
      "source_label_zh": "规则 · 同步完成",
      "source_label_en": "Rule · Sync complete",
      "priority": 80,
      "status": "unread",
      "created_at": "2026-04-12T07:18:00+10:00",
      "expires_at": "2026-04-12T23:59:59+10:00",
      "card": {
        "v": 1,
        "type": "recovery",
        "date": "2026-04-12",
        "headline_zh": "昨晚睡了 7h 42m · 恢复 78%（示例）",
        "headline_en": "Slept 7h 42m · Recovery 78% (example)",
        "actions": [
          {
            "kind": "do",
            "action": "workout.start",
            "params": { "date": "2026-04-12" },
            "confirm": false,
            "label_zh": "开始今日训练",
            "label_en": "Start today's workout",
            "fallback_page": "record.training"
          },
          { "kind": "open", "page": "sleep" }
        ]
      }
    }
  ]
}
```

### 5.3 可选 APNs 推送联动约束

- 复用现有 `notify/core.py`，在 `notify/params.py` 的 `CATEGORIES` 中新增类别：
  ```python
  "jarvis_inbox": {"zh": "Jarvis 主动卡片", "en": "Jarvis proactive cards", "default": False, "flag": "card_inbox"}
  ```
- **默认静默（仅 app 内角标/收件箱）**：`push_enabled` 默认为 `false`，只有用户显式开启推送时才通过 APNs 下发。
- **隐私与合并硬约束**：
  1. APNs 弹窗正文**严禁**出现具体生理指标值（如 HRV、心率、体重、化验值），只发中性提示（例：`今日恢复与训练卡已就绪` / `Today's recovery & training card is ready`）；
  2. 使用 `apns-collapse-id = "jarvis_inbox"` 合并同窗口多张卡片，且严格遵守 `quiet_start`–`quiet_end` 免打扰时段与 `MAX_PUSHES_PER_WINDOW`。

---

## 6. 主动推卡（第一批纯规则，零 LLM 成本）

### 6.1 核心原则

- **零 LLM 调用**：第一批主动卡片 100% 由确定性规则 + 现有 `ai/cards.py::build` 生成，**不调用任何大模型，不消耗用户 API 预算，也不消耗托底 AI 人民币额度**。
- **宁缺毋滥**：默认每天最多 **3 张**（`source IN ('rule', 'sync')`），用户可调范围为 `0–10`，且可在设置页一键关闭总开关。

### 6.2 第一批三类触发器

| 触发器 | 挂接点（现有服务端代码） | `source` | `dedupe_key`（用户本地日期） | 卡片类型与默认动作 | 优先级 | 过期策略 |
|---|---|---|---|---|---|---|
| **1. 今日首次同步完成** | `nativesync/appscores.py`（`PUT /scores/app`）或 `rawdata/api.py`（`POST /v1/ingest/healthkit`）当日首次产出有效恢复+睡眠分 | `sync` | `sync:morning:{YYYY-MM-DD}` | `recovery` / `sleep` 摘要卡；若当日有训练计划且非红区恢复，附 `do: workout.start` + `open: sleep` | 80 | 当日 23:59 本地时间 |
| **2. 训练结束入库** | `nativesync` / `rawdata/engine.py` / `training/session_log.py` 新训练记录落库（时长 ≥ 10 min） | `sync` | `sync:workout:{workout_id}`（同日第 2 场合并到 `sync:workout:{YYYY-MM-DD}`） | `training` 总结卡（负荷变化、组数/时长）；附 `send`（「记录练后餐」）+ `open: training_history` | 75 | 创建后 12 小时 |
| **3. 规则提醒到期** | `rules/engine.py::store()` 插入或更新未关闭的 `warn`/`high` 级提醒（如 `readiness`、`hydration`、`sleep_goal`、`pre_workout_fuel`） | `rule` | `rule:{rule_key}:{YYYY-MM-DD}` | 对应模块卡片（如 `water` / `sleep` / `recovery` / `meal`）；附 `do: reminder.dismiss` + 模块页跳转 | 60–70 | 当日 23:59 或提醒被关闭时立即标记 `expired` |

### 6.3 去重、合并与配额算法（`ai/inbox_rules.py`）

```text
emit_proactive_card(conn, user_id, source, source_ref, dedupe_key, card_spec, priority, expires_at):
  1. 检查开关：flags.enabled(card_inbox) 且 settings.enabled == True 且 source not in muted_sources；否则直接返回。
  2. 检查已存在记录（按 user_id + dedupe_key）：
     - 若存在且 status in ('dismissed', 'acted')：尊重用户已处理态，绝不复活，直接返回。
     - 若存在且 status in ('unread', 'seen')：原地更新 card JSON 与 updated_at（不消耗当日配额）。
  3. 检查当日配额（统计 user 本地今天 created_at 的 source in ('rule','sync') 条数，含已忽略）：
     - 若 count < settings.daily_limit：插入新行（status='unread'）。
     - 若 count >= settings.daily_limit：
       - 若新卡 priority >= 80 且存在一条 status='unread' 且 priority < 70 的旧卡：将其置为 'expired' 后插入新卡（总可见数仍 ≤ daily_limit）；
       - 否则静默跳过，写 debug 日志。
  4. 同批规则触发合并：rules/engine.py 单次评估产出多条提醒时，按 priority 降序仅取最高优先级 1 张进入收件箱，其余留在今日详情提醒列表。
```

### 6.4 阶段 3 调模型「晨报（Briefing）」前置条件

需要调用大模型生成的个性化「晨报」明确**不在阶段 2c 上线**，进入阶段 3 前必须同时满足两项硬前提：
1. **同意书核对**：确认后台定时调用 AI 处理用户健康数据属于当前数据/AI 同意书明确授权范围（必要时新增独立「主动 AI 晨报」勾选开关）；
2. **独立费用护栏**：仅对主动开启的用户生效，支持配置每日/每月独立 token 上限，默认不静默扣除托底 AI 公共额度。

---

## 7. 外部订阅 AI（MCP）通道：「推到 app」工具

使用自有订阅（Claude / Codex / Antigravity / Muse 等）连接远程 `/mcp` 的用户，以往在外部客户端里只能收到纯文字回答，app 内看不到任何卡片。本方案在 MCP 通道新增 `push_card_to_app` 工具，打通外部 AI 到 iPhone app 卡片收件箱的闭环。

### 7.1 工具定义（仅 MCP 通道暴露，不注入页内对话）

- 注册位置：`body_engine/src/body_engine/ai/mcp_cards.py`（通过 `mcp_server.py` 的 `caller_tools` 注入，类似 `McpWebTools`，仅在 `card_inbox` 开关开启且 MCP token 含 `write` 权限时可见）。
- 工具参数 Schema：

```json
{
  "name": "push_card_to_app",
  "description": "向用户的 Watch2Whoop iOS app 卡片收件箱推送一张互动卡片。数据由服务端按用户真实数据构建，无需手填数字；可附带简短中文结论与推荐动作。",
  "input_schema": {
    "type": "object",
    "properties": {
      "type": { "type": "string", "enum": ["recovery", "training", "meal", "goals", "shopping", "sleep", "trend", "weight", "supplements", "water", "journal", "report", "product"] },
      "date": { "type": ["string", "null"], "description": "YYYY-MM-DD，null=今天" },
      "metric": { "type": ["string", "null"] },
      "days": { "type": ["integer", "null"], "minimum": 7, "maximum": 90 },
      "id": { "type": ["integer", "null"], "description": "食谱或商品 ID" },
      "title_zh": { "type": ["string", "null"], "maxLength": 32 },
      "note_zh": { "type": ["string", "null"], "maxLength": 80 },
      "action": { "type": ["string", "null"], "description": "可选单个推荐 do 动作或 open 页面 ID（受能力清单与安全三档校验）" },
      "ttl_hours": { "type": ["integer", "null"], "minimum": 1, "maximum": 72, "default": 24 }
    },
    "required": ["type"],
    "additionalProperties": false
  }
}
```

### 7.2 校验、安全与防刷护栏

1. **服务端构建数据，杜绝模型编造**：内部复用 `ai/cards.py::build()` 从数据库查询用户自己的真实数据生成卡片主体；`title_zh` / `note_zh` 仅作为附加摘要，严格长度截断、纯文本转义，并在卡片顶部显著标注来源（例如 `✦ Claude MCP`）。
2. **不绕过安全三档**：若参数附带 `action`，服务端查询 `capabilities.py`——`navigate_only` 只能转成 `open`，`confirm` 动作强制置 `confirm: true`，拒绝任何未注册动作或外部 URL。
3. **独立配额与防刷**：
   - 受 `jarvis_card_inbox_settings.allow_mcp` 开关控制（用户关闭时工具返回明确提示「用户已关闭外部 AI 推卡」）；
   - 独立于规则每日 3 张上限：`source='mcp'` 每人每天最多 **10 张**，每 10 分钟最多 **3 张**；
   - `dedupe_key = "mcp:{type}:{date or today}:{id or metric or ''}"`，同一轮 MCP 多步对话中重复推送同卡只原地更新，不刷屏。
4. **iOS 端 MCP 用户体验升级**：
   - 当 `ai.mode == .mcp`（或 `.butler`）且卡片收件箱有未读卡时，点击底部 Jarvis 键不再只弹「去你自己的 app 问」的死胡同 toast，而是直接打开卡片收件箱（或双态座舱的收件箱页）查看并操作外部 AI 推来的卡片。

### 7.3 阶段 3 调研方向：MCP 客户端内嵌 UI

阶段 2c 解决「外部 AI 做完事 → Watch2Whoop app 收到互动卡」。对于「在 Claude / ChatGPT / Codex 自己的界面里直接渲染可视化卡片」，各客户端对 MCP UI 扩展（如 MCP Apps / UI Resources）的支持仍处于演进期，将在阶段 3 专项调研并复用 `cards.py` 同一份卡片 JSON Schema 输出适配视图。

---

## 8. CI 守门机制与阶段 2a–2d 拆分

### 8.1 CI 静态校验脚本（防止未来缺口复发）

新增静态校验脚本 `tools/check_jarvis_capabilities.py`，接入 `.github/workflows/ci.yml`（同时在 `body_engine` pytest 与 `iOS native` job 前运行），与现有 `ReachabilityTests.swift` 和 `apps/ios/scripts/check_sources.py` 形成互补：

| 检查项 | 校验逻辑 | 失败条件 |
|---|---|---|
| **C1. Swift 路由全覆盖** | 扫描 `apps/ios/Watch2Whoop/`（按 `ReachabilityTests.release` 逻辑去除 `#if DEBUG` 与注释），提取 `AppTab`、`AppModel.Route`、`LevelRoute`、`RecordRoute`、`TodaySheet`、`TodayDetail`、`TrendsSheet`、`JarvisDetail`、`MePage`、`MeItem` 全部枚举值 | 任何路由 case 既未登记在 `capabilities.py`，也未登记在 `AI_EXEMPT_ROUTES`（需附非空理由，如纯展示版本号 `MeItem.version`） |
| **C2. 工具与安全档一致性** | 导入 `dl_app.APP` 与 `capabilities.CAPABILITIES` 交叉核对 | 能力引用的 `tool` 不存在；`safety == "confirm"` 但工具未标 `confirm=True`；`safety == "navigate_only"` 却绑定了 `writes=True` 工具 |
| **C3. 动作双端对齐** | 扫描 Swift `JarvisActionKind` 枚举与 `capabilities.py` 中所有 `kind="action"` 项 | 任一端多出或漏掉动作处理器键 |
| **C4. 双语与降级完整性** | 检查每条能力的 `label_zh`、`label_en`、`min_ios`、`fallback_page` | 缺失中/英文文案、`label_en` 含中文、`fallback_page` 不在基础页集合内、版本号非法 |
| **C5. 测试覆盖守门** | 检查每个 `kind="action"` 和新注册工具在 `body_engine/tests/test_capabilities.py` 或对应单测中被引用 | 新增能力缺少对应测试断言 |

### 8.2 阶段 2a–2d PR 拆分、依赖与验收标准

```mermaid
flowchart LR
  P1["阶段 1: 架构协议与 UI 定稿\n(本 PR · docs/jarvis-actions-design)"]
  P2A["阶段 2a: 服务端\n能力清单 + 版本协商 + navigate/do + 缺口工具"]
  P2B["阶段 2b: iOS 原生\nJarvisActionExecutor + 全路由"]
  P2C["阶段 2c: 卡片收件箱\n1230 迁移 + 规则主动卡 + MCP 推卡 + 选定 UI"]
  P2D["阶段 2d: CI 守门\ncheck_jarvis_capabilities.py + 红绿验证"]
  P3["阶段 3: 演进项\n晨报(同意书) / MCP Apps / App Intents"]

  P1 --> P2A
  P1 --> P2B
  P2A --> P2C
  P2B --> P2C
  P2A --> P2D
  P2B --> P2D
  P2C --> P3
  P2D --> P3
```

| 阶段 | PR 拆分与核心交付 | 依赖 | 灰度开关 | 验收标准 |
|---|---|---|---|---|
| **2a（服务端）** | 1. `ai/capabilities.py` 单一清单 + 版本协商（`X-App-Client`/`X-App-Version`/`X-App-Capabilities`）<br>2. `navigate_app` 工具 + `event: navigate` SSE + `do` 卡片按钮校验与旧版降级<br>3. 补齐缺口工具：`start_workout_session`、`get_water`、`get_circle_feed`、`get_circle_leaderboard`、`like/comment_circle_post`（confirm）、`create_circle_invite`（confirm）、`update_profile_basics`、`get_inbox_summary`、`get_sharing_summary`、`get_sync_status` + `memory`/`sleep_goal` 自动卡 | 阶段 1 定稿 | `jarvis_actions` | `uv run pytest` 全绿；旧版客户端（2.0.0 / 2.1.0 / 2.1.1）快照回归零破坏；三档权限与负向鉴权单测（`test_auth_boundary.py`、`test_butler.py`）全绿 |
| **2b（iOS 原生）** | 1. `JarvisActionExecutor.swift`（`do` 执行、`confirm` 弹窗、降级日志与回执）<br>2. SSE `event: navigate` 解析与防误跳保护<br>3. 补全路由直达（`LevelRoute.day`/`metric`/`all`/`night`、`RecordRoute.*`、`MeItem.*`）<br>4. ~~座舱升级为完整卡显示~~（座舱已去掉，见 D5） | 阶段 1 协议冻结后**可与 2a 并行** | `jarvis_actions` | `iOS native` CI 全绿；`ReachabilityTests` & `check_sources.py` 全绿；模拟器中英文真机/截图验证所有新动作与跳转 |
| **2c（卡片收件箱 + 主动卡 + MCP）** | 1. 迁移 `1230_jarvis_card_inbox.sql` + `ai/card_inbox.py` + 5 个 REST 接口<br>2. `ai/inbox_rules.py`（今日首次同步、训练结束、规则提醒 3 类纯规则触发器 + 去重合并 + 上限 3 张）<br>3. MCP 工具 `push_card_to_app` + 防刷限流<br>4. 按评审选定 UI 方案实现 iOS 收件箱界面 + 设置项 + 可选静默 APNs 联动 | 2a + 2b | `card_inbox` | 每日 3 张上限、关闭开关、静默去重、MCP 限流均有冻结时钟单测；不消耗任何 LLM 费用；MCP 用户点击 Jarvis 键可查看收件箱卡片 |
| **2d（CI 守门）** | 1. `tools/check_jarvis_capabilities.py` 接入 `.github/workflows/ci.yml`<br>2. 补齐 `AI_EXEMPT_ROUTES` 清单与双端对齐校验 | 2a + 2b | 无 | 故意新增未登记 Swift 路由或删除一项清单时 CI 必红；恢复后全绿 |

---

## 9. 卡片收件箱 3 版 UI 视觉方案对比（严格对齐 2.1.0 原有座舱风格）

> **已作废（2026-12-22）**：座舱去掉了（D5），下面 3 版都不做，留作记录。

> **视觉对齐约束（2026-12-02 已按真实 2.1.0 代码重绘）**：
> - **Jarvis 核心 100% 保持现状不变**：严格沿用 `CockpitView.drawCore`（`#08090B` 深底、冰蓝 `#8FDCFF` 24 刻度圈 + 3 段弧 + 白色倒三角 + 冰蓝呼吸内三角），绝不更换图标或配色；有未读主动卡时仅在右上角叠加轻量数字微标。
> - **座舱与卡片 100% 沿用现有 HUD 体系**：卫星菜单沿用 `CockpitOrbit` 5 颗圆形亮边卫星键（`记一餐 / 记训练 / 说话 / 拍照 / 提问` + 外圈刻度环），悬浮卡片沿用 `CockpitCardFrame`（`#0B0E12` 底、冰蓝 30% 1pt 细框、左上角 44pt 冰蓝顶边光条、`CockpitTriangle` 倒三角角标、冰蓝描边胶囊主按钮），原生抽屉沿用 `SheetContainer` + `JarvisCardView`。
> - 所有展示数值均为虚构示例数据，且遵守 `CONTRIBUTING.md`「首屏无假底、每个页面两步可达、不破坏今天页结构」规则。

### 深色模式总览（Dark Mode）

![卡片收件箱 3 版 UI 方案对比（深色模式 · 2.1.0 对齐版 · 示例数据）](images/jarvis-inbox/options-dark.png)

### 浅色模式总览（Light Mode）

![卡片收件箱 3 版 UI 方案对比（浅色模式 · 2.1.0 对齐版 · 示例数据）](images/jarvis-inbox/options-light.png)

### 三版对齐方案核心差异与取舍

| 维度 | 方案 1（推荐）：卫星 + 上方悬浮卡同屏 | 方案 2：竖线托举完整卡，切回卫星 | 方案 3：原生胶囊 + 聊天卡抽屉（座舱不动） |
|---|---|---|---|
| **今天页首屏侵入度** | **0 侵入**：今天页保持 100% 原样，仅原版 Jarvis 核心右上角显示轻量数字微标（全 tab 可见） | **0 侵入**：同方案 1，仅原版 Jarvis 核心右上角显示轻量数字微标（全 tab 可见） | **极低**：顶栏下方增加 1 枚与同步胶囊同款的原生轻胶囊（`2 张新卡片 ›`）；Jarvis 核心完全不动 |
| **与 2.1.0 现有组件复用** | **100% 复用** `CockpitOrbit`（5 颗卫星键不动）+ `CockpitCardFrame`（上方浮出可左右滑的未读卡） | **100% 复用** `CockpitCardFrame` 与 `CockpitView` 冰蓝竖线托举动效（先看完整大卡，点「快捷卫星 ›」回 5 颗卫星） | **100% 复用** `TodaySyncCapsule` 胶囊语言 + `SheetContainer` + `JarvisCardView` 原生聊天卡片 |
| **操作效率与空间** | 轻点一次同时能看卡片又能直接点 5 颗卫星（高频动作零切换）；标准屏从容，SE 需压缩卡片高度 | 单张卡片空间最大（可展示完整指标行 + 恢复小环 + MCP 下一张预览），SE 也宽敞；长按核心仍直接语音 | 一次可纵向浏览全部未读卡；座舱维持纯粹「语音 + 卫星指令」心智，互不干扰 |
| **跨 Tab 可达性** | **全 App 一致**（任意 tab 轻点 Jarvis 核心即见未读卡） | **全 App 一致**（任意 tab 轻点 Jarvis 核心即见未读卡） | 胶囊仅在今天页出现 |

> **推荐意见**：优先推荐 **方案 1**（原版 5 颗卫星 + 上方 `CockpitCardFrame` 悬浮卡同屏，一点击达且不挡任何原有卫星指令）或 **方案 2**（原版竖线托举大卡，信息空间更宽裕、iPhone SE 体验最好）。如希望座舱完全保持纯语音/指令入口、把卡片留在页面原生 Sheet 中，则选 **方案 3**。

---

## 10. 已知边界与开放项

- **手表端动作范围**：本阶段优先打通 iPhone 原生端 `JarvisActionExecutor`；Apple Watch 端仍维持现有短回答 + 饮食卡确认模式，后续可按同一 `capabilities.py` 为 Watch 定义精简动作子集。
- **端上算分与服务端卡片一致性**：原生 app 本地算分并经 `PUT /v1/users/me/scores/app` 上报后，服务端 `daily_scores` 与手机端保持同一份口径；规则触发器需等当日 `scores/app` 落库后再生成首次同步卡，避免手机与卡片数字短暂不一致。
- **阶段 3 同意书与外部生态**：调模型的「晨报」与 MCP Apps 客户端内嵌卡片留在阶段 3 单独出方案。
