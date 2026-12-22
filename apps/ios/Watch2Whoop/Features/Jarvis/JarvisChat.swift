import Foundation
import UIKit

/// A picture for the AI: JPEG, base64, as `POST /v1/assistant/chat` takes it (`images[]`).
struct ChatImage: Encodable, Equatable {
  let media_type: String   // swiftlint:disable:this identifier_name
  let data: String
}

/// Something attached in the composer: a photo, or a video's frames (≤ 8 in all, ai/chat.py MAX_IMAGES).
struct ChatAttachment: Identifiable, Equatable {
  enum Kind: Equatable { case photo, video(seconds: Int) }
  let id = UUID()
  var kind: Kind
  var images: [ChatImage]
  var thumb: UIImage?

  static func == (a: ChatAttachment, b: ChatAttachment) -> Bool { a.id == b.id }
}

/// The Jarvis conversation: sends a message, reads the answer as server-sent events and keeps what the chat view shows.
/// Online only (docs/ios-native-app.md 5.5): nothing of a conversation is stored on the phone.
///
/// Protocol (body_engine ai/chat.py, ai/api.py, ai/runs.py):
/// - `POST /v1/assistant/chat {message, images, conversation_id, page}` → `conversation`, `text`…, `tool`, `card`,
///   `usage`, `notice`, then `done` / `confirm` (a delete or undo waits for the user) / `error`.
/// - `POST /v1/assistant/chat/confirm {call_id, approve}` → the same stream, the turn goes on.
/// - The turn runs to its end on the server even when the connection drops; `GET /chat/{id}/events?after=<seq>` picks
///   it up again, or answers `resync` when the turn is gone (then the conversation is read back).
@MainActor
final class JarvisChat: ObservableObject {
  struct Item: Identifiable, Equatable {
    enum Kind: Equatable {
      case user(String, images: Int)
      case assistant(String)
      case card(JSONValue)
      case navigate(JarvisNavigateEvent)
      /// approved: nil = waiting for the user.
      case confirm(PendingCall, approved: Bool?)
      case note(String, warn: Bool, retry: Bool)
    }
    let id: Int
    var kind: Kind
    /// Read back from an earlier conversation: its buttons never write anything others can see (JarvisActionExecutor).
    var replayed = false
  }

  @Published private(set) var items: [Item] = []
  @Published private(set) var busy = false
  /// The one-line state under the last message while a turn runs ("…", "查看 get_sleep…").
  @Published private(set) var status: String?
  @Published var draft = ""
  @Published var attachments: [ChatAttachment] = []
  @Published private(set) var conversationId: Int?
  /// Fallback AI: what is left of this month's allowance, in percent.
  @Published private(set) var quotaPct: Int?
  @Published var ai = JarvisAI()
  @Published private(set) var choices: [JarvisChoice] = []
  @Published private(set) var conversations: [ConversationSummary] = []
  /// Set when the fallback AI's terms must be agreed to first; the chat view shows them.
  @Published var consent: FallbackTerms?
  /// A deferred `event: navigate` ready after `done` (never set on `resync` / history replay or pending confirm).
  @Published private(set) var pendingNavigate: JarvisNavigateEvent?

  /// The page Jarvis was opened from (ai/params.PAGE_GROUPS: extra tool groups for that page).
  var page: String?
  /// After a turn that wrote something: the account's data is pulled again.
  var onWrote: (() -> Void)?
  /// After the AI choice changed (the key's tap goes the new way).
  var onAIChange: ((JarvisAI) -> Void)?

  /// Another conversation takes this one's place (a new one, an earlier one opened): its open questions are off.
  var onLeave: (() -> Void)?

  let api: APIClient
  private var nextId = 0
  private var afterConsent: (() -> Void)?
  /// What puts the waiting message back in the box when the terms are declined.
  private var onDecline: (() -> Void)?
  private var pendingText = ""
  private var flushScheduled = false
  private var streaming: Int?
  /// At most one navigate event per turn; flushed into `pendingNavigate` only on clean `done`.
  private var turnNavigate: JarvisNavigateEvent?
  private var didResyncThisTurn = false
  /// A turn whose stream dropped before its last event: picked up with GET …/events?after=seq while it is still the
  /// conversation's latest turn (`turn`).
  private var lost: Lost?
  private struct Lost { let conv: Int; let seq: Int; let tries: Int; let turn: Int }
  /// Every turn (a message, a confirmation, a retry) gets the next number. The server resumes only a conversation's
  /// LATEST turn, so a resume left from an earlier turn must never run once a newer one has started: on 2.0.0 it then
  /// added the newer reply (its cards and text) a second time, under the newer question (2.0.1).
  private var turn = 0
  /// Which `open` asked last: only its answer is shown.
  private var opening = 0
  /// A turn started while an earlier one was cut: once it ends, the conversation is read back from the server, so the
  /// earlier reply is shown complete and nothing twice.
  private var readBack = false
  /// A resume is waiting before its next try (it holds no `lost` meanwhile).
  private var resuming = false
  var sleep: (TimeInterval) async -> Void = { try? await Task.sleep(nanoseconds: UInt64($0 * 1_000_000_000)) }
  /// Whether the app is in the foreground and active (a cut stream is picked up at once only then; otherwise when the app
  /// becomes active again, JarvisLayer). A seam for the tests.
  var isActive: () -> Bool = { UIApplication.shared.applicationState == .active }

  init(api: APIClient) {
    self.api = api
  }

  var started: Bool { items.contains { if case .user = $0.kind { return true } else { return false } } }
  var imageCount: Int { attachments.reduce(0) { $0 + $1.images.count } }
  var hasPendingConfirm: Bool { items.contains { if case .confirm(_, nil) = $0.kind { return true } else { return false } } }

  func clearPendingNavigate() {
    pendingNavigate = nil
  }

  // MARK: - sending

  /// One message as it went out, kept until the server answers it: what was typed is never lost. A message is sent once.
  /// It goes out a second time only when the user says so (「重试」, or 发送 again), never by itself: the turn may have
  /// written something already (a meal, a comment) although no answer came back.
  private struct Sent {
    let text: String
    let attachments: [ChatAttachment]
    let purpose: String?
    let shown: Item.Kind
    let request: APIRequest
  }

  /// Messages that never left the phone, by their note: 「重试」 sends them.
  private var retries: [Int: Sent] = [:]
  /// The last message got no answer and nobody knows whether it arrived.
  private var doubt: Sent?

  /// Sends the draft and the attachments (the composer's send button).
  func sendDraft() {
    let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !busy, !text.isEmpty || !attachments.isEmpty else { return }
    let att = attachments
    draft = ""
    attachments = []
    send(text, attachments: att)
  }

  /// A question or a card's button that sends its words: once, however often it is tapped.
  func tapSend(_ text: String) {
    guard !busy else { return }
    send(text)
  }

  /// Puts words in the box for the user to add to or send; what they were typing stays.
  func putInBox(_ text: String) {
    guard !draft.contains(text) else { return }
    draft = draft.isEmpty ? text : "\(draft)\n\(text)"
  }

  /// Sends one message. Video frames are announced to the model ("［视频 8 帧，约 12 秒］"), as the page does.
  /// purpose: what the pictures are for; posture photos are replaced on the server when the answer ends (ai/posture.py).
  func send(_ text: String, attachments att: [ChatAttachment] = [], purpose: String? = nil) {
    guard !busy else {
      // Never into the composer: from there they would go out without their purpose, as ordinary photos, which stay on the server
      if purpose != nil {
        note(tr("上一条还在回答，等它说完再发", "Still answering the last message; wait for it to finish"), warn: true)
        return
      }
      if !text.isEmpty { draft = draft.isEmpty ? text : "\(draft)\n\(text)" }
      attachments += att
      return
    }
    let photos = att.filter { $0.kind == .photo }.count
    let tags = att.compactMap { a -> String? in
      if case .video(let s) = a.kind { return tr("［视频 \(a.images.count) 帧，约 \(s) 秒］", "[video, \(a.images.count) frames, about \(s) s]") }
      return nil
    }.joined()
    let message = tags.isEmpty ? text : tags + (text.isEmpty ? "" : "\n" + text)
    let marks = [photos > 0 ? tr("［图片 \(photos) 张］", "[\(photos) photo(s)]") : "", tags].filter { !$0.isEmpty }.joined()
    let shown = Item.Kind.user(text.isEmpty ? marks : (marks.isEmpty ? text : "\(text)\n\(marks)"), images: att.reduce(0) { $0 + $1.images.count })
    let body = ChatBody(message: message, images: att.flatMap(\.images), conversation_id: conversationId, page: page, purpose: purpose)
    guard let request = try? APIRequest.json(.post, Endpoint.assistantChat, body, idempotent: false) else { return }
    append(shown)
    deliver(Sent(text: text, attachments: att, purpose: purpose, shown: shown, request: request))
  }

  /// The message's bubble is on screen; now the turn.
  private func deliver(_ s: Sent) {
    beginTurn()
    Task {
      await run(s.request, sent: s)
      if let s = doubt {
        doubt = nil
        await leaveToTheUser(s)
      } else {
        await readBackIfNeeded()
      }
    }
  }

  /// No answer, and no way to know whether the message arrived. Nothing is sent again and nothing is guessed: the words are
  /// back in the box, a conversation with a known id is read again (read-only), so what the server has is on screen, and
  /// the user decides.
  private func leaveToTheUser(_ s: Sent) async {
    if s.purpose == nil { putBack(s) }   // posture photos never go into the box (see `send`): the message stays as it is
    let text = tr("没收到回应，不确定有没有发到。再发之前，先看看历史对话里有没有这条", "No answer, so it may or may not have arrived. Check the conversations before you send it again")
    note(text, warn: true)
    if let id = conversationId, s.purpose == nil, await open(id, readBack: true) { note(text, warn: true) }
  }

  /// A message the server did not take, or may not have: its bubble goes, its words and pictures are in the box again.
  private func putBack(_ s: Sent) {
    if let i = items.lastIndex(where: { $0.kind == s.shown }) { items.remove(at: i) }
    guard s.purpose == nil else { return }
    if !s.text.isEmpty { draft = draft.isEmpty ? s.text : "\(s.text)\n\(draft)" }
    attachments = s.attachments + attachments
  }

  /// URLError codes of a request that never left the phone: sending it later cannot write anything twice.
  nonisolated static let neverLeft: Set<Int> = [
    URLError.notConnectedToInternet.rawValue, URLError.cannotFindHost.rawValue, URLError.cannotConnectToHost.rawValue,
    URLError.dnsLookupFailed.rawValue, URLError.dataNotAllowed.rawValue, URLError.internationalRoamingOff.rawValue,
    URLError.callIsActive.rawValue, URLError.secureConnectionFailed.rawValue,
  ]

  /// A new turn starts (a message, a confirmation, a retry): whatever an earlier, cut turn still had to resume is dropped
  /// (the conversation is read back after this turn instead). Busy from this moment, not from when the request starts: a
  /// second tap in the same frame does nothing.
  private func beginTurn() {
    turn += 1
    busy = true
    status = "…"
    doubt = nil
    turnNavigate = nil
    pendingNavigate = nil
    didResyncThisTurn = false
    if lost != nil || resuming {
      lost = nil
      readBack = true
    }
  }

  /// After a turn: the conversation as the server stored it, when an earlier turn could not be picked up any more.
  private func readBackIfNeeded() async {
    guard readBack, !busy, lost == nil, let id = conversationId else { return }
    readBack = false
    _ = await open(id, readBack: true)
  }

  /// The user's answer to a pending write (delete / undo).
  func confirm(_ call: PendingCall, approve: Bool) {
    guard !busy, let i = items.firstIndex(where: { if case .confirm(let c, nil) = $0.kind { return c == call } else { return false } }) else { return }
    items[i].kind = .confirm(call, approved: approve)
    struct Body: Encodable { let call_id: Int; let approve: Bool }   // swiftlint:disable:this identifier_name
    beginTurn()
    Task {
      let started = await run(try? .json(.post, Endpoint.assistantConfirm, Body(call_id: call.callId, approve: approve), idempotent: false), wrote: approve)
      if !started { await settle(call) }
      await readBackIfNeeded()
    }
  }

  /// A yes or no whose answer never came: what the server has decides, not what was tapped. Still waiting there: the
  /// question is open again. Out of reach: it stays open too (the server runs a call at most once, whatever is sent).
  private func settle(_ call: PendingCall) async {
    let asked = turn
    if let id = conversationId, let d = try? await api.data(.get(Endpoint.conversation(id))), let v = JSONValue.parse(d) {
      guard (v["pending"]?.array ?? []).compactMap(PendingCall.init).contains(where: { $0.callId == call.callId }) else { readBack = true; return }
    }
    guard asked == turn else { return }
    if let i = items.firstIndex(where: { if case .confirm(call, _) = $0.kind { return true } else { return false } }) {
      items[i].kind = .confirm(call, approved: nil)
    }
  }

  func newConversation() {
    guard !busy else { return }
    onLeave?()
    conversationId = nil
    items = []
    lost = nil
    readBack = false
    retries = [:]
    turnNavigate = nil
    pendingNavigate = nil
    didResyncThisTurn = false
  }

  /// Back in the foreground: a turn whose connection dropped is picked up from its last event.
  func resume() async {
    guard let l = lost, !busy else { return }
    guard l.conv == conversationId, l.turn == turn else { lost = nil; return }
    lost = nil
    if l.tries > 0 {
      resuming = true
      await sleep(1.5)
      resuming = false
      // a new message went out meanwhile: the server now resumes that one, not this (it is read back after that turn)
      guard l.turn == turn, !busy else { return }
    }
    if l.tries >= 3 {
      note(tr("连不上服务器，稍后再试", "Can't reach the server, try again later"), warn: true)
      return
    }
    var r = APIRequest.get(Endpoint.assistantEvents(l.conv), ["after": String(l.seq)])
    r.timeout = 120
    await run(r, resumeFrom: l)
  }

  private struct ChatBody: Encodable {
    let message: String
    let images: [ChatImage]
    let conversation_id: Int?   // swiftlint:disable:this identifier_name
    let page: String?
    let purpose: String?
  }

  // MARK: - the stream

  /// One turn's stream. `sent`: the message it carries (nil for a confirmation or a resume). Returns whether the server
  /// started answering.
  @discardableResult
  private func run(_ request: APIRequest?, sent: Sent? = nil, wrote: Bool = false, resumeFrom: Lost? = nil) async -> Bool {
    guard var req = request else { busy = false; status = nil; return false }
    let myTurn = resumeFrom?.turn ?? turn
    // the idle limit between events; the server sends a keep-alive meanwhile
    req.timeout = max(req.timeout, Self.idleLimit)
    busy = true
    status = resumeFrom == nil ? "…" : tr("接着回答…", "Carrying on…")
    streaming = nil
    var seq = resumeFrom?.seq ?? 0, ended = false, didWrite = wrote
    defer {
      flush()
      busy = false
      if status != nil, lost == nil { status = nil }
      if didWrite { onWrote?() }
    }
    do {
      let (code, bytes) = try await api.eventStream(req)
      guard (200..<300).contains(code) else {
        status = nil
        await startFailed(code, bytes, sent: sent)
        return false
      }
      var parser = SSEParser()
      for try await b in bytes {
        guard let f = parser.feed(b) else { continue }
        if let id = f.id { seq = id }
        let e = ChatEvent(f)
        // a tool ran or a card came (write tools get one): pull the account's changes afterwards (cheap when none)
        if case .tool(_, "done", _) = e { didWrite = true }
        if case .card = e { didWrite = true }
        await apply(e)
        if e.isTerminal { ended = true; break }
      }
      if !ended { throw APIError.network(-1) }   // cut without its last event: a dropped connection, not the end
    } catch {
      flush()
      status = nil
      if seq > 0, let conv = conversationId, myTurn == turn {
        lost = Lost(conv: conv, seq: seq, tries: seq > (resumeFrom?.seq ?? 0) ? 0 : (resumeFrom?.tries ?? 0) + 1, turn: myTurn)
        status = tr("接着回答…", "Carrying on…")
        if isActive() {
          Task { [weak self] in
            await Task.yield()
            await self?.resume()
          }
        }
        return true
      }
      if case APIError.network(let code) = error, let sent, !Self.neverLeft.contains(code) {
        doubt = sent
      } else if resumeFrom == nil {
        note(tr("连不上服务器，稍后再试", "Can't reach the server, try again later"), warn: true, retry: sent)
      }
      return false
    }
    return true
  }
  /// The server sends a keep-alive every 15 s while a turn runs (ai/run_params.HEARTBEAT_SECONDS).
  static let idleLimit: TimeInterval = 60

  /// The retry button on a message that never left the phone: the same message.
  func retry(_ item: Item) {
    guard !busy, let s = retries.removeValue(forKey: item.id) else { return }
    items.removeAll { $0.id == item.id }
    deliver(s)
  }

  /// The turn did not begin: the server (or something before it) answered with an error status.
  private func startFailed(_ code: Int, _ bytes: URLSession.AsyncBytes, sent: Sent?) async {
    var data = Data()
    do {
      for try await b in bytes {
        data.append(b)
        if data.count > 65_536 { break }
      }
    } catch {}
    let detail = JSONValue.parse(data)?["detail"]
    let msg = detail?.string ?? detail?["message"]?.string ?? tr("请求失败（\(code)）", "Request failed (\(code))")
    let errCode = detail?["code"]?.string
    if errCode == "fallback_consent", let sent {
      // The terms first; agreeing sends the same message, declining puts it back in the box
      if let i = items.lastIndex(where: { $0.kind == sent.shown }) { items.remove(at: i) }
      await askConsent(then: { [weak self] in
        guard let self else { return }
        self.append(sent.shown)
        self.deliver(sent)
      }, declined: { [weak self] in self?.putBack(sent) })
      return
    }
    if let p = ChatEvent.pct(detail) { quotaPct = p }
    switch errCode {   // the AI is not the one this phone thought: the switcher and the row above the box follow
    case "no_provider": ai.mode = .none
    case "subscription": ai.mode = .mcp
    default: break
    }
    if let url = detail?["assistant_url"]?.string, let u = URL(string: url) { ai.assistantURL = u }
    if errCode != nil { onAIChange?(ai); Task { await loadChoices(changed: true) } }
    // A refusal (4xx, or the server's own reason) comes before a turn begins: nothing ran. Anything else, a gateway that
    // gave up on a restarting server, says nothing about the message.
    guard errCode != nil || ((400..<500).contains(code) && code != 408) else {
      if let sent { doubt = sent } else { note(msg, warn: true) }
      return
    }
    if let sent { putBack(sent) }
    note(msg, warn: true)
  }

  private func apply(_ e: ChatEvent) async {
    switch e {
    case .conversation(let id, _, let pct):
      conversationId = id
      if let pct { quotaPct = pct }
    case .text(let d):
      if streaming == nil {
        status = nil
        streaming = append(.assistant(""))
      }
      pendingText += d
      scheduleFlush()
    case .tool(let name, let st, let message):
      flush()
      streaming = nil
      status = [
        "running": tr("查看 \(name)…", "Checking \(name)…"),
        "done": "✓ \(name)",
        "error": "✗ \(name)",
        "rejected": tr("已取消 \(name)", "Cancelled \(name)"),
      ][st] ?? name
      if st == "error", let message { note(tr("\(name) 校验失败：\(message)", "\(name) was rejected: \(message)"), warn: true) }
    case .card(let c):
      flush()
      streaming = nil
      status = nil
      if c["type"]?.string != nil { append(.card(c)) }
    case .navigate(let nav):
      flush()
      streaming = nil
      status = nil
      append(.navigate(nav))
      if turnNavigate == nil { turnNavigate = nav }
    case .confirm(let calls):
      flush()
      streaming = nil
      status = nil
      turnNavigate = nil
      pendingNavigate = nil
      for c in calls where !items.contains(where: { if case .confirm(let x, _) = $0.kind { return x == c } else { return false } }) {
        append(.confirm(c, approved: nil))
      }
    case .usage(let pct):
      if let pct { quotaPct = pct }
    case .notice(let m):
      if !m.isEmpty { note(m, warn: true) }
    case .error(_, let m):
      flush()
      status = nil
      turnNavigate = nil
      note(m, warn: true)
    case .done:
      flush()
      status = nil
      if !didResyncThisTurn, !hasPendingConfirm, let nav = turnNavigate, nav.auto {
        pendingNavigate = nav
      }
      turnNavigate = nil
    case .resync(let id):
      flush()
      status = nil
      didResyncThisTurn = true
      turnNavigate = nil
      pendingNavigate = nil
      await reloadTail(id)
    case .unknown:
      break
    }
  }

  /// Text deltas are painted at most once a frame: re-parsing the Markdown for every token would cost frames.
  private func scheduleFlush() {
    guard !flushScheduled else { return }
    flushScheduled = true
    DispatchQueue.main.asyncAfter(deadline: .now() + 1.0 / 30) { [weak self] in self?.flush() }
  }

  private func flush() {
    flushScheduled = false
    guard !pendingText.isEmpty, let id = streaming, let i = items.firstIndex(where: { $0.id == id }),
          case .assistant(let t) = items[i].kind else { pendingText = ""; return }
    items[i].kind = .assistant(t + pendingText)
    pendingText = ""
  }

  @discardableResult
  private func append(_ k: Item.Kind, replayed: Bool = false) -> Int {
    nextId += 1
    items.append(Item(id: nextId, kind: k, replayed: replayed))
    return nextId
  }

  private func note(_ text: String, warn: Bool, retry: Sent? = nil) {
    let id = append(.note(text, warn: warn, retry: retry != nil))
    if let retry { retries[id] = retry }
  }

  // MARK: - conversations

  /// The answer the stream missed (resync): the messages after the last user message, as the server stored them. They
  /// replace what was shown of that answer (its first words, its cards), so nothing appears twice (2.0.1).
  private func reloadTail(_ id: Int) async {
    guard let v = try? await api.json(.get(Endpoint.conversation(id))) else { return }
    let view = JSONValue(any: v)
    let msgs = view["messages"]?.array ?? []
    let from = (msgs.lastIndex { $0["role"]?.string == "user" } ?? -1) + 1
    flush()
    streaming = nil
    if let u = items.lastIndex(where: { if case .user = $0.kind { return true } else { return false } }) {
      items = Array(items[...u]) + items[(u + 1)...].filter { if case .note = $0.kind { return true } else { return false } }
    }
    if from > 0, let n = msgs[from - 1]["notice"]?.string, !items.contains(where: { $0.kind == .note(n, warn: true, retry: false) }) {
      note(n, warn: true)   // the stream that would have carried it was missed
    }
    for m in msgs[from...] where m["role"]?.string == "assistant" {
      if let t = m["text"]?.string, !t.isEmpty { append(.assistant(t)) }
      for c in m["cards"]?.array ?? [] { append(.card(c)) }
    }
    for p in (view["pending"]?.array ?? []).compactMap(PendingCall.init) { append(.confirm(p, approved: nil)) }
  }

  func loadConversations() async {
    guard let d = try? await api.data(.get(Endpoint.conversations)), let v = JSONValue.parse(d) else { return }
    conversations = (v.array ?? []).compactMap(ConversationSummary.init)
  }

  /// Reopens a conversation: its messages and cards, and a write still waiting for the user. `readBack`: the one on screen,
  /// read again after a cut; the answer to its last message is still this turn's, not an old one.
  /// Returns whether it is on screen now; a message sent meanwhile wins.
  @discardableResult
  func open(_ id: Int, readBack: Bool = false) async -> Bool {
    let asked = turn, mine = opening + 1
    opening = mine
    guard !busy, let d = try? await api.data(.get(Endpoint.conversation(id))), let v = JSONValue.parse(d) else { return false }
    guard !busy, asked == turn, opening == mine, !readBack || conversationId == id else { return false }
    if !readBack { onLeave?() }
    items = []
    lost = nil
    retries = [:]
    turnNavigate = nil
    pendingNavigate = nil
    didResyncThisTurn = false
    conversationId = id
    let msgs = v["messages"]?.array ?? []
    let current = readBack ? (msgs.lastIndex { $0["role"]?.string == "user" } ?? msgs.count) : msgs.count
    for (i, m) in msgs.enumerated() {
      let text = m["text"]?.string ?? "", old = i < current
      if m["role"]?.string == "user" {
        append(.user(text, images: m["images"]?.int ?? 0), replayed: old)
        if let n = m["notice"]?.string { note(n, warn: true) }
      } else {
        if !text.isEmpty { append(.assistant(text), replayed: old) }
        for c in m["cards"]?.array ?? [] { append(.card(c), replayed: old) }
      }
    }
    for p in (v["pending"]?.array ?? []).compactMap(PendingCall.init) { append(.confirm(p, approved: nil)) }
    return true
  }

  func delete(_ id: Int) async {
    _ = try? await api.data(APIRequest(method: .delete, path: Endpoint.conversation(id)))
    conversations.removeAll { $0.id == id }
    if conversationId == id { newConversation() }
  }

  // MARK: - which AI, and the fallback's terms

  /// The read under way: whoever asks meanwhile (the start of the app, the chat opening) waits for that one.
  private var choicesRead: Task<Void, Never>?
  /// Goes up whenever the AI in use may have changed: an answer to an earlier question is out of date then and dropped.
  private var choiceEpoch = 0

  /// `GET /v1/users/me/ai-choice`: the options of the switcher and the AI in use. One at a time; when it fails, what is
  /// shown stays and the next call asks again. `changed`: something just changed the choice, a read under way is too old.
  func loadChoices(changed: Bool = false) async {
    if changed { choiceChanged() }
    if let t = choicesRead { await t.value; return }
    let epoch = choiceEpoch
    var r = APIRequest.get(Endpoint.aiChoice)
    r.timeout = 15
    let t = Task { [weak self, api] in
      let v = (try? await api.data(r)).flatMap(JSONValue.parse)
      guard let self, self.choiceEpoch == epoch else { return }
      self.choicesRead = nil
      if let v { self.applyChoice(v) }
    }
    choicesRead = t
    await t.value
  }

  @discardableResult
  private func choiceChanged() -> Int {
    choiceEpoch += 1
    choicesRead = nil
    return choiceEpoch
  }

  /// Picks an AI (takes effect at once). The fallback AI asks for its terms first when they were never agreed to.
  func choose(_ c: JarvisChoice) async -> String? {
    if c.key == "fallback" && !c.consent {
      afterConsent = { [weak self] in Task { _ = await self?.choose(JarvisChoice(JSONValue.object(["key": .string("fallback"), "consent": .bool(true)]))!) } }
      await askConsent()
      return nil
    }
    let mine = choiceChanged()   // a read that started before this must not put the old AI back
    do {
      let d = try await api.data(try .json(.put, Endpoint.aiChoice, ["key": c.key]))
      guard mine == choiceEpoch else { return nil }   // another choice was made meanwhile
      choiceChanged()   // nor one that started while this was on its way
      if let v = JSONValue.parse(d) { applyChoice(v) }
      if ai.sendsHere { newConversation() }
      return nil
    } catch {
      Task { await loadChoices() }   // it may have arrived although the answer did not: what the server says now
      return (error as? APIError)?.userMessage ?? String(describing: error)
    }
  }

  private func applyChoice(_ v: JSONValue) {
    choices = (v["options"]?.array ?? []).compactMap(JarvisChoice.init)
    if let a = v["ai"] {
      ai = JarvisAI(a, assistantURL: v["assistant_url"]?.string)
      if ai.mode == .fallback { quotaPct = ai.remainingPct }
      onAIChange?(ai)
    }
  }

  /// Shows the fallback AI's terms (`GET /ai-fallback`); `then` runs after agreeing, `declined` when they are closed without.
  func askConsent(then: (() -> Void)? = nil, declined: (() -> Void)? = nil) async {
    if let then { afterConsent = then }
    onDecline = declined
    guard let d = try? await api.data(.get(Endpoint.aiFallback)), let v = JSONValue.parse(d) else {
      declineConsent()
      note(tr("Jarvis 暂时不可用", "Jarvis is not available right now"), warn: true)
      return
    }
    consent = FallbackTerms(v)
  }

  /// Records the agreement (`POST /ai-fallback/consent`), then carries on with what asked for it.
  func acceptConsent() async -> String? {
    guard let terms = consent else { return nil }
    struct Body: Encodable { let version: String; let agree: Bool }
    do {
      _ = try await api.data(try .json(.post, Endpoint.aiFallbackConsent, Body(version: terms.version, agree: true), idempotent: false))
    } catch let e as APIError {
      return e.userMessage
    } catch {
      return String(describing: error)
    }
    onDecline = nil
    consent = nil
    await loadChoices(changed: true)
    let next = afterConsent
    afterConsent = nil
    next?()
    return nil
  }

  func declineConsent() {
    consent = nil
    afterConsent = nil
    let back = onDecline
    onDecline = nil
    back?()
  }

  // MARK: - voice

  /// Chinese: the recording through the server's recogniser with the user's own terms (`/transcribe?fix=1`).
  func transcribe(wav: Data) async -> String? {
    var r = APIRequest(method: .post, path: Endpoint.assistantTranscribe, query: [URLQueryItem(name: "fix", value: "1")],
                       body: wav, idempotent: false, timeout: 60)
    r.contentType = "audio/wav"
    guard let d = try? await api.data(r), let v = JSONValue.parse(d) else { return nil }
    let t = v["text"]?.string?.trimmingCharacters(in: .whitespacesAndNewlines)
    return t?.isEmpty == false ? t : nil
  }

  /// Text recognised on the phone, corrected with the user's own terms (`/voice-fix`); the phone's text when that fails.
  func voiceFix(_ text: String) async -> String {
    guard let d = try? await api.data(try .json(.post, Endpoint.assistantVoiceFix, ["text": text], idempotent: false)),
          let t = JSONValue.parse(d)?["text"]?.string, !t.isEmpty else { return text }
    return t
  }

  // MARK: - voice: the phone's words at once, the server's better version when it comes (2.0.1)

  /// How long the box waits for a correction before it keeps the phone's words for good.
  static let voiceBoxWait: TimeInterval = 4

  /// The better text for a recording, started at 完成 (nil = keep the phone's words). Chinese: the whole recording through
  /// the server's recogniser with the user's terms, which needs no final word from the phone; if that fails, the phone's
  /// own final word. English: the phone's final word (≤ 1 s), corrected with the user's terms (/voice-fix).
  func voiceCorrection(_ take: JarvisVoice.Take) -> Task<String?, Never> {
    Task { [weak self] in
      if let wav = take.wav {
        if let t = await self?.transcribe(wav: wav) { return t }
        let local = await take.final.value
        return local == take.text ? nil : local
      }
      let local = await take.final.value
      guard !local.isEmpty, let fixed = await self?.voiceFix(local) else { return nil }
      return fixed == take.text ? nil : fixed
    }
  }

  /// Voice corrections still on their way (the composer shows a small spinner meanwhile).
  @Published private(set) var correcting = 0

  /// Puts recognised words in the box now; their correction replaces them in place when it comes within `voiceBoxWait`,
  /// and only while that part of the box is still exactly as it was put there (an edit anywhere before it, or in it,
  /// keeps the user's text).
  func insertVoice(_ text: String, correction: Task<String?, Never>) {
    let prefix = text.isEmpty ? draft : (draft.isEmpty ? "" : draft + "\n")
    if !text.isEmpty { draft = prefix + text }
    correcting += 1
    Task {
      let better = await first(correction, within: Self.voiceBoxWait)
      correcting -= 1
      guard let better, !better.isEmpty, better != text else { return }
      if text.isEmpty {   // nothing was recognised on the phone: the server's words are added at the end
        draft = draft.isEmpty ? better : "\(draft)\n\(better)"
        return
      }
      draft = Self.replacing(in: draft, at: (prefix as NSString).length, old: text, new: better) ?? draft
    }
  }

  /// `old` replaced by `new` when it is still at that UTF-16 offset of `s`; nil when the user changed it.
  nonisolated static func replacing(in s: String, at offset: Int, old: String, new: String) -> String? {
    let ns = s as NSString, len = (old as NSString).length
    guard offset >= 0, offset + len <= ns.length, ns.substring(with: NSRange(location: offset, length: len)) == old else { return nil }
    return ns.replacingCharacters(in: NSRange(location: offset, length: len), with: new)
  }

  /// The task's value if it comes within `seconds` (the chat's own clock, `sleep`), else nil; the task itself is left to
  /// finish or be dropped.
  func first<T>(_ task: Task<T?, Never>, within seconds: TimeInterval) async -> T? {
    let once = Once()
    return await withCheckedContinuation { (c: CheckedContinuation<T?, Never>) in
      Task { @MainActor in
        let v = await task.value
        if !once.done { once.done = true; c.resume(returning: v) }
      }
      Task { @MainActor [sleep] in
        await sleep(seconds)
        if !once.done { once.done = true; c.resume(returning: nil) }
      }
    }
  }
}

/// Whether a race (JarvisChat.first) has been decided; touched on the main actor only.
private final class Once {
  var done = false
}
