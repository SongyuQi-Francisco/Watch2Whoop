import Combine
import Foundation
import GRDB

/// Document keys of the Today tab (table `docs`), next to N0's `today:<date>` / `today:current`.
enum TodayDocs {
  static func activity(_ day: String) -> String { "today.activity:\(day)" }
  static func coach(_ day: String) -> String { "today.coach:\(day)" }
  /// The strain coach a page draws: the phone's when computed (M4 primary), with the server's day curve and forecast,
  /// which only the server has (#448; for days the phone scored the curve says `not_computed`).
  static func coach(local: [String: Any]?, server: [String: Any]?) -> [String: Any]? {
    guard var l = local else { return server }
    for k in ["day_curve", "forecast"] { if let v = server?[k] { l[k] = v } }
    return l
  }
  static func monitor(_ day: String) -> String { "today.monitor:\(day)" }
  static func sleepCoach(_ day: String) -> String { "today.sleepcoach:\(day)" }
  static let memory = "memory:me"
  static let sync = "sync:overview"
  /// `GET /sync/missing-days` (the sync center's 「缺 N 天」 list), for the capsule's 「缺N天」.
  static let missing = "sync:missing"
  static let circles = "circles:overview"
  static func days(_ month: String) -> String { "days:\(month)" }
  static func sleepNight(_ day: String?) -> String { "sleep:night:\(day ?? "latest")" }
  static func explain(_ kind: String, _ key: String, _ day: String?) -> String { "explain:\(kind):\(key):\(day ?? "")" }
  static let weightRecent = "weight:recent"

  /// What a refresh of `day` pulls besides the today document. Undated views (status cards, sync, circles) only on today.
  static func fetches(day: String, isToday: Bool, circles: Bool, muscle: Bool = false) -> [DocFetch] {
    // the day's 61-day Trends document (需要注意, 今日核心; #357): the same key Trends' 「今天」 reads
    let end = isToday ? nil : day
    var f = [
      DocFetch(activity(day), Endpoint.dayActivity(day)),
      DocFetch(coach(day), Endpoint.strainCoach(day)),
      DocFetch(monitor(day), Endpoint.healthMonitor(day)),
      DocFetch(TrendsDocs.trends(TodayParams.trendsDays, end: end), Endpoint.trends(days: TodayParams.trendsDays, end: end)),
    ]
    if isToday {
      f.append(DocFetch(memory, Endpoint.memory()))
      f.append(DocFetch(sync, Endpoint.syncOverview()))
      f.append(DocFetch(missing, .get(Endpoint.syncMissingDays)))
      f.append(DocFetch(BedtimeGoal.serverKey, Endpoint.sleepGoal()))   // its `settings` feed the phone's sleep coach
      if circles { f.append(DocFetch(TodayDocs.circles, Endpoint.friendsOverview)) }
      if muscle { f.append(DocFetch(RecordDocs.muscle, RecordAPI.muscle)) }   // the small muscle map (flag muscle_load)
    }
    return f
  }
}

/// What one read of the local database gives the Today tab (compared before redrawing).
struct TodaySnapshot: Equatable {
  var docs: [String: DocRecord] = [:]
  var day: String?
  var local: DailyScore?
  var localPrev: DailyScore?

  /// The today document, then the day's other views. One read, so the page never draws half old, half new.
  static func read(_ db: Database, date: String?) throws -> TodaySnapshot {
    var s = TodaySnapshot()
    let mainKey = date.map(DocKey.today) ?? DocKey.todayCurrent
    if let main = try DocRecord.fetchOne(db, key: mainKey) { s.docs[mainKey] = main }
    s.day = date ?? (s.docs[mainKey].flatMap(Self.dateOf))
    var keys = [TodayDocs.memory, TodayDocs.sync, TodayDocs.missing, TodayDocs.circles, RecordDocs.muscle]
    if let d = s.day { keys += [TodayDocs.activity(d), TodayDocs.coach(d), TodayDocs.monitor(d), TodayDocs.sleepCoach(d), TrendsLocal.docKey(d)] }
    for r in try DocRecord.fetchAll(db, keys: keys) { s.docs[r.key] = r }
    // the 61-day Trends document under its server key: the phone's own when package `series` is primary (M3)
    let trendsKey = TrendsDocs.trends(TodayParams.trendsDays, end: date)
    s.docs[trendsKey] = try SeriesLocal.shown(db, server: trendsKey, local: SeriesLocal.trendsKey(TodayParams.trendsDays, end: date))
    if let d = s.day {
      // the phone's coach blocks (M4) when package `coach` is primary and they have been computed
      if let l = try CoachLocal.shownCoach(db, day: d) { s.docs[l.key] = l }
      // the phone's reminders (M6) when package `rules` is primary and the day has been evaluated
      if RulesStage.mode(db) == .primary, let r = try DocRecord.fetchOne(db, key: RulesStage.localKey(d)) { s.docs[r.key] = r }
      s.local = try DailyScore.filter(Column("date") == d && Column("origin") == "app").fetchOne(db)
      s.localPrev = try DailyScore.filter(Column("date") == LocalDay.add(d, -1) && Column("origin") == "app").fetchOne(db)
    }
    return s
  }

  /// `"date"` of a today document.
  static func dateOf(_ r: DocRecord) -> String? { r.json?["date"] as? String }
}

/// The Today tab's state: observes the local database (first value synchronously, so cached data is on screen in the
/// first frame), refreshes through the sync layer, and keeps the selected day (nil = the user's today).
@MainActor
final class TodayStore: ObservableObject {
  @Published private(set) var model: TodayModel = .empty
  @Published private(set) var hasData = false
  @Published private(set) var date: String?
  /// The user's own today (from the current today document).
  @Published private(set) var userToday: String?

  private var cancellable: AnyDatabaseCancellable?
  private weak var session: AccountSession?

  /// With the session the first read happens here, so the page's first body already has the cached numbers (one layout
  /// pass instead of an empty one followed by a full one).
  init(session: AccountSession? = nil) {
    if let session { observe(session) }
  }

  var isObserving: Bool { cancellable != nil }

  /// Starts (or restarts, after a date change) the observation. Synchronous first value.
  func observe(_ session: AccountSession) {
    self.session = session
    if userToday == nil, let cur = try? session.db.doc(DocKey.todayCurrent) { userToday = TodaySnapshot.dateOf(cur) }
    let date = self.date, circlesOn = session.circlesTab, muscleOn = session.flags.contains("muscle_load")
    let known = userToday
    cancellable?.cancel()
    // The documents' JSON and the model are built in the observation's own queue, off the main thread (2.0.1: a sync
    // landing while the page scrolls or a tab opens no longer costs frames); only the first value, for the first frame,
    // is built here synchronously.
    cancellable = ValueObservation.tracking { db in try TodaySnapshot.read(db, date: date) }
      .removeDuplicates()
      .map { snap in Self.build(snap, date: date, userToday: known, circlesOn: circlesOn, muscleOn: muscleOn) }
      .start(in: session.db.writer, scheduling: .immediate, onError: { _ in }, onChange: { [weak self] built in
        self?.apply(built)
      })
  }

  func stop() {
    cancellable?.cancel()
    cancellable = nil
  }

  /// One database change, ready to show: the model of the day, and what the store keeps from the snapshot.
  struct Built {
    let model: TodayModel
    /// The day of the today document (= the user's today when no date is selected).
    let day: String?
    let hasMain: Bool
  }

  private func apply(_ b: Built) {
    if date == nil, let d = b.day { userToday = d }
    if b.model != model { model = b.model }
    if !hasData && b.hasMain {
      hasData = true
      PerfProbe.shared.firstData()
    }
  }

  /// The page's model from one snapshot. Pure (no store state), so it runs in the observation's queue.
  nonisolated static func build(_ s: TodaySnapshot, date: String?, userToday known: String?, circlesOn: Bool, muscleOn: Bool) -> Built {
    let mainKey = date.map(DocKey.today) ?? DocKey.todayCurrent
    let userToday = date == nil ? (s.day ?? known) : known
    // M4 primary: the phone's strain target, health monitor and the today document's `scores` / `sleep` blocks
    let local = s.day.flatMap { s.docs[CoachLocal.coachKey($0)]?.json }
    var today = s.docs[mainKey]?.json
    if let l = local, var t = today, t["date"] as? String == l["date"] as? String {
      for k in ["scores", "sleep"] { if let v = l[k] { t[k] = v } }
      today = t
    }
    // M6 primary: the phone's reminders of the day (its own evaluation, statuses kept locally until the server has them)
    if let d = s.day, let r = s.docs[RulesStage.localKey(d)]?.json, var t = today, t["date"] as? String == d,
       let items = r["reminders"] as? [[String: Any]] {
      t["reminders"] = RulesStage.localized(items)
      today = t
    }
    let inp = TodayInputs(
      today: today, activity: s.day.flatMap { s.docs[TodayDocs.activity($0)]?.json },
      coach: TodayDocs.coach(local: local?["strain_coach"] as? [String: Any], server: s.day.flatMap { s.docs[TodayDocs.coach($0)]?.json }),
      monitor: (local?["health_monitor"] as? [String: Any]) ?? s.day.flatMap { s.docs[TodayDocs.monitor($0)]?.json },
      memory: s.docs[TodayDocs.memory]?.json, sync: s.docs[TodayDocs.sync]?.json, circles: s.docs[TodayDocs.circles]?.json,
      missing: s.docs[TodayDocs.missing]?.json,
      localDay: s.local, localPrev: s.localPrev, userToday: userToday, circlesOn: circlesOn,
      trends: s.docs[TrendsDocs.trends(TodayParams.trendsDays, end: date)]?.json,
      trendsLocal: s.day.flatMap { s.docs[TrendsLocal.docKey($0)]?.json },
      sleepCoach: (local?["sleep_coach"] as? [String: Any]) ?? s.day.flatMap { s.docs[TodayDocs.sleepCoach($0)]?.json },
      muscle: muscleOn ? s.docs[RecordDocs.muscle]?.json : nil)
    return Built(model: TodayModel(inp), day: s.day, hasMain: s.docs[mainKey] != nil)
  }

  /// Look back at `day` (nil or the user's today = today).
  func select(_ day: String?) {
    let d = (day == userToday) ? nil : day
    guard d != date, let session else { return }
    date = d
    hasData = false
    observe(session)
    Task { await refresh() }
  }

  /// Pull to refresh / on appear: the today document through the coordinator (status line, offline queue), the other
  /// views in parallel; then the phone's own scores when it has raw data.
  func refresh() async {
    guard let session else { return }
    let date = self.date
    let known = date ?? userToday
    let puller = DocPuller(api: session.api, db: session.db)
    let circles = session.circlesTab, muscle = session.flags.contains("muscle_load")
    if let day = known {
      async let main: Void = session.sync.refresh(.today(date: date))
      async let rest = puller.pull(TodayDocs.fetches(day: day, isToday: date == nil, circles: circles, muscle: muscle))
      _ = await (main, rest)
    } else {
      await session.sync.refresh(.today(date: nil))
      if let cur = try? session.db.doc(DocKey.todayCurrent), let day = TodaySnapshot.dateOf(cur) {
        userToday = day
        _ = await puller.pull(TodayDocs.fetches(day: day, isToday: true, circles: circles, muscle: muscle))
      }
    }
    scoreLocally()
    // the phone's own status cards for the day (今日核心 / 需要注意), in the background like Trends
    if let day = date ?? userToday {
      TrendsStore.computeLocal(session: session, day: day)
      CoachLocal.refresh(session: session, day: day, userToday: userToday)   // M4: coach blocks, the night's detail
      pullSleepCoach(session: session, day: day)
    }
    SeriesLocal.refresh(session: session, [.trends(days: TodayParams.trendsDays, end: date)], userToday: userToday)
  }

  /// The reminder card's actions (已看 / 不再提醒 / 标为未读): the local copy of the today document first, then the
  /// offline queue (PATCH /reminders/{id}). The phone's own row of the reminder (M6) follows too; a reminder the server
  /// has not stored yet (negative id, package `rules` primary) carries its status with the next `reminders` upload.
  func setReminder(_ id: Int, status: String) {
    guard let session else { return }
    Self.setReminder(id, status: status, in: session, date: date, userToday: userToday)
  }

  /// Shared reminder status updater used by Today reminders UI and Jarvis `reminder.dismiss`.
  static func setReminder(_ id: Int, status: String, in session: AccountSession, date: String? = nil, userToday: String? = nil) {
    RulesStage.setStatus(session.db, id: id, status: status)
    if id < 0 { return }
    let key = date.map(DocKey.today) ?? DocKey.todayCurrent
    let todayKey = userToday ?? (try? session.db.doc(DocKey.todayCurrent)).flatMap(TodaySnapshot.dateOf)
    for k in Set([key, DocKey.todayCurrent, todayKey.map(DocKey.today) ?? key]) {
      guard let rec = try? session.db.doc(k), var json = rec.json, var list = json["reminders"] as? [[String: Any]] else { continue }
      if status == "dismissed" { list.removeAll { ($0["id"] as? NSNumber)?.intValue == id } }
      else { for i in list.indices where (list[i]["id"] as? NSNumber)?.intValue == id { list[i]["status"] = status } }
      json["reminders"] = list
      if let data = try? JSONSerialization.data(withJSONObject: json) { try? session.db.saveDoc(k, json: data, version: rec.version) }
    }
    let body = try? JSONSerialization.data(withJSONObject: ["status": status])
    session.sync.enqueue(kind: "reminder", group: "reminder:\(id)", method: .patch, path: Endpoint.reminder(id), body: body)
  }

  /// The server's sleep coach, unless package `coach` is primary (then `coach.local:<day>` has it).
  private func pullSleepCoach(session: AccountSession, day: String) {
    let db = session.db, api = session.api
    Task {
      guard await CoachLocal.currentMode(db: db, api: api) != .primary else { return }
      _ = await DocPuller(api: api, db: db).pull([DocFetch(TodayDocs.sleepCoach(day), Endpoint.sleepCoach(day))])
    }
  }

  /// The phone's own scoring (#340 N2b, `ScoringSync`): only while the server has N2's sync for this user; it runs in the
  /// background, one run at a time, and does nothing when no input changed.
  private func scoreLocally() {
    session?.sync.scoreSoon(reason: "today")
  }
}
