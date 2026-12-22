import Foundation
import os

/// Built-in client-side `do` actions supported by this build (docs/jarvis-actions-design.md §3.1, Phase 2b).
/// Kept aligned with server `capabilities.py` action handlers.
enum JarvisActionKind: String, CaseIterable, Equatable, Hashable {
  case workoutStart = "workout.start"
  case syncStart = "sync.start"
  case metricOpen = "metric.open"
  case circleOpen = "circle.open"
  case circleFeedOpen = "circle.feed.open"
  case bedtimeGoalSet = "bedtime_goal.set"
  case reminderDismiss = "reminder.dismiss"
  case trainingHistoryOpen = "training_history.open"
  case exerciseLibraryOpen = "exercise_library.open"
  case bodySleepOpen = "body_sleep.open"
  case foodScanPhoto = "food.scan_photo"
  case groceryScanReceipt = "grocery.scan_receipt"
  case circleLike = "circle.like"
  case circleComment = "circle.comment"

  /// Changes the user's own records.
  var writes: Bool { self == .bedtimeGoalSet || self == .reminderDismiss }
  /// Other people see the result: always asked first, never run from an old conversation.
  var seenByOthers: Bool { self == .circleLike || self == .circleComment }

  var defaultLabel: String {
    switch self {
    case .workoutStart: return tr("开始今日训练", "Start today's workout")
    case .syncStart: return tr("立即同步", "Sync now")
    case .metricOpen: return tr("查看指标", "Open metric")
    case .circleOpen: return tr("打开圈子", "Open circles")
    case .circleFeedOpen: return tr("查看圈子动态", "Open circle feed")
    case .bedtimeGoalSet: return tr("设置入睡目标", "Set bedtime goal")
    case .reminderDismiss: return tr("关闭提醒", "Dismiss reminder")
    case .trainingHistoryOpen: return tr("训练历史", "Training history")
    case .exerciseLibraryOpen: return tr("动作库", "Exercise library")
    case .bodySleepOpen: return tr("查看睡眠", "Open sleep")
    case .foodScanPhoto: return tr("拍照记餐", "Photo meal log")
    case .groceryScanReceipt: return tr("拍照记价", "Scan receipt")
    case .circleLike: return tr("点赞动态", "Like post")
    case .circleComment: return tr("评论动态", "Comment on post")
    }
  }
}

/// One `{"kind": "do", ...}` card action payload (docs/jarvis-actions-design.md §3.1).
struct JarvisDoAction: Equatable {
  let action: String
  let params: JSONValue
  let confirm: Bool
  let confirmTextZh: String?
  let confirmTextEn: String?
  let labelZh: String?
  let labelEn: String?
  let fallbackPage: String?

  init(
    action: String,
    params: JSONValue = .object([:]),
    confirm: Bool = false,
    confirmTextZh: String? = nil,
    confirmTextEn: String? = nil,
    labelZh: String? = nil,
    labelEn: String? = nil,
    fallbackPage: String? = nil
  ) {
    self.action = action
    self.params = params
    self.confirm = confirm
    self.confirmTextZh = confirmTextZh
    self.confirmTextEn = confirmTextEn
    self.labelZh = labelZh
    self.labelEn = labelEn
    self.fallbackPage = fallbackPage
  }

  init?(json: JSONValue) {
    guard json["kind"]?.string == "do", let act = json["action"]?.string, !act.isEmpty else { return nil }
    self.action = act
    self.params = json["params"] ?? .object([:])
    self.confirm = json["confirm"]?.bool ?? false
    self.confirmTextZh = json["confirm_text_zh"]?.string
    self.confirmTextEn = json["confirm_text_en"]?.string
    self.labelZh = json["label_zh"]?.string
    self.labelEn = json["label_en"]?.string
    self.fallbackPage = json["fallback_page"]?.string
  }

  var kind: JarvisActionKind? { JarvisActionKind(rawValue: action) }

  var label: String {
    if Lang.isZh {
      if let z = labelZh, !z.isEmpty { return z }
      if let e = labelEn, !e.isEmpty { return e }
    } else {
      if let e = labelEn, !e.isEmpty { return e }
      if let z = labelZh, !z.isEmpty { return z }
    }
    if let k = kind { return k.defaultLabel }
    if let fb = fallbackPage, let l = JarvisCards.openLabel(fb) { return l }
    return tr("执行操作", "Run action")
  }

  var confirmMessage: String {
    if Lang.isZh {
      if let z = confirmTextZh, !z.isEmpty { return z }
      if let e = confirmTextEn, !e.isEmpty { return e }
    } else {
      if let e = confirmTextEn, !e.isEmpty { return e }
      if let z = confirmTextZh, !z.isEmpty { return z }
    }
    return tr("确认执行「\(label)」？", "Confirm running \"\(label)\"?")
  }
}

private extension APIError {
  /// The server answered and did not do it (4xx); a timeout, a cut connection, a 5xx or an unreadable answer is not that.
  var refused: Bool {
    switch self {
    case .unauthorized, .forbidden, .notFound, .conflict, .rateLimited, .notConfigured: return true
    case .http(let s, _): return (400..<500).contains(s) && s != 408
    case .network, .decoding: return false
    }
  }
}

/// Executes Jarvis `do` actions and SSE `navigate` events (docs/jarvis-actions-design.md §3.3).
///
/// - A write waits for a yes when the card asks for one. What other people can see (a like, a comment) always does, whatever
///   the card says, and the question names the post and carries the whole comment.
/// - A card read back from an earlier conversation never writes anything others can see, and its other writes ask first.
/// - One tap is one run. An action that needs a yes holds the one place for it from the tap until the answer, the look at the
///   server before the question included: nothing else runs meanwhile, so no question can push another aside.
/// - Leaving the conversation (closed, another one opened) is a no to whatever was not answered yet, also to a question
///   that was still being prepared: it never comes up later.
/// - The outcome is what happened: a page that was only opened is `.notRun`, a sync that failed is `.failed`.
@MainActor
final class JarvisActionExecutor: ObservableObject {
  enum Outcome: Equatable {
    case succeeded(toast: String?)
    case cancelled
    /// Nothing was carried out, and why (a page may have been opened instead).
    case notRun(message: String)
    case unsupported(fallbackOpened: Bool)
    case failed(message: String)
  }

  /// A write waiting for the user's yes: what will happen, in full.
  struct PendingConfirm: Identifiable {
    let id = UUID()
    let action: JarvisDoAction
    let title: String
    let message: String
    /// The button that does it (「发表评论」, not a bare 「确认」).
    let button: String
    fileprivate var resolve: (Bool) -> Void = { _ in }

    func approve() { resolve(true) }
    func cancel() { resolve(false) }
  }

  private static let log = Logger(subsystem: "org.watch2whoop.native", category: "JarvisActions")

  @Published private(set) var pendingConfirm: PendingConfirm?
  private weak var router: JarvisRouter?
  private var running: [JarvisDoAction] = []
  /// The action that waits for a yes or prepares its question; nil = none. `leave` empties it.
  private var asking: UUID?

  /// Injectable confirmation handler for tests; nil uses the native confirmation dialog (`pendingConfirm`).
  var confirmHandler: ((PendingConfirm) async -> Bool)?
  /// Injectable sync for tests; nil runs `HealthSyncService.shared.syncNowOutcome()`.
  var syncRunner: (() async -> ManualSync)?

  init(router: JarvisRouter? = nil) {
    self.router = router
  }

  func attach(router: JarvisRouter) {
    self.router = router
  }

  /// Runs a `do` action from a card. `replayed`: the card is from an earlier conversation.
  @discardableResult
  func run(_ action: JarvisDoAction, card: JSONValue? = nil, replayed: Bool = false) async -> Outcome {
    guard asking == nil, !running.contains(action) else {
      return .notRun(message: tr("上一个操作还没完成", "The last action isn't finished yet"))
    }
    running.append(action)
    defer { running.removeAll { $0 == action } }
    let turn = UUID()
    if action.confirm || action.kind?.seenByOthers == true || (replayed && action.kind?.writes == true) { asking = turn }
    defer { if asking == turn { asking = nil } }

    guard let kind = action.kind else {
      Self.log.debug("Unsupported Jarvis action: \(action.action, privacy: .public)")
      return fallback(page: action.fallbackPage, card: card)
    }
    if kind.seenByOthers { return await social(kind, action, replayed: replayed, turn: turn) }   // asks in its own words, always
    if action.confirm || (replayed && kind.writes) {
      let ok = await ask(PendingConfirm(action: action, title: tr("确认操作", "Confirm action"), message: Self.question(kind, action),
                                        button: action.label), turn: turn)
      guard ok else { return .cancelled }
    }
    return await execute(kind, params: action.params, fallbackPage: action.fallbackPage, card: card, replayed: replayed)
  }

  /// The conversation the cards belong to is gone from the screen: what was not answered with a yes is off.
  func leave() {
    asking = nil
    pendingConfirm?.cancel()
  }

  /// Executes a server `event: navigate` directive.
  @discardableResult
  func navigate(_ event: JarvisNavigateEvent, allowAuto: Bool) -> Outcome {
    if JarvisRouter.isKnownPage(event.target) {
      router?.open(page: event.target, card: event.params)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)
    }
    Self.log.debug("Unknown Jarvis navigate target: \(event.target, privacy: .public)")
    return fallback(page: event.fallbackPage, card: event.params)
  }

  // MARK: - private

  private func execute(_ kind: JarvisActionKind, params: JSONValue, fallbackPage: String?, card: JSONValue?,
                       replayed: Bool) async -> Outcome {
    switch kind {
    case .workoutStart:
      // only today's session can be started: a card of another day, or an old one, opens the page and no clock starts
      let day = params["date"]?.string
      let today = LocalDay.string(Date(), router?.session.flatMap { TimeZone(identifier: TrendsStore.timezone($0)) } ?? .current)
      let now = !replayed && (day == nil || day == today)
      router?.openTrainingRoute(.session, startTimer: now)
      JarvisHaptics.light.impactOccurred()
      guard now else {
        return notRun(tr("打开了今天的训练；这张卡是之前的，没有开始计时", "Opened today's workout; this card is an older one, so no timer was started"))
      }
      return done(tr("已打开今日训练", "Opened today's workout"))

    case .syncStart:
      router?.show(tr("正在同步健康数据…", "Syncing health data…"))
      let out: ManualSync
      if let syncRunner { out = await syncRunner() } else { out = await HealthSyncService.shared.syncNowOutcome() }
      if case .done = out { await router?.session?.sync.refresh(.changes) }
      switch out {
      case .done: return done(tr("同步完成", "Sync complete"))
      case .partial(let m), .failed(let m): return failed(m)
      case .notRun(let m): return notRun(m)
      }

    case .metricOpen:
      let raw = params["metric"]?.string ?? card?["metric"]?.string
      let metric = raw.flatMap(JarvisRouter.normalizeMetric) ?? JarvisRouter.trendMetric(for: card)
      let end = JarvisRouter.trendEnd(for: params) ?? JarvisRouter.trendEnd(for: card)
      let range = JarvisRouter.trendRange(for: params) ?? JarvisRouter.trendRange(for: card)
      if let metric {
        router?.openTab(.trends, request: .trends(.metrics, end: end, metric: metric, range: range))
        JarvisHaptics.light.impactOccurred()
        return .succeeded(toast: nil)
      }
      if let fb = fallbackPage, JarvisRouter.isKnownPage(fb) {
        router?.open(page: fb, card: card)
      } else {
        router?.open(page: "trends", card: card)
      }
      return .succeeded(toast: nil)

    case .circleOpen, .circleFeedOpen:
      router?.openCircle(circleId: params["circle_id"]?.int, postId: params["post_id"]?.int, openFeed: kind == .circleFeedOpen)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .bedtimeGoalSet:
      guard let target = params["target_bedtime"]?.string, BedtimeGoal.toOff(target) != nil, let session = router?.session else {
        return onlyOpened(fallbackPage, or: "bedtime_goal", card: card, tr("入睡目标没有改，在这里选一个时间", "The bedtime goal is unchanged; pick a time here"))
      }
      let tz = TimeZone(identifier: TrendsStore.timezone(session)) ?? .current
      do {
        // what the card does not name stays as the user set it: the pace, and a fixed wake time
        let old = try await session.db.writer.read { try BedtimeGoal.settings($0) }
        let wake = [params["target_wake"]?.string, old?["target_wake"] as? String].compactMap { $0 }.first { BedtimeGoal.toOff($0) != nil }
        let pace = params["pace_min_per_step"]?.int ?? (old?["pace_min_per_step"] as? NSNumber)?.intValue ?? BedtimeGoal.defaultPace
        _ = try BedtimeGoal.write(session.db, queue: session.sync.queue, body: BedtimeGoal.body(target: target, wake: wake, pace: pace), tz: tz)
      } catch {
        return failed(tr("更新入睡目标失败", "Couldn't update bedtime goal"))
      }
      CoachLocal.refresh(session: session, day: LocalDay.string(Date(), tz), userToday: nil)
      wrote()
      return done(tr("已更新入睡目标（\(target)）", "Bedtime goal updated (\(target))"))

    case .reminderDismiss:
      guard let id = params["reminder_id"]?.int ?? params["id"]?.int, let session = router?.session else {
        return onlyOpened(fallbackPage, or: "today.details", card: card, tr("没有关掉提醒，在这里处理", "No reminder was dismissed; handle it here"))
      }
      TodayStore.setReminder(id, status: "dismissed", in: session)
      wrote()
      return done(tr("已关闭提醒", "Reminder dismissed"))

    case .trainingHistoryOpen:
      router?.openTrainingRoute(.history, startTimer: false)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .exerciseLibraryOpen:
      router?.openTrainingRoute(.library, startTimer: false)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .bodySleepOpen:
      let end = JarvisRouter.trendEnd(for: params) ?? JarvisRouter.trendEnd(for: card)
      router?.openTab(.trends, request: .trends(.sleep, end: end, metric: nil))
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .foodScanPhoto, .groceryScanReceipt:   // the app's own scanners; the router has said why one did not start
      guard let router else { return .cancelled }
      if let why = kind == .foodScanPhoto ? router.scanMeal() : router.scanPrices() { return .notRun(message: why) }
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .circleLike, .circleComment:
      return .cancelled   // `social`
    }
  }

  // MARK: - what others can see

  private enum Found { case post(Post), missing, unreachable }

  /// The post as the user sees it in the feed (there is no endpoint for a single one): a few pages back at most.
  private func find(_ id: Int, _ api: APIClient) async -> Found {
    var before: String?
    for _ in 0..<4 {
      var q = ["limit": "30"]
      if let before { q["before"] = before }
      guard let page = try? await api.send(.get(Endpoint.Circles.feed, q), as: FeedPage.self) else { return .unreachable }
      if let p = page.posts.first(where: { $0.id == id }) { return .post(p) }
      guard let next = page.next, !page.posts.isEmpty else { return .missing }
      before = next
    }
    return .missing
  }

  /// One line, printable characters only: what the server will store (friends/feed.clean_comment), so what is shown for the
  /// yes is what gets published.
  nonisolated static func commentText(_ raw: String?) -> String {
    let line = String(String.UnicodeScalarView((raw ?? "").unicodeScalars.map { $0 == "\r" || $0 == "\n" ? " " : $0 }))
      .trimmingCharacters(in: .whitespacesAndNewlines)
    let hidden: Set<Unicode.GeneralCategory> = [.control, .format, .surrogate, .privateUse, .unassigned, .lineSeparator,
                                                .paragraphSeparator, .spaceSeparator]
    return String(String.UnicodeScalarView(line.unicodeScalars.filter { $0 == " " || !hidden.contains($0.properties.generalCategory) }))
  }

  private func social(_ kind: JarvisActionKind, _ action: JarvisDoAction, replayed: Bool, turn: UUID) async -> Outcome {
    let isLike = kind == .circleLike
    let nothing = isLike ? tr("没有点赞", "Not liked") : tr("没有发表评论", "No comment was posted")
    let circle = action.params["circle_id"]?.int
    guard let id = action.params["post_id"]?.int else {
      router?.openCircle(circleId: circle, postId: nil, openFeed: true)
      return notRun(tr("\(nothing)：没说是哪条动态，已打开圈子", "\(nothing): the post isn't named; opened circles"))
    }
    /// The post's page, for the user to do it there.
    func open(_ why: String) -> Outcome {
      router?.openCircle(circleId: circle, postId: id, openFeed: true)
      return notRun(why)
    }
    if replayed { return open(tr("\(nothing)：这是之前的对话，已打开这条动态", "\(nothing): this is an earlier conversation; opened the post")) }
    let text = Self.commentText(action.params["text"]?.string)
    if !isLike {
      if text.isEmpty { return open(tr("\(nothing)：评论是空的，已打开这条动态", "\(nothing): it is empty; opened the post")) }
      if text.unicodeScalars.count > 300 { return open(tr("\(nothing)：超过 300 字，已打开这条动态", "\(nothing): over 300 characters; opened the post")) }
    }
    guard let api = router?.session?.api else { return notRun(nothing) }
    let post: Post
    let found = await find(id, api)
    guard asking == turn else { return .cancelled }   // left meanwhile
    switch found {
    case .post(let p): post = p
    case .missing: return open(tr("\(nothing)：找不到这条动态，已打开圈子", "\(nothing): the post can't be found; opened circles"))
    case .unreachable: return notRun(tr("\(nothing)：连不上服务器，稍后再试", "\(nothing): can't reach the server, try again later"))
    }
    if isLike, post.likes.mine { return notRun(tr("这条已经赞过了，没有改动", "You already liked this post; nothing changed")) }
    if !isLike {
      let read = try? await api.send(.get(Endpoint.Circles.comments(id)), as: PostComments.self)
      guard asking == turn else { return .cancelled }
      guard let theirs = read else {
        return notRun(tr("\(nothing)：连不上服务器，稍后再试", "\(nothing): can't reach the server, try again later"))
      }
      if theirs.comments.contains(where: { $0.user.isSelf && $0.body == text }) {
        return notRun(tr("这条动态下已经有你同样的评论，没有再发", "Your same comment is already under this post; not posted again"))
      }
    }

    let who = post.user.isSelf ? tr("你自己", "yourself") : post.user.shownName
    let target = [who, post.date, post.title].filter { !$0.isEmpty }.joined(separator: " · ")
    let seen = tr("圈子里的人看得到。", "People in your circle can see it.")
    let ok = await ask(PendingConfirm(
      action: action,
      title: isLike ? tr("给这条动态点赞？", "Like this post?") : tr("发表这条评论？", "Post this comment?"),
      message: isLike ? "\(target)\n\n\(seen)" : "\(target)\n\n「\(text)」\n\n\(seen)",
      button: isLike ? tr("点赞", "Like") : tr("发表评论", "Post comment")), turn: turn)
    guard ok else { return .cancelled }

    /// Not known whether it is there: never sent again, the post itself shows it.
    func unclear() -> Outcome {
      router?.openCircle(circleId: circle, postId: id, openFeed: true)
      return failed(isLike ? tr("没收到明确回应，不确定有没有点上，先看看这条动态", "No clear answer, so the like may or may not be there; check the post")
        : tr("没收到明确回应，不确定有没有发出去，先看看这条动态再发", "No clear answer, so the comment may or may not be there; check the post before posting again"))
    }

    do {
      if isLike {
        // PUT sets the like and never takes one away, however often it arrives
        let r = try await api.json(APIRequest(method: .put, path: Endpoint.Circles.like(id)))
        guard r["mine"] as? Bool == true else { return unclear() }   // only the server's own word counts
        wrote()
        return done(tr("已点赞", "Liked"))
      }
      // one id for this yes: the request may be repeated on a bad connection, the comment is written once
      struct Body: Encodable { let body: String; let client_id: String }   // swiftlint:disable:this identifier_name
      let c = try await api.send(.json(.post, Endpoint.Circles.comments(id), Body(body: text, client_id: UUID().uuidString.lowercased()), idempotent: true),
                                 as: Comment.self)
      guard c.id > 0, c.user.isSelf, c.body == text else { return unclear() }
      wrote()
      return done(tr("评论已发表", "Comment posted"))
    } catch {
      switch error as? APIError {   // the server said no; anything else says nothing about the write
      case let e? where e.refused: return failed(tr("\(nothing)：\(e.userMessage)", "\(nothing): \(e.userMessage)"))
      default: return unclear()
      }
    }
  }

  private struct PostComments: Decodable { let comments: [Comment] }

  // MARK: - helpers

  /// What a write in the user's own data will do, when the card has no words of its own for it.
  private static func question(_ kind: JarvisActionKind, _ a: JarvisDoAction) -> String {
    guard a.confirmTextZh ?? a.confirmTextEn == nil else { return a.confirmMessage }
    if kind == .bedtimeGoalSet, let t = a.params["target_bedtime"]?.string {
      return tr("把入睡目标改成 \(t)？", "Change the bedtime goal to \(t)?")
    }
    return a.confirmMessage
  }

  private func done(_ text: String) -> Outcome {
    JarvisHaptics.notice.notificationOccurred(.success)
    router?.show(text)
    return .succeeded(toast: text)
  }

  private func failed(_ text: String) -> Outcome {
    JarvisHaptics.notice.notificationOccurred(.warning)
    router?.show(text)
    return .failed(message: text)
  }

  private func notRun(_ text: String) -> Outcome {
    router?.show(text)
    return .notRun(message: text)
  }

  private func onlyOpened(_ page: String?, or other: String, card: JSONValue?, _ text: String) -> Outcome {
    router?.open(page: page.flatMap { JarvisRouter.isKnownPage($0) ? $0 : nil } ?? other, card: card)
    return notRun(text)
  }

  /// The user's records changed: pages showing them refresh.
  private func wrote() {
    NotificationCenter.default.post(name: JarvisRouter.wroteNotification, object: nil)
    let sync = router?.session?.sync
    Task { await sync?.refresh(.changes) }
  }

  private func fallback(page: String?, card: JSONValue?) -> Outcome {
    if let fb = page, !fb.isEmpty, JarvisRouter.isKnownPage(fb) {
      router?.open(page: fb, card: card)
      router?.show(tr("这个版本还不能直接执行，已打开对应页面", "This version can't do that by itself; opened the matching page"))
      return .unsupported(fallbackOpened: true)
    }
    router?.show(tr("请升级 Watch2Whoop 以使用此快捷操作", "Update Watch2Whoop to use this action"))
    return .unsupported(fallbackOpened: false)
  }

  private func ask(_ question: PendingConfirm, turn: UUID) async -> Bool {
    guard asking == turn, pendingConfirm == nil else { return false }
    if let confirmHandler { return await confirmHandler(question) && asking == turn }
    return await withCheckedContinuation { cont in
      var done = false
      var q = question
      q.resolve = { [weak self] ok in
        guard !done else { return }
        done = true
        self?.pendingConfirm = nil
        cont.resume(returning: ok)
      }
      pendingConfirm = q
    }
  }
}
