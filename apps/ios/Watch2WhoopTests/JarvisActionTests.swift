import XCTest
@testable import Watch2Whoop

/// Jarvis card actions (JarvisActionExecutor): what others can see always asks with the whole target and text, once, and
/// never from an old conversation; the outcome is what the server or the sync said. A fake server, made-up people; no real
/// circle, no real Health data.
@MainActor
final class JarvisActionTests: XCTestCase {
  private var savedLang: String?
  private var db: AppDatabase!
  private var session: AccountSession!
  private var router: JarvisRouter!
  private var routes: [AppModel.Route] = []

  override func setUp() async throws {
    savedLang = Lang.override
    Lang.override = "zh"
  }

  override func tearDown() async throws {
    Lang.override = savedLang
    JarvisPageLink.shared.circle = nil
    JarvisPageLink.shared.recordRoute = nil
    JarvisPageLink.shared.startTrainingTimer = false
  }

  /// `route`: what the server answers; nil = the test answers each request itself.
  private func start(_ route: ((URLRequest) -> StubProtocol.Reply?)? = { _ in .init(status: 404) }) throws {
    let api = APIClient(baseURL: URL(string: "https://body.example.com")!, token: { "example-token" },
                        session: HeldProtocol.session(route), sleep: { _ in })
    db = try AppDatabase.inMemory()
    session = AccountSession(config: AccountConfig(server: "https://body.example.com", userId: 7, displayName: "示例用户"), api: api, db: db,
                             flags: ["friends", "circle_feed"])
    router = JarvisRouter()
    router.attach(session)
    routes = []
    router.openAppRoute = { [weak self] in self?.routes.append($0) }
    router.selectTab = { _ in }
  }

  private func json(_ s: String) -> JSONValue { JSONValue.parse(Data(s.utf8))! }
  private func wait(_ what: String, _ file: StaticString = #filePath, _ line: UInt = #line, _ cond: () -> Bool) async {
    let deadline = Date().addingTimeInterval(20)
    while !cond(), Date() < deadline { try? await Task.sleep(nanoseconds: 5_000_000) }
    XCTAssertTrue(cond(), what, file: file, line: line)
  }
  private func settle() async { for _ in 0..<20 { try? await Task.sleep(nanoseconds: 5_000_000) } }

  // MARK: - a like, a comment

  private func feed(liked: Bool = false) -> String {
    #"{"posts":[{"id":19,"date":"2026-12-20","user":{"id":3,"name":"示例甲","remark":"小甲"},"title":"上肢力量","likes":{"count":2,"mine":\#(liked)}},{"id":20,"date":"2026-12-19","user":{"id":4,"name":"示例乙"},"title":"跑步","likes":{"count":0,"mine":false}}],"next":null}"#
  }

  private let like = JarvisDoAction(action: "circle.like", params: JSONValue.parse(Data(#"{"post_id":19}"#.utf8))!)
  private func comment(_ text: String, post: Int = 19) -> JarvisDoAction {
    JarvisDoAction(action: "circle.comment", params: .object(["post_id": .number(Double(post)), "text": .string(text)]))
  }

  /// A server with the circle's paths; `write` is what the like / comment gets.
  private func serve(liked: Bool = false, comments: String = "[]", write: StubProtocol.Reply) throws {
    let feed = feed(liked: liked)
    try start { r in
      let path = r.url!.path
      if path.hasSuffix("/like") || (path.hasSuffix("/comments") && r.httpMethod == "POST") { return write }
      if path.hasSuffix("/comments") { return .init(status: 200, body: #"{"comments":\#(comments)}"#) }
      if path.hasSuffix("/friends/feed") { return .init(status: 200, body: feed) }
      return .init(status: 404)
    }
  }
  private var writes: [URLRequest] {
    HeldProtocol.seen.filter { $0.url!.path.contains("/feed/posts/") && $0.httpMethod != "GET" }
  }
  private func body(_ r: URLRequest) -> [String: Any] {
    var data = r.httpBody ?? Data()
    if data.isEmpty, let s = r.httpBodyStream {
      s.open()
      var buf = [UInt8](repeating: 0, count: 65_536)
      while s.hasBytesAvailable { let n = s.read(&buf, maxLength: buf.count); if n <= 0 { break }; data.append(buf, count: n) }
      s.close()
    }
    return (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
  }

  func testALikeAsksWithTheWholeTargetEvenWhenTheCardDoesNot() async throws {
    try serve(write: .init(status: 200, body: #"{"count":3,"mine":true}"#))
    var asked: [JarvisActionExecutor.PendingConfirm] = []
    router.executor.confirmHandler = { asked.append($0); return false }
    XCTAssertFalse(like.confirm)
    let no = await router.perform(like)
    XCTAssertEqual(no, .cancelled)
    XCTAssertTrue(writes.isEmpty)
    for part in ["小甲", "2026-12-20", "上肢力量"] { XCTAssertTrue(asked[0].message.contains(part), part) }
    XCTAssertEqual(asked[0].button, "点赞")

    router.executor.confirmHandler = { _ in true }
    let yes = await router.perform(like)
    XCTAssertEqual(yes, .succeeded(toast: "已点赞"))
    XCTAssertEqual(writes.map(\.httpMethod), ["PUT"])
  }

  func testALikeAlreadyThereIsLeftAlone() async throws {
    try serve(liked: true, write: .init(status: 200, body: #"{"count":1,"mine":false}"#))
    router.executor.confirmHandler = { _ in XCTFail("nothing to ask"); return true }
    let out = await router.perform(like)
    guard case .notRun = out else { return XCTFail("\(out)") }
    XCTAssertTrue(writes.isEmpty)
  }

  /// Only the server's explicit word is a success.
  func testALikeWithoutAClearAnswerIsNotASuccess() async throws {
    for reply in [StubProtocol.Reply(status: 200, body: "{}"), .init(status: 200, body: #"{"count":3,"mine":false}"#), .init(status: 200, body: "ok"),
                  .init(status: 503), .init(status: 0, error: .timedOut)] {
      try serve(write: reply)
      router.executor.confirmHandler = { _ in true }
      let out = await router.perform(like)
      guard case .failed(let m) = out else { return XCTFail("\(reply): \(out)") }
      XCTAssertTrue(m.contains("不确定"), m)
      XCTAssertEqual(routes, [.circles(post: 19)], "the post itself shows whether it is there")
    }
  }

  func testACommentShowsTheWholeTextAndIsWrittenOnce() async throws {
    let text = String(repeating: "练得真好", count: 74) + "收尾。"   // 299 characters
    try serve(write: .init(status: 201, body: #"{"id":88,"user":{"id":7,"name":"示例用户","self":true},"body":"\#(text)"}"#))
    var asked: JarvisActionExecutor.PendingConfirm?
    router.executor.confirmHandler = { asked = $0; return true }
    let out = await router.perform(comment(" \(text)\n"))
    XCTAssertEqual(out, .succeeded(toast: "评论已发表"))
    XCTAssertTrue(asked!.message.contains("「\(text)」"))
    for part in ["小甲", "2026-12-20", "上肢力量"] { XCTAssertTrue(asked!.message.contains(part), part) }
    XCTAssertEqual(asked!.button, "发表评论")
    XCTAssertEqual(writes.count, 1)
    XCTAssertEqual(body(writes[0])["body"] as? String, text)
    XCTAssertNotNil(body(writes[0])["client_id"] as? String)
  }

  /// A resend on a bad connection carries the same id, so the server writes it once; no answer at all is said as it is.
  func testACommentWithoutAnAnswerKeepsItsId() async throws {
    try serve(write: .init(status: 0, error: .timedOut))
    router.executor.confirmHandler = { _ in true }
    let out = await router.perform(comment("加油"))
    guard case .failed(let m) = out else { return XCTFail("\(out)") }
    XCTAssertTrue(m.contains("不确定"), m)
    XCTAssertEqual(Set(writes.compactMap { body($0)["client_id"] as? String }).count, 1)
  }

  func testACommentAnswerThatDoesNotMatchIsNotASuccess() async throws {
    for reply in ["{}", #"{"id":0,"user":{"id":7,"name":"我","self":true},"body":"加油"}"#, #"{"id":9,"user":{"id":7,"name":"我","self":true},"body":"别的"}"#] {
      try serve(write: .init(status: 201, body: reply))
      router.executor.confirmHandler = { _ in true }
      let out = await router.perform(comment("加油"))
      guard case .failed = out else { return XCTFail("\(reply): \(out)") }
    }
  }

  func testARefusedCommentSaysWhy() async throws {
    try serve(write: .init(status: 429))
    router.executor.confirmHandler = { _ in true }
    let out = await router.perform(comment("加油"))
    guard case .failed(let m) = out else { return XCTFail("\(out)") }
    XCTAssertTrue(m.hasPrefix("没有发表评论"), m)
  }

  func testTheSameCommentIsNotPostedTwice() async throws {
    try serve(comments: #"[{"id":5,"user":{"id":7,"name":"示例用户","self":true},"body":"加油"}]"#, write: .init(status: 201))
    router.executor.confirmHandler = { _ in XCTFail("nothing to ask"); return true }
    let out = await router.perform(comment("加油"))   // the AI wrote it already in the same answer
    guard case .notRun = out else { return XCTFail("\(out)") }
    XCTAssertTrue(writes.isEmpty)
  }

  func testNothingIsSentForAnEmptyTooLongMissingOrOldOne() async throws {
    try serve(write: .init(status: 200))
    router.executor.confirmHandler = { _ in XCTFail("nothing to ask"); return true }
    let cases: [(JarvisDoAction, Bool)] = [
      (comment(" \n "), false), (comment(String(repeating: "字", count: 301)), false), (comment("加油", post: 999), false),
      (JarvisDoAction(action: "circle.like"), false), (like, true), (comment("加油"), true),
    ]
    for (a, replayed) in cases {
      let out = await router.perform(a, replayed: replayed)
      guard case .notRun(let m) = out else { return XCTFail("\(a): \(out)") }
      XCTAssertTrue(m.hasPrefix("没有"), m)
    }
    XCTAssertTrue(writes.isEmpty)
  }

  func testAFeedThatCannotBeReadMeansNoWrite() async throws {
    try start { _ in .init(status: 500) }
    router.executor.confirmHandler = { _ in XCTFail("nothing to ask"); return true }
    for a in [like, comment("加油")] {
      let out = await router.perform(a)
      guard case .notRun = out else { return XCTFail("\(out)") }
    }
    XCTAssertTrue(writes.isEmpty)
  }

  /// What is shown for the yes is what the server stores (friends/feed.clean_comment).
  func testCommentTextIsTheServersOneLine() {
    XCTAssertEqual(JarvisActionExecutor.commentText("  练得好\n下次一起\u{200B}  "), "练得好 下次一起")
    XCTAssertEqual(JarvisActionExecutor.commentText("👍🏻 \u{2764}\u{FE0F}"), "👍🏻 \u{2764}\u{FE0F}")
    XCTAssertEqual(JarvisActionExecutor.commentText("a\u{202E}b\tc"), "abc")
    XCTAssertEqual(JarvisActionExecutor.commentText(nil), "")
  }

  // MARK: - one question at a time (a server that answers when the test says so)

  private func answerFeed() async {
    await wait("the feed is read") { !HeldProtocol.held("/friends/feed").isEmpty }
    HeldProtocol.held("/friends/feed")[0].answer(200, feed())
  }
  private var held: Int { HeldProtocol.held("/friends/feed").count }

  /// Two different buttons in a row, both still looking the post up: the second does nothing, the first question stays and
  /// is answered.
  func testASecondActionDuringTheLookupDoesNotReplaceTheFirst() async throws {
    try start(nil)
    let first = Task { await self.router.perform(self.like) }
    await wait("looking") { self.held == 1 }
    for a in [comment("加油"), like, JarvisDoAction(action: "sync.start", confirm: true)] {
      let out = await router.perform(a)
      guard case .notRun = out else { return XCTFail("\(out)") }
    }
    XCTAssertEqual(held, 1, "no second lookup")
    await answerFeed()
    await wait("asked") { self.router.executor.pendingConfirm != nil }
    let q = router.executor.pendingConfirm!
    XCTAssertEqual(q.button, "点赞")
    let late = await router.perform(comment("加油"))   // the question is open now
    guard case .notRun = late else { return XCTFail("\(late)") }
    XCTAssertEqual(router.executor.pendingConfirm?.id, q.id)
    q.approve()
    q.approve()   // a double tap on the button
    q.cancel()
    await wait("written") { HeldProtocol.held("/like", "PUT").count == 1 }
    HeldProtocol.held("/like", "PUT")[0].answer(200, #"{"count":3,"mine":true}"#)
    let out = await first.value
    XCTAssertEqual(out, .succeeded(toast: "已点赞"))
    XCTAssertEqual(HeldProtocol.seen.filter { $0.httpMethod == "PUT" }.count, 1)
    // and the place is free again
    let next = Task { await self.router.perform(self.comment("加油")) }
    await answerFeed()
    await wait("comments") { HeldProtocol.held("/comments", "GET").count == 1 }
    router.executor.leave()
    HeldProtocol.held("/comments", "GET")[0].answer(200, #"{"comments":[]}"#)
    let gone = await next.value
    XCTAssertEqual(gone, .cancelled)
  }

  /// The conversation is closed while the post is looked up: the question never comes up, not in the next one either.
  func testLeavingDuringTheLookupEndsIt() async throws {
    let ways: [(String, (JarvisRouter) -> Void)] = [
      ("closed", { $0.executor.leave() }), ("a new conversation", { $0.chat?.newConversation() }),
      ("a page over it", { $0.open(page: "sleep") }),
    ]
    for (how, leave) in ways {
      try start(nil)
      let old = Task { await self.router.perform(self.comment("加油")) }
      await wait("looking") { self.held == 1 }
      let late = HeldProtocol.held("/friends/feed")[0]
      leave(router)
      // the next conversation asks for something of its own at once
      let new = Task { await self.router.perform(self.like) }
      await wait("the new one looks: \(how)") { self.held == 2 }
      late.answer(200, feed())
      let out = await old.value
      XCTAssertEqual(out, .cancelled, how)
      XCTAssertNil(router.executor.pendingConfirm, how)
      await answerFeed()
      await wait("asked: \(how)") { self.router.executor.pendingConfirm != nil }
      XCTAssertEqual(router.executor.pendingConfirm?.button, "点赞", how)
      router.executor.pendingConfirm?.cancel()
      let no = await new.value
      XCTAssertEqual(no, .cancelled, how)
      XCTAssertTrue(HeldProtocol.seen.allSatisfy { $0.httpMethod == "GET" }, how)
    }
  }

  func testLeavingAnOpenQuestionIsANo() async throws {
    try start(nil)
    let run = Task { await self.router.perform(self.like) }
    await answerFeed()
    await wait("asked") { self.router.executor.pendingConfirm != nil }
    let q = router.executor.pendingConfirm!
    router.executor.leave()
    let out = await run.value
    XCTAssertEqual(out, .cancelled)
    XCTAssertNil(router.executor.pendingConfirm)
    q.approve()   // too late
    await settle()
    XCTAssertTrue(HeldProtocol.held("/like").isEmpty)
  }

  // MARK: - sync, bedtime, workout, scanners

  func testASyncIsReportedAsItWent() async throws {
    try start()
    let cases: [(ManualSync, JarvisActionExecutor.Outcome)] = [
      (.done, .succeeded(toast: "同步完成")), (.partial("传了一部分"), .failed(message: "传了一部分")),
      (.notRun("没开"), .notRun(message: "没开")), (.failed("断了"), .failed(message: "断了")),
    ]
    for (sync, want) in cases {
      router.executor.syncRunner = { sync }
      let out = await router.perform(JarvisDoAction(action: "sync.start"))
      XCTAssertEqual(out, want)
    }
  }

  func testManualSyncOnlySaysDoneWhenEverythingWent() {
    typealias F = ManualSync.Facts
    XCTAssertEqual(ManualSync.of(F()), .done)
    func kind(_ change: (inout F) -> Void) -> String {
      var f = F()
      change(&f)
      switch ManualSync.of(f) {
      case .done: return "done"
      case .partial: return "partial"
      case .notRun: return "notRun"
      case .failed: return "failed"
      }
    }
    XCTAssertEqual(kind { $0.serverProblem = "unauthorized" }, "failed")
    XCTAssertEqual(kind { $0.serverProblem = "offline" }, "failed")
    XCTAssertEqual(kind { $0.consentRequired = true }, "notRun")
    XCTAssertEqual(kind { $0.permission = .notAsked }, "notRun")
    XCTAssertEqual(kind { $0.permission = .unavailable }, "notRun")
    XCTAssertEqual(kind { $0.engineActive = false }, "notRun")
    for (stop, want) in ["budget": "partial", "busy": "notRun", "consent_required": "notRun", "unauthorized": "failed", "offline": "failed",
                         "locked": "failed", "off": "notRun", "backoff": "failed", "something_new": "failed"] {
      XCTAssertEqual(kind { $0.stop = stop }, want, stop)
    }
    XCTAssertEqual(kind { $0.behind = ["心率"] }, "partial")
    XCTAssertEqual(kind { $0.rawStop = "offline" }, "partial")
    XCTAssertEqual(kind { $0.rawReadProblem = "locked" }, "partial")
  }

  func testTheBedtimeGoalKeepsWhatTheCardDoesNotName() async throws {
    try start()
    try db.saveDoc(BedtimeGoal.serverKey, json: Data(#"{"settings":{"target_bedtime":"23:30","target_wake":"06:45","pace_min_per_step":10}}"#.utf8))
    let out = await router.perform(JarvisDoAction(action: "bedtime_goal.set", params: json(#"{"target_bedtime":"23:00"}"#)))
    guard case .succeeded = out else { return XCTFail("\(out)") }
    let sent = try XCTUnwrap(session.sync.queue.all().first { $0.kind == BedtimeGoal.kind }?.body)
    let b = try XCTUnwrap(JSONSerialization.jsonObject(with: sent) as? [String: Any])
    XCTAssertEqual(b["target_bedtime"] as? String, "23:00")
    XCTAssertEqual(b["target_wake"] as? String, "06:45")
    XCTAssertEqual(b["pace_min_per_step"] as? Int, 10)
  }

  func testWritesFromAnOldConversationAskFirst() async throws {
    try start()
    var asked = 0
    router.executor.confirmHandler = { _ in asked += 1; return false }
    for a in [JarvisDoAction(action: "bedtime_goal.set", params: json(#"{"target_bedtime":"23:00"}"#)),
              JarvisDoAction(action: "reminder.dismiss", params: json(#"{"reminder_id":4}"#))] {
      let out = await router.perform(a, replayed: true)
      XCTAssertEqual(out, .cancelled)
    }
    XCTAssertEqual(asked, 2)
    XCTAssertTrue(try session.sync.queue.all().isEmpty)
  }

  func testOnlyTodaysWorkoutStartsTheClock() async throws {
    try start()
    for (params, replayed) in [(#"{"date":"2026-01-02"}"#, false), ("{}", true)] {
      let out = await router.perform(JarvisDoAction(action: "workout.start", params: json(params)), replayed: replayed)
      guard case .notRun = out else { return XCTFail("\(out)") }
      XCTAssertEqual(JarvisPageLink.shared.recordRoute, .session)
      XCTAssertFalse(JarvisPageLink.shared.startTrainingTimer)
    }
  }

  func testTheScannersAreTheAppsOwn() async throws {
    try start()
    router.chat?.ai.mode = .api
    router.cameraBlocked = { false }
    var tabs = 0
    router.selectTab = { _ in tabs += 1 }
    router.sheet = .chat
    for action in ["grocery.scan_receipt", "food.scan_photo"] {
      router.cameraOverChat = false
      let out = await router.perform(JarvisDoAction(action: action))
      XCTAssertEqual(out, .succeeded(toast: nil), action)
      XCTAssertTrue(router.cameraOverChat, action)
      XCTAssertEqual(router.sheet, .chat, "the conversation stays")
    }
    XCTAssertEqual(tabs, 0, "not just a page")
    router.cameraOverChat = false
    router.cameraBlocked = { true }
    let blocked = await router.perform(JarvisDoAction(action: "grocery.scan_receipt"))
    guard case .notRun = blocked else { return XCTFail("\(blocked)") }
    XCTAssertFalse(router.cameraOverChat)
    router.cameraBlocked = { false }
    router.chat?.ai.mode = .none
    let none = await router.perform(JarvisDoAction(action: "grocery.scan_receipt"))
    guard case .notRun = none else { return XCTFail("\(none)") }
  }

  // MARK: - the server's list

  /// Every action and page the server may send (body_engine ai/capabilities.py) is known to this app.
  func testEveryServerActionAndPageIsKnown() throws {
    let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    let src = try String(contentsOf: root.appendingPathComponent("body_engine/src/body_engine/ai/capabilities.py"), encoding: .utf8)
    func all(_ pattern: String) throws -> Set<String> {
      let re = try NSRegularExpression(pattern: pattern)
      return Set(re.matches(in: src, range: NSRange(src.startIndex..., in: src)).map { String(src[Range($0.range(at: 1), in: src)!]) })
    }
    let actions = try all(#"action_handler="([^"]+)""#)
    XCTAssertEqual(actions.count, 10)
    for a in actions { XCTAssertNotNil(JarvisActionKind(rawValue: a), a) }
    let pages = try all(#"id="(page\.[^"]+)""#).union(all(#"fallback_page="([^"]+)""#)).union(all(#"legacy_page="([^"]+)""#))
    XCTAssertGreaterThan(pages.count, 30)
    for p in pages { XCTAssertTrue(JarvisRouter.isKnownPage(p), p) }
  }
}
