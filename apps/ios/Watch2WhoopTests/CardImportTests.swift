import XCTest
@testable import Watch2Whoop

// Adding a creator's post on the phone (docs/training-cards.md sections 10 and 11, flag `card_import`): what the phone
// takes from the server's answers, how a pasted link, the frame times, the voice-over lines and a clip's seconds are
// worked out, and what a corrected draft and a followed creator send. Fictional creators, links and exercises only.

private func json(_ s: String) -> [String: Any] { (try? JSONSerialization.jsonObject(with: Data(s.utf8))) as? [String: Any] ?? [:] }

private let draftJSON = """
{"item": {"id": 9, "position": 1, "source_kind": "video", "label": "post", "status": "draft",
          "source_url": "https://example.test/p/1", "duration_sec": 58, "title": "Push day", "warmup_count": 1, "main_count": 4,
          "banned_count": 1, "unresolved_count": 1, "same_link_card_id": 2,
          "card": {"title": "Push day", "focus": "chest", "notes": "",
                   "warmup": [{"exercise": "band_pull", "name": "Band pull", "sets_text": "2x15", "sets": 2, "rep_low": 15, "rep_high": 15, "status": "active"}],
                   "main": [{"exercise": "bench_press", "name": "Bench press", "sets_text": "4x8-10", "sets": 4, "rep_low": 8, "rep_high": 10,
                             "rest_sec": 90, "status": "active", "clip_start_sec": 19, "clip_end_sec": 31},
                            {"exercise": "fly", "name": "Fly", "sets_text": "3x12", "sets": 3, "rep_low": 12, "rep_high": 12, "status": "active", "group": "A"},
                            {"exercise": "push_up", "name": "Push-up", "sets_text": "3x12", "sets": 3, "rep_low": 12, "rep_high": 12, "status": "banned", "group": "A"},
                            {"name": "Mystery move", "sets_text": "", "unresolved": true, "candidates": []}]},
          "banned": [{"name": "Push-up", "alternatives": [{"name": "Incline push-up"}]}],
          "unresolved": [{"name": "Mystery move"}]}}
"""

final class CardImportTests: XCTestCase {
  func testPaths() {
    XCTAssertEqual(CardImportAPI.creators, "/v1/users/me/training/creators")
    XCTAssertEqual(CardImportAPI.creator(4), "/v1/users/me/training/creators/4")
    XCTAssertEqual(CardImportAPI.checked(4), "/v1/users/me/training/creators/4/checked")
    XCTAssertEqual(CardImportAPI.imports, "/v1/users/me/training/card-imports")
    XCTAssertEqual(CardImportAPI.link, "/v1/users/me/training/card-imports/link")
    XCTAssertEqual(CardImportAPI.batch(3), "/v1/users/me/training/card-imports/3")
    XCTAssertEqual(CardImportAPI.items(3), "/v1/users/me/training/card-imports/3/items")
    XCTAssertEqual(CardImportAPI.item(3, 9), "/v1/users/me/training/card-imports/3/items/9")
    XCTAssertEqual(CardImportAPI.confirm(3), "/v1/users/me/training/card-imports/3/confirm")
  }

  func testFollowPageCarriesTheFollowRecordsAndTheImportNumbers() throws {
    let f = try XCTUnwrap(FollowOverview.parse(json("""
    {"creators": [
       {"key": "creator a", "creator": "Creator A", "platform": "douyin", "platform_name": "Douyin", "cards": [], "plans": [],
        "follow": {"id": 4, "profile_url": "https://example.test/u/1", "remind_days": 7, "due": true, "days_since_check": 8}},
       {"key": "creator b", "creator": "Creator B", "platform": "", "platform_name": "", "cards": [], "plans": [],
        "follow": {"id": 5, "profile_url": "http://example.test/u/2", "remind_days": 0, "due": false}},
       {"key": "creator c", "creator": "Creator C", "cards": [], "plans": [], "follow": null}],
     "mine": [],
     "platforms": [{"key": "douyin", "name": "Douyin"}, {"key": "xiaohongshu", "name": "Xiaohongshu"}, {"name": "no key"}],
     "import": {"max_items": 20, "max_images": 6, "frame_seconds": 3, "sheet_tiles": 0, "remind_default_days": 7, "remind_max_days": 90,
                "max_transcript": 6000, "max_clip_sec": 300, "max_label": 120,
                "platform_hosts": {"douyin": ["douyin.com", "iesdouyin.com"], "xiaohongshu": ["xiaohongshu.com", "xhslink.com"]}}}
    """)))
    XCTAssertEqual(f.creators.map(\.platform), ["douyin", "", ""])
    let a = try XCTUnwrap(f.creators[0].record)
    XCTAssertEqual(a.id, 4)
    XCTAssertEqual(a.profileURL?.absoluteString, "https://example.test/u/1")
    XCTAssertEqual(a.remindDays, 7)
    XCTAssertTrue(a.due)
    XCTAssertTrue(a.lastLook?.contains("8") == true)
    XCTAssertTrue(a.dueNote.contains("8"))
    let b = try XCTUnwrap(f.creators[1].record)
    XCTAssertNil(b.profileURL, "only an https profile link opens")
    XCTAssertNil(b.lastLook)
    XCTAssertNil(f.creators[2].record)
    XCTAssertEqual(f.due.map(\.key), ["creator a"])
    XCTAssertEqual(f.platforms.map(\.key), ["douyin", "xiaohongshu"])

    let limits = try XCTUnwrap(f.importing)
    XCTAssertEqual(limits.maxImages, 6)
    XCTAssertEqual(limits.frameSeconds, 3)
    XCTAssertEqual(limits.sheetTiles, 12, "a number the server does not send (or sends as 0) keeps its default")
    XCTAssertEqual(limits.platform(of: "https://v.douyin.com/abc/"), "douyin")
    XCTAssertEqual(limits.platform(of: "https://xhslink.com/a"), "xiaohongshu")
    XCTAssertNil(limits.platform(of: "https://notdouyin.com/a"), "a host that only ends like a platform's is not that platform")
    XCTAssertNil(limits.platform(of: "not a link"))

    // without `card_import` the page has no import block: nothing of the import shows
    let plain = try XCTUnwrap(FollowOverview.parse(json(#"{"creators": [{"key": "creator a", "creator": "Creator A", "cards": [], "plans": []}], "mine": []}"#)))
    XCTAssertNil(plain.importing)
    XCTAssertNil(plain.creators[0].record)
    XCTAssertEqual(plain.due.count, 0)
  }

  func testThePostLinkIsTakenOutOfWhatWasPasted() {
    XCTAssertEqual(PostLink.url(in: "look at this https://v.example.test/abc123/ and copy it"), "https://v.example.test/abc123/")
    XCTAssertEqual(PostLink.url(in: "8.99 https://example.test/p/1\u{3002}more"), "https://example.test/p/1", "the link ends where the share text goes on")
    XCTAssertEqual(PostLink.url(in: "(see https://example.test/a)."), "https://example.test/a")
    XCTAssertEqual(PostLink.url(in: "HTTPS://example.test/a"), "https://example.test/a")
    XCTAssertNil(PostLink.url(in: "http://example.test/x"), "only https")
    XCTAssertNil(PostLink.url(in: "https://localhost/x"))
    XCTAssertNil(PostLink.url(in: "no link here"))
    XCTAssertNil(PostLink.url(in: "https://example.test/" + String(repeating: "a", count: PostLink.maxLength)))
    XCTAssertEqual(PostLink.shown("https://example.test/p/1"), "example.test/p/1")
    XCTAssertEqual(PostLink.shown("https://example.test/p/1", limit: 7), "example\u{2026}")
  }

  func testTheLinkAnswerOnlyCarriesPageTextThatWasRead() throws {
    let no = try XCTUnwrap(PostLinkAnswer.parse(json(#"{"url": "https://v.example.test/a", "platform": "douyin", "platform_name": "Douyin", "read": "not_read"}"#)))
    XCTAssertEqual(no.platform, "douyin")
    XCTAssertNil(no.pageText)
    XCTAssertTrue(no.note.contains("Douyin"))
    let ok = try XCTUnwrap(PostLinkAnswer.parse(json(#"{"url": "https://example.test/a", "read": "ok", "title": "T", "text": "hello"}"#)))
    XCTAssertEqual(ok.pageText, "hello")
    let empty = try XCTUnwrap(PostLinkAnswer.parse(json(#"{"url": "https://example.test/a", "read": "ok", "text": ""}"#)))
    XCTAssertNil(empty.pageText)
    let failed = try XCTUnwrap(PostLinkAnswer.parse(json(#"{"url": "https://example.test/a", "read": "failed", "text": "left over"}"#)))
    XCTAssertNil(failed.pageText)
    XCTAssertNil(PostLinkAnswer.parse(json(#"{"read": "ok"}"#)))
  }

  func testClipSecondsReadAndWriteAsMinutesAndSeconds() {
    XCTAssertEqual(ClipClock.text(19), "0:19")
    XCTAssertEqual(ClipClock.text(62), "1:02")
    XCTAssertEqual(ClipClock.text(3725), "1:02:05")
    XCTAssertEqual(ClipClock.text(-4), "0:00")
    XCTAssertEqual(ClipClock.range(19, 31), "0:19\u{2013}0:31")
    XCTAssertEqual(ClipClock.seconds("1:05"), 65)
    XCTAssertEqual(ClipClock.seconds(" 65 "), 65)
    XCTAssertEqual(ClipClock.seconds("1:02:05"), 3725)
    XCTAssertEqual(ClipClock.seconds("1\u{FF1A}05"), 65, "the full-width colon of a Chinese keyboard")
    XCTAssertNil(ClipClock.seconds("a"))
    XCTAssertNil(ClipClock.seconds(""))
    XCTAssertNil(ClipClock.seconds("-1"))
    XCTAssertNil(ClipClock.seconds("1:2:3:4"))
  }

  func testFramesAreSpreadOverTheVideoAndFitTheSheets() {
    XCTAssertEqual(CardImportMedia.frameTimes(duration: 10, step: 2, tiles: 12, maxImages: 8), [1, 3, 5, 7, 9])
    let long = CardImportMedia.frameTimes(duration: 960, step: 2, tiles: 12, maxImages: 8)
    XCTAssertEqual(long.count, 96, "a long video stretches the step so the frames still fit the sheets")
    XCTAssertEqual(long.first, 5)
    XCTAssertEqual(long.last, 955)
    XCTAssertEqual(CardImportMedia.frameTimes(duration: 0.5, step: 2, tiles: 12, maxImages: 8), [0.25])
    XCTAssertEqual(CardImportMedia.frameTimes(duration: 0, step: 2, tiles: 12, maxImages: 8), [0])
    XCTAssertEqual(CardImportMedia.chunks([1, 2, 3, 4, 5], of: 2), [[1, 2], [3, 4], [5]])
    XCTAssertEqual(CardImportMedia.chunks([Int](), of: 3), [])
    XCTAssertEqual(CardImportMedia.chunks([1], of: 0), [])

    let tall = CardImportMedia.layout(frame: CGSize(width: 1080, height: 1920))
    XCTAssertEqual(tall.columns, 4)
    XCTAssertEqual(tall.tile, CGSize(width: 288, height: 512))
    let wide = CardImportMedia.layout(frame: CGSize(width: 1920, height: 1080))
    XCTAssertEqual(wide.columns, 3)
    XCTAssertEqual(wide.tile, CGSize(width: 512, height: 288))
    XCTAssertEqual(CardImportMedia.layout(frame: .zero).columns, 3)
  }

  func testTheVoiceOverBecomesTimedLinesWithinTheLimit() {
    let words = [CardImportMedia.Heard(at: 5.4, text: "sets"), CardImportMedia.Heard(at: 0.2, text: "\u{5148}\u{505A}"),
                 CardImportMedia.Heard(at: 0.6, text: "\u{5367}\u{63A8}"), CardImportMedia.Heard(at: 5.0, text: "four"),
                 CardImportMedia.Heard(at: 5.2, text: "  ")]
    // sorted by time; a pause starts a new line; Latin words keep their space, Chinese runs on
    XCTAssertEqual(CardImportMedia.lines(words, limit: 6000), "[0:00] \u{5148}\u{505A}\u{5367}\u{63A8}\n[0:05] four sets")
    XCTAssertEqual(CardImportMedia.lines(words, limit: 12), "[0:00] \u{5148}\u{505A}\u{5367}\u{63A8}", "whole lines only")
    XCTAssertEqual(CardImportMedia.lines(words, limit: 5), "")
    XCTAssertEqual(CardImportMedia.lines([], limit: 100), "")
  }

  func testAnImportKeepsItsPostsAndWhereEachStands() throws {
    let b = try XCTUnwrap(ImportBatch.wrapped(json("""
    {"import": {"id": 3, "creator": "Creator A", "creator_id": 4, "platform": "douyin", "platform_name": "Douyin", "state": "open",
                "can_confirm": true, "max_items": 20,
                "items": [{"id": 9, "position": 1, "source_kind": "video", "label": "post", "status": "draft", "title": "Push day",
                           "source_url": "https://example.test/p/1", "duration_sec": 58, "warmup_count": 1, "main_count": 4, "same_name_card_id": 6},
                          {"id": 10, "position": 2, "source_kind": "image_text", "label": "", "status": "failed", "error": "nothing read"},
                          {"position": 3}]}}
    """)))
    XCTAssertEqual(b.id, 3)
    XCTAssertEqual(b.creatorId, 4)
    XCTAssertEqual(b.state, "open")
    XCTAssertTrue(b.canConfirm)
    XCTAssertEqual(b.items.map(\.id), [9, 10])
    XCTAssertEqual(b.item(9)?.durationSec, 58)
    XCTAssertEqual(b.item(9)?.sameNameCardId, 6)
    XCTAssertNil(b.item(9)?.sameLinkCardId)
    XCTAssertEqual(b.item(10)?.error, "nothing read")
    XCTAssertNil(b.item(10)?.title)
    XCTAssertEqual(ImportBatch.list(json(#"{"imports": [{"id": 1, "state": "open", "items": []}, {"state": "open"}]}"#)).map(\.id), [1])
    XCTAssertNil(ImportBatch.wrapped(json(#"{"id": 3}"#)))
  }

  func testADraftKeepsBothPhasesTheClipMarksAndWhatTheLibraryDoesNotKnow() throws {
    let d = try XCTUnwrap(ImportDraft.parse(json(draftJSON)))
    XCTAssertEqual(d.title, "Push day")
    XCTAssertEqual(d.focus, "chest")
    XCTAssertNil(d.notes)
    XCTAssertEqual(d.item.sameLinkCardId, 2)
    XCTAssertEqual(d.warmup.map(\.exercise), ["band_pull"])
    XCTAssertEqual(d.main.map(\.exercise), ["bench_press", "fly", "push_up", "Mystery move"], "an exercise the library does not know goes back by its name")
    XCTAssertEqual(d.rows.map(\.key), [0, 1, 2, 3, 4])
    XCTAssertEqual(d.main[0].clip, "0:19\u{2013}0:31")
    XCTAssertNil(d.main[1].clip)
    XCTAssertEqual(d.main[1].group, "A")
    XCTAssertEqual(d.main[2].status, "banned")
    XCTAssertFalse(d.main[3].known)
    XCTAssertEqual(d.banned.first?.alternative, "Incline push-up")
    XCTAssertEqual(d.unresolved, ["Mystery move"])
    XCTAssertTrue(d.keepable)
    XCTAssertNil(ImportDraft.parse(json(#"{"item": {"id": 9, "status": "reading"}}"#)), "a post that is still being read has no draft")
  }

  func testTheCorrectedDraftGoesBackWithSupersetsJoined() throws {
    let d = try XCTUnwrap(ImportDraft.parse(json(draftJSON)))
    let body = d.body()
    XCTAssertEqual(body["title"] as? String, "Push day")
    XCTAssertEqual(body["focus"] as? String, "chest")
    XCTAssertNil(body["notes"])
    XCTAssertNil(body["creator"], "the attribution stays the import's")
    let warmup = try XCTUnwrap(body["warmup"] as? [[String: Any]])
    XCTAssertEqual(warmup.count, 1)
    XCTAssertEqual(warmup[0]["exercise"] as? String, "band_pull")
    XCTAssertEqual(warmup[0]["sets"] as? Int, 2)
    let main = try XCTUnwrap(body["main"] as? [[String: Any]])
    XCTAssertEqual(main.map { $0["exercise"] as? String }, ["bench_press", "fly + push_up", "Mystery move"], "the parts of a superset go back as one item")
    XCTAssertEqual(main[0]["rest_sec"] as? Int, 90)
    XCTAssertEqual(main[0]["clip_start_sec"] as? Int, 19)
    XCTAssertEqual(main[0]["clip_end_sec"] as? Int, 31)
    XCTAssertEqual(main[1]["sets"] as? Int, 3)
    XCTAssertNil(main[1]["clip_start_sec"])
    XCTAssertNil(main[0]["group"], "the server takes no group key")
    XCTAssertNoThrow(try JSONSerialization.data(withJSONObject: body))
  }

  func testARowIsCorrectedWithinTheServersLimits() throws {
    let d = try XCTUnwrap(ImportDraft.parse(json(draftJSON)))
    let bench = d.main[0]
    var form = ImportRowForm(row: bench)
    XCTAssertEqual(form.sets, "4")
    XCTAssertEqual(form.repLow, "8")
    XCTAssertEqual(form.repHigh, "10")
    XCTAssertEqual(form.rest, "90")
    XCTAssertEqual(form.clipStart, "0:19")
    XCTAssertEqual(form.clipEnd, "0:31")

    form.sets = "5"
    form.clipEnd = "0:40"
    let changed = try XCTUnwrap(form.apply(to: bench, maxClip: 300, duration: 58).row)
    XCTAssertEqual(changed.sets, 5)
    XCTAssertEqual(changed.clipEnd, 40)
    XCTAssertEqual(changed.exercise, "bench_press")

    form.clipEnd = "1:10"
    XCTAssertNil(form.apply(to: bench, maxClip: 300, duration: 58).row, "a clip cannot run past the end of the video")
    XCTAssertNotNil(form.apply(to: bench, maxClip: 300, duration: 58).error)
    XCTAssertNotNil(form.apply(to: bench, maxClip: 300, duration: nil).row, "without a known length the server decides")
    XCTAssertNil(form.apply(to: bench, maxClip: 30, duration: nil).row, "a clip is no longer than the server allows")
    form.clipEnd = "0:10"
    XCTAssertNil(form.apply(to: bench, maxClip: 300, duration: 58).row, "the end comes after the start")
    form.clipEnd = ""
    XCTAssertNil(form.apply(to: bench, maxClip: 300, duration: 58).row, "both ends or neither")
    form.clipStart = ""
    let bare = try XCTUnwrap(form.apply(to: bench, maxClip: 300, duration: 58).row)
    XCTAssertNil(bare.clipStart)
    XCTAssertNil(bare.clip)

    form.sets = "0"
    XCTAssertNil(form.apply(to: bench, maxClip: 300, duration: 58).row)
    form.sets = ""
    form.repLow = "12"
    form.repHigh = "8"
    XCTAssertNil(form.apply(to: bench, maxClip: 300, duration: 58).row)
    form.repHigh = ""
    form.rest = "601"
    XCTAssertNil(form.apply(to: bench, maxClip: 300, duration: 58).row)
    form.rest = ""
    let open = try XCTUnwrap(form.apply(to: bench, maxClip: 300, duration: 58).row)
    XCTAssertNil(open.sets, "an empty field means not set")
    XCTAssertEqual(open.repLow, 12)
    XCTAssertNil(open.repHigh)
    XCTAssertNil(open.restSec)
  }

  func testARowLeavesTheDraftButTheTrainingPhaseKeepsOne() throws {
    let d = try XCTUnwrap(ImportDraft.parse(json(draftJSON)))
    var bench = d.main[0]
    bench.sets = 6
    let edited = try XCTUnwrap(d.replacing(bench.key, with: bench))
    XCTAssertEqual(edited.main[0].sets, 6)
    XCTAssertEqual(edited.rows.count, 5)
    XCTAssertNil(d.replacing(99, with: bench), "a row the draft does not hold")

    let noWarmup = try XCTUnwrap(d.replacing(0, with: nil))
    XCTAssertTrue(noWarmup.warmup.isEmpty, "a draft can do without a warm-up")
    var rest = noWarmup
    for key in [1, 2, 3] { rest = try XCTUnwrap(rest.replacing(key, with: nil)) }
    XCTAssertEqual(rest.main.map(\.exercise), ["Mystery move"])
    XCTAssertNil(rest.replacing(4, with: nil), "the training phase keeps at least one exercise")
  }

  func testAFollowedCreatorIsSentWithItsLinkAndReminder() throws {
    XCTAssertNil(CreatorForm().request().body)
    XCTAssertNotNil(CreatorForm().request().error)
    var form = CreatorForm(name: " Creator A ", platform: "douyin", profile: "example.test/u/1", remindDays: 14)
    XCTAssertNil(form.request().body, "a profile link has to be https")
    form.profile = "my page: https://example.test/u/1"
    let body = try XCTUnwrap(form.request().body)
    XCTAssertEqual(body["name"] as? String, "Creator A")
    XCTAssertEqual(body["platform"] as? String, "douyin")
    XCTAssertEqual(body["profile_url"] as? String, "https://example.test/u/1")
    XCTAssertEqual(body["remind_days"] as? Int, 14)
    let bare = try XCTUnwrap(CreatorForm(name: "Creator B", remindDays: 0).request().body)
    XCTAssertNil(bare["platform"])
    XCTAssertNil(bare["profile_url"])
    XCTAssertEqual(bare["remind_days"] as? Int, 0, "0 = never remind")

    XCTAssertEqual(CreatorForm.intervals(ImportLimits(), current: 21), [0, 7, 14, 21, 30], "the creator's own interval is one of the choices")
    var short = ImportLimits()
    short.remindMaxDays = 20
    XCTAssertEqual(CreatorForm.intervals(short, current: 7), [0, 7, 14])
  }

  func testAStillAloneIsKeptForAComboAndTheNewSheetOpens() throws {
    let fm = FileManager.default
    let dir = fm.temporaryDirectory.appendingPathComponent("w2w-import-\(UUID().uuidString)", isDirectory: true)
    try fm.createDirectory(at: dir, withIntermediateDirectories: true)
    defer { try? fm.removeItem(at: dir) }
    let store = TrainingClipStore(account: dir)
    try store.save(still: Data([7]), card: 5, slug: TrainingClipStore.cover)
    XCTAssertNotNil(store.still(card: 5, slug: TrainingClipStore.cover), "the cover of a combo read from a post")
    XCTAssertNil(store.clip(card: 5, slug: TrainingClipStore.cover))
    try store.save(still: Data([8]), card: 5, slug: "bench_press")
    XCTAssertEqual(try Data(contentsOf: store.stillURL(card: 5, slug: "bench_press")), Data([8]), "the picture of an image post that shows an exercise")
    XCTAssertEqual(store.cards(), [5])

    XCTAssertEqual(TrainingSheet.dev("add-creator", muscle: nil)?.id, "add-creator")
    XCTAssertTrue(CardImportFlow.Stage.listening.working)
    XCTAssertFalse(CardImportFlow.Stage.draft.working)
    XCTAssertFalse(CardImportFlow.Stage.saved(3).working)
  }

  // MARK: a superset is one thing with one prescription (each of its exercises shows it)

  func testASupersetIsChangedAsAWholeFromAnyOfItsExercises() throws {
    let d = try XCTUnwrap(ImportDraft.parse(json(draftJSON)))
    let second = d.main[2]
    XCTAssertEqual(d.together(second).map(\.exercise), ["fly", "push_up"])
    XCTAssertEqual(d.together(d.main[0]).map(\.exercise), ["bench_press"], "an exercise alone")

    var form = ImportRowForm(row: second)
    form.sets = "5"
    form.clipStart = "0:10"
    form.clipEnd = "0:15"
    let row = try XCTUnwrap(form.apply(to: second, maxClip: 300, duration: 58).row)
    let edited = try XCTUnwrap(d.replacing(second.key, with: row))
    for r in edited.together(edited.main[1]) {
      XCTAssertEqual(r.sets, 5, r.name)
      XCTAssertEqual(r.clip, "0:10\u{2013}0:15", r.name)
      XCTAssertEqual(r.group, "A", "still done together")
    }
    XCTAssertEqual(edited.main[1].exercise, "fly")
    XCTAssertEqual(edited.main[1].status, "active", "what belongs to the exercise itself stays")
    XCTAssertEqual(edited.main[2].status, "banned")
    XCTAssertEqual(edited.main[0], d.main[0], "the exercises outside the set stay as they were")

    // what goes to the server: one item, with what was set on its second exercise
    let main = try XCTUnwrap(edited.body()["main"] as? [[String: Any]])
    XCTAssertEqual(main.map { $0["exercise"] as? String }, ["bench_press", "fly + push_up", "Mystery move"])
    XCTAssertEqual(main[1]["sets"] as? Int, 5)
    XCTAssertEqual(main[1]["clip_start_sec"] as? Int, 10)
    XCTAssertEqual(main[1]["clip_end_sec"] as? Int, 15)

    // emptying a field is a change of the whole set too
    form.clipStart = ""
    form.clipEnd = ""
    let bare = try XCTUnwrap(edited.replacing(second.key, with: XCTUnwrap(form.apply(to: row, maxClip: 300, duration: 58).row)))
    XCTAssertEqual(bare.together(second).map(\.clip), [nil, nil])
    let without = try XCTUnwrap((bare.body()["main"] as? [[String: Any]])?[1])
    XCTAssertNil(without["clip_start_sec"])
    XCTAssertEqual(without["sets"] as? Int, 5)
  }

  func testTheAnswerIsReadBackAgainstWhatWasSet() throws {
    let d = try XCTUnwrap(ImportDraft.parse(json(draftJSON)))
    var row = d.main[2]
    row.sets = 5
    row.clipStart = 10
    row.clipEnd = 15
    let sent = try XCTUnwrap(d.replacing(row.key, with: row))
    XCTAssertTrue(sent.kept(row.key, in: sent))
    XCTAssertFalse(sent.kept(row.key, in: d), "the server answered with the old sets and no clip")

    var half = sent
    half.rows[2].sets = 3
    XCTAssertFalse(sent.kept(row.key, in: half), "one exercise of the set is not as it was set")
    var filled = sent
    for i in [2, 3] { filled.rows[i].restSec = 60 }
    XCTAssertTrue(sent.kept(row.key, in: filled), "a field left empty may be filled in by the server")
    var fewer = sent
    fewer.rows.removeLast()
    XCTAssertFalse(sent.kept(row.key, in: fewer))
    XCTAssertFalse(sent.kept(99, in: sent))
  }

  // MARK: which AI reads a post

  func testThePageSaysWhichAIGetsThePostAndOnWhoseBill() throws {
    let limits = try XCTUnwrap(ImportLimits.parse(json(#"{"max_items": 20, "ai": {"ready": true, "key": "p:7", "name": "Example AI", "model": "m-1", "sees": true}}"#)))
    let own = try XCTUnwrap(limits.reader)
    XCTAssertEqual(own, ImportReader(ready: true, key: "p:7", name: "Example AI", sees: true, message: nil))
    XCTAssertTrue(ImportReader.note(own).contains("Example AI"))
    let unsure = try XCTUnwrap(ImportReader.parse(json(#"{"ready": true, "key": "p:8", "name": "Example AI", "sees": null}"#)))
    XCTAssertNil(unsure.sees)
    XCTAssertGreaterThan(ImportReader.note(unsure).count, ImportReader.note(own).count, "it also says the pictures depend on the model")
    let none = try XCTUnwrap(ImportReader.parse(json(#"{"ready": false, "code": "import_needs_own_ai", "message": "set one up"}"#)))
    XCTAssertFalse(none.ready)
    XCTAssertEqual(none.message, "set one up")
    XCTAssertNil(try XCTUnwrap(ImportLimits.parse(json(#"{"max_items": 20}"#))).reader, "a server that does not say")
    XCTAssertFalse(ImportReader.note(nil).isEmpty)
  }

  func testOnlyAPostThatWasNotRecognisedHasFailed() {
    XCTAssertEqual(CardImportFlow.outcome("draft", card: nil), .draft)
    XCTAssertEqual(CardImportFlow.outcome("reading", card: nil), .reading)
    XCTAssertEqual(CardImportFlow.outcome("saved", card: 6), .saved(6))
    XCTAssertEqual(CardImportFlow.outcome("discarded", card: nil), .dropped)
    XCTAssertEqual(CardImportFlow.outcome("failed", card: nil), .failed(""))
  }

  private static let ownAI = #"{"ready": true, "key": "p:7", "name": "Example AI", "sees": true}"#
  private static let otherAI = #"{"ready": true, "key": "p:8", "name": "Other AI", "sees": true}"#
  private static let noAI = #"{"ready": false, "code": "import_needs_own_ai", "message": "set up your own AI"}"#

  /// A server with one open import: `ai` is what the follow page names, `post` answers the post itself.
  @MainActor private func flow(shown: String, now ai: @escaping () -> String, post: StubProtocol.Reply) throws -> CardImportFlow {
    StubProtocol.reset([])
    StubProtocol.route = { r in
      let path = r.url?.path ?? ""
      if path == CardImportAPI.items(3) { return post }
      if path == CardImportAPI.imports {
        return .init(status: 200, body: #"{"imports": [{"id": 3, "creator": "Creator A", "platform": "", "state": "open", "max_items": 20, "items": []}]}"#)
      }
      if path == TrainingCardAPI.follow { return .init(status: 200, body: #"{"creators": [], "mine": [], "platforms": [], "import": {"max_items": 20, "ai": \#(ai())}}"#) }
      if path == CardImportAPI.batch(3) {
        return .init(status: 200, body: #"{"id": 3, "creator": "Creator A", "platform": "", "state": "open", "max_items": 20, "items": [{"id": 9, "position": 1, "source_kind": "image_text", "label": "", "status": "draft", "title": "Push day"}]}"#)
      }
      return .init(status: 404)
    }
    var cfg = AccountConfig(server: "https://body.example.com")
    cfg.userId = 1
    let api = APIClient(baseURL: URL(string: "https://body.example.com")!, token: { "example-token" }, session: StubProtocol.session(), sleep: { _ in })
    let store = TrainingStore(session: AccountSession(config: cfg, api: api, db: try AppDatabase.inMemory(), flags: []))
    let creator = try XCTUnwrap(FollowCreator.parse(json(#"{"key": "creator a", "creator": "Creator A", "platform": "", "cards": [], "plans": []}"#)))
    return CardImportFlow(store: store, creator: creator, limits: try XCTUnwrap(ImportLimits.parse(json(#"{"max_items": 20, "ai": \#(shown)}"#))))
  }

  @MainActor private func add(_ f: CardImportFlow) {
    let picture = UIGraphicsImageRenderer(size: CGSize(width: 40, height: 60)).image { c in
      UIColor.gray.setFill()
      c.fill(CGRect(x: 0, y: 0, width: 40, height: 60))
    }
    f.add(link: nil, pageText: nil, media: .pictures([picture]))
  }

  private func sent() -> [URLRequest] { StubProtocol.requests.filter { $0.httpMethod == "POST" && $0.url?.path == CardImportAPI.items(3) } }

  @MainActor private func until(_ what: String, _ cond: () -> Bool) async throws {
    let deadline = Date().addingTimeInterval(30)
    while !cond() {
      guard Date() < deadline else { return XCTFail("timed out: \(what)") }
      try await Task.sleep(nanoseconds: 10_000_000)
    }
  }

  @MainActor func testWithoutAnAIOfTheirOwnNothingLeavesThePhoneAndThePostWaits() async throws {
    var now = Self.noAI
    let f = try flow(shown: Self.noAI, now: { now }, post: .init(status: 200, body: #"{"item": {"id": 9, "position": 1, "source_kind": "image_text", "label": "", "status": "draft"}}"#))
    defer { StubProtocol.reset([]) }
    add(f)
    f.run()
    try await until("held") { f.held != nil }
    XCTAssertEqual(f.held, "set up your own AI")
    XCTAssertEqual(f.posts.map(\.stage), [.waiting])
    XCTAssertFalse(f.running, "the page can be used again")
    XCTAssertTrue(StubProtocol.requests.allSatisfy { $0.httpMethod == "GET" }, "no frame, no text, not even an import")

    // the user picked their own AI and starts again: the same post goes, to that AI
    now = Self.ownAI
    try await until("draft") {
      f.run()   // does nothing while the last run is still ending
      return f.posts.first?.stage == .draft
    }
    XCTAssertEqual(sent().count, 1)
    let r = try XCTUnwrap(sent().first)
    let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(r.httpBodyStream.map(DeltaRemoteTests.read) ?? r.httpBody)) as? [String: Any])
    XCTAssertEqual(body["ai"] as? String, "p:7", "the server checks it against the AI in use")
  }

  @MainActor func testAnotherAIThanThePageNamedIsAskedAboutFirst() async throws {
    let refused = StubProtocol.Reply(status: 409, body: #"{"detail": {"code": "import_ai_changed", "message": "now it is Other AI"}}"#)
    let f = try flow(shown: Self.ownAI, now: { Self.otherAI }, post: refused)
    defer { StubProtocol.reset([]) }
    add(f)
    f.run()
    try await until("held") { f.held != nil }
    XCTAssertEqual(f.held, "now it is Other AI")
    XCTAssertEqual(f.posts.map(\.stage), [.waiting], "not failed: it goes when the user starts again")
    XCTAssertEqual(f.reader?.name, "Other AI", "the page names the AI that would get it now")
    XCTAssertEqual(sent().count, 1, "not sent again by itself")
  }

  @MainActor func testARefusalThatIsNotAboutTheAIEndsThatPostOnly() async throws {
    let f = try flow(shown: Self.ownAI, now: { Self.ownAI }, post: .init(status: 409, body: #"{"detail": {"code": "busy", "message": "still answering"}}"#))
    defer { StubProtocol.reset([]) }
    add(f)
    f.run()
    try await until("failed") { f.posts.first?.stage == .failed("still answering") }
    XCTAssertNil(f.held)
  }
}
