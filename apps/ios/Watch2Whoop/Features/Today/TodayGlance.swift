import Foundation

/// What the 2.0.1 Today draws (docs/design/2.0.1 `01-today`, `02`–`04`, `kit-states`): one recovery dial, two attached
/// readings (sleep score, strain so far), the face row, and the numbers of the three L1 sheets. Built from the same
/// documents as `TodayModel` (no new data source); anything the documents do not carry is left out, never made up.
/// Pure values, so SwiftUI can compare them and the rules can be tested.
struct TodayGlance: Equatable {
  /// The hero: recovery on a 0–100 tick dial.
  struct Dial: Equatable {
    var value: Double?
    var tone: Tone = .text
    /// Your usual (30-day P25–P75), drawn as a grey lane inside the dial; nil in the first two weeks.
    var usual: ClosedRange<Double>?
    /// The last 7 days, today last (nil = no score that day).
    var week: [Double?] = []
    /// The verdict word under the number (the server's `recovery_word`, else by zone).
    var verdict: String?
    /// Why there is no number (≤ 6 characters), e.g. 「昨晚没戴表」.
    var reason: String?
  }

  /// A reading under the hero: number + bullet gauge on a tick scale.
  struct Gauge: Equatable {
    var value: Double?
    var text: String?
    var max: Double
    var usual: ClosedRange<Double>?
    var target: ClosedRange<Double>?
    var step: Double
    var majors: [Double] = []
    var tone: Tone
  }

  /// One row of an L1 sheet: label · 14-day spark on the usual band · today · change vs usual.
  struct Row: Equatable, Identifiable {
    var id: String
    var label: String
    var value: String?
    var unit: String?
    var spark: [Double?] = []
    var usual: ClosedRange<Double>?
    var delta: String?
    var deltaTone: Tone = .text
    /// A bullet instead of a spark (strain rows): today against the usual and the scale's end.
    var bullet: Bullet?
    /// Explain sheet of the row (metric key, title).
    var explain: (key: String, title: String)?

    static func == (a: Row, b: Row) -> Bool {
      a.id == b.id && a.label == b.label && a.value == b.value && a.unit == b.unit && a.spark == b.spark && a.usual == b.usual
        && a.delta == b.delta && a.deltaTone == b.deltaTone && a.bullet == b.bullet && a.explain?.key == b.explain?.key
    }
  }

  struct Bullet: Equatable {
    var value: Double
    var max: Double
    var usual: ClosedRange<Double>?
    /// Centred scale (training state: TSB around 0).
    var centred = false
  }

  var recovery = Dial()
  var sleep = Gauge(value: nil, text: nil, max: 100, step: 10, tone: .sleep)
  var strain = Gauge(value: nil, text: nil, max: 21, step: 2, majors: TodayGlanceRules.strainMajors, tone: .train)
  /// Recovery L1: the last 30 days (today last) and their dates.
  var month: [Double?] = []
  var monthDates: [String] = []
  var recoveryRows: [Row] = []
  var strainRows: [Row] = []
  /// Strain L1's curve of the day (nil = the server has no curve field yet: the sheet keeps the gauge).
  var strainDay: StrainDay?

  /// `strain-coach` `day_curve` + `forecast` (#448): cumulative strain at the end of every local hour, and the expected
  /// strain of the day from the last sessions of today's planned type.
  struct StrainDay: Equatable {
    /// values[h] = strain accumulated up to (h + 1):00; the last one is the day's strain.
    var values: [Double]
    /// Why there is no curve (`no_scores`, `no_raw_hr`, `not_computed`) when `values` is empty.
    var reason: String?
    /// Expected strain at 24:00 (max of the forecast and the strain so far); nil = nothing planned or no past session.
    var forecast: Double?
    /// Sessions the forecast averages, of how many it wants (n < of: fewer than usual).
    var forecastN: Int?
    var forecastOf: Int?
  }
  /// The attention face's last 7 days (its metric's series), when it has one.
  var attentionWeek: [Double?] = []
}

/// The rules behind the glance (tested in TodayGlanceTests). Thresholds are the design's (direction.md 2.5, 3, 7).
enum TodayGlanceRules {
  /// The strain sheet's curve from the strain coach document; nil when the document has no `day_curve` (an older server).
  static func strainDay(_ coach: [String: Any]?, current: Double?, isPast: Bool) -> TodayGlance.StrainDay? {
    guard let c = coach, let dc = c["day_curve"] as? [String: Any] else { return nil }
    let values = ((dc["values"] as? [Any]) ?? []).compactMap { TodayModel.num($0) }
    var out = TodayGlance.StrainDay(values: Array(values.prefix(24)),
                                    reason: values.isEmpty ? (dc["reason"] as? String ?? "not_computed") : nil)
    if !isPast, let f = c["forecast"] as? [String: Any], let s = TodayModel.num(f["strain"]),
       let n = TodayModel.num(f["n"]).map({ Int($0) }), n > 0 {
      out.forecast = Swift.max(s, current ?? values.last ?? 0)
      out.forecastN = n
      out.forecastOf = TodayModel.num(f["of"]).map { Int($0) }
    }
    return out
  }

  /// The empty curve's short label.
  static func curveReason(_ reason: String?) -> String {
    switch reason {
    case "no_scores": return tr("没有评分", "No score")
    case "no_raw_hr": return tr("没有心率", "No heart rate")
    default: return tr("曲线未算", "Not computed")
    }
  }

  /// 「4 次」 next to the forecast when fewer sessions than usual went into it.
  static func forecastCount(_ d: TodayGlance.StrainDay) -> String? {
    guard let n = d.forecastN, let of = d.forecastOf, n < of else { return nil }
    return tr("\(n) 次", "\(n)×")
  }

  /// Zone edges of the recovery dial (long ticks) and of the strain scale.
  static let recoveryZones: [Double] = [34, 67]
  static let strainMajors: [Double] = [10, 14, 18]
  /// The usual lane needs this many days in the window (first two weeks: no usual line).
  static let usualMinDays = 14
  static let usualWindow = 30
  static let sparkDays = 14

  /// Your usual: P25–P75 of the last `usualWindow` days before the last one (today is not part of its own usual).
  static func usual(_ values: [Double?], includeLast: Bool = false) -> ClosedRange<Double>? {
    let hist = includeLast ? values : Array(values.dropLast())
    let xs = hist.suffix(usualWindow).compactMap { $0 }.sorted()
    guard xs.count >= usualMinDays else { return nil }
    let lo = percentile(xs, 0.25), hi = percentile(xs, 0.75)
    return lo...max(lo, hi)
  }

  /// The middle of your usual (median of the same window), what a delta is measured from.
  static func usualMid(_ values: [Double?]) -> Double? {
    let xs = values.dropLast().suffix(usualWindow).compactMap { $0 }.sorted()
    guard xs.count >= usualMinDays else { return nil }
    return percentile(xs, 0.5)
  }

  /// Linear-interpolated percentile of sorted values.
  static func percentile(_ sorted: [Double], _ p: Double) -> Double {
    guard !sorted.isEmpty else { return 0 }
    let r = p * Double(sorted.count - 1)
    let i = Int(r.rounded(.down)), f = r - Double(i)
    return i + 1 < sorted.count ? sorted[i] + (sorted[i + 1] - sorted[i]) * f : sorted[i]
  }

  /// Arc fraction of a recovery value (0…1, clamped).
  static func dialFraction(_ v: Double?) -> Double {
    guard let v else { return 0 }
    return min(1, max(0, v / 100))
  }

  /// Position of a value on a gauge's scale (0…1, clamped).
  static func fraction(_ v: Double, max: Double, min lo: Double = 0) -> Double {
    guard max > lo else { return 0 }
    return Swift.min(1, Swift.max(0, (v - lo) / (max - lo)))
  }

  /// The verdict word: the server's, else by zone (the server's words, recovery_word in web/views.py).
  static func verdict(server: String?, value: Double?) -> String? {
    if let s = server, !s.isEmpty { return s }
    guard let v = value else { return nil }
    switch TodayModel.zone(v) {
    case .good: return tr("可上强度", "Ready to push")
    case .mid: return tr("按计划练", "Train as planned")
    default: return tr("以恢复为主", "Focus on recovery")
    }
  }

  /// Why a day has no recovery, short (≤ 6 characters): from the score's flags, else the empty state's own label.
  static func reason(flags: [String: Any]?, emptyLabel: String?) -> String? {
    if let f = flags {
      if f["no_sleep"] != nil { return tr("昨晚没戴表", "Not worn") }
      if f["hrv_missing"] != nil { return tr("缺 HRV", "No HRV") }
      if f["baseline_insufficient"] != nil { return tr("基线不足", "Short baseline") }
    }
    guard let l = emptyLabel, !l.isEmpty else { return nil }
    return l.count <= 6 ? l : tr("暂无评分", "No score")
  }

  /// Signed change vs your usual ("+6", "−2", "±0"), digits like the value.
  static func delta(_ v: Double?, mid: Double?, digits: Int) -> String? {
    guard let v, let mid else { return nil }
    let d = v - mid
    if abs(d) < 0.5 / pow(10, Double(digits)) { return "±0" }
    return (d > 0 ? "+" : "−") + TodayModel.fmt(abs(d), digits: digits)
  }

  /// Colour of a delta: outside your usual in the better direction = good, in the worse = mid, else ink.
  /// `better`: +1 higher is better, −1 lower is better, 0 neither.
  static func deltaTone(_ v: Double?, usual: ClosedRange<Double>?, better: Int) -> Tone {
    guard let v, let u = usual, better != 0 else { return .text }
    if v > u.upperBound { return better > 0 ? .good : .mid }
    if v < u.lowerBound { return better < 0 ? .good : .mid }
    return .text
  }

  /// The last `n` values, padded with nil at the front (a series shorter than n, a new user).
  static func tail(_ values: [Double?], _ n: Int) -> [Double?] {
    let t = Array(values.suffix(n))
    return Array(repeating: nil, count: max(0, n - t.count)) + t
  }

  /// Vitals in range of those that have a value: (in range, total).
  static func vitalsCount(_ vitals: [TodayModel.Vital]) -> (ok: Int, total: Int) {
    let have = vitals.filter { $0.value != nil }
    return (have.filter { !$0.off }.count, have.count)
  }

  /// Where a vital's dot sits on its pill (0 = bottom of its range, 1 = top), clamped a little outside.
  static func vitalPosition(_ v: TodayModel.Vital) -> Double? {
    guard let x = v.value, let lo = v.low, let hi = v.high, hi > lo else { return nil }
    return min(1.1, max(-0.1, (x - lo) / (hi - lo)))
  }
}

/// The capsule at the top right of every tab root (kit-states: ok / syncing / behind / failed, plus stale and off). What is
/// on screen must never look newer than it is (sync is P0): an offline page or old data says so.
enum SyncCapsuleState: Equatable {
  case ok(ago: String?)
  case busy
  /// The page shows old data (offline, or the latest data is older than `TodayParams.syncStaleMinutes`): refresh-cw + age.
  case stale(String)
  /// Something needs the user (permission, a stuck sync): alert + a short label.
  case behind(String)
  /// Health sync is not set up or turned off.
  case off
  case failed

  /// A tap opens the sync center (it needs the user, or there is nothing to start); otherwise a tap syncs now / retries.
  var opensCenter: Bool {
    switch self {
    case .busy, .behind, .off: return true
    case .ok, .stale, .failed: return false
    }
  }

  /// From the phone's sync (`HealthSyncService.diagnosis.overall`), the page's own refresh (`SyncCoordinator.status`) and
  /// the server's overview card (`minutes_ago`, issue). `background`: the phone's own background verdict
  /// (BackgroundCheck, the sync center's rule); when given, the server's phone-side codes (`SyncStuck.phoneCodes`, built
  /// from the phone's last report) give way to it, so a fixed setting clears the capsule at once.
  static func of(overall: SyncDiagnosis.Overall, page: SyncCoordinator.Status, card: TodayModel.SyncCard?,
                 background: BackgroundCheck.Verdict? = nil,
                 staleAfter: Int = TodayParams.syncStaleMinutes) -> SyncCapsuleState {
    var card = card
    if background != nil, let c = card, c.state == "issue", let code = c.issueCode, SyncStuck.phoneCodes.contains(code) {
      card?.state = "ok"
      card?.issueCode = nil
      card?.issueLabel = nil
    }
    if overall == .syncing || overall == .processing || page == .syncing { return .busy }
    // sync off wins over offline: the page being offline changes nothing until sync is turned on (sync center)
    if overall == .off { return .off }
    if case .failed = page { return .failed }
    if let card, card.state == "issue", card.tone == .bad { return .failed }
    // offline first: the phone's own check also flags attention then, and 「离线」 says what is going on
    if page == .offline { return .stale(tr("离线", "Offline")) }
    if overall == .attention || card?.state == "issue" { return .behind(card?.ago ?? tr("需处理", "Check")) }
    if let b = background, b.warns, let h = BackgroundCheck.hint(b) { return .behind(h.short) }
    if let age = TodayGlanceRules.staleAge(page: page, card: card, staleAfter: staleAfter) { return .stale(age) }
    if let n = card?.missingDays, n > 0 { return .behind(tr("缺\(n)天", "\(n) d missing")) }
    return .ok(ago: card?.ago)
  }
}

extension TodayGlanceRules {
  /// The age to show on faces and the capsule when the page shows old data: 「离线」 when the refresh could not reach the
  /// server (the page is the cached copy), the server's age of the latest data when it is past `staleAfter` minutes; nil = fresh.
  static func staleAge(page: SyncCoordinator.Status, card: TodayModel.SyncCard?,
                       staleAfter: Int = TodayParams.syncStaleMinutes) -> String? {
    if page == .offline { return tr("离线", "Offline") }
    if let m = card?.minutes, m >= staleAfter { return card?.ago ?? TodayModel.ago(m) }
    return nil
  }

  /// Days missing on the server among the `TodayParams.missingRecentDays` before `today` (today itself is still coming in).
  static func recentMissing(_ dates: [String], today: String, window: Int = TodayParams.missingRecentDays) -> Int {
    let from = LocalDay.add(today, -window)
    return Set(dates.filter { $0 >= from && $0 < today }).count
  }

  /// The two edges of a range for drawing, once when they are the same value (a range of one value has one edge).
  static func edges(_ r: ClosedRange<Double>) -> [Double] {
    r.lowerBound == r.upperBound ? [r.lowerBound] : [r.lowerBound, r.upperBound]
  }
}

/// What the 圈子 face shows: nothing until the circles are known (never a made-up 「0 人练了」), the count once the member
/// overview is there, an invite when the list says there is no circle.
enum CirclesFaceMode: Equatable {
  case hidden, count, invite

  static func of(listLoaded: Bool, hasCircles: Bool, overviewLoaded: Bool) -> CirclesFaceMode {
    if hasCircles { return overviewLoaded ? .count : .hidden }
    return listLoaded ? .invite : .hidden
  }
}

extension AppTab {
  /// Where a link or a saved tab lands, with the 记录 segment to open: 饮食 lands on 记录 → 饮食 (2.0.1).
  func destination(circles: Bool) -> (tab: AppTab, segment: RecordTab.Segment?) {
    self == .food ? (.record, .food) : (landing(circles: circles), nil)
  }
}

extension TodayGlance {
  /// Built inside `TodayModel.init` from the same inputs.
  init(model m: TodayModel, scores: [String: Any], today t: [String: Any], sleepScore: Double?, trends: TodayTrends?,
       daily: [String: Any]) {
    let R = TodayGlanceRules.self
    let series = trends?.data.series ?? [:]
    func values(_ key: String) -> [Double?] { series[key]?.values ?? [] }

    // ---- hero: recovery
    let rec = values("recovery")
    recovery.value = m.detail.recovery
    recovery.tone = m.detail.recovery == nil ? .text : m.detail.zone
    recovery.usual = R.usual(rec)
    var week = R.tail(rec, 7)
    if let v = m.detail.recovery, !week.isEmpty { week[week.count - 1] = v }   // the phone's own score fills today
    recovery.week = week.contains { $0 != nil } ? week : []
    recovery.verdict = m.detail.recovery == nil ? nil : R.verdict(server: scores["recovery_word"] as? String, value: m.detail.recovery)
    if m.detail.recovery == nil {
      recovery.reason = R.reason(flags: t["flags"] as? [String: Any], emptyLabel: (scores["recovery_empty"] as? [String: Any])?["label"] as? String)
    }
    var month = R.tail(rec, 30)
    if let v = m.detail.recovery, !month.isEmpty { month[month.count - 1] = v }
    self.month = month.contains { $0 != nil } ? month : []
    monthDates = Array((trends?.data.dates ?? []).suffix(30))

    // ---- readings: sleep score, strain so far against today's target
    let sleepVals = values("sleep_score")
    sleep.value = sleepScore
    sleep.text = sleepScore.map { TodayModel.fmt($0) }
    sleep.usual = R.usual(sleepVals)

    // the strain target's live number; without it the day's own strain in the series (never yesterday's)
    strain.value = m.coach?.current ?? (series["strain"]?.values.last ?? nil)
    if let c = m.coach { strain.target = c.low...max(c.low, c.high) }
    strain.text = strain.value.map { TodayModel.fmt($0, digits: 1) }

    // ---- recovery L1 rows: HRV, resting HR, breathing (14-day spark on the usual band, delta vs usual)
    func row(_ key: String, label: String, unit: String, digits: Int, better: Int, explain: String, today: Double?) -> Row? {
      let vs = values(key)
      let v = today ?? (vs.last ?? nil)
      guard v != nil || vs.contains(where: { $0 != nil }) else { return nil }
      let u = R.usual(vs)
      var spark = R.tail(vs, R.sparkDays)
      if let v, !spark.isEmpty { spark[spark.count - 1] = v }
      return Row(id: key, label: label, value: v.map { TodayModel.fmt($0, digits: digits) }, unit: unit,
                 spark: spark, usual: u, delta: R.delta(v, mid: R.usualMid(vs), digits: digits),
                 deltaTone: R.deltaTone(v, usual: u, better: better), explain: (explain, label))
    }
    recoveryRows = [
      row("hrv", label: "HRV", unit: "ms", digits: 0, better: 1, explain: "hrv", today: TodayModel.num(t["hrv_night_ms"])),
      row("resting_hr", label: tr("静息心率", "Resting HR"), unit: "bpm", digits: 0, better: -1, explain: "resting_hr",
          today: TodayModel.num(t["rhr_night"])),
      row("resp_rate", label: tr("呼吸", "Breathing"), unit: tr("次/分", "/min"), digits: 1, better: 0, explain: "resp_rate", today: nil),
    ].compactMap { $0 }

    // ---- strain L1 rows: steps, active energy, exercise minutes (bullet: today vs usual), training state (TSB)
    func bulletRow(_ key: String, label: String, unit: String, today: Double?, explain: String) -> Row? {
      let vs = values(key)
      guard let v = today ?? (vs.last ?? nil) else { return nil }
      let u = R.usual(vs)
      let top = Swift.max(v, u?.upperBound ?? 0) * 1.4
      return Row(id: key, label: label, value: TodayModel.fmt(v), unit: unit, usual: u,
                 delta: R.delta(v, mid: R.usualMid(vs), digits: 0), deltaTone: R.deltaTone(v, usual: u, better: 1),
                 bullet: Bullet(value: v, max: Swift.max(1, top), usual: u), explain: (explain, label))
    }
    var rows: [Row?] = [
      bulletRow("steps", label: tr("步数", "Steps"), unit: tr("步", "steps"), today: TodayModel.num(daily["steps"]), explain: "steps"),
      bulletRow("active_kcal", label: tr("活动能量", "Active energy"), unit: "kcal", today: TodayModel.num(daily["active_kcal"]),
                explain: "active_kcal"),
    ]
    if let ex = TodayModel.num(daily["exercise_min"]) {
      rows.append(Row(id: "exercise_min", label: tr("运动分钟", "Exercise"), value: TodayModel.fmt(ex), unit: tr("分", "min"),
                      bullet: Bullet(value: ex, max: Swift.max(60, ex * 1.4)), explain: ("exercise_min", tr("锻炼分钟", "Exercise minutes"))))
    }
    if let tsb = m.detail.tsb {
      rows.append(Row(id: "tsb", label: tr("训练状态", "Form"), value: TodayGlanceRules.signed(tsb), unit: nil,
                      delta: m.detail.loadLabel, bullet: Bullet(value: tsb, max: 40, centred: true), explain: ("tsb", tr("训练状态", "Training state"))))
    }
    strainRows = rows.compactMap { $0 }

    if let a = m.attention.first, let s = series[a.id] {
      let w = R.tail(s.values, 7)
      attentionWeek = w.contains { $0 != nil } ? w : []
    }
  }
}

extension TodayGlanceRules {
  /// "+4" / "−12" (whole numbers, signed).
  static func signed(_ v: Double) -> String {
    let r = v.rounded()
    return r > 0 ? "+\(TodayModel.fmt(r))" : r < 0 ? "−\(TodayModel.fmt(-r))" : "0"
  }
}

/// What my own first glance adds to the two readings: the night's length, the strain target and three direct metrics.
/// Every value belongs to the selected day (the general Sleep section can fall back to an older night, this never does);
/// one that is missing is nil or left out of `readings`.
struct TodayGlanceSummary: Equatable {
  struct Reading: Equatable, Identifiable {
    let id: String
    let label: String
    let value: String
    let unit: String?
  }

  let sleep: String?
  let strain: String?
  let readings: [Reading]

  init(_ model: TodayModel) {
    sleep = model.detail.sleepMin.map(FeedFormat.duration)
    strain = model.glance.strain.target.map {
      let range = "\(TodayModel.fmt($0.lowerBound, digits: 1))–\(TodayModel.fmt($0.upperBound, digits: 1))"
      return tr("目标 \(range)", "Target \(range)")
    }
    // Reuse the localized labels and the phone's same-day fallback. The trend rows already
    // reject cached series ending on another day. Steps need no repeated unit.
    readings = model.sections.flatMap(\.metrics).compactMap { metric in
      let id: String
      switch metric.id {
      case "hrv", "steps": id = metric.id
      case "rhr": id = "resting_hr"
      default: return nil
      }
      let rows = id == "steps" ? model.glance.strainRows : model.glance.recoveryRows
      guard let value = metric.value ?? rows.first(where: { $0.id == id })?.value else { return nil }
      return Reading(id: id, label: metric.label, value: value, unit: metric.unit)
    }
  }
}
