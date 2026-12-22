import UIKit
import XCTest
@testable import Watch2Whoop

// What the import page shows after the server answered (docs/training-cards.md section 11): a post being read becomes a
// draft, a draft that was kept or dropped leaves the list, the others stay, a full import that is finished makes room for
// the next, and with as many imports open as allowed the user may end one with nothing left in it. The stand-in below answers in the server's own shapes: every answer about one import is `{"import": …}`.
// Fictional creators and exercises only.

private func json(_ s: String) -> [String: Any] { (try? JSONSerialization.jsonObject(with: Data(s.utf8))) as? [String: Any] ?? [:] }

/// The import endpoints with their state. A post is `reading` when it is sent and a draft after `polls` looks at its import;
/// an import closes when it is confirmed and no draft and nothing being read is left (never by dropping one).
private final class ImportServer {
  struct Item {
    var id: Int
    var status: String
    var card: Int?
  }

  struct Batch {
    var id: Int
    var creator = "Creator A"
    var state = "open"
    var items: [Item] = []
  }

  var batches: [Batch]
  var polls = 2
  /// The draft's name is taken: it stays a draft with this reason.
  var refuse: String?
  /// How many may be open, and whether the list says so (an older server does not).
  var maxOpen = 3
  var saysMaxOpen = true
  /// What the follow page says about the AI (nil: that page cannot be read).
  var ai: String?
  /// The bodies of the confirmations and of the posts, as they came.
  private(set) var confirmed: [[String: Any]] = []
  private(set) var sent: [[String: Any]] = []
  /// Answers instead of the server, after the server did its part.
  var instead: ((URLRequest) -> StubProtocol.Reply?)?
  private var nextItem = 500
  private var looked: [Int: Int] = [:]

  init(_ batches: [Batch]) { self.batches = batches }

  static func item(_ it: Item) -> [String: Any] {
    var out: [String: Any] = ["id": it.id, "position": it.id, "source_kind": "image_text", "label": "", "status": it.status, "warmup_count": 1, "main_count": 3]
    if it.status == "draft" || it.status == "saved" { out["title"] = "Combo \(it.id)" }
    if let card = it.card { out["card_id"] = card }
    return out
  }

  static func view(_ b: Batch) -> [String: Any] {
    ["id": b.id, "creator": b.creator, "creator_id": NSNull(), "platform": "", "state": b.state, "items": b.items.map(item), "max_items": 20, "can_confirm": true]
  }

  static func reply(_ j: [String: Any], _ status: Int = 200) -> StubProtocol.Reply {
    .init(status: status, body: String(decoding: (try? JSONSerialization.data(withJSONObject: j)) ?? Data(), as: UTF8.self))
  }

  private func refused(_ message: String) -> StubProtocol.Reply { Self.reply(["detail": message], 422) }

  func answer(_ r: URLRequest) -> StubProtocol.Reply {
    let real = handle(r)
    return instead?(r) ?? real
  }

  private func handle(_ r: URLRequest) -> StubProtocol.Reply {
    let path = r.url?.path ?? ""
    let method = r.httpMethod ?? "GET"
    let body = (r.httpBodyStream.map(DeltaRemoteTests.read) ?? r.httpBody).flatMap { (try? JSONSerialization.jsonObject(with: $0)) as? [String: Any] } ?? [:]
    if path == TrainingCardAPI.follow, let ai { return .init(status: 200, body: #"{"creators": [], "mine": [], "platforms": [], "import": {"max_items": 20, "ai": \#(ai)}}"#) }
    if path == CardImportAPI.imports {
      let open = batches.filter { $0.state == "open" }
      if method == "GET" {
        var out: [String: Any] = ["imports": open.reversed().map(Self.view), "max_items": 20]
        if saysMaxOpen { out["max_open"] = maxOpen }
        return Self.reply(out)
      }
      guard open.count < maxOpen else { return refused("too many") }
      batches.append(Batch(id: (batches.map(\.id).max() ?? 0) + 1, creator: body["creator"] as? String ?? ""))
      return Self.reply(["import": Self.view(batches[batches.count - 1])])
    }
    for n in batches.indices {
      let id = batches[n].id
      if path == CardImportAPI.batch(id) {
        for i in batches[n].items.indices where batches[n].items[i].status == "reading" {
          let it = batches[n].items[i].id
          looked[it, default: 0] += 1
          if looked[it, default: 0] >= polls { batches[n].items[i].status = "draft" }
        }
        return Self.reply(["import": Self.view(batches[n])])
      }
      if path == CardImportAPI.items(id) {
        guard batches[n].state == "open" else { return refused("already closed") }
        guard batches[n].items.count < 20 else { return refused("at most 20") }
        sent.append(body)
        nextItem += 1
        batches[n].items.append(Item(id: nextItem, status: "reading"))
        return Self.reply(["item": Self.item(batches[n].items[batches[n].items.count - 1]), "import_id": id])
      }
      if path == CardImportAPI.confirm(id) {
        confirmed.append(body)
        if batches[n].state != "open", body["item_ids"] as? [Int] == [] { return refused("already closed") }
        let ids = body["item_ids"] as? [Int] ?? batches[n].items.map(\.id)   // no list: every draft
        var saved: [[String: Any]] = [], kept: [[String: Any]] = []
        for i in batches[n].items.indices where ids.contains(batches[n].items[i].id) {
          let it = batches[n].items[i]
          if it.status == "draft", let refuse {
            kept.append(["item_id": it.id, "title": "Combo \(it.id)", "error": refuse])
            continue
          }
          if it.status == "draft" {
            batches[n].items[i].status = "saved"
            batches[n].items[i].card = 990_000 + it.id
          }
          if let card = batches[n].items[i].card { saved.append(["item_id": it.id, "card_id": card, "title": "Combo \(it.id)"]) }
        }
        if saved.isEmpty, batches[n].state != "open" { return refused("already closed") }
        if !batches[n].items.contains(where: { $0.status == "draft" || $0.status == "reading" }) { batches[n].state = "closed" }
        return Self.reply(["import": Self.view(batches[n]), "saved": saved, "kept": kept])
      }
      for i in batches[n].items.indices where path == CardImportAPI.item(id, batches[n].items[i].id) {
        let it = batches[n].items[i]
        if method == "DELETE" {
          if batches[n].state != "open" || it.status == "saved" { return refused("already a combo") }
          batches[n].items[i].status = "discarded"
          return Self.reply(["import": Self.view(batches[n])])
        }
        return Self.reply(["item": Self.item(it)])
      }
    }
    return .init(status: 404)
  }
}

final class CardImportReturnTests: XCTestCase {
  override func tearDown() { StubProtocol.reset([]) }

  private static func drafts(_ ids: Int...) -> [ImportServer.Item] { ids.map { .init(id: $0, status: "draft") } }
  private static func gone(_ n: Int) -> [ImportServer.Item] { (0..<n).map { .init(id: 100 + $0, status: "discarded") } }

  @MainActor private func flow(_ server: ImportServer, ai: String = "null") throws -> CardImportFlow {
    StubProtocol.reset([])
    StubProtocol.route = { server.answer($0) }
    var cfg = AccountConfig(server: "https://body.example.com")
    cfg.userId = 1
    let api = APIClient(baseURL: URL(string: "https://body.example.com")!, token: { "example-token" }, session: StubProtocol.session(), sleep: { _ in })
    let store = TrainingStore(session: AccountSession(config: cfg, api: api, db: try AppDatabase.inMemory(), flags: []))
    let creator = try XCTUnwrap(FollowCreator.parse(json(#"{"key": "creator a", "creator": "Creator A", "platform": "", "cards": [], "plans": []}"#)))
    return CardImportFlow(store: store, creator: creator, limits: try XCTUnwrap(ImportLimits.parse(json(#"{"ai": \#(ai)}"#))))
  }

  @MainActor private func add(_ f: CardImportFlow) {
    let picture = UIGraphicsImageRenderer(size: CGSize(width: 40, height: 60)).image { c in
      UIColor.gray.setFill()
      c.fill(CGRect(x: 0, y: 0, width: 40, height: 60))
    }
    f.add(link: nil, pageText: nil, media: .pictures([picture]))
  }

  private func asked(_ method: String, _ path: String) -> Int { StubProtocol.requests.filter { $0.httpMethod == method && $0.url?.path == path }.count }

  /// Runs the waiting posts to their end.
  @MainActor private func read(_ f: CardImportFlow, within seconds: TimeInterval = 20) async throws {
    f.run()
    let deadline = Date().addingTimeInterval(seconds)
    while f.started {
      guard Date() < deadline else { return XCTFail("timed out: \(f.posts.map(\.stage))") }
      try await Task.sleep(nanoseconds: 10_000_000)
    }
  }

  // MARK: reading

  @MainActor func testAPostBeingReadBecomesADraftWhenTheServerSaysSo() async throws {
    let server = ImportServer([])
    let f = try flow(server)
    add(f)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.draft])
    XCTAssertEqual(asked("GET", CardImportAPI.batch(1)), 2, "one look found it still being read, the next one a draft")
    XCTAssertEqual(f.batch?.items.map(\.status), ["draft"])
  }

  @MainActor func testAnAnswerWithoutTheImportIsSaidAtOnce() async throws {
    let server = ImportServer([])
    server.instead = { r in r.url?.path == CardImportAPI.batch(1) ? .init(status: 200, body: #"{"id": 1, "state": "open", "items": []}"#) : nil }
    let f = try flow(server)
    add(f)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.failed(APIError.decoding("import").userMessage)], "not five minutes of looking")
    XCTAssertEqual(asked("GET", CardImportAPI.batch(1)), 1)

    // the AI went on: the draft is there once the server can be understood
    server.instead = nil
    await f.resume()
    await f.resume()
    XCTAssertEqual(f.posts.map(\.stage), [.draft])
  }

  // MARK: keeping and dropping

  /// As it was seen: 18 posts dropped, the last draft kept, and the page still listed it.
  @MainActor func testAKeptDraftLeavesTheListAndTheNextPostOpensANewImport() async throws {
    let server = ImportServer([.init(id: 8, items: Self.gone(18) + Self.drafts(16))])
    let f = try flow(server)
    await f.resume()
    XCTAssertEqual(f.earlier.map(\.id), [16])
    let kept = await f.keep(16, draft: nil)
    XCTAssertEqual(kept, .combo(note: nil))
    XCTAssertEqual(f.earlier.map(\.id), [])
    XCTAssertNil(f.batch, "it is over")
    XCTAssertTrue(f.room)

    add(f)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.draft])
    XCTAssertEqual(asked("POST", CardImportAPI.items(8)), 0)
    XCTAssertEqual(asked("POST", CardImportAPI.items(9)), 1, "a new import")
  }

  @MainActor func testTheOtherDraftsAndTheWaitingPostStay() async throws {
    let server = ImportServer([.init(id: 8, items: Self.drafts(1, 2, 3))])
    let f = try flow(server)
    await f.resume()
    add(f)
    let looks = asked("GET", CardImportAPI.batch(8))
    var kept = await f.keep(1, draft: nil)
    XCTAssertEqual(kept, .combo(note: nil))
    XCTAssertEqual(f.earlier.map(\.id), [2, 3])
    let dropped = await f.drop(2)
    XCTAssertNil(dropped)
    XCTAssertEqual(f.earlier.map(\.id), [3])
    XCTAssertEqual(asked("GET", CardImportAPI.batch(8)), looks, "each answer brought the import along")
    XCTAssertEqual(f.posts.map(\.stage), [.waiting])

    // refused: it stays a draft, with the reason
    server.refuse = "same name"
    kept = await f.keep(3, draft: nil)
    XCTAssertEqual(kept, .no("same name"))
    XCTAssertEqual(f.earlier.map(\.id), [3])

    try await read(f)
    XCTAssertEqual(asked("POST", CardImportAPI.items(8)), 1, "the same import goes on")
    XCTAssertEqual(f.posts.map(\.stage), [.draft])
    let item = try XCTUnwrap(f.posts[0].itemId)
    kept = await f.keep(item, draft: nil)
    XCTAssertEqual(kept, .no("same name"))
    XCTAssertEqual(f.posts.map(\.stage), [.draft], "can be opened again")
    server.refuse = nil
    kept = await f.keep(item, draft: nil)
    XCTAssertEqual(kept, .combo(note: nil))
    XCTAssertEqual(f.posts.map(\.stage), [.saved(990_000 + item)])
    XCTAssertEqual(f.earlier.map(\.id), [3])
  }

  /// An answer asked for before the draft was kept or dropped comes in late, or the server cannot be asked again.
  @MainActor func testAnOldAnswerDoesNotBringADraftBack() async throws {
    let server = ImportServer([.init(id: 8, items: Self.drafts(1, 2, 3))])
    let old = ImportServer.view(server.batches[0])
    let f = try flow(server)
    await f.resume()
    server.instead = { r in
      guard r.httpMethod == "GET" else { return nil }
      return r.url?.path == CardImportAPI.batch(8) ? .init(status: 503) : nil
    }
    _ = await f.keep(1, draft: nil)
    _ = await f.drop(2)
    await f.resume()
    XCTAssertEqual(f.earlier.map(\.id), [3], "the server could not be asked again")

    server.instead = { r in
      guard r.httpMethod == "GET" else { return nil }
      if r.url?.path == CardImportAPI.batch(8) { return ImportServer.reply(["import": old]) }
      return r.url?.path == CardImportAPI.imports ? ImportServer.reply(["imports": [old]]) : nil
    }
    await f.resume()
    XCTAssertEqual(f.earlier.map(\.id), [3])
    _ = await f.keep(3, draft: nil)
    XCTAssertNil(f.batch)
    await f.resume()
    XCTAssertEqual(f.earlier.map(\.id), [], "nor the import that is over")
    XCTAssertNil(f.batch)
  }

  /// The server did it and only the answer was lost: that is no failure, and nothing is made twice.
  @MainActor func testALostAnswerIsAskedForAgain() async throws {
    let server = ImportServer([.init(id: 8, items: Self.drafts(1, 2, 3))])
    server.instead = { r in r.httpMethod == "GET" ? nil : .init(status: 503) }
    let f = try flow(server)
    await f.resume()
    let kept = await f.keep(1, draft: nil)
    XCTAssertEqual(kept, .combo(note: nil))
    let dropped = await f.drop(2)
    XCTAssertNil(dropped)
    XCTAssertEqual(f.earlier.map(\.id), [3])
    XCTAssertEqual(asked("POST", CardImportAPI.confirm(8)), 1)

    // the server cannot say either: the draft stays, with the error
    server.instead = { _ in .init(status: 503) }
    let unsure = await f.drop(3)
    XCTAssertNotNil(unsure)
    XCTAssertEqual(f.earlier.map(\.id), [3])
  }

  /// Kept or dropped on another phone meanwhile: the page follows when it comes back on screen.
  @MainActor func testWhatAnotherPhoneDecidedShowsHere() async throws {
    let server = ImportServer([.init(id: 8, items: Self.drafts(1, 2))])
    let f = try flow(server)
    add(f)
    try await read(f)
    XCTAssertEqual(f.earlier.map(\.id), [1, 2])
    server.batches[0].items[0].status = "discarded"
    server.batches[0].items[2].status = "discarded"
    await f.resume()
    XCTAssertEqual(f.earlier.map(\.id), [2])
    XCTAssertEqual(f.posts.map(\.stage), [.dropped])
    let refused = await f.drop(1)
    XCTAssertNil(refused, "dropped already")
  }

  // MARK: a full import

  @MainActor func testAFullImportWithNothingLeftMakesRoomForTheNext() async throws {
    let server = ImportServer([.init(id: 8, items: Self.gone(19) + Self.drafts(16))])
    let f = try flow(server)
    await f.resume()
    XCTAssertFalse(f.room, "20 of 20, one still to decide")
    let dropped = await f.drop(16)   // dropping never closes an import on the server
    XCTAssertNil(dropped)
    XCTAssertEqual(server.batches[0].state, "open")
    XCTAssertTrue(f.room)
    XCTAssertEqual(f.earlier.map(\.id), [])

    // the page opened again finds it on the server, and does not take it up again
    let g = try flow(server)
    await g.resume()
    XCTAssertTrue(g.room)
    add(g)
    try await read(g)
    XCTAssertEqual(g.posts.map(\.stage), [.draft])
    XCTAssertEqual(asked("POST", CardImportAPI.items(8)), 0)
    XCTAssertEqual(asked("POST", CardImportAPI.items(9)), 1)
  }

  /// The posts of an import that is over do not count for the next one.
  @MainActor func testTheLimitCountsTheOpenImportOnly() async throws {
    let server = ImportServer([.init(id: 8, items: Self.gone(19))])
    let f = try flow(server)
    await f.resume()
    add(f)
    XCTAssertFalse(f.room, "the 20th")
    try await read(f)
    XCTAssertFalse(f.room)
    let item = try XCTUnwrap(f.posts[0].itemId)
    let kept = await f.keep(item, draft: nil)
    XCTAssertEqual(kept, .combo(note: nil))
    XCTAssertTrue(f.room)
    add(f)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.saved(990_000 + item), .draft])
    XCTAssertEqual(f.batch?.id, 9)
    XCTAssertTrue(f.room)
  }

  // MARK: as many imports open as the server allows

  /// Three other creators' imports: one with a draft, one with nothing left, one without any post (the newest).
  private static func full() -> ImportServer {
    ImportServer([.init(id: 1, creator: "Creator B", items: drafts(11)), .init(id: 2, creator: "Creator C", items: gone(2)), .init(id: 3, creator: "Creator D")])
  }

  private func confirmations() -> Int { [1, 2, 3].map { asked("POST", CardImportAPI.confirm($0)) }.reduce(0, +) }

  @MainActor func testWithoutRoomThePostsWaitAndTheUserMayEndAnImportWithNothingLeft() async throws {
    let server = Self.full()
    let f = try flow(server)
    add(f)
    add(f)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.waiting, .waiting], "neither failed nor lost")
    XCTAssertNotNil(f.held)
    XCTAssertEqual(f.idle?.creator, "Creator C", "not the one with a draft, nor the one that may be in use on another phone")
    XCTAssertEqual(confirmations(), 0, "nothing is tried to find out")
    XCTAssertEqual(server.batches.map(\.state), ["open", "open", "open"])

    await f.end(try XCTUnwrap(f.idle))
    XCTAssertEqual(server.batches.map(\.state), ["open", "closed", "open"])
    XCTAssertEqual(server.batches[0].items.map(\.status), ["draft"])
    XCTAssertEqual(server.confirmed.count, 1)
    XCTAssertEqual(server.confirmed[0].keys.sorted(), ["item_ids"])
    XCTAssertEqual(server.confirmed[0]["item_ids"] as? [Int], [], "named as empty: without it every draft would be kept")
    XCTAssertEqual(StubProtocol.requests.filter { $0.httpMethod == "DELETE" }.count, 0)
    XCTAssertNil(f.idle, "offered only while there is no room")
    XCTAssertNotNil(f.held, "told to start again")
    XCTAssertEqual(f.posts.map(\.stage), [.waiting, .waiting])
    XCTAssertFalse(f.started)
    XCTAssertEqual(server.sent.count, 0, "nothing goes by itself")
    XCTAssertEqual(asked("POST", CardImportAPI.imports), 1, "nor is an import opened by itself")

    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.draft, .draft])
    XCTAssertEqual(asked("POST", CardImportAPI.items(4)), 2)
    XCTAssertNil(f.held)
  }

  /// As it was seen: three empty imports from before, and a video picked from the library. It is sent without picking it again.
  @MainActor func testAPickedVideoSurvivesThreeEmptyImports() async throws {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent("w2w-room-\(UUID().uuidString)", isDirectory: true)
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: dir) }
    let server = ImportServer(["Creator B", "Creator C", "Creator D"].enumerated().map { .init(id: $0 + 1, creator: $1) })
    let f = try flow(server)
    f.listen = false
    f.add(link: "https://example.org/post/1", pageText: nil, media: .video(ImportedFile(try await makeVideo(12, in: dir)), seconds: 12))
    let post = f.posts[0].id
    for _ in 0..<2 {   // tapping again changes nothing while there is no room
      try await read(f)
      XCTAssertEqual(f.posts.map(\.stage), [.waiting])
      XCTAssertEqual(f.idle?.creator, "Creator B", "the oldest")
    }
    await f.end(try XCTUnwrap(f.idle))
    XCTAssertEqual(server.batches.map(\.state), ["closed", "open", "open"], "one, not all of them")
    XCTAssertEqual(f.posts.map(\.stage), [.waiting])
    XCTAssertEqual(server.sent.count, 0)

    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.draft])
    XCTAssertEqual(f.posts.map(\.id), [post])
    XCTAssertEqual(server.sent.count, 1)
    XCTAssertEqual(server.sent[0]["source_url"] as? String, "https://example.org/post/1")
    XCTAssertEqual(server.sent[0]["source_kind"] as? String, "video")
    XCTAssertFalse((server.sent[0]["images"] as? [Any] ?? []).isEmpty)
  }

  @MainActor func testWithoutAnyIdleImportThereIsNothingToEnd() async throws {
    let server = Self.full()
    server.batches[1].items.append(.init(id: 12, status: "reading"))
    server.batches[2].items = Self.drafts(13)
    server.polls = 100
    let f = try flow(server)
    add(f)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.waiting])
    XCTAssertNil(f.idle)
    for who in ["Creator B", "Creator C", "Creator D"] { XCTAssertTrue(f.held?.contains(who) == true, String(describing: f.held)) }
    for b in f.blocked where b.id != 2 { XCTAssertFalse(b.idle) }
    XCTAssertEqual(confirmations(), 0)

    // the last post that waited is removed: the reason goes with it
    f.remove(f.posts[0].id)
    XCTAssertNil(f.held)
    XCTAssertTrue(f.blocked.isEmpty)
  }

  /// The page is older than what another phone did: that phone's draft, or its post being read, stays.
  @MainActor func testAnImportInUseAgainIsNotEnded() async throws {
    for status in ["draft", "reading"] {
      let server = Self.full()
      server.polls = 100
      let f = try flow(server)
      add(f)
      try await read(f)
      let old = try XCTUnwrap(f.idle)
      server.batches[1].items.append(.init(id: 12, status: status))
      await f.end(old)
      XCTAssertEqual(server.batches[1].state, "open", status)
      XCTAssertEqual(server.batches[1].items.last?.status, status, "neither kept nor dropped")
      XCTAssertEqual(server.batches[0].items.map(\.status), ["draft"])
      XCTAssertTrue(f.held?.contains("Creator C") == true, String(describing: f.held))
      XCTAssertEqual(f.idle?.creator, "Creator D", "the one that is still idle")
      XCTAssertEqual(f.posts.map(\.stage), [.waiting])
      XCTAssertEqual(server.sent.count, 0)
    }
  }

  @MainActor func testEndingTwiceOrWithTheAnswerLost() async throws {
    let server = Self.full()
    let f = try flow(server)
    add(f)
    try await read(f)
    let idle = try XCTUnwrap(f.idle)

    // the server cannot be reached at all: it says so, and the button stays
    let route = StubProtocol.route
    StubProtocol.route = { _ in .init(status: 503) }
    await f.end(idle)
    XCTAssertEqual(f.held, TrainingStore.message(APIError.http(503, nil)))
    XCTAssertEqual(f.idle?.id, idle.id)
    XCTAssertFalse(f.ending)
    StubProtocol.route = route

    // refused by a server error, and the import is still idle: the same
    let state = server.batches
    server.instead = { r in
      guard r.url?.path == CardImportAPI.confirm(2) else { return nil }
      server.batches = state
      return .init(status: 500)
    }
    await f.end(idle)
    XCTAssertEqual(f.idle?.id, idle.id)
    XCTAssertEqual(server.batches.map(\.state), ["open", "open", "open"])

    // done, and only the answer was lost; two taps at once are one
    server.instead = { r in r.url?.path == CardImportAPI.confirm(2) ? .init(status: 503) : nil }
    let before = confirmations()
    async let one: Void = f.end(idle)
    async let two: Void = f.end(idle)
    _ = await (one, two)
    XCTAssertEqual(confirmations() - before, 1)
    XCTAssertEqual(server.batches.map(\.state), ["open", "closed", "open"])
    XCTAssertTrue(f.blocked.isEmpty)
    XCTAssertTrue(f.held?.contains("Creator C") == true)
    await f.end(idle)
    XCTAssertEqual(confirmations() - before, 1, "nothing left to end")

    // ended on another phone meanwhile: the server refuses, and it is over all the same
    server.instead = nil
    server.batches[1].state = "open"
    let g = try flow(server)
    add(g)
    try await read(g)
    let other = try XCTUnwrap(g.idle)
    server.batches[1].state = "closed"
    await g.end(other)
    XCTAssertTrue(g.blocked.isEmpty)
    XCTAssertEqual(g.posts.map(\.stage), [.waiting])
  }

  /// Only the limit is answered with a way out: another refusal, or a server that does not say its limit, fails the post.
  @MainActor func testAnotherRefusalIsNotTakenForTheLimit() async throws {
    for (says, max) in [(true, 9), (false, 3)] {
      let server = Self.full()
      server.maxOpen = max
      server.saysMaxOpen = says
      server.instead = { r in r.httpMethod == "POST" && r.url?.path == CardImportAPI.imports ? ImportServer.reply(["detail": "refused"], 422) : nil }
      let f = try flow(server)
      add(f)
      try await read(f)
      XCTAssertEqual(f.posts.map(\.stage), [.failed("refused")])
      XCTAssertTrue(f.blocked.isEmpty)
      XCTAssertNil(f.held)
    }
  }

  /// The AI changes while the posts wait for room: ending an import is no consent to the new one.
  @MainActor func testEndingAnImportDoesNotAgreeToAnotherAI() async throws {
    let own = #"{"ready": true, "key": "p:7", "name": "Example AI", "sees": true}"#
    let server = Self.full()
    server.ai = own
    let f = try flow(server, ai: own)
    add(f)
    try await read(f)
    server.ai = #"{"ready": true, "key": "p:8", "name": "Other AI", "sees": true}"#
    await f.resume()
    XCTAssertNotNil(f.idle, "still offered")
    await f.end(try XCTUnwrap(f.idle))
    XCTAssertTrue(f.held?.contains("Creator C") == true)
    XCTAssertTrue(f.held?.contains("Other AI") == true, "named before anything goes to it")
    XCTAssertEqual(server.sent.count, 0)
    try await read(f)
    XCTAssertEqual(server.sent.map { $0["ai"] as? String }, ["p:8"])
  }

  /// This page's own import is ended on another phone before its next post goes: the post waits, and a new one is opened.
  @MainActor func testAPostWhoseImportWasEndedElsewhereIsNotLost() async throws {
    let server = ImportServer([.init(id: 8, items: Self.gone(1))])
    let f = try flow(server)
    await f.resume()
    XCTAssertEqual(f.batch?.id, 8)
    server.batches[0].state = "closed"
    add(f)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.waiting])
    XCTAssertNotNil(f.held)
    XCTAssertNil(f.batch)
    XCTAssertEqual(server.sent.count, 0)
    try await read(f)
    XCTAssertEqual(f.posts.map(\.stage), [.draft])
    XCTAssertEqual(asked("POST", CardImportAPI.items(9)), 1)
  }
}
