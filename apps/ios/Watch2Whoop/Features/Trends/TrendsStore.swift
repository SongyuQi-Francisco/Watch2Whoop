import Foundation
import GRDB

/// Document keys of the Trends tab (table `docs`). `end` nil = ending on the user's today, so today's keys stay the same
/// from day to day (the page's cache keys work the same way).
enum TrendsDocs {
  static func trends(_ days: Int, end: String?) -> String { "trends:\(days)" + (end.map { ":\($0)" } ?? "") }
  static func vo2max(_ end: String?) -> String { "trends.vo2max:\(end ?? "")" }
  static func sleepDetails(_ end: String?) -> String { "trends.sleepdetails:\(end ?? "")" }
  static func sleepNights(_ end: String?) -> String { "trends.nights:\(end ?? "")" }

  static func fetches(days: Int, end: String?) -> [DocFetch] {
    [DocFetch(trends(days, end: end), Endpoint.trends(days: days, end: end)),
     DocFetch(vo2max(end), Endpoint.vo2max(end: end)),
     DocFetch(sleepDetails(end), Endpoint.sleepDetails(end: end))]
  }
}

/// The ranges of the range control (the page's five). 「今天」 (#357) is one day: its
/// metric list reads the 61-day document (the day plus its 60-day baseline window, `TodayParams.trendsDays`).
enum TrendRange: Int, CaseIterable, Identifiable {
  case today = 1, week = 7, month = 30, quarter = 90, halfYear = 180, year = 365
  var id: Int { rawValue }
  var label: String {
    switch self {
    case .today: return tr("今天", "Today")
    case .week: return tr("7 天", "7 d")
    case .month: return tr("30 天", "30 d")
    case .quarter: return tr("90 天", "90 d")
    case .halfYear: return tr("180 天", "180 d")
    case .year: return tr("365 天", "365 d")
    }
  }

  /// `days` of the `/trends` document this range draws.
  var docDays: Int { self == .today ? TodayParams.trendsDays : rawValue }
}

/// A link into the 身体 tab from elsewhere (a Jarvis card, a row of 全部功能): its level 2 in one mode (指标 · 睡眠 · 报告),
/// up to today. 2.1.0: the day's full list lives on 今天 → 今日详情, so nothing switches tabs to show a day any more.
@MainActor
final class TrendsLink: ObservableObject {
  static let shared = TrendsLink()

  struct Request: Equatable {
    /// nil = the user's today.
    var end: String?
    /// nil = keep the tab's range.
    var range: TrendRange?
    var mode: TrendsView.Mode = .metrics
    /// When set in `.metrics` mode, push directly to that metric's level-3 page.
    var metric: String? = nil
  }

  @Published private(set) var pending: Request?

  /// This mode (optionally ending on `end`, with `range`, and opening `metric`).
  func open(mode: TrendsView.Mode, end: String? = nil, range: TrendRange? = nil, metric: String? = nil) {
    pending = Request(end: end, range: range, mode: mode, metric: metric)
  }

  /// The pending request, once.
  func take() -> Request? {
    defer { pending = nil }
    return pending
  }
}

/// One read of the local database: the range's documents and the phone's own status cards for the end date.
struct TrendsSnapshot: Equatable {
  var trends: DocRecord?
  var local: DocRecord?
  var vo2: DocRecord?
  var sleep: DocRecord?
  /// The server's own range document when the phone's is shown: `training_sessions` is the server's only.
  var server: DocRecord?

  /// The page this snapshot draws (nil until the range's document is cached).
  static func page(_ s: TrendsSnapshot) -> TrendsPage? {
    guard let json = s.trends?.json, var data = TrendsData(json: json) else { return nil }
    if data.trainingSessions == nil { data.trainingSessions = TrendsData.sessions(s.server?.json) }
    return TrendsPage(data: data, local: TrendsLocal.Output(json: s.local?.json), vo2: s.vo2?.json, sleep: s.sleep?.json)
  }

  /// The phone's own documents instead of the server's when package `series` is primary (M3, `SeriesLocal`).
  static func read(_ db: Database, days: Int, end: String?, endDay: String?) throws -> TrendsSnapshot {
    var s = TrendsSnapshot()
    s.trends = try SeriesLocal.shown(db, server: TrendsDocs.trends(days, end: end), local: SeriesLocal.trendsKey(days, end: end))
    if s.trends?.key != TrendsDocs.trends(days, end: end) { s.server = try DocRecord.fetchOne(db, key: TrendsDocs.trends(days, end: end)) }
    let day = end ?? endDay ?? (s.trends?.json?["end"] as? String).map { String($0.prefix(10)) }
    if let day { s.local = try DocRecord.fetchOne(db, key: TrendsLocal.docKey(day)) }
    s.vo2 = try SeriesLocal.shown(db, server: TrendsDocs.vo2max(end), local: SeriesLocal.vo2Key(end))
    s.sleep = try SeriesLocal.shown(db, server: TrendsDocs.sleepDetails(end), local: SeriesLocal.detailsKey(end))
    return s
  }
}

/// What the metrics view draws.
struct TrendsPage: Equatable {
  var data: TrendsData
  var status: TrendStatus
  var localCount: Int
  /// Fitness level from the VO₂max endpoint (same-age, same-sex percentile).
  var fitness: String?
  var regularity: Regularity?

  struct Regularity: Equatable {
    var pct7: Double?
    var pct30: Double?
    /// Bedtime → wake per night, minutes after 18:00 (the page's regularity bars).
    var nights: [ClosedRange<Double>]
  }

  init(data: TrendsData, local: TrendsLocal.Output?, vo2: [String: Any]?, sleep: [String: Any]?) {
    self.data = data
    let merged = TrendsLocal.merge(server: data.status, local: local)
    status = TrendStatus(status: merged.status, local: merged.keys)
    localCount = merged.keys.count
    if let level = vo2?["level"] as? String {
      let names = ["excellent": tr("优秀", "Excellent"), "good": tr("良好", "Good"), "average": tr("中等", "Average"),
                   "fair": tr("一般", "Fair"), "poor": tr("较差", "Poor")]
      fitness = names[level].map { tr("体能 \($0)", "Fitness \($0)") }
    }
    if let s = sleep, s["consistency_pct_7d"] != nil || s["consistency_pct_30d"] != nil {
      let off = { (iso: String) -> Double? in
        let t = Array(iso)
        guard t.count >= 16, let h = Int(String(t[11...12])), let m = Int(String(t[14...15])) else { return nil }
        let x = Double(h * 60 + m)
        let evening: Double = 1080   // 18:00 → 0
        return x < evening ? x + 360 : x - evening
      }
      let nights: [ClosedRange<Double>] = ((s["nights"] as? [[String: Any]]) ?? []).compactMap { n in
        guard let bs = n["bedtime"] as? String, let ws = n["wake_time"] as? String, let b = off(bs), let w = off(ws) else { return nil }
        let end: Double = Swift.max(b + 10, w)
        return b...end
      }
      regularity = Regularity(pct7: TodayModel.num(s["consistency_pct_7d"]), pct30: TodayModel.num(s["consistency_pct_30d"]), nights: nights)
    }
  }
}

/// The Trends tab's state: reads the local database first (the cached `/trends` document and the phone's own status
/// cards), refreshes the documents through `DocPuller`, then recomputes the local status cards off the main thread.
@MainActor
final class TrendsStore: ObservableObject {
  @Published private(set) var page: TrendsPage?
  @Published private(set) var loading = false
  @Published private(set) var offline = false
  @Published private(set) var range: TrendRange
  /// Last day of the range; nil = the user's today.
  @Published private(set) var end: String?
  @Published private(set) var userToday: String?

  private var cancellable: AnyDatabaseCancellable?
  private weak var session: AccountSession?
  /// The range picked in this run of the app (kept while the app runs). 2.0.1: a fresh launch starts on 30 days, the
  /// range of the 身体 hero (`05-body`, 「近 30 天」). Metric pages keep their own range (`remember` off).
  static var sessionRange: TrendRange = .month

  /// Whether a range picked here is the one the 身体 tab starts with next time (off for a metric page's own switch).
  private let remember: Bool
  /// Someone else's range (a metric page of the read-only view): their documents, in that view's memory only. No database,
  /// no local status cards, no local series: their numbers are the server's copy.
  private let member: MemberViewStore?

  /// `range` nil = the range picked last in this run; `end` = the range's last day (nil = the user's today).
  init(session: AccountSession? = nil, range: TrendRange? = nil, end: String? = nil, remember: Bool = true) {
    self.remember = remember
    self.member = nil
    self.range = range ?? Self.sessionRange
    self.end = end
    // frame-meter runs (PerfProbe): `W2W_PERF_TRENDS_DAYS=365` picks the range
    if remember, PerfProbe.enabled, let n = ProcessInfo.processInfo.environment["W2W_PERF_TRENDS_DAYS"].flatMap(Int.init),
       let r = TrendRange(rawValue: n) {
      self.range = r
    }
    if let session { observe(session) }
  }

  /// Someone else's range, read through `member` (MemberViewStore: GET-only, their path, the `readable` allow-list).
  init(member: MemberViewStore, range: TrendRange, end: String?) {
    self.remember = false
    self.member = member
    self.range = range
    self.end = end
    self.userToday = member.today
    self.loading = true   // nothing cached on the phone: a spinner until their range is in, never 「暂无」 first
  }

  /// Someone else's store has nothing to observe: it counts as observing, so no page starts my own observation on it.
  var isObserving: Bool { cancellable != nil || member != nil }

  func observe(_ session: AccountSession) {
    self.session = session
    if userToday == nil, let cur = try? session.db.doc(DocKey.todayCurrent) { userToday = TodaySnapshot.dateOf(cur) }
    let days = range.docDays, end = self.end, endDay = end ?? userToday
    cancellable?.cancel()
    // Parsing a year of 37 series happens in `map`, off the main thread (except the first, synchronous value).
    let observation = ValueObservation.tracking { db in try TrendsSnapshot.read(db, days: days, end: end, endDay: endDay) }
      .removeDuplicates()
      .map(TrendsSnapshot.page)
    let apply: (TrendsPage?) -> Void = { [weak self] p in
      guard let self, p != self.page else { return }
      self.page = p
    }
    if remember {
      // the 身体 tab: the cached range in its first frame
      cancellable = observation.start(in: session.db.writer, scheduling: .immediate, onError: { _ in }, onChange: apply)
    } else {
      // a metric page: even the first value is read and parsed off the main thread, a frame later. It appears while its
      // level zooms out of the door, and two synchronous parses there cost 6–11 frames of the zoom (2.1.0, PR #474).
      cancellable = observation.start(in: session.db.writer, scheduling: .async(onQueue: .main), onError: { _ in }, onChange: apply)
    }
  }

  func setRange(_ r: TrendRange) {
    if member != nil {
      guard r != range else { return }
      range = r
      Task { await refresh() }
      return
    }
    guard r != range, let session else { return }
    range = r
    if remember { Self.sessionRange = r }
    observe(session)
    Task { await refresh() }
  }

  /// A request of `TrendsLink`: range and end date at once, one reload.
  func apply(_ r: TrendsLink.Request) {
    let d = (r.end == userToday) ? nil : r.end
    let newRange = r.range ?? range
    guard newRange != range || d != end else { return }
    range = newRange
    Self.sessionRange = newRange
    end = d
    guard let session else { return }
    observe(session)
    Task { await refresh() }
  }

  /// End the range on `day` (nil or the user's today = today).
  func select(_ day: String?) {
    let d = (day == userToday) ? nil : day
    guard d != end, let session else { return }
    end = d
    observe(session)
    Task { await refresh() }
  }

  /// The range's documents from the server, then the phone's own status cards and (package `series` on) its own series.
  func refresh() async {
    if let member { return await refresh(member) }
    guard let session else { return }
    loading = true
    let days = range.docDays, end = self.end
    let out = await DocPuller(api: session.api, db: session.db).pull(TrendsDocs.fetches(days: days, end: end))
    offline = out.offline
    loading = false
    computeLocal()
    SeriesLocal.refresh(session: session, [.trends(days: days, end: end), .vo2(end: end), .details(end: end)], userToday: userToday)
  }

  /// Someone else's range: the same three documents, from the server, kept in the view's memory.
  private func refresh(_ m: MemberViewStore) async {
    loading = true
    let days = range.docDays, e = end, u = m.user
    let t = Endpoint.trends(days: days, end: e, user: u), v = Endpoint.vo2max(end: e, user: u), s = Endpoint.sleepDetails(end: e, user: u)
    await m.load([t, v, s])
    guard days == range.docDays, e == end else { return }   // the range changed while this one loaded
    loading = false
    offline = m.state(t) == .offline
    let p = m.json(t).flatMap(TrendsData.init(json:)).map { TrendsPage(data: $0, local: nil, vo2: m.json(v), sleep: m.json(s)) }
    if p != page { page = p }
  }

  /// The phone's own status cards for the end date (`TrendsStore.computeLocal(session:day:)`).
  private func computeLocal() {
    guard let session, let day = end ?? page?.data.end ?? userToday else { return }
    Self.computeLocal(session: session, day: day)
  }

  private static var computing: Set<String> = []

  /// TrendsLocal off the main thread, once at a time per day; the bundle is only loaded when the phone has score rows.
  /// Shared by Trends and the Today tab's 今日核心 / 需要注意 (#357).
  static func computeLocal(session: AccountSession, day: String) {
    guard !computing.contains(day) else { return }
    let hasRows = (try? session.db.writer.read { db in
      try Bool.fetchOne(db, sql: "SELECT EXISTS (SELECT 1 FROM daily_scores LIMIT 1) OR EXISTS (SELECT 1 FROM daily_metrics WHERE metric = 'heart_rate_variability_sdnn' LIMIT 1)")
    }) ?? false
    guard hasRows else { return }
    computing.insert(day)
    let db = session.db, tz = TrendsStore.timezone(session)
    Task.detached(priority: .utility) {
      defer { Task { @MainActor in TrendsStore.computing.remove(day) } }
      guard let rt = try? OpenBodyScoreRuntime.builtin() else { return }
      _ = try? TrendsLocal.run(db: db, runtime: rt, end: day, tz: tz)
    }
  }

  /// The user's time zone from the today document (the server's), else the phone's.
  static func timezone(_ session: AccountSession) -> String {
    if let j = (try? session.db.doc(DocKey.todayCurrent))??.json, let tz = (j["user"] as? [String: Any])?["timezone"] as? String {
      return tz
    }
    return TimeZone.current.identifier
  }
}
