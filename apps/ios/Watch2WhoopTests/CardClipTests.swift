import AVFoundation
import XCTest
@testable import Watch2Whoop

// The explanation clips on this phone (docs/training-cards.md sections 3b and 11): a combo can be kept without them, the
// user is told, and the same video picked again brings them back. The videos are made here (a grey that gets lighter every
// second) and are really cut, read back and played. Fictional creators and exercises only.

private func json(_ s: String) -> [String: Any] { (try? JSONSerialization.jsonObject(with: Data(s.utf8))) as? [String: Any] ?? [:] }

/// A video of `seconds` seconds, one shade per second; a key frame only every 5 s, so a cut rarely starts on one.
func makeVideo(_ seconds: Double, in dir: URL, name: String = UUID().uuidString) async throws -> URL {
  let url = dir.appendingPathComponent(name + ".mp4")
  let size = CGSize(width: 320, height: 240)
  let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
  let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
    AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: size.width, AVVideoHeightKey: size.height,
    AVVideoCompressionPropertiesKey: [AVVideoMaxKeyFrameIntervalKey: 50],
  ])
  let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [
    kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA, kCVPixelBufferWidthKey as String: size.width, kCVPixelBufferHeightKey as String: size.height,
  ])
  writer.add(input)
  guard writer.startWriting() else { throw writer.error ?? CocoaError(.fileWriteUnknown) }
  writer.startSession(atSourceTime: .zero)
  for i in 0..<Int(seconds * 10) {
    while !input.isReadyForMoreMediaData { try await Task.sleep(nanoseconds: 2_000_000) }
    var buffer: CVPixelBuffer?
    CVPixelBufferPoolCreatePixelBuffer(nil, try XCTUnwrap(adaptor.pixelBufferPool), &buffer)
    let b = try XCTUnwrap(buffer)
    CVPixelBufferLockBaseAddress(b, [])
    memset(CVPixelBufferGetBaseAddress(b), Int32(20 + (i / 10) * 15), CVPixelBufferGetDataSize(b))
    CVPixelBufferUnlockBaseAddress(b, [])
    adaptor.append(b, withPresentationTime: CMTime(value: CMTimeValue(i), timescale: 10))
  }
  input.markAsFinished()
  writer.endSession(atSourceTime: CMTime(value: CMTimeValue(seconds * 10), timescale: 10))
  await writer.finishWriting()
  guard writer.status == .completed else { throw writer.error ?? CocoaError(.fileWriteUnknown) }
  return url
}

/// How light the picture is at a second (0…255).
private func shade(_ url: URL, at seconds: Double) async throws -> Int {
  let gen = AVAssetImageGenerator(asset: AVURLAsset(url: url))
  gen.requestedTimeToleranceBefore = .zero
  gen.requestedTimeToleranceAfter = .zero
  let image = try await gen.image(at: CMTime(seconds: seconds, preferredTimescale: 600)).image
  var px = [UInt8](repeating: 0, count: 4)
  let c = try XCTUnwrap(CGContext(data: &px, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
  c.draw(image, in: CGRect(x: 0, y: 0, width: 1, height: 1))
  return Int(px[0])
}

final class CardClipTests: XCTestCase {
  private var dir: URL!
  private let cardId = 990_005

  override func setUpWithError() throws {
    dir = FileManager.default.temporaryDirectory.appendingPathComponent("w2w-clips-\(UUID().uuidString)", isDirectory: true)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
  }

  override func tearDown() {
    StubProtocol.reset([])
    try? FileManager.default.removeItem(at: dir)
  }

  /// A superset (fly + push_up at 0:04–0:09) and one exercise alone.
  private func card(kind: String = "video", bench: String = #""clip_start_sec": 1, "clip_end_sec": 4"#) throws -> TrainingCardDetail {
    try XCTUnwrap(TrainingCardDetail.parse(json("""
    {"card": {"id": \(cardId), "title": "Push day", "creator": "Creator A", "source_kind": "\(kind)",
              "warmup": [{"exercise": "bench_press", "name": "Bench press", "clip_start_sec": 9, "clip_end_sec": 10},
                         {"exercise": "band_pull", "name": "Band pull"}],
              "main": [{"exercise": "bench_press", "name": "Bench press"\(bench.isEmpty ? "" : ", " + bench)},
                       {"exercise": "fly", "name": "Fly", "group": "m-ss1", "clip_start_sec": 4, "clip_end_sec": 9},
                       {"exercise": "push_up", "name": "Push-up", "group": "m-ss1", "clip_start_sec": 4, "clip_end_sec": 9},
                       {"exercise": "row", "name": "Row", "clip_start_sec": 2, "clip_end_sec": 6, "from": {"card_id": 7, "title": "Pull", "creator": "Creator B"}},
                       {"name": "Mystery move", "unresolved": true, "clip_start_sec": 1, "clip_end_sec": 2}]}}
    """)))
  }

  private func temporaries() throws -> Set<String> {
    Set(try FileManager.default.contentsOfDirectory(atPath: FileManager.default.temporaryDirectory.path).filter { $0.hasPrefix("card-clip-") || $0.hasPrefix("card-import-") })
  }

  // MARK: which clips a combo should have, and when the user is offered to pick the video again

  func testOnlyUsableSecondsOfASavedVideoAreClips() throws {
    let c = try card()
    XCTAssertEqual(c.clipMarks.map(\.slug), ["bench_press", "fly", "push_up"], "both exercises of the superset; not another combo's, not an unknown one")
    XCTAssertEqual(c.clipMarks[0].text, "0:01\u{2013}0:04", "the training phase's own mark, as on the explanation page")
    XCTAssertTrue(try card(kind: "image_text").clipMarks.isEmpty)
    XCTAssertTrue(try card(kind: "manual").clipMarks.isEmpty)
    XCTAssertEqual(ClipMark.list([("a", 5, 5), ("b", nil, 4), ("c", -1, 4), (nil, 1, 2), ("d", 1, 2)]).map(\.slug), ["d"])
  }

  @MainActor func testPickingAgainIsOnlyOfferedForAClipThatIsMissing() throws {
    let c = try card()
    XCTAssertEqual(ClipRestore.offer(c, slug: "push_up", importing: true, here: false)?.text, "0:04\u{2013}0:09")
    XCTAssertNil(ClipRestore.offer(c, slug: "push_up", importing: true, here: true), "the clip is here")
    XCTAssertNil(ClipRestore.offer(c, slug: "push_up", importing: false, here: false), "importing is off for this account")
    XCTAssertNil(ClipRestore.offer(c, slug: "band_pull", importing: true, here: false), "the creator does not explain it")
    XCTAssertNil(ClipRestore.offer(try card(kind: "image_text"), slug: "push_up", importing: true, here: false), "a picture post")
    XCTAssertNil(ClipRestore.offer(nil, slug: "push_up", importing: true, here: false))
  }

  func testWhatIsSaidAboutMissingClips() {
    XCTAssertNil(CardImportFlow.clipNote(0))
    XCTAssertTrue(CardImportFlow.clipNote(2)?.contains("2") == true)
    XCTAssertNotNil(CardImportFlow.clipNote(nil), "not known is not the same as all there")
  }

  // MARK: a real cut

  @MainActor func testAClipShowsItsPartOfTheVideoAndPlays() async throws {
    let video = try await makeVideo(12, in: dir)
    let mark = ClipMark(slug: "fly", start: 4, end: 9)
    let clip = try await CardImportMedia.clip(video, mark)
    defer { try? FileManager.default.removeItem(at: clip) }
    let length = await CardImportMedia.playable(clip)
    XCTAssertEqual(try XCTUnwrap(length), 5, accuracy: 0.3)
    for t in [0.5, 2.5, 4.5] {
      let got = try await shade(clip, at: t), want = try await shade(video, at: 4 + t)
      XCTAssertEqual(got, want, accuracy: 5, "at \(t) s")
    }

    let player = AVPlayer(url: clip)
    player.isMuted = true
    player.play()
    let deadline = Date().addingTimeInterval(20)
    while player.currentTime().seconds < 0.5, Date() < deadline { try await Task.sleep(nanoseconds: 50_000_000) }
    XCTAssertEqual(player.currentItem?.status, .readyToPlay)
    XCTAssertGreaterThanOrEqual(player.currentTime().seconds, 0.5, "it really runs")
    player.pause()
  }

  func testAPartThatIsNotInTheVideoIsRefusedNotShortened() async throws {
    let before = try temporaries()
    let video = try await makeVideo(8, in: dir)
    func problem(_ url: URL, _ a: Double, _ z: Double) async -> CardImportMedia.ClipProblem? {
      do {
        let out = try await CardImportMedia.clip(url, ClipMark(slug: "fly", start: a, end: z))
        try? FileManager.default.removeItem(at: out)
        return nil
      } catch { return error as? CardImportMedia.ClipProblem }
    }
    var got = await problem(video, 4, 9)
    XCTAssertEqual(got, .tooShort(8), "a shorter clip would look like the whole explanation")
    got = await problem(video, 20, 25)
    XCTAssertEqual(got, .tooShort(8))
    got = await problem(video, 4, 8)
    XCTAssertNil(got, "up to the very end")
    let text = dir.appendingPathComponent("notes.mp4")
    try Data("not a video".utf8).write(to: text)
    got = await problem(text, 1, 2)
    XCTAssertEqual(got, .unreadable)
    got = await problem(dir.appendingPathComponent("gone.mp4"), 1, 2)
    XCTAssertEqual(got, .unreadable)
    XCTAssertEqual(try temporaries(), before, "nothing is left behind")
    for p in [CardImportMedia.ClipProblem.unreadable, .tooShort(8), .failed] { XCTAssertFalse(p.message(ClipMark(slug: "fly", start: 4, end: 9)).isEmpty) }
  }

  func testMarksAgainstALengthRoundedUpStillCut() async throws {
    let video = try await makeVideo(7.6, in: dir)   // shown and sent as 8 s
    let clip = try await CardImportMedia.clip(video, ClipMark(slug: "fly", start: 5, end: 8))
    defer { try? FileManager.default.removeItem(at: clip) }
    let length = await CardImportMedia.playable(clip)
    XCTAssertEqual(try XCTUnwrap(length), 2.6, accuracy: 0.3)
  }

  // MARK: filling the store

  func testOnlyMissingAndDamagedClipsAreCutAgain() async throws {
    let store = TrainingClipStore(account: dir)
    let video = try await makeVideo(12, in: dir)
    let marks = try card().clipMarks
    // the first plays and is another take, the second is damaged
    try store.save(clip: try await makeVideo(2, in: dir), still: Data([1]), card: cardId, slug: "bench_press")
    let mine = try Data(contentsOf: store.clipURL(card: cardId, slug: "bench_press"))
    let broken = dir.appendingPathComponent("broken.mp4")
    try mine.prefix(400).write(to: broken)
    try store.save(clip: broken, still: nil, card: cardId, slug: "fly")
    XCTAssertNotNil(store.clip(card: cardId, slug: "fly"))
    var left = await store.missing(marks, card: cardId)
    XCTAssertEqual(left.map(\.slug), ["fly", "push_up"], "a file that does not play is not a clip")

    left = await store.fill(marks + [ClipMark(slug: "row", start: 10, end: 20)], card: cardId, from: video)
    XCTAssertEqual(left.map(\.slug), ["row"], "what is not in the video stays missing")
    XCTAssertNil(store.clip(card: cardId, slug: "row"))
    XCTAssertEqual(try Data(contentsOf: store.clipURL(card: cardId, slug: "bench_press")), mine, "a clip that plays is left alone")
    XCTAssertEqual(try Data(contentsOf: store.stillURL(card: cardId, slug: "bench_press")), Data([1]))
    for slug in ["fly", "push_up"] {
      let url = await store.playable(card: cardId, slug: slug)
      XCTAssertNotNil(url, slug)
      XCTAssertNotNil(store.still(card: cardId, slug: slug), slug)
    }
  }

  // MARK: 重选原视频

  @MainActor func testTheCutIsShownFirstAndKeptOnlyWhenTheUserSaysSo() async throws {
    let store = TrainingClipStore(account: dir)
    store.keep(sourceLength: 12, card: cardId)
    let c = try card()
    let mark = try XCTUnwrap(ClipRestore.offer(c, slug: "push_up", importing: true, here: false))
    let before = try temporaries()
    StubProtocol.reset([])

    let r = ClipRestore()
    var video: ImportedFile? = ImportedFile(try await makeVideo(12, in: dir))
    let source = try XCTUnwrap(video?.url)
    await r.cut(mark, card: c.id, from: { video }, clips: store)
    if case .preview(let take) = r.stage { XCTAssertNil(take.doubt) } else { return XCTFail("no cut to look at: \(r.stage)") }
    XCTAssertNil(store.clip(card: c.id, slug: "push_up"), "nothing is kept yet")

    let left = await r.keep(c, clips: store)
    XCTAssertEqual(left, 0)
    for slug in ["bench_press", "fly", "push_up"] {
      let url = await store.playable(card: c.id, slug: slug)
      XCTAssertNotNil(url, "\(slug): one pick brings back every clip of the combo")
    }
    XCTAssertTrue(StubProtocol.requests.isEmpty, "no server, no AI")

    // looked at and not kept: the page goes, and so do the cut and the copy of the video
    try FileManager.default.removeItem(at: store.clipURL(card: c.id, slug: "fly"))
    await leave(try XCTUnwrap(c.clipMarks.first { $0.slug == "fly" }), c, store, video)
    video = nil
    XCTAssertNil(store.clip(card: c.id, slug: "fly"))
    XCTAssertEqual(try temporaries(), before)
    XCTAssertFalse(FileManager.default.fileExists(atPath: source.path), "nor the copy of the picked video")
  }

  @MainActor private func leave(_ mark: ClipMark, _ c: TrainingCardDetail, _ store: TrainingClipStore, _ video: ImportedFile?) async {
    let r = ClipRestore()
    await r.cut(mark, card: c.id, from: { video }, clips: store)
    if case .preview = r.stage {} else { XCTFail("no cut to look at") }
  }

  @MainActor func testAWrongVideoIsNeverReportedAsKept() async throws {
    let store = TrainingClipStore(account: dir)
    store.keep(sourceLength: 12, card: cardId)
    let c = try card()
    let mark = try XCTUnwrap(c.clipMarks.last)
    let r = ClipRestore()
    func failed() -> String? { if case .failed(let why) = r.stage { return why } else { return nil } }

    let short = ImportedFile(try await makeVideo(6, in: dir))
    await r.cut(mark, card: c.id, from: { short }, clips: store)
    XCTAssertTrue(failed()?.contains("0:06") == true, "says why: \(String(describing: failed()))")
    var left = await r.keep(c, clips: store)
    XCTAssertNil(left, "there is nothing to keep")

    await r.cut(mark, card: c.id, from: { nil }, clips: store)
    XCTAssertNotNil(failed(), "the library could not hand it over")

    let longer = ImportedFile(try await makeVideo(16, in: dir))
    await r.cut(mark, card: c.id, from: { longer }, clips: store)
    guard case .preview(let take) = r.stage else { return XCTFail("no cut to look at") }
    XCTAssertTrue(take.doubt?.contains("0:16") == true && take.doubt?.contains("0:12") == true, "another length than the imported one is said")
    XCTAssertEqual(store.sourceLength(card: c.id), 12)
    XCTAssertTrue(["bench_press", "fly", "push_up"].allSatisfy { store.clip(card: c.id, slug: $0) == nil })

    // the phone cannot write the clip: said, not claimed
    try FileManager.default.removeItem(at: store.root)
    try Data([0]).write(to: store.root)
    left = await r.keep(c, clips: store)
    XCTAssertNil(left)
    XCTAssertNotNil(failed())
  }

  // MARK: keeping a draft

  private func draft(_ end: Int) -> String {
    """
    {"item": {"id": 9, "position": 1, "source_kind": "video", "label": "", "status": "draft", "duration_sec": 12, "title": "Push day",
              "warmup_count": 0, "main_count": 3,
              "card": {"title": "Push day", "warmup": [],
                       "main": [{"exercise": "bench_press", "name": "Bench press", "sets": 4, "status": "active", "clip_start_sec": 1, "clip_end_sec": \(end)},
                                {"exercise": "fly", "name": "Fly", "sets": 3, "status": "active", "group": "A", "clip_start_sec": 4, "clip_end_sec": 9},
                                {"exercise": "push_up", "name": "Push-up", "sets": 3, "status": "active", "group": "A", "clip_start_sec": 4, "clip_end_sec": 9}]}}}
    """
  }

  @MainActor private func flow() throws -> CardImportFlow {
    let item = #"{"id": 9, "position": 1, "source_kind": "video", "label": "", "status": "draft", "title": "Push day"}"#
    let batch = #"{"id": 3, "creator": "Creator A", "platform": "", "state": "open", "max_items": 20, "items": [\#(item)]}"#
    let id = cardId
    let over = batch.replacingOccurrences(of: #""state": "open""#, with: #""state": "closed""#).replacingOccurrences(of: #""status": "draft""#, with: #""status": "saved", "card_id": \#(id)"#)
    StubProtocol.reset([])
    StubProtocol.route = { r in
      switch r.url?.path ?? "" {
      case CardImportAPI.items(3): return .init(status: 200, body: #"{"item": \#(item)}"#)
      case CardImportAPI.imports: return .init(status: 200, body: #"{"imports": [\#(batch)]}"#)
      case CardImportAPI.batch(3): return .init(status: 200, body: #"{"import": \#(batch)}"#)
      case CardImportAPI.confirm(3): return .init(status: 200, body: #"{"import": \#(over), "saved": [{"item_id": 9, "card_id": \#(id)}], "kept": []}"#)
      default: return .init(status: 404)
      }
    }
    var cfg = AccountConfig(server: "https://body.example.com")
    cfg.userId = 1
    let api = APIClient(baseURL: URL(string: "https://body.example.com")!, token: { "example-token" }, session: StubProtocol.session(), sleep: { _ in })
    let store = TrainingStore(session: AccountSession(config: cfg, api: api, db: try AppDatabase.inMemory(), flags: []))
    store.clips?.remove(card: cardId)
    let creator = try XCTUnwrap(FollowCreator.parse(json(#"{"key": "creator a", "creator": "Creator A", "platform": "", "cards": [], "plans": []}"#)))
    let f = CardImportFlow(store: store, creator: creator, limits: ImportLimits())
    f.listen = false
    return f
  }

  private func posts(_ path: String) -> Int { StubProtocol.requests.filter { $0.httpMethod == "POST" && $0.url?.path == path }.count }

  @MainActor private func read(_ f: CardImportFlow, _ video: URL) async throws {
    f.add(link: nil, pageText: nil, media: .video(ImportedFile(video), seconds: 12))
    f.run()
    let deadline = Date().addingTimeInterval(60)
    while f.posts.first?.stage != .draft {
      guard Date() < deadline else { return XCTFail("timed out: \(String(describing: f.posts.first?.stage))") }
      try await Task.sleep(nanoseconds: 20_000_000)
    }
  }

  @MainActor func testAKeptComboHasItsClipsOrSaysHowManyAreMissing() async throws {
    let f = try flow()
    let clips = try XCTUnwrap(f.store.clips)
    defer { clips.remove(card: cardId) }
    try await read(f, try await makeVideo(12, in: dir))
    var kept = await f.keep(9, draft: ImportDraft.parse(json(draft(4))))
    XCTAssertEqual(kept, .combo(note: nil))
    XCTAssertEqual(f.posts.first?.stage, .saved(cardId))
    XCTAssertNil(f.posts.first?.clipNote)
    for slug in ["bench_press", "fly", "push_up"] {
      let url = await clips.playable(card: cardId, slug: slug)
      XCTAssertNotNil(url, slug)
    }
    XCTAssertNotNil(clips.still(card: cardId, slug: TrainingClipStore.cover))
    XCTAssertEqual(clips.sourceLength(card: cardId), 12)

    // one mark runs past the video: the combo is kept all the same, and the missing clip is told
    clips.remove(card: cardId)
    let g = try flow()
    try await read(g, try await makeVideo(12, in: dir))
    kept = await g.keep(9, draft: ImportDraft.parse(json(draft(20))))
    XCTAssertEqual(kept, .combo(note: CardImportFlow.clipNote(1)))
    XCTAssertEqual(g.posts.first?.stage, .saved(cardId))
    XCTAssertEqual(g.posts.first?.clipNote, CardImportFlow.clipNote(1))
    XCTAssertEqual(posts(CardImportAPI.confirm(3)), 1)
  }

  @MainActor func testADraftReadEarlierIsKeptAndItsClipsComeFromTheVideoPickedAgain() async throws {
    let f = try flow()
    let clips = try XCTUnwrap(f.store.clips)
    defer { clips.remove(card: cardId) }
    await f.resume()
    XCTAssertTrue(f.posts.isEmpty, "the copy of the video went with the sheet")
    let kept = await f.keep(9, draft: ImportDraft.parse(json(draft(4))))
    XCTAssertEqual(kept, .combo(note: CardImportFlow.clipNote(3)), "the combo is there, its clips are not")

    StubProtocol.requests = []
    let c = try card()
    let video = ImportedFile(try await makeVideo(12, in: dir))
    let r = ClipRestore()
    await r.cut(try XCTUnwrap(ClipRestore.offer(c, slug: "fly", importing: true, here: false)), card: c.id, from: { video }, clips: clips)
    let left = await r.keep(c, clips: clips)
    XCTAssertEqual(left, 0)
    let url = await clips.playable(card: cardId, slug: "push_up")
    XCTAssertNotNil(url, "the other exercise of the superset too")
    XCTAssertTrue(StubProtocol.requests.isEmpty, "nothing is uploaded, read by an AI or saved a second time")
  }
}
