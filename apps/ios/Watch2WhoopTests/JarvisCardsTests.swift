import SwiftUI
import XCTest
@testable import Watch2Whoop

/// Native Jarvis cards against `Fixtures/jarvis_cards.json`: one card of every server type (ai/cards.py), built by the real
/// server code from the Quick Start's synthetic data and trimmed, with hand-made diet cards in the builders' shapes.
///
/// `testEveryCardRenders` also writes contact sheets when `W2W_CARD_SHOTS` is set (run with
/// `TEST_RUNNER_W2W_CARD_SHOTS=<dir>`); `W2W_CARD_JSON` swaps in another dump of the same shape.
@MainActor
final class JarvisCardsTests: XCTestCase {
  /// cards.TYPES + TYPES_V2 + product.
  private static let serverTypes: Set<String> = [
    "training", "meal", "metric", "sleep", "actions", "muscle", "goals", "suggest", "recipe", "recipes", "templates", "shopping",
    "recovery", "strain", "stress", "healthspan", "trend", "weight", "lab", "supplements", "water", "journal", "report", "hr_zones",
    "vo2max", "monitor", "data_status", "product",
  ]
  private static let openPages = ["today", "trends", "record.training", "food", "sleep", "profile", "food.recipes", "food.shopping", "recipe",
                                  "healthspan", "lab", "trends.report", "supplements", "data_status",
                                  "journal", "circles", "me", "sync_center", "inbox", "whats_new"]
  private static let sendKeys = ["adjust_training", "next_meal", "explain_trend", "analyze_muscles", "more_meals", "log_recipe", "recipe_steps",
                                 "shopping_plan", "undo_meal", "explain_recovery", "explain_stress", "improve_body_age", "improve_vo2max",
                                 "explain_monitor", "explain_lab", "log_supplements", "explain_journal", "explain_report", "explain_sleep",
                                 "log_product"]

  private var savedLang: String?

  override func setUp() async throws {
    savedLang = Lang.override
    Lang.override = "zh"
  }

  override func tearDown() async throws {
    Lang.override = savedLang
  }

  private func fixture() throws -> [JSONValue] {
    let env = ProcessInfo.processInfo.environment["W2W_CARD_JSON"]
    let url = try env.map { URL(fileURLWithPath: $0) }
      ?? XCTUnwrap(Bundle(for: Self.self).url(forResource: "jarvis_cards", withExtension: "json"))
    return try XCTUnwrap(JSONValue.parse(Data(contentsOf: url))?.array)
  }

  private func card(_ type: String, _ all: [JSONValue]) throws -> JSONValue {
    try XCTUnwrap(all.first { $0["type"]?.string == type }, type)
  }

  private func json(_ s: String) -> JSONValue { JSONValue.parse(Data(s.utf8))! }

  // MARK: - coverage

  func testEveryServerTypeIsNativeAndInTheFixture() throws {
    XCTAssertEqual(JarvisCards.nativeTypes, Self.serverTypes)
    XCTAssertEqual(Set(try fixture().compactMap { $0["type"]?.string }), Self.serverTypes)
  }

  func testEveryTypeHasATitleAndEveryButtonALabel() throws {
    for t in Self.serverTypes where t != "actions" && t != "metric" {
      XCTAssertNotEqual(JarvisCards.title(t), tr("卡片", "Card"), t)
    }
    for p in Self.openPages { XCTAssertNotNil(JarvisCards.openLabel(p), p) }
    let c = json(#"{"name":"示例","id":1,"metric":"hrv","test_name":"示例","date":"2026-01-02"}"#)
    for k in Self.sendKeys { XCTAssertNotNil(JarvisCards.send(k, c), k) }
  }

  // MARK: - GenericCard

  func testGenericCardShowsOnlyTranslatedLabels() {
    let c = json(#"{"type":"future_card","date":"2026-01-02","score":41.5,"status":"in_range","level":"Low","raw_field_name":7,"other":"text","nested":{"a":1},"actions":[]}"#)
    let rows = GenericCard.rows(c)
    XCTAssertEqual(rows.map(\.0), [tr("分数", "Score"), tr("等级", "Level")])
    XCTAssertEqual(rows.map(\.1), ["41.5", "Low"])
    XCTAssertFalse(rows.contains { $0.0.contains("_") || $0.1.contains("_") })
    XCTAssertEqual(JarvisCards.title("future_card"), tr("卡片", "Card"))
  }

  func testMetricNameNeverABareKey() {
    XCTAssertEqual(JarvisCards.metricName("sleep_efficiency"), tr("睡眠效率", "Sleep efficiency"))
    let c = json(#"{"trend":{"series":{"ctl":{"label":"体能 CTL"}}}}"#)
    XCTAssertEqual(JarvisCards.metricName("ctl", card: c), "体能 CTL")
    XCTAssertEqual(JarvisCards.metricName("no_such_metric"), tr("这个指标", "this metric"))
    XCTAssertTrue(JarvisCards.send("explain_trend", json(#"{"metric":"no_such_metric"}"#))?.1.contains("no_such_metric") == false)
  }

  // MARK: - body cards

  func testRecoveryAndSleep() throws {
    let all = try fixture()
    XCTAssertEqual(try XCTUnwrap(JarvisCards.percent(0.51)), 51, accuracy: 0.001)
    XCTAssertNil(JarvisCards.percent(nil))
    let r = try XCTUnwrap(JarvisCards.trendsData(card("recovery", all)))
    XCTAssertNotNil(TrendCards.recovery(r)?.spec)
    let s = try card("sleep", all)
    XCTAssertEqual(JarvisCards.stages(try XCTUnwrap(s["main"])).count, 3)
    XCTAssertEqual(JarvisCards.stages(json("{}")).count, 0)
    XCTAssertEqual(JarvisCards.sleepPart("duration"), tr("时长", "Duration"))
    XCTAssertEqual(JarvisCards.sleepPart("nope"), tr("其他", "Other"))
  }

  func testStrain() throws {
    let c = try card("strain", fixture()), coach = try XCTUnwrap(c["coach"])
    XCTAssertEqual(StrainJarvisCard.state(json(#"{"status":"in_range"}"#)).1, .good)
    XCTAssertEqual(StrainJarvisCard.state(json(#"{"status":"above"}"#)).1, .mid)
    XCTAssertEqual(StrainJarvisCard.state(json(#"{"status":"below","current_strain":4,"remaining_to_low":6.5}"#)).0, tr("差 6.5", "6.5 to go"))
    XCTAssertEqual(StrainJarvisCard.state(json(#"{"status":null,"current_strain":null}"#)).0, "—")
    XCTAssertNotNil(coach["target_low"]?.double)
    let d = try XCTUnwrap(JarvisCards.trendsData(c))
    XCTAssertEqual(d.dates.count, 14)
    let m = try XCTUnwrap(JarvisCards.trendModel("strain", d))
    XCTAssertNotNil(m.spec)
    XCTAssertEqual(m.title, tr("负荷", "Strain"))
    XCTAssertFalse(m.legend.isEmpty)
  }

  func testStress() throws {
    let c = try card("stress", fixture()), d = try XCTUnwrap(c["days"]?[0])
    XCTAssertEqual(d["score"]?.double, 1.4)
    XCTAssertEqual(StressJarvisCard.level("medium")?.1, .mid)
    XCTAssertNil(StressJarvisCard.level(nil))
    XCTAssertEqual(StressJarvisCard.reason(json(#"{"no_motion_data":"x","no_raw_hr":"y"}"#)), tr("无心率", "No heart rate"))
    XCTAssertNil(StressJarvisCard.reason(json("{}")))
  }

  func testHealthspan() throws {
    let c = try card("healthspan", fixture())
    XCTAssertNotNil(c["body_age"]?.double)
    XCTAssertFalse((c["contributors"]?.array ?? []).isEmpty)
    XCTAssertEqual(HealthspanJarvisCard.signed(-2.96), "−3.0")
    XCTAssertEqual(HealthspanJarvisCard.signed(4), "+4.0")
    XCTAssertEqual(HealthspanJarvisCard.value(json(#"{"value":43.7,"unit":"mL/kg/min"}"#)), "43.7 mL/kg/min")
    XCTAssertEqual(HealthspanJarvisCard.value(json(#"{"key":"body_comp","measure":"bmi","value":22.46}"#)), "BMI 22.5")
    XCTAssertEqual(HealthspanJarvisCard.value(json(#"{"key":"activity","value":10675,"unit":"步"}"#)), "10,675 步")
    XCTAssertNil(HealthspanJarvisCard.value(json("{}")))
    XCTAssertNotEqual(HealthspanJarvisCard.category("nope"), "nope")
  }

  func testTrendWeightVO2() throws {
    let all = try fixture()
    let trend = try XCTUnwrap(all.first { $0["type"]?.string == "trend" && $0["metric"]?.string == "hrv" })
    let hrv = try XCTUnwrap(JarvisCards.trendModel("hrv", XCTUnwrap(JarvisCards.trendsData(trend))))
    XCTAssertEqual(hrv.title, "HRV")
    XCTAssertEqual(hrv.unit, "ms")
    XCTAssertNotNil(hrv.base)
    // a series the Trends tab has no card for: its own label, still a chart
    let ctl = try XCTUnwrap(all.first { $0["type"]?.string == "trend" && $0["metric"]?.string == "ctl" })
    let m = try XCTUnwrap(JarvisCards.trendModel("ctl", XCTUnwrap(JarvisCards.trendsData(ctl))))
    XCTAssertNotEqual(m.title, "ctl")
    XCTAssertNotNil(m.spec)
    let weight = try card("weight", all)
    XCTAssertEqual(JarvisCards.trendModel("weight", try XCTUnwrap(JarvisCards.trendsData(weight)))?.unit, "kg")
    let vo2 = try card("vo2max", all)
    XCTAssertEqual(VO2JarvisCard.level(vo2), vo2["level_zh"]?.string)
    Lang.override = "en"
    XCTAssertEqual(VO2JarvisCard.level(json(#"{"level":"good","level_zh":"良好"}"#)), "good")
  }

  func testHRZones() throws {
    let z = try XCTUnwrap(HRZonesJarvisCard.zones(card("hr_zones", fixture())))
    XCTAssertEqual(z.labels.count, 5)
    XCTAssertEqual(z.totalMin.count, 5)
    XCTAssertFalse(z.weeks.isEmpty)
    XCTAssertNil(HRZonesJarvisCard.zones(json(#"{"zones":null}"#)))
  }

  func testLab() throws {
    let c = try card("lab", fixture())
    let h = try XCTUnwrap(LabHistory.parse(c.any as? [String: Any]))
    XCTAssertEqual(h.key, "uric_acid")
    XCTAssertEqual(h.rows.count, 4)
    XCTAssertEqual(h.rows.last?.homeDevice, true)
    XCTAssertEqual(h.rows.last?.delta, -43)
    XCTAssertEqual(h.rows.last?.fasting, true)
    XCTAssertEqual(h.deltaTone(-43), .good)   // good_direction: down
  }

  func testReport() throws {
    let c = try card("report", fixture())
    let r = try XCTUnwrap((c.any as? [String: Any]).flatMap(ReportModel.init(json:)))
    XCTAssertFalse(r.tiles.isEmpty)
    XCTAssertEqual(r.findings.first?.diff, -6.4)
    XCTAssertNotNil(r.previous)
    XCTAssertEqual(r.tiles.first { $0.id == "stress" }?.tone, .good)   // lower is better, and it went down
  }

  func testMonitor() throws {
    let v = MonitorJarvisCard.vitals(try card("monitor", fixture()))
    XCTAssertEqual(v.count, 5)
    XCTAssertEqual(v.filter(\.off).count, 1)
    XCTAssertEqual(v.first?.name, tr("静息心率", "Resting HR"))   // the app's name, not the server's long label
    XCTAssertEqual(v.first?.explainKey, "resting_hr")
    // an item without a value is not off, whatever its status says
    XCTAssertFalse(MonitorJarvisCard.vitals(json(#"{"metrics":[{"key":"spo2","value":null,"status":"low"}]}"#))[0].off)
  }

  func testJournal() throws {
    let c = try card("journal", fixture())
    let b = BehaviorRow.parse((c["results"]?.any as? [[String: Any]]) ?? [])
    XCTAssertEqual(b.rows.map(\.diff), [-6.4, 3.1])   // largest effect first
    XCTAssertEqual(b.rows[0].tone, .bad)
    XCTAssertFalse(b.rows[1].reliable)
    XCTAssertEqual(b.lacking, 1)
  }

  func testDataStatus() throws {
    let c = try card("data_status", fixture())
    XCTAssertEqual(DataStatusJarvisCard.sorted(c).compactMap { $0["status"]?.string }, ["never", "stale", "ok", "ok"])
    XCTAssertEqual(DataStatusJarvisCard.state("stale").1, .mid)
    XCTAssertEqual(DataStatusJarvisCard.state("nope").0, "—")
  }

  // MARK: - muscle and diet cards

  func testMuscle() throws {
    let c = try card("muscle", fixture())
    let (m, range) = MuscleJarvisCard.load(c)
    XCTAssertEqual(range, .week)
    XCTAssertEqual(m.muscles.count, c["muscles"]?.array?.count)
    XCTAssertFalse(m.regions(range).isEmpty)
    XCTAssertTrue(MuscleJarvisCard.low(c).count < m.muscles.count)
    XCTAssertNotNil(MuscleBodies.shared.side(sex: m.sex, front: true))
    XCTAssertEqual(MuscleJarvisCard.load(json(#"{"range":"nope","muscles":[]}"#)).1, .week)
  }

  func testSuggestAndRows() throws {
    let all = try fixture(), c = try card("suggest", all)
    XCTAssertEqual(SuggestJarvisCard.slots(c).count, 2)
    XCTAssertTrue(SuggestJarvisCard.slots(json(#"{"slots":[{"slot":"lunch","logged":null,"items":[]}]}"#)).isEmpty)
    let r = try XCTUnwrap(c["slots"]?[1]?["items"]?[0])
    XCTAssertEqual(JarvisRows.recipe(r, slot: "dinner"), "按食谱「示例鸡胸饭」记一份晚餐（食谱 id 1）")
    XCTAssertEqual(JarvisRows.recipe(r, slot: nil), "按食谱「示例鸡胸饭」记一份（食谱 id 1）")
    XCTAssertEqual(JarvisRows.meta(r), "620 kcal 含饭 · 蛋白 45 g · 25′")
    XCTAssertEqual(JarvisRows.badges(r).map(\.1), [.good, .mid])
    let t = try XCTUnwrap(card("templates", all)["items"]?[1])
    XCTAssertEqual(JarvisRows.template(t), "按快捷模板「示例酸奶」记一次（模板 id 6）")
    XCTAssertEqual(JarvisRows.templateLine(t), "加餐 · 150 kcal · 蛋白 17 g")
    Lang.override = "en"
    XCTAssertEqual(JarvisRows.recipe(r, slot: "dinner"), "Log one serving of “示例鸡胸饭” as Dinner (recipe id 1)")
  }

  func testRecipeAndShopping() throws {
    let all = try fixture()
    XCTAssertEqual(RecipeJarvisCard.meta(try card("recipe", all)), "25′ · 4 步 · 每份 1 碗")
    let s = try card("shopping", all)
    XCTAssertEqual(ShoppingJarvisCard.ordered(s).map { $0["bought"]?.bool }, [false, false, true])
    XCTAssertEqual(ShoppingJarvisCard.cost(s), "≈ AUD 42.50")
  }

  // MARK: - where the buttons go

  func testRoutes() {
    let lab = json(#"{"test_key":"uric_acid","test_name":"尿酸"}"#)
    typealias R = JarvisRouter
    XCTAssertEqual(R.route(page: "lab", card: lab, circles: true), .detail(.lab(key: "uric_acid", name: "尿酸")))
    XCTAssertEqual(R.route(page: "supplements", card: nil, circles: true), .detail(.supplements))
    XCTAssertEqual(R.route(page: "data_status", card: nil, circles: true), .detail(.dataStatus))
    XCTAssertEqual(R.route(page: "profile", card: nil, circles: true), .detail(.profile))
    XCTAssertEqual(R.route(page: "sleep", card: json(#"{"date":"2026-01-02"}"#), circles: true), .detail(.sleep(date: "2026-01-02")))
    XCTAssertEqual(R.route(page: "explain.hrv", card: json(#"{"title":"HRV"}"#), circles: true), .detail(.explain(key: "hrv", title: "HRV")))
    XCTAssertEqual(R.route(page: "today", card: nil, circles: true), .tab(.today, nil))
    XCTAssertEqual(R.route(page: "trends", card: nil, circles: true), .tab(.trends, .trends(.metrics, end: nil, metric: nil)))
    XCTAssertEqual(R.route(page: "trends",
                           card: json(#"{"type":"trend","metric":"hrv","trend":{"end":"2026-10-20"}}"#),
                           circles: true),
                   .tab(.trends, .trends(.metrics, end: "2026-10-20", metric: "hrv")))
    XCTAssertEqual(R.route(page: "trends",
                           card: json(#"{"type":"metric","metric":"rhr","dates":["2026-10-14","2026-10-20"]}"#),
                           circles: true),
                   .tab(.trends, .trends(.metrics, end: "2026-10-20", metric: "resting_hr")))
    XCTAssertEqual(R.route(page: "trends",
                           card: json(#"{"type":"metric","metric":"sleep","dates":["2026-10-20"]}"#),
                           circles: true),
                   .tab(.trends, .trends(.metrics, end: "2026-10-20", metric: "sleep_hours")))
    XCTAssertEqual(R.route(page: "trends",
                           card: json(#"{"type":"hr_zones","date":"2026-10-20"}"#),
                           circles: true),
                   .tab(.trends, .trends(.metrics, end: "2026-10-20", metric: "hr_zones")))
    XCTAssertEqual(R.route(page: "trends",
                           card: json(#"{"type":"trend","metric":"unknown_metric","trend":{"end":"2026-10-20"}}"#),
                           circles: true),
                   .tab(.trends, .trends(.metrics, end: "2026-10-20", metric: nil)))
    XCTAssertEqual(R.route(page: "healthspan", card: nil, circles: true), .detail(.bodyAge))
    XCTAssertEqual(R.route(page: "healthspan", card: nil, circles: false), .detail(.bodyAge))
    XCTAssertEqual(R.route(page: "trends.report", card: nil, circles: true), .tab(.trends, .trends(.report, end: nil, metric: nil)))
    XCTAssertEqual(R.route(page: "trends.report", card: json(#"{"type":"report","end":"2026-10-20"}"#), circles: true),
                   .tab(.trends, .trends(.report, end: "2026-10-20", metric: nil)))
    XCTAssertEqual(R.route(page: "record.training", card: nil, circles: true), .tab(.record, .training))
    // food is a segment of 记录 (2.0.1), with or without the friends flag
    XCTAssertEqual(R.route(page: "food", card: nil, circles: true), .tab(.record, .food(.diet)))
    XCTAssertEqual(R.route(page: "food", card: nil, circles: false), .tab(.record, .food(.diet)))
    XCTAssertEqual(R.route(page: "food.shopping", card: nil, circles: false), .tab(.record, .food(.shopping)))
    XCTAssertEqual(R.route(page: "food.recipes", card: nil, circles: true), .tab(.record, .food(.recipes)))
    XCTAssertEqual(R.route(page: "recipe", card: json(#"{"id":12}"#), circles: true), .tab(.record, .food(.recipe(id: "12"))))
    // 6 existing app destinations added for iOS 2.1.1+
    XCTAssertEqual(R.route(page: "me", card: nil, circles: true), .tab(.me, nil))
    XCTAssertEqual(R.route(page: "journal", card: nil, circles: true), .app(.journal))
    XCTAssertEqual(R.route(page: "circles", card: nil, circles: true), .app(.circles(post: nil)))
    XCTAssertEqual(R.route(page: "sync_center", card: nil, circles: true), .app(.syncCenter))
    XCTAssertEqual(R.route(page: "inbox", card: nil, circles: true), .app(.inbox(item: nil)))
    XCTAssertEqual(R.route(page: "whats_new", card: nil, circles: true), .app(.whatsNew))
  }

  func testOpenLabelsBilingual() {
    Lang.override = "zh"
    XCTAssertEqual(JarvisCards.openLabel("profile"), "个人资料")
    XCTAssertEqual(JarvisCards.openLabel("trends"), "打开身体")
    XCTAssertEqual(JarvisCards.openLabel("journal"), "打开日记")
    XCTAssertEqual(JarvisCards.openLabel("circles"), "打开圈子")
    XCTAssertEqual(JarvisCards.openLabel("me"), "打开「我」")
    XCTAssertEqual(JarvisCards.openLabel("sync_center"), "同步中心")
    XCTAssertEqual(JarvisCards.openLabel("inbox"), "消息中心")
    XCTAssertEqual(JarvisCards.openLabel("whats_new"), "更新记录")
    XCTAssertNil(JarvisCards.openLabel("future_unknown_page"))

    Lang.override = "en"
    XCTAssertEqual(JarvisCards.openLabel("profile"), "Profile")
    XCTAssertEqual(JarvisCards.openLabel("trends"), "Open body")
    XCTAssertEqual(JarvisCards.openLabel("journal"), "Open journal")
    XCTAssertEqual(JarvisCards.openLabel("circles"), "Open circles")
    XCTAssertEqual(JarvisCards.openLabel("me"), "Open Me")
    XCTAssertEqual(JarvisCards.openLabel("sync_center"), "Sync center")
    XCTAssertEqual(JarvisCards.openLabel("inbox"), "Messages")
    XCTAssertEqual(JarvisCards.openLabel("whats_new"), "What's new")
  }

  func testRouterOpenStateTransitionsWithAndWithoutTheChat() {
    let router = JarvisRouter()
    var selectedTabs: [AppTab] = []
    var appRoutes: [AppModel.Route] = []
    router.selectTab = { selectedTabs.append($0) }
    router.openAppRoute = { appRoutes.append($0) }

    // With the chat closed (router.sheet == nil): all 6 detail pages set router.detail while keeping sheet == nil
    let detailPages: [(String, JSONValue?, JarvisDetail)] = [
      ("sleep", json(#"{"date":"2026-10-20"}"#), .sleep(date: "2026-10-20")),
      ("healthspan", nil, .bodyAge),
      ("lab", json(#"{"test_key":"uric_acid","test_name":"尿酸"}"#), .lab(key: "uric_acid", name: "尿酸")),
      ("supplements", nil, .supplements),
      ("data_status", nil, .dataStatus),
      ("profile", nil, .profile),
    ]
    for (page, card, expected) in detailPages {
      router.sheet = nil
      router.detail = nil
      router.open(page: page, card: card)
      XCTAssertNil(router.sheet, page)
      XCTAssertEqual(router.detail, expected, page)
    }

    // From chat (router.sheet == .chat): opening a detail keeps .chat underneath
    router.sheet = .chat
    router.detail = nil
    router.open(page: "sleep", card: json(#"{"date":"2026-10-21"}"#))
    XCTAssertEqual(router.sheet, .chat)
    XCTAssertEqual(router.detail, .sleep(date: "2026-10-21"))

    // Opening a tab clears both sheet and detail, passes trends payload through
    router.open(page: "trends", card: json(#"{"type":"trend","metric":"hrv","trend":{"end":"2026-10-21"}}"#))
    XCTAssertNil(router.sheet)
    XCTAssertNil(router.detail)
    XCTAssertEqual(selectedTabs, [.trends])
    XCTAssertEqual(TrendsLink.shared.take(), TrendsLink.Request(end: "2026-10-21", range: nil, mode: .metrics, metric: "hrv"))

    // Opening an app route with nothing on top fires synchronously
    for (page, expected) in [("journal", AppModel.Route.journal),
                             ("circles", AppModel.Route.circles(post: nil)),
                             ("sync_center", AppModel.Route.syncCenter),
                             ("inbox", AppModel.Route.inbox(item: nil)),
                             ("whats_new", AppModel.Route.whatsNew)] {
      router.open(page: page)
      XCTAssertEqual(appRoutes.last, expected, page)
    }
  }

  func testPageLink() {
    let link = JarvisPageLink.shared
    link.ask(.food(.shopping), circles: true)
    XCTAssertEqual(link.segment, .food)
    XCTAssertEqual(link.food, .shopping)
    link.segment = nil
    link.food = nil
    link.ask(.food(.diet), circles: false)
    XCTAssertEqual(link.segment, .food)
    XCTAssertEqual(link.food, .diet)
    link.segment = nil
    link.food = nil
    link.ask(.training, circles: true)
    XCTAssertEqual(link.segment, .training)
    link.segment = nil
    link.ask(.trends(.report, end: "2026-10-20", metric: nil), circles: true)
    XCTAssertEqual(TrendsLink.shared.take(), TrendsLink.Request(end: "2026-10-20", range: nil, mode: .report, metric: nil))
    link.ask(.trends(.metrics, end: "2026-10-20", metric: "hrv"), circles: true)
    XCTAssertEqual(TrendsLink.shared.take(), TrendsLink.Request(end: "2026-10-20", range: nil, mode: .metrics, metric: "hrv"))
  }

  func testAnyKeepsTheShapeOfJSONSerialization() {
    let v = json(#"{"n":1.5,"b":true,"s":"x","null":null,"a":[1,2],"o":{"k":3}}"#)
    let o = v.any as? [String: Any]
    XCTAssertEqual(TodayModel.num(o?["n"]), 1.5)
    XCTAssertNil(TodayModel.num(o?["b"]))   // a boolean is not a number
    XCTAssertNil(TodayModel.num(o?["null"]))
    XCTAssertEqual((o?["a"] as? [Any])?.compactMap(TodayModel.num), [1, 2])
    XCTAssertEqual(TodayModel.num((o?["o"] as? [String: Any])?["k"]), 3)
  }

  // MARK: - drawing

  private func page(_ cards: [JSONValue], dark: Bool) -> some View {
    HStack(alignment: .top, spacing: 16) {
      ForEach(Array(stride(from: 0, to: cards.count, by: 2)), id: \.self) { i in
        VStack(alignment: .leading, spacing: 16) {
          ForEach(i..<min(i + 2, cards.count), id: \.self) { k in
            JarvisCardView(card: cards[k], send: { _ in }, open: { _, _ in }).frame(width: 358)
          }
        }
        .frame(width: 358, alignment: .topLeading)
      }
    }
    .padding(16)
    .background(Palette.sheet)
    .environment(\.colorScheme, dark ? .dark : .light)
  }

  /// Every card draws in both languages; with `W2W_CARD_SHOTS` the contact sheets are written there.
  func testEveryCardRenders() throws {
    let all = try fixture()
    let dir = ProcessInfo.processInfo.environment["W2W_CARD_SHOTS"]
    for lang in ["zh", "en"] {
      Lang.override = lang
      for c in all {
        let r = ImageRenderer(content: JarvisCardView(card: c, send: { _ in }, open: { _, _ in }).frame(width: 358))
        XCTAssertNotNil(r.uiImage, "\(lang) \(c["type"]?.string ?? "")")
      }
      guard let dir else { continue }
      try FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
      let chunks = stride(from: 0, to: all.count, by: 6).map { Array(all[$0..<min($0 + 6, all.count)]) }
      for (n, chunk) in chunks.enumerated() {
        for dark in lang == "zh" ? [false, true] : [false] {
          let r = ImageRenderer(content: page(chunk, dark: dark))
          r.scale = 1.4
          let data = try XCTUnwrap(r.uiImage?.pngData())
          try data.write(to: URL(fileURLWithPath: "\(dir)/cards-\(lang)\(dark ? "-dark" : "")-\(n).png"))
        }
      }
    }
  }

  // MARK: - Phase 2b: do actions, SSE navigate & full route coverage

  func testActionExecutorCoversAllActionsAndFallback() async throws {
    XCTAssertEqual(JarvisActionKind.allCases.count, 14)
    for kind in JarvisActionKind.allCases {
      Lang.override = "zh"
      XCTAssertFalse(kind.defaultLabel.isEmpty, kind.rawValue)
      Lang.override = "en"
      XCTAssertFalse(kind.defaultLabel.isEmpty, kind.rawValue)
    }
    Lang.override = "zh"

    let db = try AppDatabase.inMemory()
    let cfg = AccountConfig(server: "https://body.example.com", userId: 7, displayName: "示例用户")
    let api = PathStub.client()
    let session = AccountSession(config: cfg, api: api, db: db, flags: ["friends"])

    let router = JarvisRouter()
    router.attach(session)
    var selectedTabs: [AppTab] = []
    var appRoutes: [AppModel.Route] = []
    router.selectTab = { selectedTabs.append($0) }
    router.openAppRoute = { appRoutes.append($0) }
    var syncCalls = 0
    router.executor.syncRunner = { syncCalls += 1; return .done }

    // 1. workout.start
    let workoutOut = await router.perform(JarvisDoAction(action: "workout.start"))
    guard case .succeeded = workoutOut else { return XCTFail("\(workoutOut)") }
    XCTAssertEqual(selectedTabs.last, .record)
    XCTAssertEqual(JarvisPageLink.shared.recordRoute, .session)
    XCTAssertTrue(JarvisPageLink.shared.startTrainingTimer)
    JarvisPageLink.shared.recordRoute = nil
    JarvisPageLink.shared.startTrainingTimer = false

    // 2. sync.start
    let syncOut = await router.perform(JarvisDoAction(action: "sync.start"))
    guard case .succeeded = syncOut else { return XCTFail("\(syncOut)") }
    XCTAssertEqual(syncCalls, 1)

    // 3. metric.open
    let metricOut = await router.perform(JarvisDoAction(action: "metric.open", params: json(#"{"metric":"rhr","end":"2026-04-12","days":30}"#)))
    guard case .succeeded = metricOut else { return XCTFail("\(metricOut)") }
    XCTAssertEqual(selectedTabs.last, .trends)
    XCTAssertEqual(TrendsLink.shared.take(), TrendsLink.Request(end: "2026-04-12", range: .month, mode: .metrics, metric: "resting_hr"))

    // 4. circle.open
    let circleOut = await router.perform(JarvisDoAction(action: "circle.open", params: json(#"{"circle_id":3,"post_id":19}"#)))
    guard case .succeeded = circleOut else { return XCTFail("\(circleOut)") }
    XCTAssertEqual(appRoutes.last, .circles(post: 19))
    XCTAssertEqual(JarvisPageLink.shared.circle, .init(circleId: 3, postId: 19, openFeed: false))
    JarvisPageLink.shared.circle = nil

    // 5. circle.feed.open
    let feedOut = await router.perform(JarvisDoAction(action: "circle.feed.open", params: json(#"{"post_id":22}"#)))
    guard case .succeeded = feedOut else { return XCTFail("\(feedOut)") }
    XCTAssertEqual(appRoutes.last, .circles(post: 22))
    XCTAssertEqual(JarvisPageLink.shared.circle, .init(circleId: nil, postId: 22, openFeed: true))
    JarvisPageLink.shared.circle = nil

    // 6. bedtime_goal.set (with valid HH:MM writes locally & queues PUT)
    let bedOut = await router.perform(JarvisDoAction(action: "bedtime_goal.set", params: json(#"{"target_bedtime":"23:00","target_wake":"07:00"}"#)))
    guard case .succeeded = bedOut else { return XCTFail("\(bedOut)") }
    let queuedGoal = try session.sync.queue.all().first { $0.kind == BedtimeGoal.kind }
    XCTAssertNotNil(queuedGoal)
    // Without target_bedtime opens bedtime_goal page
    let noGoal = await router.perform(JarvisDoAction(action: "bedtime_goal.set"))
    guard case .notRun = noGoal else { return XCTFail("\(noGoal)") }   // a page was opened, nothing was changed
    XCTAssertEqual(selectedTabs.last, .me)
    XCTAssertEqual(JarvisPageLink.shared.me, .sheet(.bedtimeGoal))
    JarvisPageLink.shared.me = nil

    // 7. reminder.dismiss (with reminder_id queues PATCH; without id opens today.details)
    let remOut = await router.perform(JarvisDoAction(action: "reminder.dismiss", params: json(#"{"reminder_id":42}"#)))
    guard case .succeeded = remOut else { return XCTFail("\(remOut)") }
    XCTAssertTrue(try session.sync.queue.all().contains { $0.path == Endpoint.reminder(42) })
    let noReminder = await router.perform(JarvisDoAction(action: "reminder.dismiss"))
    guard case .notRun = noReminder else { return XCTFail("\(noReminder)") }
    XCTAssertEqual(selectedTabs.last, .today)
    XCTAssertEqual(JarvisPageLink.shared.today, .day(anchor: nil, date: nil))
    JarvisPageLink.shared.today = nil

    // 8. training_history.open
    _ = await router.perform(JarvisDoAction(action: "training_history.open"))
    XCTAssertEqual(selectedTabs.last, .record)
    XCTAssertEqual(JarvisPageLink.shared.recordRoute, .history)
    JarvisPageLink.shared.recordRoute = nil

    // 9. exercise_library.open
    _ = await router.perform(JarvisDoAction(action: "exercise_library.open"))
    XCTAssertEqual(selectedTabs.last, .record)
    XCTAssertEqual(JarvisPageLink.shared.recordRoute, .library)
    JarvisPageLink.shared.recordRoute = nil

    // 10. body_sleep.open
    _ = await router.perform(JarvisDoAction(action: "body_sleep.open", params: json(#"{"end":"2026-04-12"}"#)))
    XCTAssertEqual(selectedTabs.last, .trends)
    XCTAssertEqual(TrendsLink.shared.take(), TrendsLink.Request(end: "2026-04-12", range: nil, mode: .sleep, metric: nil))

    // Unknown action with valid fallback_page degrades cleanly
    let fbOut = await router.perform(JarvisDoAction(action: "future.unknown", fallbackPage: "sync_center"))
    XCTAssertEqual(fbOut, .unsupported(fallbackOpened: true))
    XCTAssertEqual(appRoutes.last, .syncCenter)

    // Unknown action with no valid fallback_page reports unsupported(fallbackOpened: false)
    let noFbOut = await router.perform(JarvisDoAction(action: "future.unknown", fallbackPage: "not_a_page"))
    XCTAssertEqual(noFbOut, .unsupported(fallbackOpened: false))
  }

  func testActionExecutorConfirmGateCancelsAndExecutes() async {
    let router = JarvisRouter()
    var syncCalls = 0
    router.executor.syncRunner = { syncCalls += 1; return .done }
    let gated = JarvisDoAction(action: "sync.start", confirm: true, confirmTextZh: "现在同步？", confirmTextEn: "Sync now?",
                               labelZh: "立即同步", labelEn: "Sync now")

    router.executor.confirmHandler = { _ in false }
    let cancelled = await router.perform(gated)
    XCTAssertEqual(cancelled, .cancelled)
    XCTAssertEqual(syncCalls, 0)

    router.executor.confirmHandler = { _ in true }
    let approved = await router.perform(gated)
    guard case .succeeded = approved else { return XCTFail("\(approved)") }
    XCTAssertEqual(syncCalls, 1)
  }

  func testDoCardButtonParsingAndRendering() {
    let doCard = json(#"""
      {"type":"training","date":"2026-04-12","plan":"示例下肢","exercises":[],
       "actions":[
         {"kind":"do","action":"workout.start","params":{"date":"2026-04-12"},"confirm":false,
          "label_zh":"开始今日训练","label_en":"Start today's workout","fallback_page":"record.training"},
         {"kind":"open","page":"training.history"}
       ]}
      """#)
    let parsed = JarvisDoAction(json: doCard["actions"]![0]!)
    XCTAssertEqual(parsed?.action, "workout.start")
    XCTAssertEqual(parsed?.fallbackPage, "record.training")
    Lang.override = "zh"
    XCTAssertEqual(parsed?.label, "开始今日训练")
    Lang.override = "en"
    XCTAssertEqual(parsed?.label, "Start today's workout")

    for lang in ["zh", "en"] {
      Lang.override = lang
      let renderer = ImageRenderer(content: JarvisCardView(card: doCard, send: { _ in }, open: { _, _ in }, perform: { _, _ in }).frame(width: 358))
      XCTAssertNotNil(renderer.uiImage, lang)
    }
  }

  func testExpandedRoutesAndCapabilityPageIds() {
    typealias R = JarvisRouter
    XCTAssertEqual(R.route(page: "today.details", card: json(#"{"anchor":"vitals","date":"2026-04-12"}"#), circles: true),
                   .tab(.today, .today(.day(anchor: "vitals", date: "2026-04-12"))))
    XCTAssertEqual(R.route(page: "page.today_detail", card: nil, circles: true),
                   .tab(.today, .today(.day(anchor: nil, date: nil))))
    XCTAssertEqual(R.route(page: "body.metric", card: json(#"{"metric":"hrv","days":90,"end":"2026-04-12"}"#), circles: true),
                   .tab(.trends, .trends(.metrics, end: "2026-04-12", metric: "hrv", range: .quarter)))
    XCTAssertEqual(R.route(page: "page.metric_detail", card: json(#"{"metric":"rhr"}"#), circles: true),
                   .tab(.trends, .trends(.metrics, end: nil, metric: "resting_hr", range: nil)))
    XCTAssertEqual(R.route(page: "body.sleep", card: json(#"{"end":"2026-04-12"}"#), circles: true),
                   .tab(.trends, .trends(.sleep, end: "2026-04-12", metric: nil, range: nil)))
    XCTAssertEqual(R.route(page: "page.body_sleep", card: nil, circles: true),
                   .tab(.trends, .trends(.sleep, end: nil, metric: nil, range: nil)))
    XCTAssertEqual(R.route(page: "training.history", card: nil, circles: true), .tab(.record, .trainingRoute(.history)))
    XCTAssertEqual(R.route(page: "page.training_history", card: nil, circles: true), .tab(.record, .trainingRoute(.history)))
    XCTAssertEqual(R.route(page: "training.library", card: nil, circles: true), .tab(.record, .trainingRoute(.library)))
    XCTAssertEqual(R.route(page: "page.exercise_library", card: nil, circles: true), .tab(.record, .trainingRoute(.library)))
    XCTAssertEqual(R.route(page: "bedtime_goal", card: nil, circles: true), .tab(.me, .me(.sheet(.bedtimeGoal))))
    XCTAssertEqual(R.route(page: "notifications", card: nil, circles: true), .tab(.me, .me(.sheet(.notifications))))
    XCTAssertEqual(R.route(page: "sharing", card: nil, circles: true), .tab(.me, .me(.audience)))
    XCTAssertEqual(R.route(page: "page.shared_with_me", card: nil, circles: true), .tab(.me, .me(.page(.shared))))
    XCTAssertEqual(R.route(page: "ai_settings", card: nil, circles: true), .tab(.me, .me(.sheet(.ai))))
    XCTAssertEqual(R.route(page: "page.account", card: nil, circles: true), .tab(.me, .me(.page(.account))))
    XCTAssertEqual(R.route(page: "page.memory", card: nil, circles: true), .tab(.me, .me(.sheet(.memory))))
    XCTAssertEqual(R.route(page: "page.backfill", card: json(#"{"days":90}"#), circles: true), .app(.history(days: 90)))

    for p in ["today.details", "body.metric", "body.sleep", "training.history", "training.library",
              "bedtime_goal", "notifications", "sharing", "ai_settings", "page.metric_detail", "page.ai_settings"] {
      XCTAssertTrue(R.isKnownPage(p), p)
      XCTAssertNotNil(JarvisCards.openLabel(p), p)
    }
  }

  func testNavigateEventParsingAndAntiMisjumpGuard() {
    let frame = SSEFrame(id: 14, event: "navigate", data: #"""
      {"target":"page.metric_detail","params":{"metric":"hrv","days":30},"label_zh":"打开 HRV 趋势","label_en":"Open HRV trend","auto":true,"fallback_page":"trends","call_id":981}
      """#)
    let ev = ChatEvent(frame)
    guard case .navigate(let nav) = ev else { return XCTFail("\(ev)") }
    XCTAssertFalse(ev.isTerminal)
    XCTAssertEqual(nav.target, "page.metric_detail")
    XCTAssertEqual(nav.params["metric"]?.string, "hrv")
    XCTAssertEqual(nav.params["days"]?.int, 30)
    XCTAssertEqual(nav.fallbackPage, "trends")
    XCTAssertEqual(nav.callId, 981)
    Lang.override = "zh"
    XCTAssertEqual(nav.label, "打开 HRV 趋势")
    Lang.override = "en"
    XCTAssertEqual(nav.label, "Open HRV trend")

    // Anti-misjump guard: every blocking condition prevents auto-navigation
    XCTAssertTrue(JarvisNavigationGuard.shouldAutoNavigate(event: nav, composerFocused: false, draftText: "", isRecording: false, hasPendingConfirm: false, isResyncOrReplay: false))
    XCTAssertFalse(JarvisNavigationGuard.shouldAutoNavigate(event: nav, composerFocused: true, draftText: "", isRecording: false, hasPendingConfirm: false, isResyncOrReplay: false))
    XCTAssertFalse(JarvisNavigationGuard.shouldAutoNavigate(event: nav, composerFocused: false, draftText: "typing", isRecording: false, hasPendingConfirm: false, isResyncOrReplay: false))
    XCTAssertFalse(JarvisNavigationGuard.shouldAutoNavigate(event: nav, composerFocused: false, draftText: "", isRecording: true, hasPendingConfirm: false, isResyncOrReplay: false))
    XCTAssertFalse(JarvisNavigationGuard.shouldAutoNavigate(event: nav, composerFocused: false, draftText: "", isRecording: false, hasPendingConfirm: true, isResyncOrReplay: false))
    XCTAssertFalse(JarvisNavigationGuard.shouldAutoNavigate(event: nav, composerFocused: false, draftText: "", isRecording: false, hasPendingConfirm: false, isResyncOrReplay: true))
    let manualNav = JarvisNavigateEvent(target: "sync_center", auto: false)
    XCTAssertFalse(JarvisNavigationGuard.shouldAutoNavigate(event: manualNav, composerFocused: false, draftText: "", isRecording: false, hasPendingConfirm: false, isResyncOrReplay: false))

    // Executor navigate target & fallback
    let router = JarvisRouter()
    var tabs: [AppTab] = []
    router.selectTab = { tabs.append($0) }
    XCTAssertEqual(router.executor.navigate(nav, allowAuto: true), .succeeded(toast: nil))
    XCTAssertEqual(tabs.last, .trends)
    XCTAssertEqual(TrendsLink.shared.take(), TrendsLink.Request(end: nil, range: .month, mode: .metrics, metric: "hrv"))

    let unknownNav = JarvisNavigateEvent(target: "page.future_screen", fallbackPage: "trends")
    XCTAssertEqual(router.executor.navigate(unknownNav, allowAuto: false), .unsupported(fallbackOpened: true))
  }

  func testChatStreamNavigateSetsPendingOnDoneAndSuppressesOnResync() async {
    let api = APIClient(baseURL: URL(string: "https://body.example.com")!, token: { "example-token" },
                        session: StubProtocol.session(), sleep: { _ in })
    let navData = #"{"target":"sync_center","label_zh":"同步中心","label_en":"Sync center","auto":true,"call_id":7}"#
    StubProtocol.reset([.init(status: 200, body:
      "id: 1\nevent: conversation\ndata: {\"id\":10}\n\n" +
      "id: 2\nevent: navigate\ndata: \(navData)\n\n" +
      "id: 3\nevent: text\ndata: {\"delta\":\"好的\"}\n\n" +
      "id: 4\nevent: done\ndata: {}\n\n"
    )])
    let c = JarvisChat(api: api)
    c.sleep = { _ in }
    c.isActive = { true }
    c.send("带我去同步中心")
    let deadline = Date().addingTimeInterval(5)
    while (c.busy || c.pendingNavigate == nil) && Date() < deadline { try? await Task.sleep(nanoseconds: 10_000_000) }
    XCTAssertEqual(c.pendingNavigate?.target, "sync_center")
    XCTAssertTrue(c.items.contains { if case .navigate(let n) = $0.kind { return n.target == "sync_center" } else { return false } })

    // Resync must suppress pendingNavigate
    StubProtocol.reset([
      .init(status: 200, body: "id: 1\nevent: conversation\ndata: {\"id\":11}\n\nid: 2\nevent: navigate\ndata: \(navData)\n\n"),
      .init(status: 200, body: "event: resync\ndata: {\"conversation_id\":11}\n\n"),
      .init(status: 200, body: #"{"id":11,"messages":[{"id":1,"role":"user","text":"去同步"},{"id":2,"role":"assistant","text":"已就绪","cards":[]}],"pending":[]}"#),
    ])
    let c2 = JarvisChat(api: api)
    c2.sleep = { _ in }
    c2.isActive = { true }
    c2.send("去同步")
    let d2 = Date().addingTimeInterval(5)
    while (c2.busy || StubProtocol.requests.count < 3) && Date() < d2 { try? await Task.sleep(nanoseconds: 10_000_000) }
    try? await Task.sleep(nanoseconds: 100_000_000)
    XCTAssertNil(c2.pendingNavigate)
  }
}
