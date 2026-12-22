import UIKit
import XCTest
@testable import Watch2Whoop

// What the import page shows after the server answered (docs/training-cards.md section 11): a post being read becomes a
// draft, a draft that was kept or dropped leaves the list, the others stay, and a full import that is finished makes room
// for the next. The stand-in below answers in the server's own shapes: every answer about one import is `{"import": …}`.
// Fictional creators and exercises only.

private func json(_ s: String) -> [String: Any] { (try? JSONSerialization.jsonObject(with: Data(s.utf8))) as? [String: Any] ?? [:] }

/// The import endpoints with their state. A post is `reading` when it is sent and a draft after `polls` looks at its import;
/// an import closes when a draft was kept and no draft and nothing being read is left (never by dropping one).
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
    if path == CardImportAPI.imports {
      if method == "GET" { return Self.reply(["imports": batches.filter { $0.state == "open" }.reversed().map(Self.view), "max_items": 20]) }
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
        nextItem += 1
        batches[n].items.append(Item(id: nextItem, status: "reading"))
        return Self.reply(["item": Self.item(batches[n].items[batches[n].items.count - 1]), "import_id": id])
      }
      if path == CardImportAPI.confirm(id) {
        let ids = body["item_ids"] as? [Int] ?? []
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

  @MainActor private func flow(_ server: ImportServer) throws -> CardImportFlow {
    StubProtocol.reset([])
    StubProtocol.route = { server.answer($0) }
    var cfg = AccountConfig(server: "https://body.example.com")
    cfg.userId = 1
    let api = APIClient(baseURL: URL(string: "https://body.example.com")!, token: { "example-token" }, session: StubProtocol.session(), sleep: { _ in })
    let store = TrainingStore(session: AccountSession(config: cfg, api: api, db: try AppDatabase.inMemory(), flags: []))
    let creator = try XCTUnwrap(FollowCreator.parse(json(#"{"key": "creator a", "creator": "Creator A", "platform": "", "cards": [], "plans": []}"#)))
    return CardImportFlow(store: store, creator: creator, limits: ImportLimits())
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
}
