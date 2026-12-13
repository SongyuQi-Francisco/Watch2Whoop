import XCTest
@testable import Watch2Whoop

// Training cards on the phone (docs/training-cards.md section 8): what the list and a card take from the server's
// answers, how the list groups, and what 排进周计划 sends. Fictional creators and exercises only.

private func json(_ s: String) -> [String: Any] { (try? JSONSerialization.jsonObject(with: Data(s.utf8))) as? [String: Any] ?? [:] }

final class TrainingCardTests: XCTestCase {
  func testPaths() {
    XCTAssertEqual(TrainingCardAPI.list, "/v1/users/me/training/cards")
    XCTAssertEqual(TrainingCardAPI.card(7), "/v1/users/me/training/cards/7")
    XCTAssertEqual(TrainingCardAPI.plan(7), "/v1/users/me/training/cards/7/plan")
  }

  func testListKeepsTheServersOrderAndSkipsRowsWithoutAnId() {
    let list = TrainingCardSummary.list(json("""
    {"cards": [
      {"id": 3, "title": "Push day", "creator": "Creator A", "platform": "douyin", "platform_name": "Douyin", "source_kind": "video",
       "warmup_count": 4, "main_count": 8, "main_names": ["A", "B", "C", "D", "E", "F"],
       "in_plan": [{"day_of_week": 1, "weekday": "Mon", "session_name": "Push day"}, {"weekday": "no number"}]},
      {"id": 2, "title": "Mine", "creator": "", "platform": "", "platform_name": "", "warmup_count": 0, "main_count": 2, "main_names": ["A", "B"], "in_plan": []},
      {"title": "no id"}
    ]}
    """))
    XCTAssertEqual(list.map(\.id), [3, 2])
    XCTAssertEqual(list[0].inPlan, [CardPlacement(dayOfWeek: 1, weekday: "Mon")])
    // six names of eight: the row says there are more
    XCTAssertEqual(list[0].subtitle, tr("热身 4 · 训练 8", "Warm-up 4 · training 8") + " · " + ["A", "B", "C", "D", "E", "F"].joined(separator: tr("、", ", ")) + "…")
    XCTAssertEqual(list[1].subtitle, tr("热身 0 · 训练 2", "Warm-up 0 · training 2") + " · " + ["A", "B"].joined(separator: tr("、", ", ")))
    XCTAssertEqual(TrainingCardSummary.list(nil), [])
  }

  func testPlacementFallsBackToTheAppsWeekdayName() {
    XCTAssertEqual(CardPlacement.list([["day_of_week": 3]]), [CardPlacement(dayOfWeek: 3, weekday: ExerciseVocab.weekday(3))])
    XCTAssertEqual(CardPlacement.list("x"), [])
  }

  func testGroupsByCreatorWithTheUsersOwnLast() {
    func card(_ id: Int, _ creator: String, _ platform: String) -> TrainingCardSummary {
      TrainingCardSummary(id: id, title: "T\(id)", creator: creator, platformName: platform, warmupCount: 0, mainCount: 1, mainNames: [], inPlan: [])
    }
    let groups = TrainingCardGroup.groups([card(5, "", ""), card(4, "Creator A", "Douyin"), card(3, "Creator B", "RedNote"),
                                           card(2, "Creator A", "Douyin"), card(1, "", "Douyin")])
    XCTAssertEqual(groups.map(\.creator), ["Creator A", "Creator B", ""])
    XCTAssertEqual(groups.map { $0.cards.map(\.id) }, [[4, 2], [3], [5, 1]])
    XCTAssertEqual(groups[0].platformName, "Douyin")
    XCTAssertEqual(groups[2].title, tr("我自己的", "My own"))
    XCTAssertEqual(groups[2].platformName, "", "a card without a creator is the user's own, whatever platform it names")
    XCTAssertEqual(TrainingCardGroup.groups([]), [])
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
