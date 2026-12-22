import Foundation

/// 记录 → 日记: the day's behaviours, numbers and supplement check-ins. Each answer is local first, then
/// `PUT` / `DELETE /journal/{day}/{key}` through the offline queue (last answer wins, section 5.4).
@MainActor
final class JournalStore: LocalPageStore {
  @Published private(set) var day: String
  @Published private(set) var today: String
  @Published private(set) var journal: JournalDay?

  init(session: AccountSession) {
    let t = session.db.userToday()
    today = t
    day = t
    super.init(api: session.api, db: session.db, queue: session.sync.queue)
    observeDay()
  }

  private func observeDay() {
    observe(keys: [RecordDocs.journalItems, RecordDocs.journalFrequent, RecordDocs.journal(day)], kinds: [RecordKind.journal])
  }

  override func changed() {
    journal = JournalDay.build(items: view.list(RecordDocs.journalItems), frequent: view.list(RecordDocs.journalFrequent),
                               entries: view.list(RecordDocs.journal(day)), day: day, pending: view.pending)
  }

  func select(_ d: String) {
    let d = min(d, today)
    guard d != day else { return }
    day = d
    observeDay()
    changed()
    Task { await refresh() }
  }

  func refresh() async {
    today = db.userToday()
    await send()
    await pull([DocFetch(RecordDocs.journalItems, RecordAPI.journalItems), DocFetch(RecordDocs.journalFrequent, RecordAPI.journalFrequent),
                DocFetch(RecordDocs.journal(day), RecordAPI.journal(day))])
  }

  /// Store (value) or clear (nil) one item of the shown day.
  @discardableResult
  func set(_ key: String, _ value: Double?) async -> WriteOutcome {
    await JournalWrite.set(self, day: day, key: key, value: value)
  }
}

/// One journal answer, local first (shared by 日记 and the supplement check-ins of 健康档案).
enum JournalWrite {
  @MainActor
  static func set(_ store: LocalPageStore, day: String, key: String, value: Double?) async -> WriteOutcome {
    let path = RecordAPI.journalEntry(day, key)
    let overlay: [String: Any] = ["key": key, "value": value.map { $0 as Any } ?? NSNull()]
    let out: WriteOutcome
    if let value {
      out = await store.write(kind: RecordKind.journal, date: day, group: "journal:\(day):\(key)", method: .put, path: path,
                              body: ["value": value], overlay: overlay, supersede: true)
    } else {
      out = await store.write(kind: RecordKind.journal, date: day, group: "journal:\(day):\(key)", method: .delete, path: path,
                              body: nil, overlay: overlay, clientIdInBody: false, supersede: true)
    }
    if out.sent { await store.pull([DocFetch(RecordDocs.journal(day), RecordAPI.journal(day))]) }
    return out
  }
}

/// 记录 → 训练: today's plan with set-by-set logging, the week, restrictions, the muscle load map and the history
/// calendar. The day's draft is one whole-day write (`PUT /training/session/{day}`), last one wins; 「提交」 queues
/// after it (`POST …/submit`).
@MainActor
final class TrainingStore: LocalPageStore {
  @Published private(set) var today: String
  @Published private(set) var month: String
  @Published private(set) var session: TrainingSession?
  @Published private(set) var week: TrainingWeek?
  @Published private(set) var calendar: TrainingMonth?
  @Published private(set) var muscle: MuscleLoad?
  @Published private(set) var rules: [ExerciseRule] = []
  /// The rows being edited (the draft), kept here so typing is not overwritten by a refresh.
  @Published var rows: [String: [SetRow]] = [:]
  @Published private(set) var saveState = ""
  /// The whole library's size (`library_total`, 2.1.0); nil on an older server.
  @Published private(set) var libraryTotal: Int?
  /// Stars this phone has not had confirmed yet (queued writes), by slug.
  @Published private(set) var pendingStars: [String: Bool] = [:]
  /// When the phone saw today's first set ticked (sent as `started_at`, TrainingTimer).
  private var firstTick: Date?
  private var editing = false
  private var saveTask: Task<Void, Never>?
  let muscleOn: Bool
  /// Flag `exercise_add_to_plan`: the exercise detail's 「加入训练计划」.
  let addToPlanOn: Bool
  /// Flag `training_cards`: the third face of 记录 → 训练 is 跟练 (creators, combos, plans) instead of the library.
  let cardsOn: Bool
  /// The follow-along page (`/training/follow`), kept like the other documents so the face and the page open offline.
  @Published private(set) var follow: FollowOverview?
  /// The creators' clips kept on this phone (never uploaded); nil when the account has no folder yet.
  let clips: TrainingClipStore?

  init(session: AccountSession) {
    let t = session.db.userToday()
    today = t
    month = String(t.prefix(7))
    muscleOn = session.flags.contains("muscle_load")
    addToPlanOn = session.flags.contains("exercise_add_to_plan")
    cardsOn = session.flags.contains("training_cards")
    clips = session.config.userId.flatMap { try? AppDatabase.accountDirectory(server: session.config.server, userId: $0) }.map(TrainingClipStore.init(account:))
    super.init(api: session.api, db: session.db, queue: session.sync.queue)
    observeAll()
  }

  var monday: String { RecordDay.monday(today) }

  private func observeAll() {
    var keys = [RecordDocs.session(today), RecordDocs.week(monday), RecordDocs.calendar(month), RecordDocs.calendar(String(monday.prefix(7))),
                RecordDocs.rules, TrainingLocal.calendarKey(month), TrainingLocal.calendarKey(String(monday.prefix(7))),
                LocalCompute.stateDoc, RecordDocs.libraryCount]
    if muscleOn { keys.append(RecordDocs.muscle) }
    if cardsOn { keys.append(RecordDocs.follow) }
    observe(keys: keys, kinds: RecordDocs.kinds)
  }

  override func changed() {
    let s = TrainingSession.build(view.json(RecordDocs.session(today)), day: today, pending: view.pending)
    session = s
    if !editing, let s { rows = s.rows }
    var cal = (calendarDoc(String(monday.prefix(7)))?["days"] as? [[String: Any]]) ?? []
    if String(RecordDay.add(monday, 6).prefix(7)) != String(monday.prefix(7)) {
      cal += (calendarDoc(String(RecordDay.add(monday, 6).prefix(7)))?["days"] as? [[String: Any]]) ?? []
    }
    week = TrainingWeek.build(view.json(RecordDocs.week(monday)), calendar: cal, monday: monday)
    calendar = TrainingMonth.build(calendarDoc(month), month: month, server: view.json(RecordDocs.calendar(month)))
    libraryTotal = (view.json(RecordDocs.libraryCount)?["library_total"] as? NSNumber)?.intValue
    pendingStars = ExerciseFavorites.pending(view.pending)
    muscle = muscleOn ? MuscleLoad.parse(view.json(RecordDocs.muscle)) : nil
    rules = ExerciseRule.parseList(view.list(RecordDocs.rules))
    follow = cardsOn ? FollowOverview.parse(view.json(RecordDocs.follow)) : nil
  }

  /// A month's calendar: the server's, the phone's when the package `workouts` is primary (2.0.0 M1c, TrainingLocal).
  private func calendarDoc(_ m: String) -> [String: Any]? {
    TrainingLocal.shown(state: view.json(LocalCompute.stateDoc), server: view.json(RecordDocs.calendar(m)),
                        local: view.json(TrainingLocal.calendarKey(m)))
  }

  /// The phone's calendars of these months, in the background (nothing while the package is off).
  private func computeLocal(_ months: [String]) {
    let db = db, api = api, t = today
    Task.detached(priority: .utility) { await TrainingLocal.refresh(db: db, api: api, months: Array(Set(months)).sorted(), today: t) }
  }

  func refresh() async {
    let t = db.userToday()
    if t != today {
      today = t
      firstTick = nil
      observeAll()
    }
    defer { computeLocal([month, String(monday.prefix(7)), String(RecordDay.add(monday, 6).prefix(7))]) }
    await send()
    var f = [DocFetch(RecordDocs.session(today), RecordAPI.session(today)), DocFetch(RecordDocs.week(monday), RecordAPI.week(today)),
             DocFetch(RecordDocs.calendar(month), RecordAPI.calendar(month)), DocFetch(RecordDocs.rules, RecordAPI.rules),
             DocFetch(RecordDocs.libraryCount, RecordAPI.libraryCount)]
    if String(monday.prefix(7)) != month {
      f.append(DocFetch(RecordDocs.calendar(String(monday.prefix(7))), RecordAPI.calendar(String(monday.prefix(7)))))
    }
    if muscleOn { f.append(DocFetch(RecordDocs.muscle, RecordAPI.muscle)) }
    if cardsOn { f.append(DocFetch(RecordDocs.follow, RecordAPI.follow)) }
    await pull(f)
  }

  func showMonth(_ m: String) {
    guard m != month, m <= String(today.prefix(7)) else { return }
    month = m
    observeAll()
    changed()
    Task {
      await pull([DocFetch(RecordDocs.calendar(m), RecordAPI.calendar(m))])
      computeLocal([m])
    }
  }

  /// A past day's detail (watch workouts + logged strength): the server's, else the cached copy (offline); the phone's
  /// own when the package `workouts` is primary (2.0.0 M1c, TrainingLocal; computed and compared in shadow).
  func dayDetail(_ day: String) async -> [String: Any]? {
    let key = RecordDocs.trainingDay(day)
    _ = await RecordsPuller(api: api, db: db).pull([DocFetch(key, RecordAPI.day(day))], kinds: [])
    await TrainingLocal.refresh(db: db, api: api, months: [], days: [day], today: db.userToday())
    return TrainingLocal.shown(state: (try? db.doc(LocalCompute.stateDoc))?.json, server: (try? db.doc(key))?.json,
                               local: (try? db.doc(TrainingLocal.dayKey(day)))?.json)
  }

  /// An exercise the library did not recognise, swapped in the weekly plan for one it knows (`POST /training/plan/swap`;
  /// online, it edits the plan). Returns the error to show, nil when done.
  func swap(_ slug: String, for candidate: SwapCandidate) async -> String? {
    guard let data = try? JSONSerialization.data(withJSONObject: ["from_exercise": slug, "to_exercise": candidate.slug]) else {
      return tr("出错了", "Something went wrong")
    }
    do {
      _ = try await api.data(APIRequest(method: .post, path: RecordAPI.swapPath, body: data))
      await pull([DocFetch(RecordDocs.session(today), RecordAPI.session(today)), DocFetch(RecordDocs.week(monday), RecordAPI.week(today))])
      return nil
    } catch let e as APIError {
      return e.userMessage
    } catch {
      return tr("出错了", "Something went wrong")
    }
  }

  // MARK: - set-by-set logging

  /// A change waiting to be saved goes out now (the plan is about to change under it).
  func flushDraft() async {
    guard editing else { return }
    saveTask?.cancel()
    await saveDraft()
  }

  func edit(_ slug: String, _ change: (inout [SetRow]) -> Void) {
    editing = true
    var r = rows[slug] ?? []
    change(&r)
    rows[slug] = r
    if firstTick == nil, session?.startedFrom != "first_set", r.contains(where: \.done) { firstTick = Date() }
    saveState = tr("保存中…", "Saving…")
    saveTask?.cancel()
    saveTask = Task { [weak self] in
      try? await Task.sleep(nanoseconds: 700_000_000)
      guard !Task.isCancelled else { return }
      await self?.saveDraft()
    }
  }

  /// The day's draft, local first; a queued 「提交」 is put back after it so it still submits the newest sets.
  func saveDraft() async {
    guard var s = session else { return }
    s.rows = rows
    let hadSubmit = s.pendingSubmit != nil
    let hasDone = rows.values.contains { $0.contains(where: \.done) }
    let start = TrainingTimer.startToSend(accepts: s.acceptsStart || serverKnowsStart, queued: s.pendingSave?.json["started_at"] as? String,
                                          server: s.startedAt, serverFrom: s.startedFrom, hasDone: hasDone, firstTick: firstTick, now: Date())
    let out = await write(kind: RecordKind.session, date: today, group: "training:\(today)", method: .put,
                          path: RecordAPI.sessionPath(today), body: s.payload(startedAt: start), supersede: true)
    if hadSubmit {
      _ = await write(kind: RecordKind.submit, date: today, group: "training:\(today)", method: .post,
                      path: RecordAPI.sessionPath(today) + "/submit", body: ["allow_duplicate": false])
    }
    editing = false
    saveState = out.sent ? tr("已保存", "Saved") : out.queued ? tr("离线，已存在本机", "Offline, kept on this phone") : out.message
    if out.sent { await pull([DocFetch(RecordDocs.session(today), RecordAPI.session(today))]) }
  }

  /// A day without a log yet cannot say whether the server takes `started_at`: a 2.1.0 server's calendar has the
  /// server-only `muscles` on its days, an older one has not.
  /// The phone's own first tick for the timer until the save comes back; only with a server that keeps it (an older one
  /// has no timer at all).
  var timerLocalStart: Date? { session?.acceptsStart == true || serverKnowsStart ? firstTick : nil }

  /// Starts today's local workout timer when triggered by Jarvis `workout.start`.
  func startSessionTimer(now: Date = Date()) {
    if firstTick == nil, session?.startedFrom != "first_set" {
      firstTick = now
      objectWillChange.send()
    }
  }

  private var serverKnowsStart: Bool {
    let days = (view.json(RecordDocs.calendar(month))?["days"] as? [[String: Any]]) ?? []
    return days.contains { $0.keys.contains("muscles") }
  }

  // MARK: - starred exercises (2.1.0)

  /// The star of an exercise as shown: this phone's queued change over the server's flag (nil = no stars on this server).
  func star(_ slug: String, server: Bool?) -> Bool? {
    ExerciseFavorites.shown(server: server, pending: pendingStars[slug], tapped: nil)
  }

  /// Stars or unstars, local first (`PUT` / `DELETE …/favorite`, last one wins); offline it waits in the queue. Returns
  /// false when it could not be kept (the page puts the star back).
  func setStar(_ slug: String, _ on: Bool) async -> Bool {
    let out = await write(kind: ExerciseFavorites.kind, date: nil, group: "favorite:\(slug)", method: on ? .put : .delete,
                          path: ExerciseFavorites.path(slug), body: nil, overlay: ["slug": slug, "favorite": on],
                          clientIdInBody: false, supersede: true)
    return out.saved && !out.failed && !out.conflict
  }

  /// 「提交」: the draft first, then the submit. Returns false when the server kept it as a draft (the same exercises
  /// were already logged today): the page offers 「仍然提交」.
  func submit(allowDuplicate: Bool = false) async -> (WriteOutcome, keptAsDraft: Bool) {
    saveTask?.cancel()
    await saveDraft()
    let out = await write(kind: RecordKind.submit, date: today, group: "training:\(today)", method: .post,
                          path: RecordAPI.sessionPath(today) + "/submit", body: ["allow_duplicate": allowDuplicate])
    guard out.sent else { return (out, false) }
    await pull([DocFetch(RecordDocs.session(today), RecordAPI.session(today)), DocFetch(RecordDocs.calendar(month), RecordAPI.calendar(month)),
                DocFetch(RecordDocs.week(monday), RecordAPI.week(today))])
    let log = (try? db.doc(RecordDocs.session(today)))?.json?["log"] as? [String: Any]
    return (out, (log?["status"] as? String) != "submitted")
  }
}
