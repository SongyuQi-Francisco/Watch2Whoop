import Combine
import XCTest
@testable import Watch2Whoop

/// 2.2.0, one key: a tap is the conversation at once whatever the server does, a second tap changes nothing, a message goes
/// out once, and the AI in use is never put back by an older answer. A fake server that answers when the test says so
/// (`HeldProtocol`); no AI is called. Made-up words only.
@MainActor
final class JarvisKeyTests: XCTestCase {
  private func chat() -> JarvisChat {
    let c = JarvisChat(api: APIClient(baseURL: URL(string: "https://body.example.com")!, token: { "example-token" },
                                      session: HeldProtocol.session(), sleep: { _ in }))
    c.sleep = { _ in }
    c.isActive = { true }
    return c
  }

  private func wait(_ what: String, _ file: StaticString = #filePath, _ line: UInt = #line, _ cond: () -> Bool) async {
    let deadline = Date().addingTimeInterval(20)
    while !cond(), Date() < deadline { try? await Task.sleep(nanoseconds: 5_000_000) }
    XCTAssertTrue(cond(), what, file: file, line: line)
  }

  private func settle() async { for _ in 0..<20 { try? await Task.sleep(nanoseconds: 5_000_000) } }

  private let api = #"{"options":[{"key":"api","label":"Own","current":true},{"key":"butler","label":"Butler"}],"ai":{"mode":"api","display_name":"Own"}}"#
  private let butler = #"{"options":[{"key":"api","label":"Own"},{"key":"butler","label":"Butler","current":true}],"ai":{"mode":"butler","display_name":"Butler","assistant_url":"https://ai.example.com/x"}}"#

  // MARK: - the key

  func testATapOpensTheChatOnceAndClosingComesBack() async {
    let r = JarvisRouter(), c = chat()
    r.prepareForTesting(chat: c)
    var opened = 0
    let sub = r.$sheet.dropFirst().sink { if $0 == .chat { opened += 1 } }
    r.page = "record"
    for _ in 0..<5 { r.tapKey() }   // however fast
    XCTAssertEqual(r.sheet, .chat, "in the same call, nothing is waited for")
    XCTAssertEqual(opened, 1)
    XCTAssertTrue(r.focusComposer, "an empty conversation opens with the keyboard")
    var tabs: [AppTab] = []
    r.selectTab = { tabs.append($0) }
    r.sheet = nil
    r.chatLeft()
    XCTAssertEqual(r.page, "record")
    XCTAssertTrue(tabs.isEmpty, "closing it leaves the tab and its level alone")
    r.tapKey()
    XCTAssertEqual(r.sheet, .chat)
    XCTAssertEqual(opened, 2)
    sub.cancel()
  }

  /// Tapped while the conversation is still sliding away: it opens right after, once.
  func testATapDuringTheClosingOpensAfterIt() async {
    let r = JarvisRouter()
    r.prepareForTesting(chat: chat())
    r.tapKey()
    r.sheet = nil
    r.tapKey()
    r.tapKey()
    XCTAssertNil(r.sheet)
    await wait("opens again") { r.sheet == .chat }
  }

  /// A cover iOS never put on screen must not leave a dead key.
  func testAKeyWhoseChatNeverCameUpWorksAgain() {
    let r = JarvisRouter()
    r.prepareForTesting(chat: chat())
    var t = Date()
    r.now = { t }
    r.tapKey()
    t += 0.3
    r.tapKey()
    XCTAssertEqual(r.sheet, .chat)
    var opened = 0
    let sub = r.$sheet.dropFirst().sink { if $0 == .chat { opened += 1 } }
    t += 2
    r.tapKey()
    XCTAssertEqual(r.sheet, .chat)
    XCTAssertEqual(opened, 1)
    sub.cancel()
  }

  // MARK: - which AI: a server that hangs

  func testAHangingChoiceNeitherBlocksNorSaysNotSetUp() async {
    let r = JarvisRouter(), c = chat()
    r.prepareForTesting(chat: c)
    let start = Task { await c.loadChoices() }
    await wait("the start asked") { HeldProtocol.held("ai-choice").count == 1 }
    r.tapKey()
    XCTAssertEqual(r.sheet, .chat)
    XCTAssertEqual(c.ai.mode, .unknown)
    XCTAssertTrue(c.ai.sendsHere, "not known is not 「not set up」")
    XCTAssertNil(r.toast)
    let opening = Task { await c.loadChoices() }   // what the chat view does
    c.draft = "早饭吃了燕麦"
    await settle()
    XCTAssertEqual(HeldProtocol.seen.count, 1, "the request under way is used")
    r.sheet = nil
    XCTAssertEqual(c.draft, "早饭吃了燕麦", "kept when the chat is closed")
    HeldProtocol.held("ai-choice")[0].answer(200, api)
    await start.value
    await opening.value
    XCTAssertEqual(c.ai.mode, .api)
    XCTAssertEqual(c.draft, "早饭吃了燕麦")
  }

  func testAFailedChoiceIsAskedForAgain() async {
    let c = chat()
    let a = Task { await c.loadChoices() }
    for _ in 0..<3 {   // the client tries a read three times
      await wait("asked") { !HeldProtocol.held("ai-choice").isEmpty }
      HeldProtocol.held("ai-choice")[0].fail(.notConnectedToInternet)
    }
    await a.value
    XCTAssertEqual(c.ai.mode, .unknown)
    let b = Task { await c.loadChoices() }
    await wait("asked again") { !HeldProtocol.held("ai-choice").isEmpty }
    HeldProtocol.held("ai-choice")[0].answer(200, api)
    await b.value
    XCTAssertEqual(c.ai.mode, .api)
  }

  func testAnOldAnswerNeverPutsTheOldAIBack() async {
    let c = chat()
    let before = Task { await c.loadChoices() }
    await wait("read") { HeldProtocol.held("ai-choice", "GET").count == 1 }
    let old = HeldProtocol.held("ai-choice", "GET")[0]
    let pick = Task { await c.choose(JarvisChoice(.object(["key": .string("butler"), "label": .string("Butler")]))!) }
    await wait("switch") { HeldProtocol.held("ai-choice", "PUT").count == 1 }
    let during = Task { await c.loadChoices() }   // asked while the switch is on its way: may still carry the old one
    await wait("second read") { HeldProtocol.held("ai-choice", "GET").count == 2 }
    let between = HeldProtocol.held("ai-choice", "GET")[1]
    HeldProtocol.held("ai-choice", "PUT")[0].answer(200, butler)
    let err = await pick.value
    XCTAssertNil(err)
    XCTAssertEqual(c.ai.mode, .butler)
    old.answer(200, api)
    between.answer(200, api)
    await before.value
    await during.value
    XCTAssertEqual(c.ai.mode, .butler)
    XCTAssertEqual(c.choices.first { $0.current }?.key, "butler")
  }

  func testAFailedSwitchAsksWhatTheServerHas() async {
    let c = chat()
    let pick = Task { await c.choose(JarvisChoice(.object(["key": .string("butler"), "label": .string("Butler")]))!) }
    for _ in 0..<3 {
      await wait("switch") { !HeldProtocol.held("ai-choice", "PUT").isEmpty }
      HeldProtocol.held("ai-choice", "PUT")[0].fail(.timedOut)
    }
    let err = await pick.value
    XCTAssertNotNil(err)
    await wait("read") { HeldProtocol.held("ai-choice", "GET").count == 1 }
    HeldProtocol.held("ai-choice", "GET")[0].answer(200, butler)   // it had arrived
    await wait("shown") { c.ai.mode == .butler }
  }

  // MARK: - a message goes out once

  /// No answer, or a gateway's: nobody knows whether it arrived. It is not sent again; the words and pictures are back.
  func testAnUnclearMessageIsNeverSentAgainByItself() async {
    let photo = ChatAttachment(kind: .photo, images: [ChatImage(media_type: "image/jpeg", data: "Rg==")])
    for end in ["timeout", "cut", "502", "503", "504"] {
      let c = chat()
      c.draft = "午饭鸡胸饭"
      c.attachments = [photo]
      c.sendDraft()
      XCTAssertTrue(c.busy, "busy at once, so a second tap does nothing")
      c.sendDraft()
      await wait("sent \(end)") { HeldProtocol.held("chat").count == 1 }
      c.draft = "还有"   // typed meanwhile
      let h = HeldProtocol.held("chat")[0]
      switch end {
      case "timeout": h.fail(.timedOut)
      case "cut": h.fail(.networkConnectionLost)
      default: h.answer(Int(end)!, "<html>restarting</html>")
      }
      await wait("over \(end)") { !c.busy && !c.items.isEmpty && !c.draft.hasPrefix("还有") }
      await settle()
      XCTAssertEqual(HeldProtocol.seen.count, 1, end)
      XCTAssertEqual(c.draft, "午饭鸡胸饭\n还有", end)
      XCTAssertEqual(c.attachments, [photo], end)
      guard c.items.count == 1, case .note(_, true, false) = c.items[0].kind else { return XCTFail("\(end): \(c.items)") }
    }
  }

  /// The conversation is known: it is read again (never written), so what the server has is on screen.
  func testAnUnclearMessageInAKnownConversationIsReadBack() async {
    let c = chat()
    let open = Task { await c.open(7) }
    await wait("read") { HeldProtocol.held("conversations/7").count == 1 }
    HeldProtocol.held("conversations/7")[0].answer(200, #"{"id":7,"messages":[{"id":1,"role":"user","text":"早"}],"pending":[]}"#)
    let ok = await open.value
    XCTAssertTrue(ok)
    c.send("记一杯水")
    await wait("sent") { HeldProtocol.held("/chat", "POST").count == 1 }
    HeldProtocol.held("/chat", "POST")[0].fail(.timedOut)
    await wait("read back") { HeldProtocol.held("conversations/7", "GET").count == 1 }
    HeldProtocol.held("conversations/7", "GET")[0].answer(200, #"{"id":7,"messages":[{"id":1,"role":"user","text":"早"},{"id":2,"role":"user","text":"记一杯水"}],"pending":[]}"#)
    await wait("shown") { c.items.count == 3 }
    XCTAssertEqual(c.items[1].kind, .user("记一杯水", images: 0))
    XCTAssertEqual(c.conversationId, 7)
    XCTAssertEqual(HeldProtocol.seen.filter { $0.httpMethod == "POST" }.count, 1)
  }

  /// A yes whose answer never came: the server's own list of open questions decides.
  func testAYesWithoutAnAnswerIsOpenAgainOnlyIfTheServerStillAsks() async {
    for still in [true, false] {
      let c = chat()
      let open = Task { await c.open(7) }
      let asked = #"{"id":7,"messages":[{"id":1,"role":"user","text":"撤销午饭"}],"pending":[{"call_id":41,"tool":"undo_meal_log","summary":"撤销午饭"}]}"#
      await wait("read") { HeldProtocol.held("conversations/7").count == 1 }
      HeldProtocol.held("conversations/7")[0].answer(200, asked)
      _ = await open.value
      guard case .confirm(let call, nil)? = c.items.last?.kind else { return XCTFail("\(c.items)") }
      c.confirm(call, approve: true)
      c.confirm(call, approve: true)
      await wait("answered") { HeldProtocol.held("chat/confirm").count == 1 }
      HeldProtocol.held("chat/confirm")[0].fail(.timedOut)
      await wait("asks") { HeldProtocol.held("conversations/7").count == 1 }
      HeldProtocol.held("conversations/7")[0].answer(200, still ? asked : #"{"id":7,"messages":[],"pending":[]}"#)
      if still {
        await wait("open again") { c.items.contains { $0.kind == .confirm(call, approved: nil) } }
      } else {
        await wait("reads back") { HeldProtocol.held("conversations/7").count == 1 }
        HeldProtocol.held("conversations/7")[0].answer(200, #"{"id":7,"messages":[{"id":1,"role":"user","text":"撤销午饭"},{"id":2,"role":"assistant","text":"撤了"}],"pending":[]}"#)
        await wait("shown") { c.items.last?.kind == .assistant("撤了") }
      }
      XCTAssertEqual(HeldProtocol.seen.filter { $0.httpMethod == "POST" }.count, 1, "the yes goes out once")
    }
  }

  func testDecliningTheTermsPutsTheMessageBack() async {
    let c = chat()
    c.draft = "你好"
    c.sendDraft()
    await wait("sent") { HeldProtocol.held("/chat", "POST").count == 1 }
    HeldProtocol.held("/chat", "POST")[0].answer(403, #"{"detail":{"code":"fallback_consent","message":"agree first"}}"#)
    await wait("terms") { HeldProtocol.held("ai-fallback").count == 1 }
    HeldProtocol.held("ai-fallback")[0].answer(200, #"{"points":["A"],"consent_version":"v9"}"#)
    await wait("shown") { c.consent != nil }
    c.declineConsent()
    XCTAssertEqual(c.draft, "你好")
    XCTAssertTrue(c.items.isEmpty)
  }

  /// Two conversations opened quickly: the one tapped last stays, however late the other answers.
  func testTheConversationOpenedLastStays() async {
    let c = chat()
    let a = Task { await c.open(1) }
    await wait("first") { HeldProtocol.held("conversations/1").count == 1 }
    let b = Task { await c.open(2) }
    await wait("second") { HeldProtocol.held("conversations/2").count == 1 }
    let first = HeldProtocol.held("conversations/1")[0]
    HeldProtocol.held("conversations/2")[0].answer(200, #"{"id":2,"messages":[{"id":1,"role":"user","text":"B"}],"pending":[]}"#)
    _ = await b.value
    first.answer(200, #"{"id":1,"messages":[{"id":1,"role":"user","text":"A"}],"pending":[]}"#)
    _ = await a.value
    XCTAssertEqual(c.conversationId, 2)
    XCTAssertEqual(c.items.map(\.kind), [.user("B", images: 0)])
    XCTAssertTrue(c.items.allSatisfy(\.replayed))
  }

  // MARK: - other ways in

  func testAnAIOfItsOwnAppGetsACopyAndTheWordsStay() async {
    let r = JarvisRouter(), c = chat()
    r.prepareForTesting(chat: c)
    c.ai.mode = .mcp
    c.draft = "解释一下 HRV"
    r.sendDraft()
    XCTAssertEqual(UIPasteboard.general.string, "解释一下 HRV")
    XCTAssertEqual(c.draft, "解释一下 HRV")
    c.ai.mode = .none
    r.sendDraft()
    XCTAssertNotNil(r.toast)
    XCTAssertEqual(c.draft, "解释一下 HRV")
    await settle()
    XCTAssertTrue(HeldProtocol.seen.isEmpty)
  }

  func testAskPutsTheQuestionInTheBoxOnce() {
    let r = JarvisRouter(), c = chat()
    r.prepareForTesting(chat: c)
    r.ask(prompt: "解释一下 HRV")
    r.ask(prompt: "解释一下 HRV")
    XCTAssertEqual(r.sheet, .chat)
    XCTAssertEqual(c.draft, "解释一下 HRV")
    XCTAssertTrue(HeldProtocol.seen.isEmpty, "the user sends it")
  }

  func testQuickQuestionIcons() {
    XCTAssertEqual(JarvisChatView.icon(for: JarvisRouter.Quick(text: "x", photo: true)), .camera)
    XCTAssertEqual(JarvisChatView.icon(for: JarvisRouter.Quick(text: "zzz")), .messageCircle)
    for q in JarvisRouter.quick(for: "today") { _ = JarvisChatView.icon(for: q) }   // every list entry gets a mark
  }

  func testCameraAccess() {
    XCTAssertFalse(JarvisMedia.cameraBlocked(status: .authorized, available: true))
    XCTAssertFalse(JarvisMedia.cameraBlocked(status: .notDetermined, available: true))   // iOS asks when it opens
    XCTAssertTrue(JarvisMedia.cameraBlocked(status: .denied, available: true))
    XCTAssertTrue(JarvisMedia.cameraBlocked(status: .restricted, available: true))
    XCTAssertFalse(JarvisMedia.cameraBlocked(status: .denied, available: false))   // no camera here: the photo library
  }
}

/// Holds every request until the test answers it (or answers by `route`). Each `session()` starts afresh: what an earlier
/// test's session still sends (a sync that goes on in the background) fails at once and is not counted.
final class HeldProtocol: URLProtocol {
  private static let lock = NSLock()
  private static let tag = "X-Test-Session"
  nonisolated(unsafe) private static var current = ""
  nonisolated(unsafe) private static var open: [HeldProtocol] = []
  nonisolated(unsafe) private static var all: [URLRequest] = []
  nonisolated(unsafe) private static var answers: ((URLRequest) -> StubProtocol.Reply?)?

  static func session(_ route: ((URLRequest) -> StubProtocol.Reply?)? = nil) -> URLSession {
    let id = UUID().uuidString
    lock.withLock { current = id; open = []; all = []; answers = route }
    let c = URLSessionConfiguration.ephemeral
    c.protocolClasses = [HeldProtocol.self]
    c.httpAdditionalHeaders = [tag: id]
    return URLSession(configuration: c)
  }

  static var seen: [URLRequest] { lock.withLock { all } }
  /// The unanswered requests whose path ends with `path`, oldest first.
  static func held(_ path: String, _ method: String? = nil) -> [HeldProtocol] {
    lock.withLock { open.filter { $0.request.url!.path.hasSuffix(path) && (method == nil || $0.request.httpMethod == method) } }
  }

  override class func canInit(with request: URLRequest) -> Bool { true }
  override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
  override func startLoading() {
    let mine = Self.lock.withLock { () -> Bool in
      guard request.value(forHTTPHeaderField: Self.tag) == Self.current else { return false }
      Self.all.append(request)
      Self.open.append(self)
      return true
    }
    guard mine else { return fail(.cancelled) }
    guard let r = Self.lock.withLock({ Self.answers })?(request) else { return }
    if let e = r.error { fail(e) } else { answer(r.status, r.body) }
  }
  override func stopLoading() { drop() }

  private func drop() { Self.lock.withLock { Self.open.removeAll { $0 === self } } }

  func answer(_ status: Int, _ body: String) {
    drop()
    client?.urlProtocol(self, didReceive: HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: nil)!, cacheStoragePolicy: .notAllowed)
    client?.urlProtocol(self, didLoad: Data(body.utf8))
    client?.urlProtocolDidFinishLoading(self)
  }

  func fail(_ code: URLError.Code) {
    drop()
    client?.urlProtocol(self, didFailWithError: URLError(code))
  }
}
