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

/// Executes Jarvis `do` actions and SSE `navigate` events with confirmation gating and safe fallback
/// (docs/jarvis-actions-design.md §3.3).
@MainActor
final class JarvisActionExecutor: ObservableObject {
  enum ActionSource: Equatable {
    case chatCard
    case cockpitCard
    case inboxCard(Int)
    case navigate
  }

  enum Outcome: Equatable {
    case succeeded(toast: String?)
    case cancelled
    case unsupported(fallbackOpened: Bool)
    case failed(message: String)
  }

  struct PendingConfirm: Identifiable {
    let id = UUID()
    let action: JarvisDoAction
    let title: String
    let message: String
    private let resolve: (Bool) -> Void

    init(action: JarvisDoAction, title: String, message: String, resolve: @escaping (Bool) -> Void) {
      self.action = action
      self.title = title
      self.message = message
      self.resolve = resolve
    }

    func approve() { resolve(true) }
    func cancel() { resolve(false) }
  }

  private static let log = Logger(subsystem: "org.watch2whoop.native", category: "JarvisActions")

  @Published var pendingConfirm: PendingConfirm?
  private weak var router: JarvisRouter?

  /// Injectable confirmation handler for tests; nil uses the native confirmation dialog (`pendingConfirm`).
  var confirmHandler: ((JarvisDoAction) async -> Bool)?
  /// Injectable sync trigger for tests; nil triggers `HealthSyncService.shared.syncNow()` and `session.sync.refresh(.changes)`.
  var syncRunner: (() async -> Bool)?
  /// Callback for Phase 2c inbox receipt reporting (`POST /v1/users/me/cards/inbox/{id}/act`).
  var onInboxAct: ((Int, String, Outcome) async -> Void)?

  init(router: JarvisRouter? = nil) {
    self.router = router
  }

  func attach(router: JarvisRouter) {
    self.router = router
  }

  /// Runs a `do` action from a chat card, cockpit reply card, or inbox card.
  @discardableResult
  func run(_ action: JarvisDoAction, card: JSONValue? = nil, source: ActionSource = .chatCard) async -> Outcome {
    if action.confirm {
      let ok = await confirmAction(action)
      if !ok {
        await reportInbox(source: source, action: action.action, outcome: .cancelled)
        return .cancelled
      }
    }

    guard let kind = action.kind else {
      Self.log.debug("Unsupported Jarvis action: \(action.action, privacy: .public)")
      let outcome = fallback(page: action.fallbackPage, card: card)
      await reportInbox(source: source, action: action.action, outcome: outcome)
      return outcome
    }

    let outcome = await execute(kind, params: action.params, fallbackPage: action.fallbackPage, card: card)
    await reportInbox(source: source, action: action.action, outcome: outcome)
    return outcome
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

  private func execute(_ kind: JarvisActionKind, params: JSONValue, fallbackPage: String?, card: JSONValue?) async -> Outcome {
    switch kind {
    case .workoutStart:
      router?.openTrainingRoute(.session, startTimer: true)
      JarvisHaptics.light.impactOccurred()
      let msg = tr("已打开今日训练", "Opened today's workout")
      router?.show(msg)
      return .succeeded(toast: msg)

    case .syncStart:
      let syncing = tr("正在同步健康数据…", "Syncing health data…")
      router?.show(syncing)
      let ok: Bool
      if let syncRunner {
        ok = await syncRunner()
      } else {
        _ = await HealthSyncService.shared.syncNow()
        await router?.session?.sync.refresh(.changes)
        ok = true
      }
      JarvisHaptics.notice.notificationOccurred(ok ? .success : .warning)
      if ok {
        let done = tr("同步完成", "Sync complete")
        router?.show(done)
        return .succeeded(toast: done)
      }
      let err = tr("同步未完成，请稍后重试", "Sync didn't finish; try again shortly")
      router?.show(err)
      return .failed(message: err)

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

    case .circleOpen:
      let circleId = params["circle_id"]?.int
      let postId = params["post_id"]?.int
      router?.openCircle(circleId: circleId, postId: postId, openFeed: false)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .circleFeedOpen:
      let circleId = params["circle_id"]?.int
      let postId = params["post_id"]?.int
      router?.openCircle(circleId: circleId, postId: postId, openFeed: true)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .bedtimeGoalSet:
      let target = params["target_bedtime"]?.string
      let wake = params["target_wake"]?.string
      let pace = params["pace_min_per_step"]?.int ?? BedtimeGoal.defaultPace
      if let target, BedtimeGoal.toOff(target) != nil, let session = router?.session {
        let tz = TimeZone(identifier: TrendsStore.timezone(session)) ?? .current
        let validWake = wake.flatMap { BedtimeGoal.toOff($0) != nil ? $0 : nil }
        let body = BedtimeGoal.body(target: target, wake: validWake, pace: pace)
        do {
          _ = try BedtimeGoal.write(session.db, queue: session.sync.queue, body: body, tz: tz)
          CoachLocal.refresh(session: session, day: LocalDay.string(Date(), tz), userToday: nil)
          NotificationCenter.default.post(name: JarvisRouter.wroteNotification, object: nil)
          Task { await session.sync.refresh(.changes) }
          JarvisHaptics.notice.notificationOccurred(.success)
          let msg = tr("已更新入睡目标（\(target)）", "Bedtime goal updated (\(target))")
          router?.show(msg)
          return .succeeded(toast: msg)
        } catch {
          let err = tr("更新入睡目标失败", "Couldn't update bedtime goal")
          router?.show(err)
          return .failed(message: err)
        }
      }
      router?.open(page: fallbackPage.flatMap { JarvisRouter.isKnownPage($0) ? $0 : nil } ?? "bedtime_goal", card: card)
      return .succeeded(toast: nil)

    case .reminderDismiss:
      let reminderId = params["reminder_id"]?.int ?? params["id"]?.int
      if let reminderId, let session = router?.session {
        TodayStore.setReminder(reminderId, status: "dismissed", in: session)
        NotificationCenter.default.post(name: JarvisRouter.wroteNotification, object: nil)
        JarvisHaptics.notice.notificationOccurred(.success)
        let msg = tr("已关闭提醒", "Reminder dismissed")
        router?.show(msg)
        return .succeeded(toast: msg)
      }
      router?.open(page: fallbackPage.flatMap { JarvisRouter.isKnownPage($0) ? $0 : nil } ?? "today.details", card: card)
      return .succeeded(toast: nil)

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

    case .foodScanPhoto:
      router?.detail = nil
      router?.sheet = .mealPhoto
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .groceryScanReceipt:
      router?.open(page: "food.shopping", card: card)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)

    case .circleLike, .circleComment:
      let circleId = params["circle_id"]?.int
      let postId = params["post_id"]?.int
      router?.openCircle(circleId: circleId, postId: postId, openFeed: true)
      JarvisHaptics.light.impactOccurred()
      return .succeeded(toast: nil)
    }
  }

  private func fallback(page: String?, card: JSONValue?) -> Outcome {
    if let fb = page, !fb.isEmpty, JarvisRouter.isKnownPage(fb) {
      router?.open(page: fb, card: card)
      router?.show(tr("已为你打开对应页面", "Opened the matching page"))
      return .unsupported(fallbackOpened: true)
    }
    router?.show(tr("请升级 Watch2Whoop 以使用此快捷操作", "Update Watch2Whoop to use this action"))
    return .unsupported(fallbackOpened: false)
  }

  private func confirmAction(_ action: JarvisDoAction) async -> Bool {
    if let confirmHandler { return await confirmHandler(action) }
    return await withCheckedContinuation { cont in
      var done = false
      let finish: (Bool) -> Void = { [weak self] ok in
        guard !done else { return }
        done = true
        self?.pendingConfirm = nil
        cont.resume(returning: ok)
      }
      pendingConfirm = PendingConfirm(
        action: action,
        title: tr("确认操作", "Confirm action"),
        message: action.confirmMessage,
        resolve: finish
      )
    }
  }

  private func reportInbox(source: ActionSource, action: String, outcome: Outcome) async {
    guard case .inboxCard(let id) = source else { return }
    await onInboxAct?(id, action, outcome)
  }
}
