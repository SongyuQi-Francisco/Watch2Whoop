import Combine
import SwiftUI
import UIKit

/// The one way into Jarvis from anywhere in the app (#340 N6). The key (JarvisKey) opens the conversation, and nothing else:
/// `openChat` puts it on screen in the same frame, whatever the AI in use, the network or the account's data are doing.
///
/// Other pages call `JarvisRouter.ask(prompt:)` (an explain sheet's 「问 AI」, a detail page): the question goes to the
/// AI the user picked, the same way as on the Today page (app.js askAI):
/// - in-app AI (own API key, or the fallback Jarvis), or not known yet: the chat opens with the question in the box, for
///   the user to send;
/// - the body butler (a link): the question is copied and the link opens (the Claude app);
/// - a subscription AI used in its own app: the question is copied, a short note says where to paste it;
/// - none yet: the chat, with the question in the box and the way to the AI settings.
///
/// MainTabView hands N3's environment hook `\.askAI` (explain sheets) to it.
@MainActor
final class JarvisRouter: ObservableObject {
  /// The router of the signed-in account's tab view (set when the Jarvis layer appears).
  static weak var current: JarvisRouter?

  /// Ask the user's AI about something (see the type's comment). Does nothing before the tabs exist.
  static func ask(prompt: String) {
    current?.ask(prompt: prompt)
  }

  /// The Apple Watch's 「在手机上继续」 (watch-app-plan 2.3, mockup J4): that conversation opens in the chat, now when the
  /// tabs exist, else at the next start (kept for `continueKeepSec`; an old one is not opened by surprise).
  static func continueFromWatch(_ conversation: Int, now: Date = Date()) {
    if let r = current, r.chat != nil {
      r.openWatchConversation(conversation)
    } else {
      UserDefaults.standard.set(["id": conversation, "at": now.timeIntervalSince1970], forKey: watchContinueKey)
    }
  }

  static let watchContinueKey = "w2w.jarvis.watchContinue.v1"
  static let continueKeepSec: TimeInterval = 600

  private func openWatchConversation(_ id: Int) {
    guard let chat else { return }
    Task {
      await chat.open(id)
      presentOverOthers(.chat)
    }
  }

  /// A conversation handed over by the watch while the tabs were not there.
  private func takeWatchConversation() {
    let d = UserDefaults.standard
    guard let v = d.dictionary(forKey: Self.watchContinueKey) else { return }
    d.removeObject(forKey: Self.watchContinueKey)
    guard let id = (v["id"] as? NSNumber)?.intValue, let at = (v["at"] as? NSNumber)?.doubleValue,
          Date().timeIntervalSince1970 - at < Self.continueKeepSec else { return }
    openWatchConversation(id)
  }

  /// Posted after Jarvis changed the user's records: pages showing server views refresh.
  static let wroteNotification = Notification.Name("w2w.jarvis.wrote")

  /// What covers the tabs: the conversation (full screen), or the camera of 一键小票 on its way to it.
  enum Sheet: Identifiable, Equatable {
    case chat, camera
    var id: Self { self }
  }

  @Published var sheet: Sheet? {
    didSet {
      if sheet != nil && oldValue == nil { shownAt = now() }
      if sheet == nil && oldValue != nil { leftAt = now() }
    }
  }
  /// The camera over the open conversation (a card's 「拍照记餐」), which stays where it is underneath.
  @Published var cameraOverChat = false
  /// The conversation opens with the keyboard up (the key, on an empty conversation).
  var focusComposer = false
  /// The clock, and when something last came up / went away (`tapKey`).
  var now: () -> Date = Date.init
  private var shownAt = Date.distantPast
  private var leftAt = Date.distantPast
  /// A page a card opened over the chat (closing it comes back to the conversation).
  @Published var detail: JarvisDetail?
  /// A short message over the tab bar (copied, needs a connection, …); clears itself.
  @Published private(set) var toast: String?
  /// The page Jarvis is opened from: picks the quick questions and the server's extra tool groups.
  @Published var page = "today"

  private(set) var chat: JarvisChat?
  private(set) var session: AccountSession?
  /// Client-side `do` action and SSE `navigate` executor (docs/jarvis-actions-design.md §3.3).
  let executor = JarvisActionExecutor()
  /// Switches the tab bar (a card's 「打开身体」…); set by the layer.
  var selectTab: ((AppTab) -> Void)?
  /// Opens an app-level route (journal, circles, sync center, inbox, what's new); set by the layer.
  var openAppRoute: ((AppModel.Route) -> Void)?
  private var toastTask: Task<Void, Never>?
  /// The question a camera photo goes into the chat with, for the user to send (一键小票); nil = 拍照记一餐, sent at once.
  private var photoPrompt: String?
  private var executorSub: AnyCancellable?

  init() {
    executor.attach(router: self)
    executorSub = executor.objectWillChange.sink { [weak self] _ in self?.objectWillChange.send() }
  }

  /// The AI in use (from the chat model, which keeps it fresh).
  var ai: JarvisAI { chat?.ai ?? JarvisAI() }

  func attach(_ s: AccountSession) {
    Self.current = self
    guard session !== s else { return }
    session = s
    let c = JarvisChat(api: s.api)
    c.onWrote = { [weak s] in
      NotificationCenter.default.post(name: Self.wroteNotification, object: nil)
      Task { await s?.sync.refresh(.changes) }
    }
    c.onAIChange = { [weak self] _ in self?.objectWillChange.send() }
    c.onLeave = { [weak self] in self?.executor.leave() }
    chat = c
    Task { await c.loadChoices() }
    takeWatchConversation()
    // asking the recognisers what they can do takes a while the first time: done before the chat is ever opened
    Task { [weak self] in
      let langs = await Task.detached(priority: .utility) { JarvisVoice.supportedLangs }.value
      self?.canTalk = !langs.isEmpty
    }
  }

  /// This phone can turn speech into text by itself (the chat's microphone).
  @Published private(set) var canTalk = false

  // MARK: - the key

  /// How long a closing conversation takes to be gone: UIKit drops what is presented meanwhile.
  static let leaving: TimeInterval = 0.5

  /// The Jarvis key: the conversation, now. No question about the AI, the network or the account comes before it, a second
  /// tap does nothing, and closing it is back on the page it was opened from (the tabs stay as they are underneath).
  func tapKey() {
    guard chat != nil else { return }
    if sheet == nil { JarvisPerf.shared.start("jarvis-key-to-chat", "jarvis-key-to-focus", "jarvis-key-to-typing") }
    if sheet != nil || detail != nil {
      // The key cannot be reached while something covers it. Still set after a second = it never came up (UIKit refused it
      // behind another sheet): start over, so the key never goes dead.
      guard now().timeIntervalSince(shownAt) > 1 else { return }
      sheet = nil
      detail = nil
      leftAt = .distantPast
    }
    let left = Self.leaving - now().timeIntervalSince(leftAt)
    guard left <= 0 else {   // tapped while the last one is still sliding away: right after that
      reopen?.cancel()
      let w = DispatchWorkItem { [weak self] in
        guard let self, self.sheet == nil else { return }
        self.leftAt = .distantPast
        self.tapKey()
      }
      reopen = w
      DispatchQueue.main.asyncAfter(deadline: .now() + left, execute: w)
      return
    }
    focusComposer = chat?.started == false
    presentOverOthers(.chat, animated: false)
  }
  private var reopen: DispatchWorkItem?

  /// The cover is gone: the next tap need not wait.
  func chatLeft() {
    guard sheet == nil else { return }
    leftAt = .distantPast
  }

  // MARK: - entry points

  func ask(prompt: String) {
    guard let chat, ai.sendsHere || ai.mode == .none else { handOver(prompt); return }
    chat.putInBox(prompt)
    detail = nil
    presentOverOthers(.chat)
  }

  /// A question for an AI used outside the app (the butler's link, a subscription): copied, and its link opened.
  func handOver(_ prompt: String) {
    UIPasteboard.general.string = prompt
    if let url = ai.assistantURL {
      UIApplication.shared.open(url)
      show(tr("问题已复制", "Question copied"))
    } else {
      show(tr("问题已复制 · 去你的 AI app 粘贴", "Question copied · paste it in your AI app"))
    }
  }

  /// The composer's send button. An AI used outside the app gets a copy, and the words stay in the box.
  func sendDraft() {
    guard let chat else { return }
    if ai.sendsHere { chat.sendDraft(); return }
    let text = chat.draft.trimmingCharacters(in: .whitespacesAndNewlines)
    guard ai.mode != .none, !text.isEmpty else {
      show(tr("先在 AI 设置里选一个 AI，写的字会留着", "Pick an AI in AI settings first; your words stay here"))
      return
    }
    handOver(text)
  }

  /// A quick question or a card's button that sends its words.
  func say(_ text: String) {
    guard let chat else { return }
    if ai.sendsHere { chat.tapSend(text) } else { chat.putInBox(text); sendDraft() }
  }

  /// How 一键小票 goes for the AI in use (#292).
  enum ScanRoute: Equatable {
    /// The camera, then the chat with the picture and the question.
    case camera
    /// The fallback AI's terms first, then the camera.
    case consent
    /// This AI cannot read pictures.
    case noVision
    /// The fallback AI is paused or its allowance is used up: the server's message.
    case unavailable(String?)
    /// A subscription AI in its own app, or the butler's link: the question is copied, the picture stays with the user.
    case elsewhere
    /// No AI yet.
    case none
  }

  static func scanRoute(_ ai: JarvisAI) -> ScanRoute {
    switch ai.mode {
    case .none: return .none
    case .unknown: return .camera   // the server says what is missing when the picture is sent
    case .butler, .mcp: return .elsewhere
    case .api, .fallback:
      // The server's order (ai/fallback.py summary): paused, main consent, allowance, then the fallback's own terms.
      if ai.mode == .fallback, ai.reason == "fallback_consent" || (ai.reason == nil && !ai.consent) { return .consent }
      if !ai.available { return .unavailable(ai.message) }
      return ai.vision ? .camera : .noVision
    }
  }

  /// 一键小票 (#292): one tap to the camera; the photo goes to the chat with `Self.receiptPrompt` in the box, and the AI the user
  /// picked records the prices (`record_store_prices`). Its usage counts against that AI, nothing else leaves the phone.
  /// Returns why it did not start (shown already), nil when the camera or the AI's terms came up.
  @discardableResult
  func scanPrices() -> String? {
    page = "food.shopping"
    return startCamera(prompt: Self.receiptPrompt)
  }

  /// 拍照记餐 (a card's button): the camera, then the photo goes to Jarvis at once with 「拍照记一餐」.
  @discardableResult
  func scanMeal() -> String? { startCamera(prompt: nil) }

  private func startCamera(prompt: String?) -> String? {
    var why: String?
    switch Self.scanRoute(ai) {
    case .camera:
      why = openCamera(prompt: prompt)
    case .consent:
      guard let chat else { return tr("Jarvis 暂时不可用", "Jarvis is not available right now") }
      Task {
        await chat.askConsent(then: { [weak self] in
          // the terms' sheet goes first: two sheets cannot change places at once
          DispatchQueue.main.asyncAfter(deadline: .now() + Self.leaving) { self?.openCamera(prompt: prompt) }
        })
        presentOverOthers(.chat)
      }
    case .noVision:
      why = tr("这个 AI 看不了图片", "This AI can't read pictures")
    case .unavailable(let m):
      why = m ?? tr("Jarvis 暂时不可用", "Jarvis is not available right now")
    case .elsewhere:
      handOver(prompt ?? Self.mealPrompt)
      return tr("这个 AI 在它自己的 app 里用，照片在那边发", "This AI runs in its own app; send the photo there")
    case .none:
      why = tr("还没设置 AI：「我」→ AI 设置", "No AI yet: Me → AI settings")
    }
    if let why { show(why) }
    return why
  }

  /// A seam for the tests.
  var cameraBlocked: () -> Bool = { JarvisMedia.cameraBlocked() }

  @discardableResult
  private func openCamera(prompt: String?) -> String? {
    guard !cameraBlocked() else {
      let why = JarvisMedia.cameraBlockedText
      show(why)
      return why
    }
    photoPrompt = prompt
    chat?.page = page
    if sheet == .chat { cameraOverChat = true } else { presentOverOthers(.camera) }
    return nil
  }

  static var mealPrompt: String { tr("拍照记一餐", "Log this meal from the photo") }

  /// What goes with the picture. Plain words: the tool is the AI's business (its description says the same).
  static var receiptPrompt: String {
    tr("记下这张小票 / 价签的价格：逐行读商品、规格、价格、特价和原价，超市和日期也记上，一次记完。小票上的算我买了；读不准的行问我，别猜。", "Record the prices on this receipt / price tag: each line's product, size, price, special and original price, plus store and date, in one go. Receipt items count as bought; ask me about lines you can't read, don't guess.")
  }

  /// Asked from inside another sheet (an explain sheet): that one goes first, then the chat comes up.
  private func presentOverOthers(_ s: Sheet, animated: Bool = true) {
    let root = UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.keyWindow }.first?.rootViewController
    if sheet == nil, let root, root.presentedViewController != nil {
      root.dismiss(animated: animated) { [weak self] in self?.present(s, animated: animated) }
    } else {
      present(s, animated: animated)
    }
  }

  func present(_ s: Sheet, animated: Bool = true) {
    chat?.page = page
    if animated { sheet = s; return }
    var t = Transaction()
    t.disablesAnimations = true   // the key's conversation is there in the next frame, it does not slide up first
    withTransaction(t) { sheet = s }
  }

  /// A photo of a meal goes to Jarvis at once with its text; one from 一键小票 waits in the box with its question, for the
  /// user to add to or send.
  func sendPhoto(_ image: UIImage) {
    guard let chat, let a = JarvisMedia.photo(image) else { return }
    if sheet != .chat { present(.chat) }
    if let prompt = photoPrompt {
      photoPrompt = nil
      if chat.imageCount + a.images.count <= JarvisMedia.maxImages { chat.attachments.append(a) }
      chat.putInBox(prompt)
      return
    }
    chat.send(Self.mealPrompt, attachments: [a])
  }

  /// The camera was closed without a photo.
  func cancelPhoto() {
    photoPrompt = nil
  }

  #if DEBUG
  /// Unit tests: the state `scanPrices` and `attach` leave, without a camera or a session.
  func prepareForTesting(chat: JarvisChat, photoPrompt: String? = nil) {
    self.chat = chat
    chat.onLeave = { [weak self] in self?.executor.leave() }
    self.photoPrompt = photoPrompt
  }

  /// Simulator screenshots (`W2W_DEV_FOOD=scan`): what the chat looks like after the camera, with a blank picture.
  func devScanShot() {
    photoPrompt = Self.receiptPrompt
    sendPhoto(UIGraphicsImageRenderer(size: CGSize(width: 600, height: 900)).image { ctx in
      UIColor.lightGray.setFill()
      ctx.fill(CGRect(x: 0, y: 0, width: 600, height: 900))
    })
  }
  #endif

  /// Where a card's button goes: the sheets over the chat, a tab with its link request, or an app-level route.
  enum Route: Equatable {
    case detail(JarvisDetail)
    case tab(AppTab, JarvisPageLink.Request?)
    case app(AppModel.Route)
  }

  /// Composite metric ids that `MetricCatalog` handles directly (besides every `TrendDay.conf` key).
  private static let compositeMetrics: Set<String> = [
    "training_load", "azm", "vol", "hr_zones", "sleep_regularity", "recovery_vs_strain",
  ]

  /// Normalizes server/card metric aliases (`rhr`, `sleep`, `ctl`/`atl`) into a valid `MetricCatalog` metric id.
  static func normalizeMetric(_ raw: String) -> String? {
    guard !raw.isEmpty else { return nil }
    let normalized: String
    switch raw {
    case "rhr": normalized = "resting_hr"
    case "sleep": normalized = "sleep_hours"
    case "ctl", "atl": normalized = "training_load"
    default: normalized = raw
    }
    return (TrendDay.conf(normalized) != nil || compositeMetrics.contains(normalized)) ? normalized : nil
  }

  /// Extracts a valid `MetricCatalog` metric id from a card payload for opening the Body tab directly on that metric.
  static func trendMetric(for card: JSONValue?) -> String? {
    guard let card else { return nil }
    let raw: String?
    if let m = card["metric"]?.string, !m.isEmpty {
      raw = m
    } else {
      switch card["type"]?.string {
      case "weight": raw = "weight"
      case "strain": raw = "strain"
      case "vo2max": raw = "vo2max"
      case "hr_zones": raw = "hr_zones"
      default: raw = nil
      }
    }
    return raw.flatMap(normalizeMetric)
  }

  /// Extracts an ISO date (`YYYY-MM-DD`) end date from a card payload (`trend.end`, `end`, `date`, or `dates.last`).
  static func trendEnd(for card: JSONValue?) -> String? {
    guard let card else { return nil }
    let candidate = card["trend"]?["end"]?.string
      ?? card["end"]?.string
      ?? card["date"]?.string
      ?? card["dates"]?.array?.last?.string
    guard let candidate, candidate.count >= 10 else { return nil }
    let day = String(candidate.prefix(10))
    return day.range(of: #"^\d{4}-\d{2}-\d{2}$"#, options: .regularExpression) != nil ? day : nil
  }

  /// Extracts a `TrendRange` from a card or params payload (`days`).
  static func trendRange(for card: JSONValue?) -> TrendRange? {
    guard let days = card?["days"]?.int else { return nil }
    return TrendRange(rawValue: days)
  }

  /// Maps capability IDs (`page.*`) and aliases to canonical page route keys.
  nonisolated static func canonicalPage(_ p: String) -> String {
    switch p {
    case "page.today": return "today"
    case "page.today_detail": return "today.details"
    case "page.metric_detail": return "body.metric"
    case "page.body_all": return "trends"
    case "page.body_report": return "trends.report"
    case "page.body_age": return "healthspan"
    case "page.body_sleep", "trends.sleep": return "body.sleep"
    case "page.sleep_night": return "sleep"
    case "page.sleep_coach": return "sleep.coach"
    case "page.training_today": return "record.training"
    case "page.training_session": return "training.session"
    case "page.training_week": return "training.week"
    case "page.training_muscles": return "training.muscles"
    case "page.training_history": return "training.history"
    case "page.exercise_library": return "training.library"
    case "page.training_settings": return "training.settings"
    case "page.food", "page.water": return "food"   // water has no page of its own: it is logged on 饮食
    case "page.food_templates": return "food.templates"
    case "page.food_recipes": return "food.recipes"
    case "page.recipe_detail": return "recipe"
    case "page.food_shopping": return "food.shopping"
    case "page.weight_trend": return "weight.trend"
    case "page.supplements": return "supplements"
    case "page.lab_detail": return "lab"
    case "page.journal": return "journal"
    case "page.events": return "events"
    case "page.bedtime_goal": return "bedtime_goal"
    case "page.circles": return "circles"
    case "page.me": return "me"
    case "page.circle_invite": return "circle_invite"
    case "page.profile": return "profile"
    case "page.appearance": return "appearance"
    case "page.language": return "language"
    case "page.inbox": return "inbox"
    case "page.notifications_settings": return "notifications"
    case "page.whats_new": return "whats_new"
    case "page.sharing_audience", "sharing": return "sharing.audience"
    case "page.shared_with_me": return "sharing.shared"
    case "page.ai_settings": return "ai_settings"
    case "page.sync_center": return "sync_center"
    case "page.data_status": return "data_status"
    case "page.backfill": return "backfill"
    case "page.hevy_import": return "hevy"
    case "page.account": return "account"
    case "page.sign_in_methods": return "sign_in_methods"
    case "page.memory": return "memory"
    default: return p
    }
  }

  /// Known page keys that `route(page:card:circles:)` maps to a real destination (not the generic default).
  private nonisolated static let knownPages: Set<String> = [
    "lab", "supplements", "data_status", "profile", "sleep", "healthspan", "today", "today.details",
    "trends", "trends.report", "body.metric", "body.sleep", "weight.trend", "sleep.coach", "weight.log",
    "record.training", "training.session", "training.week", "training.muscles", "training.history", "training.library",
    "training.settings", "food", "food.shopping", "food.recipes", "food.templates", "recipe",
    "me", "journal", "circles", "sync_center", "inbox", "whats_new", "backfill",
    "bedtime_goal", "notifications", "sharing.audience", "sharing.shared", "ai_settings",
    "account", "sign_in_methods", "memory", "appearance", "language", "events", "hevy", "circle_invite",
  ]

  nonisolated static func isKnownPage(_ p: String) -> Bool {
    if p.hasPrefix("explain.") { return true }
    return knownPages.contains(canonicalPage(p))
  }

  /// `card`: the card or the row the button is on (a lab's key, a night's date, a recipe's id, a trend's metric/end).
  /// The page keys are cards.OPEN_PAGES, capability `page.*` targets, plus `explain.<metric>` from a card's own title.
  static func route(page p: String, card: JSONValue?, circles: Bool) -> Route {
    let foodTab: AppTab = .record   // 2.0.1: 饮食 is a segment of 记录 (AppTab.landing)
    if p.hasPrefix("explain.") {
      return .detail(.explain(key: String(p.dropFirst(8)), title: card?["title"]?.string ?? ""))
    }
    switch canonicalPage(p) {
    case "lab": return .detail(.lab(key: card?["test_key"]?.string, name: card?["test_name"]?.string))
    case "supplements": return .detail(.supplements)
    case "data_status": return .detail(.dataStatus)
    case "profile": return .detail(.profile)
    case "sleep": return .detail(.sleep(date: card?["date"]?.string))
    case "healthspan": return .detail(.bodyAge)
    case "today": return .tab(.today, nil)
    case "today.details": return .tab(.today, .today(.day(anchor: card?["anchor"]?.string, date: trendEnd(for: card))))
    case "sleep.coach": return .tab(.today, .today(.sheet(.detail(.sleepCoach))))
    case "weight.log": return .tab(.today, .today(.sheet(.weight)))
    case "trends": return .tab(.trends, .trends(.metrics, end: trendEnd(for: card), metric: trendMetric(for: card), range: trendRange(for: card)))
    case "body.metric": return .tab(.trends, .trends(.metrics, end: trendEnd(for: card), metric: trendMetric(for: card), range: trendRange(for: card)))
    case "weight.trend": return .tab(.trends, .trends(.metrics, end: trendEnd(for: card), metric: "weight", range: trendRange(for: card)))
    case "body.sleep": return .tab(.trends, .trends(.sleep, end: trendEnd(for: card), metric: nil, range: nil))
    case "trends.report": return .tab(.trends, .trends(.report, end: trendEnd(for: card), metric: nil, range: nil))
    case "record.training": return .tab(.record, .training)
    case "training.session": return .tab(.record, .trainingRoute(.session, startTimer: false))
    case "training.week": return .tab(.record, .trainingRoute(.week, startTimer: false))
    case "training.muscles": return .tab(.record, .trainingRoute(.muscles, startTimer: false))
    case "training.history": return .tab(.record, .trainingRoute(.history, startTimer: false))
    case "training.library": return .tab(.record, .trainingRoute(.library, startTimer: false))
    case "food", "food.templates": return .tab(foodTab, .food(.diet))
    case "food.shopping": return .tab(foodTab, .food(.shopping))
    case "food.recipes": return .tab(foodTab, .food(.recipes))
    case "recipe": return .tab(foodTab, .food(.recipe(id: card?["id"]?.string ?? "")))
    case "me": return .tab(.me, nil)
    case "bedtime_goal": return .tab(.me, .me(.sheet(.bedtimeGoal)))
    case "notifications": return .tab(.me, .me(.sheet(.notifications)))
    case "sharing.audience": return .tab(.me, .me(.audience))
    case "sharing.shared": return .tab(.me, .me(.page(.shared)))
    case "ai_settings": return .tab(.me, .me(.sheet(.ai)))
    case "training.settings": return .tab(.me, .me(.sheet(.trainingGoals)))
    case "account": return .tab(.me, .me(.page(.account)))
    case "sign_in_methods": return .tab(.me, .me(.sheet(.signIn)))
    case "memory": return .tab(.me, .me(.sheet(.memory)))
    case "appearance": return .tab(.me, .me(.sheet(.appearance)))
    case "language": return .tab(.me, .me(.page(.preferences)))
    case "events": return .tab(.me, .me(.sheet(.records(.events))))
    case "hevy": return .tab(.me, .me(.sheet(.hevy)))
    case "circle_invite": return .tab(.me, .me(.sheet(.invite)))
    case "journal": return .app(.journal)
    case "circles": return .app(.circles(post: card?["post_id"]?.int))
    case "sync_center": return .app(.syncCenter)
    case "backfill": return .app(.history(days: card?["days"]?.int ?? SyncSettings.backfillDays))
    case "inbox": return .app(.inbox(item: card?["item"]?.string))
    case "whats_new": return .app(.whatsNew)
    default: return .tab(.record, nil)
    }
  }

  /// A card's 「open」 button.
  func open(page p: String, card: JSONValue? = nil) {
    switch Self.route(page: p, card: card, circles: session?.circlesTab ?? false) {
    case .detail(let d):
      if sheet != .chat { sheet = nil }
      executor.leave()   // a question cannot be answered under the page, nor come up after it
      detail = d
    case .tab(let tab, let request):
      openTab(tab, request: request)
    case .app(let r):
      openApp(r)
    }
  }

  /// Opens a tab and dispatches an optional deep-link request inside it.
  func openTab(_ tab: AppTab, request: JarvisPageLink.Request?) {
    detail = nil
    sheet = nil
    if let request { JarvisPageLink.shared.ask(request, circles: session?.circlesTab ?? false) }
    selectTab?(tab)
  }

  /// Opens a pushed training destination under 记录 → 训练.
  func openTrainingRoute(_ route: RecordRoute, startTimer: Bool = false) {
    openTab(.record, request: .trainingRoute(route, startTimer: startTimer))
  }

  /// Opens Circles with optional circle filter, feed switch, and post focus.
  func openCircle(circleId: Int?, postId: Int?, openFeed: Bool) {
    if circleId != nil || openFeed {
      JarvisPageLink.shared.ask(.circle(.init(circleId: circleId, postId: postId, openFeed: openFeed)),
                                circles: session?.circlesTab ?? false)
    }
    openApp(.circles(post: postId))
  }

  private func openApp(_ r: AppModel.Route) {
    let hadSheet = sheet != nil || detail != nil
    detail = nil
    sheet = nil
    if hadSheet {
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.35) { [weak self] in self?.openAppRoute?(r) }
    } else {
      openAppRoute?(r)
    }
  }

  /// Runs a card's `do` action through `executor`. `replayed`: the card is from an earlier conversation.
  @discardableResult
  func perform(_ action: JarvisDoAction, card: JSONValue? = nil, replayed: Bool = false) async -> JarvisActionExecutor.Outcome {
    await executor.run(action, card: card, replayed: replayed)
  }

  func show(_ text: String) {
    toastTask?.cancel()
    withAnimation(.easeOut(duration: 0.2)) { toast = text }
    toastTask = Task { [weak self] in
      try? await Task.sleep(nanoseconds: 2_600_000_000)
      guard !Task.isCancelled else { return }
      withAnimation(.easeIn(duration: 0.2)) { self?.toast = nil }
    }
  }

  // MARK: - quick questions

  /// Quick questions for the page Jarvis was opened from (ai.js quickList, #101). photo: picks a photo and sends the text
  /// with it.
  struct Quick: Equatable, Hashable {
    let text: String
    var photo = false
  }

  static func quick(for page: String, vision: Bool = true) -> [Quick] {
    let lists: [String: [Quick]] = [
      "today": [Quick(text: tr("今天适合练吗", "Should I train today")), Quick(text: tr("解释一下今天的恢复分", "Explain today's recovery score")),
                Quick(text: tr("昨晚睡得怎么样", "How did I sleep last night"))],
      "trends": [Quick(text: tr("复盘这一周", "Review this week")), Quick(text: tr("最近负荷是不是太高", "Is my strain too high lately")),
                 Quick(text: tr("最近睡得够吗", "Am I sleeping enough lately"))],
      "record": [Quick(text: tr("今天练什么", "What should I train today")), Quick(text: tr("记一下今天的状态", "Log how I feel today")),
                 Quick(text: tr("这周按恢复调整一下", "Adjust this week to my recovery"))],
      "record.training": [Quick(text: tr("今天练什么", "What should I train today")), Quick(text: tr("这周按恢复调整一下", "Adjust this week to my recovery"))],
      "record.journal": [Quick(text: tr("最近哪些习惯影响恢复", "Which habits affect my recovery")), Quick(text: tr("记一下今天的状态", "Log how I feel today"))],
      "food": [Quick(text: tr("拍照记一餐", "Log a meal from a photo"), photo: true), Quick(text: tr("今天还差多少蛋白", "How much protein is left today")),
               Quick(text: tr("下一餐吃什么合适", "What should my next meal be"))],
      "food.shopping": [Quick(text: tr("按下周菜单列清单并查价", "List next week's shopping with prices")),
                        Quick(text: tr("这周有什么半价适合我", "Which half-price items suit me this week"))],
      "circles": [Quick(text: tr("这周我和朋友比怎么样", "How do I compare with my friends this week")), Quick(text: tr("今天适合练吗", "Should I train today"))],
      "me": [Quick(text: tr("我的数据都共享给了谁", "Who can see my data")), Quick(text: tr("你都记得我哪些事", "What do you remember about me"))],
    ]
    let tab = page.split(separator: ".").first.map(String.init) ?? page
    return (lists[page] ?? lists[tab] ?? []).filter { vision || !$0.photo }
  }
}
