import XCTest
@testable import Watch2Whoop

// Follow-along training on the phone (docs/training-cards.md section 8): what the follow page, a creator, a plan and a
// combo take from the server's answers, what 跟练这套计划 and 排进周计划 send, and where the clips live. Fictional creators
// and exercises only.

private func json(_ s: String) -> [String: Any] { (try? JSONSerialization.jsonObject(with: Data(s.utf8))) as? [String: Any] ?? [:] }

final class TrainingCardTests: XCTestCase {
  func testPaths() {
    XCTAssertEqual(TrainingCardAPI.list, "/v1/users/me/training/cards")
    XCTAssertEqual(TrainingCardAPI.card(7), "/v1/users/me/training/cards/7")
    XCTAssertEqual(TrainingCardAPI.plan(7), "/v1/users/me/training/cards/7/plan")
    XCTAssertEqual(TrainingCardAPI.follow, "/v1/users/me/training/follow")
    XCTAssertEqual(TrainingCardAPI.followPlan(4), "/v1/users/me/training/card-plans/4/follow")
  }

  func testListKeepsTheServersOrderAndSkipsRowsWithoutAnId() {
    let list = TrainingCardSummary.list(json("""
    {"cards": [
      {"id": 3, "title": "Push day", "creator": "Creator A", "platform": "douyin", "platform_name": "Douyin", "source_kind": "video",
       "warmup_count": 4, "main_count": 8, "main_names": ["A", "B"], "groups": ["chest", "shoulders"],
       "in_plan": [{"day_of_week": 1, "weekday": "Mon", "session_name": "Push day"}, {"weekday": "no number"}]},
      {"id": 2, "title": "Mine", "creator": "", "platform": "", "platform_name": "", "warmup_count": 0, "main_count": 2, "in_plan": []},
      {"id": 1, "title": "Mix", "warmup_count": 1, "main_count": 4, "from_creators": ["Creator A", "Creator B"]},
      {"title": "no id"}
    ]}
    """)["cards"])
    XCTAssertEqual(list.map(\.id), [3, 2, 1])
    XCTAssertEqual(list[0].inPlan, [CardPlacement(dayOfWeek: 1, weekday: "Mon")])
    XCTAssertEqual(list[0].subtitle, [tr("胸", "Chest"), tr("肩", "Shoulders")].joined(separator: " · ") + " · " + tr("热身 4 · 训练 8", "Warm-up 4 · training 8"))
    XCTAssertEqual(list[1].subtitle, tr("热身 0 · 训练 2", "Warm-up 0 · training 2"), "no body part known: the counts alone")
    XCTAssertEqual(list[1].ownSubtitle, tr("自己建的", "My own") + " · " + tr("热身 0 · 训练 2", "Warm-up 0 · training 2"))
    XCTAssertEqual(list[2].ownSubtitle,
                   tr("来自 ", "From ") + ["Creator A", "Creator B"].joined(separator: tr("、", ", ")) + " · " + tr("热身 1 · 训练 4", "Warm-up 1 · training 4"))
    XCTAssertEqual(TrainingCardSummary.list(nil), [])
    XCTAssertEqual(CardGroups.names(["chest", "zzz"]), tr("胸", "Chest") + " · zzz", "a group the app does not know keeps the server's key")
  }

  func testPlacementFallsBackToTheAppsWeekdayName() {
    XCTAssertEqual(CardPlacement.list([["day_of_week": 3]]), [CardPlacement(dayOfWeek: 3, weekday: ExerciseVocab.weekday(3))])
    XCTAssertEqual(CardPlacement.list("x"), [])
  }

  func testOverviewKeepsCreatorsWithTheirPlansAndTheUsersOwnCombos() throws {
    let f = try XCTUnwrap(FollowOverview.parse(json("""
    {"creators": [
      {"key": "creator a", "creator": "Creator A", "platform": "douyin", "platform_name": "Douyin", "card_count": 2,
       "groups": ["chest", "legs"], "per_week": 2, "following": true,
       "cards": [{"id": 3, "title": "Push day", "warmup_count": 3, "main_count": 5, "groups": ["chest", "shoulders"],
                  "in_plan": [{"day_of_week": 1, "weekday": "Mon"}]},
                 {"id": 4, "title": "Leg day", "warmup_count": 2, "main_count": 6, "groups": ["legs"], "in_plan": []}],
       "plans": [{"id": 9, "name": "Two days", "notes": "", "per_week": 2, "following": true,
                  "days": [{"card_id": 3, "title": "Push day", "day_of_week": 1, "weekday": "Mon"},
                           {"card_id": 4, "title": "Leg day", "day_of_week": 4, "weekday": "Thu"}, {"title": "no card"}]},
                 {"name": "no id"}]},
      {"key": "creator b", "creator": "Creator B", "platform_name": "", "groups": ["back"], "per_week": null, "following": false,
       "cards": [{"id": 5, "title": "Back", "warmup_count": 0, "main_count": 4}], "plans": []},
      {"key": "x", "creator": ""}
    ],
    "mine": [{"id": 7, "title": "My mix", "warmup_count": 1, "main_count": 4, "from_creators": ["Creator A"], "in_plan": []}],
    "platforms": []}
    """)))
    XCTAssertEqual(f.creators.map(\.key), ["creator a", "creator b"], "the server's order; a creator without a name is skipped")
    XCTAssertEqual(f.followed?.name, "Creator A")
    let a = try XCTUnwrap(f.creator("creator a"))
    XCTAssertEqual(a.initial, "C")
    XCTAssertEqual(a.subtitle, ["Douyin", tr("2 套组合", "2 combos"), tr("每周 2 练", "2 days a week")].joined(separator: " · "))
    XCTAssertEqual(a.combos(group: "").map(\.id), [3, 4])
    XCTAssertEqual(a.combos(group: "legs").map(\.id), [4])
    XCTAssertEqual(a.plans.map(\.id), [9])
    XCTAssertEqual(a.plans[0].days.map(\.cardId), [3, 4], "a plan day without a combo is skipped")
    XCTAssertEqual(a.plans[0].perWeek, 2)
    XCTAssertNil(a.plans[0].notes)
    XCTAssertTrue(a.plans[0].following)
    XCTAssertEqual(a.plans[0].subtitle, tr("每周 2 练", "2 days a week") + " · Push day / Leg day")
    let b = f.creators[1]
    XCTAssertNil(b.perWeek)
    XCTAssertEqual(b.subtitle, tr("1 套组合", "1 combo"), "no platform, no plan: the number of combos alone")
    XCTAssertEqual(f.creator(ofCard: 4)?.key, "creator a")
    XCTAssertNil(f.creator(ofCard: 7), "the user's own combo belongs to no creator")
    XCTAssertEqual(f.mine.map(\.id), [7])
    XCTAssertNil(FollowOverview.parse(nil))
    XCTAssertNil(FollowOverview.parse(["detail": "x"]), "an answer that is not the page")
    XCTAssertEqual(FollowOverview.parse(["creators": [Any]()]), FollowOverview(creators: [], mine: []))
  }

  func testFollowingAPlanGivesEachComboItsOwnWeekday() throws {
    func plan(_ days: [Int]) -> CreatorPlan {
      CreatorPlan(id: 9, name: "P", notes: nil, days: days.enumerated().map { CreatorPlan.Day(cardId: $0.offset + 1, title: "C\($0.offset)", dayOfWeek: $0.element) },
                  following: false)
    }
    var f = FollowPlanForm(plan: plan([1, 3, 5]))
    XCTAssertEqual(f.weekdays, [1, 3, 5], "opens on the weekdays the plan gives")
    XCTAssertEqual(f.restDays, [2, 4, 6, 7])
    XCTAssertEqual(f.index(on: 3), 1)
    XCTAssertNil(f.index(on: 2))
    f.put(0, on: 2)
    XCTAssertEqual(f.weekdays, [2, 3, 5], "onto a rest day: its old day rests")
    f.put(0, on: 3)
    XCTAssertEqual(f.weekdays, [3, 2, 5], "onto a day that trains: the two combos swap days")
    f.put(2, on: 5)
    f.put(7, on: 1)
    f.put(0, on: 9)
    XCTAssertEqual(f.weekdays, [3, 2, 5], "the same day, an unknown combo or weekday change nothing")
    XCTAssertTrue(f.canRest(5))
    XCTAssertFalse(f.canRest(1), "a day that already rests")
    f.rest(5)
    XCTAssertEqual(f.weekdays, [3, 2, 1], "the combo moves to the first free weekday")
    XCTAssertFalse(f.clash)
    var body = try XCTUnwrap(f.request().body)
    XCTAssertEqual(body["weekdays"] as? [Int], [3, 2, 1])
    XCTAssertEqual(body["auto_swap_banned"] as? Bool, true)
    XCTAssertEqual(Set(body.keys), ["weekdays", "auto_swap_banned"], "the server refuses fields it does not know")
    f.swapBanned = false
    body = try XCTUnwrap(f.request().body)
    XCTAssertEqual(body["auto_swap_banned"] as? Bool, false)

    f.weekdays = [1, 1, 2]
    XCTAssertTrue(f.clash)
    XCTAssertNil(f.request().body)
    XCTAssertNotNil(f.request().error)
    XCTAssertNil(FollowPlanForm(plan: plan([])).request().body, "a plan without combos is not followed")
    XCTAssertFalse(FollowPlanForm(plan: plan([1, 2, 3, 4, 5, 6, 7])).canRest(1), "seven combos leave no day to move to")
  }

  /// One exercise in the warm-up and in the training, with other sets and another cue: each row explains itself.
  func testEachRowOfTheSameExerciseHasItsOwnSetsAndCue() throws {
    let c = try XCTUnwrap(TrainingCardDetail.parse(json("""
    {"card": {"id": 7, "title": "Pull day", "creator": "Creator A", "source_kind": "video",
              "warmup": [{"exercise": "band_pull", "name": "Band pull", "sets_text": "1 x 20", "sets": 1, "status": "active"},
                         {"exercise": "face_pull", "name": "Face pull", "sets_text": "2 x 15", "sets": 2, "status": "active", "note": "Go light",
                          "clip_start_sec": 1, "clip_end_sec": 3}],
              "main": [{"exercise": "face_pull", "name": "Face pull", "sets_text": "5 x 12-15", "sets": 5, "rest_sec": 60, "status": "active",
                        "note": "Pause for a second", "clip_start_sec": 4, "clip_end_sec": 9},
                       {"exercise": "row", "name": "Row", "sets_text": "4 x 8", "sets": 4, "status": "active",
                        "from": {"card_id": 3, "title": "Back day", "creator": "Creator B"}},
                       {"exercise": "face_pull", "name": "Face pull", "sets_text": "1 x 30", "sets": 1, "status": "active", "note": "Finisher"}]}}
    """)))
    let shown = [c.warmup[1], c.main[0], c.main[2]].map { x -> TrainingCardDetail.Item? in
      let at = c.explained(x)
      XCTAssertEqual(at.card, 7)
      return c.item(slug: "face_pull", row: at.row)
    }
    XCTAssertEqual(shown.map { $0?.setsText }, ["2 x 15", "5 x 12-15", "1 x 30"])
    XCTAssertEqual(shown.map { $0?.cues }, [["Go light"], ["Pause for a second"], ["Finisher"]])
    XCTAssertEqual(shown[0]?.prescription, "2 x 15", "not the training's rest")
    XCTAssertEqual(c.clipMarks.first { $0.slug == "face_pull" }?.start, 4, "one clip per exercise, the training's")

    // from a workout no row is named; a row that moved is still looked for in its phase
    XCTAssertEqual(c.item(slug: "face_pull")?.setsText, "5 x 12-15")
    XCTAssertEqual(c.item(slug: "face_pull", row: "warmup:0")?.setsText, "2 x 15")
    XCTAssertEqual(c.item(slug: "band_pull", row: "main:0")?.setsText, "1 x 20")
    XCTAssertNil(c.item(slug: "nope", row: "main:0"))

    // another combo's exercise: its combo, and none of this one's row numbers
    let from = c.explained(c.main[1])
    XCTAssertEqual(from.card, 3)
    XCTAssertNil(from.row)
  }

  func testAnExerciseKeepsTheCreatorsCueTheClipTimesAndWhereItCameFrom() throws {
    let c = try XCTUnwrap(TrainingCardDetail.parse(json("""
    {"card": {"id": 7, "title": "My mix", "creator": "", "warmup": [],
              "main": [{"exercise": "bench", "name": "Bench press", "sets_text": "4 x 8-12", "sets": 4, "rest_sec": 90, "status": "active",
                        "note": "Elbows at 45 degrees; pause at the bottom\\nDrive with the legs", "clip_start_sec": 72, "clip_end_sec": 131,
                        "primary_muscles": ["chest"], "from_card_id": 3,
                        "from": {"card_id": 3, "title": "Push day", "creator": "Creator A", "platform": "douyin"}},
                       {"exercise": "row", "name": "Row", "sets_text": "", "sets": 3, "status": "active", "note": ""}]}}
    """)))
    let x = try XCTUnwrap(c.item(slug: "bench"))
    XCTAssertEqual(x.cues, ["Elbows at 45 degrees", "pause at the bottom", "Drive with the legs"])
    XCTAssertEqual(x.prescription, "4 x 8-12 · " + tr("组间休息 90 秒", "rest 90 s"))
    XCTAssertEqual(x.clipStart, 72)
    XCTAssertEqual(x.clipEnd, 131)
    XCTAssertEqual(x.primaryMuscles, ["chest"])
    XCTAssertEqual(x.from, TrainingCardDetail.Source(cardId: 3, title: "Push day", creator: "Creator A"))
    XCTAssertEqual(c.credit(x), "Creator A", "in the user's own combo: the creator the exercise was taken from")
    let y = try XCTUnwrap(c.item(slug: "row"))
    XCTAssertNil(y.note)
    XCTAssertEqual(y.cues, [])
    XCTAssertEqual(y.prescription, "")
    XCTAssertNil(y.from)
    XCTAssertNil(c.credit(y), "the user's own exercise has no creator")
    XCTAssertNil(c.item(slug: "nope"))
  }

  func testASessionExerciseKeepsItsCardMarks() throws {
    let taken = try XCTUnwrap(PlannedExercise.parse(json("""
    {"slug": "bench", "name_zh": "Bench", "target": {"sets": 4, "reps": 8}, "phase": "main", "card_id": 7, "from_card_id": 3, "note": "Elbows in"}
    """)))
    XCTAssertEqual(taken.phase, "main")
    XCTAssertEqual(taken.cardId, 7)
    XCTAssertEqual(taken.explainCardId, 3, "the explanation is the one of the combo it was taken from")
    XCTAssertEqual(taken.note, "Elbows in")
    let own = try XCTUnwrap(PlannedExercise.parse(json(#"{"slug": "bench", "name_zh": "Bench", "target": {"sets": 4, "reps": 8}, "phase": "warmup", "card_id": 7}"#)))
    XCTAssertEqual(own.explainCardId, 7)
    let plain = try XCTUnwrap(PlannedExercise.parse(json(#"{"slug": "row", "name_zh": "Row", "target": {"sets": 3, "reps": 10}, "note": ""}"#)))
    XCTAssertNil(plain.explainCardId, "not from a combo: no explanation to open")
    XCTAssertNil(plain.phase)
    XCTAssertNil(plain.note)
  }

  func testClipsLiveUnderTheAccountByComboAndGoWithIt() throws {
    let fm = FileManager.default
    let dir = fm.temporaryDirectory.appendingPathComponent("w2w-clips-\(UUID().uuidString)", isDirectory: true)
    try fm.createDirectory(at: dir, withIntermediateDirectories: true)
    defer { try? fm.removeItem(at: dir) }
    let store = TrainingClipStore(account: dir)
    XCTAssertEqual(store.root.lastPathComponent, "training-clips")
    XCTAssertEqual(TrainingClipStore.fileName("bench_press-2"), "bench_press-2")
    XCTAssertFalse(TrainingClipStore.fileName("a/b c").contains("/"), "a slug never leaves its combo's folder")
    XCTAssertNil(store.clip(card: 3, slug: "bench"))
    XCTAssertEqual(store.cards(), [])

    let incoming = dir.appendingPathComponent("in.mp4")
    try Data([1, 2, 3]).write(to: incoming)
    try store.save(clip: incoming, still: Data([9]), card: 3, slug: "bench")
    XCTAssertEqual(store.clip(card: 3, slug: "bench"), store.clipURL(card: 3, slug: "bench"))
    XCTAssertNotNil(store.still(card: 3, slug: "bench"))
    XCTAssertNil(store.still(card: 3, slug: TrainingClipStore.cover))
    XCTAssertFalse(fm.fileExists(atPath: incoming.path), "the clip is moved, not copied")
    try Data([4]).write(to: incoming)
    try store.save(clip: incoming, still: nil, card: 3, slug: "bench")
    XCTAssertEqual(try Data(contentsOf: store.clipURL(card: 3, slug: "bench")), Data([4]), "a new clip replaces the old one")
    try Data([5]).write(to: incoming)
    try store.save(clip: incoming, still: nil, card: 4, slug: "row")
    XCTAssertEqual(store.cards().sorted(), [3, 4])

    store.prune(keeping: [4])
    XCTAssertEqual(store.cards(), [4], "a combo that is gone takes its clips with it")
    XCTAssertNil(store.clip(card: 3, slug: "bench"))
    store.remove(card: 4)
    XCTAssertEqual(store.cards(), [])
  }

  func testDebugValuesOpenTheFollowSheets() {
    XCTAssertEqual(TrainingSheet.dev("creator:creator a", muscle: nil)?.id, "creator:creator a")
    XCTAssertEqual(TrainingSheet.dev("combo:7", muscle: nil)?.id, "combo:7")
    XCTAssertEqual(TrainingSheet.dev("explain:3:bench_press", muscle: nil)?.id, "explain:3:bench_press")
    XCTAssertNil(TrainingSheet.dev("combo:x", muscle: nil))
    XCTAssertNil(TrainingSheet.dev("explain:3", muscle: nil))
    XCTAssertNil(TrainingSheet.dev("cards", muscle: nil), "the old list of cards is gone")
  }

  func testCardKeepsBothPhasesAndTodaysRestrictions() throws {
    let c = try XCTUnwrap(TrainingCardDetail.parse(json("""
    {"card": {"id": 3, "title": "Push day", "creator": "Creator A", "platform": "douyin", "platform_name": "Douyin",
              "source_url": "https://example.test/post/1", "source_kind": "video", "notes": "",
              "warmup": [{"exercise": "band_pull", "name": "Band pull-apart", "sets_text": "2 x 15", "sets": 2, "status": "active"}],
              "main": [{"exercise": "bench", "name": "Bench press", "sets_text": "4 x 8-10", "sets": 4, "status": "caution", "group": "chest"},
                       {"exercise": "upright_row", "name": "Upright row", "sets_text": "3 x 12", "sets": 3, "status": "banned", "group": "shoulders"},
                       {"exercise": "", "name": "Mystery move", "sets_text": "3 x 12", "sets": 3, "status": "active", "unresolved": true, "candidates": []}]},
     "banned": [{"phase": "main", "exercise": "upright_row", "name": "Upright row", "reason": "r",
                 "alternatives": [{"exercise": "lateral_raise", "name": "Lateral raise"}, {"exercise": "x", "name": "Other"}]}],
     "cautions": [{"phase": "main", "exercise": "bench", "name": "Bench press", "reason": "r", "cues": "c"}],
     "unresolved": [{"phase": "main", "name": "Mystery move", "candidates": []}],
     "sets_by_group": {"shoulders": 3, "chest": 4, "zzz": 1},
     "can_add_to_plan": false,
     "in_plan": [{"day_of_week": 1, "weekday": "Mon", "session_name": "Push day"}]}
    """)))
    XCTAssertEqual(c.id, 3)
    XCTAssertEqual(c.warmup.map(\.name), ["Band pull-apart"])
    XCTAssertEqual(c.main.map(\.status), ["caution", "banned", "active"])
    XCTAssertEqual(c.main.map(\.slug), ["bench", "upright_row", nil], "a name the library does not know opens nothing")
    XCTAssertEqual(c.main.map(\.id), ["main:0", "main:1", "main:2"])
    XCTAssertEqual(c.mainSets, 10, "the warm-up is not counted")
    XCTAssertEqual(c.banned, [TrainingCardDetail.Banned(name: "Upright row", alternative: "Lateral raise")])
    XCTAssertEqual(c.cautions, ["Bench press"])
    XCTAssertEqual(c.unresolved, ["Mystery move"])
    // the library's group order, an unknown group last
    XCTAssertEqual(c.setsByGroup.map(\.key), ["chest", "shoulders", "zzz"])
    XCTAssertEqual(c.setsByGroup.map(\.sets), [4, 3, 1])
    XCTAssertEqual(c.setsByGroup[0].name, tr("胸", "Chest"))
    XCTAssertEqual(c.setsByGroup[2].name, "zzz")
    XCTAssertNil(c.notes)
    XCTAssertEqual(c.sourceURL?.absoluteString, "https://example.test/post/1")
    XCTAssertEqual(c.attribution, tr("来自 ", "From ") + ["Creator A", "Douyin", tr("视频", "video")].joined(separator: " · "))
    XCTAssertEqual(c.inPlan.map(\.dayOfWeek), [1])
  }

  func testCardWithoutASourceHasNoAttributionAndOnlyHttpsOpens() throws {
    let own = try XCTUnwrap(TrainingCardDetail.parse(json(#"{"card": {"id": 1, "title": "Mine", "source_kind": "manual", "warmup": [], "main": []}}"#)))
    XCTAssertNil(own.attribution)
    XCTAssertNil(own.sourceURL)
    XCTAssertEqual(own.mainSets, 0)
    XCTAssertEqual(own.setsByGroup, [])
    let plain = try XCTUnwrap(TrainingCardDetail.parse(json(#"{"card": {"id": 1, "title": "T", "source_url": "http://example.test/x", "notes": "n"}}"#)))
    XCTAssertNil(plain.sourceURL)
    XCTAssertEqual(plain.notes, "n")
    XCTAssertNil(TrainingCardDetail.parse(json(#"{"card": {"title": "no id"}}"#)))
    XCTAssertNil(TrainingCardDetail.parse(nil))
  }

  func testPlanRequestSendsTheWeekdayOrTheDate() throws {
    var f = CardPlanForm()
    XCTAssertNil(f.request(hasBanned: false).body)
    XCTAssertEqual(f.request(hasBanned: false).error, tr("先选星期几", "Pick a weekday first"))
    XCTAssertNil(f.target)
    f.dayOfWeek = 2
    var body = try XCTUnwrap(f.request(hasBanned: false).body)
    XCTAssertEqual(body["day_of_week"] as? Int, 2)
    XCTAssertEqual(body["mode"] as? String, "replace")
    XCTAssertEqual(body["auto_swap_banned"] as? Bool, false, "nothing to swap: the server is not asked to")
    XCTAssertNil(body["day"])
    XCTAssertEqual(f.target, ExerciseVocab.weekday(2))

    f.scope = .day
    XCTAssertEqual(f.request(hasBanned: false).error, tr("先选一天", "Pick a day first"))
    f.day = "2026-01-07"
    f.mode = .add
    body = try XCTUnwrap(f.request(hasBanned: true).body)
    XCTAssertEqual(body["day"] as? String, "2026-01-07")
    XCTAssertNil(body["day_of_week"], "the weekday chosen before is not sent with a date")
    XCTAssertEqual(body["mode"] as? String, "add")
    XCTAssertEqual(body["auto_swap_banned"] as? Bool, true)
    XCTAssertEqual(f.target, "\(ExerciseVocab.weekday(3)) \(RecordDay.short("2026-01-07"))")
    XCTAssertEqual(Set(body.keys), ["day", "mode", "auto_swap_banned"], "the server refuses fields it does not know")
  }

  func testPlanRequestIsHeldBackWhenABannedExerciseWouldStay() {
    var f = CardPlanForm(dayOfWeek: 1)
    f.swapBanned = false
    let r = f.request(hasBanned: true)
    XCTAssertNil(r.body)
    XCTAssertNotNil(r.error)
    XCTAssertNotNil(f.request(hasBanned: false).body, "without a banned exercise the switch does not matter")
  }

  func testOneDayOffersTodayAndTheSixDaysAfter() {
    XCTAssertEqual(CardPlanForm.days(from: "2026-01-29"),
                   ["2026-01-29", "2026-01-30", "2026-01-31", "2026-02-01", "2026-02-02", "2026-02-03", "2026-02-04"])
  }

  func testWhatADayHoldsComesFromTheWeekThePageHas() throws {
    // 2026-01-05 is a Monday
    let w = try XCTUnwrap(TrainingWeek.build(json("""
    {"plan": null, "days": [
      {"date": "2026-01-06", "planned": [{"name": "A", "exercises": []}, {"name": "B", "added_for_day": true, "exercises": []}]},
      {"date": "2026-01-07", "planned": [{"name": "C", "exercises": []}], "change": {"from": ["Old"]}}
    ]}
    """), calendar: [], monday: "2026-01-05"))
    XCTAssertEqual(CardPlanForm.planned(w, dayOfWeek: 1), [], "a rest day")
    XCTAssertEqual(CardPlanForm.planned(w, dayOfWeek: 2), ["A"], "a session added for this date only is not the weekday's")
    XCTAssertEqual(CardPlanForm.planned(w, dayOfWeek: 3), ["Old"], "a changed date shows what the weekday holds every week")
    XCTAssertEqual(CardPlanForm.planned(w, date: "2026-01-06"), ["A", "B"])
    XCTAssertEqual(CardPlanForm.planned(w, date: "2026-01-07"), ["C"])
    XCTAssertNil(CardPlanForm.planned(w, date: "2026-02-01"), "a date outside the loaded week is not known here")
    XCTAssertEqual(CardPlanForm.planned(nil, dayOfWeek: 1), [])
  }
}
