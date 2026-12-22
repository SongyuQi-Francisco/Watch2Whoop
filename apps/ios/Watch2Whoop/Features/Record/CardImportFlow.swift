import SwiftUI
import UIKit

/// Adding posts and followed creators on the training store (flag `card_import`). Like the plan edits these are sent once
/// and never queued: a post is read by the user's AI on the server, so the phone needs the server's answer.
extension TrainingStore {
  private func importCall(_ method: APIRequest.Method, _ path: String, _ body: [String: Any]? = nil, timeout: TimeInterval = 30) async throws -> [String: Any] {
    let data = try body.map { try JSONSerialization.data(withJSONObject: $0) }
    // Sent once: a retry belongs to the user (a post sent twice would be read twice).
    return try await api.json(APIRequest(method: method, path: path, body: data, idempotent: false, timeout: timeout))
  }

  /// What the server makes of a pasted link: the platform, and the page's text where it may read that one page.
  func readLink(_ link: String) async throws -> PostLinkAnswer? {
    PostLinkAnswer.parse(try await importCall(.post, CardImportAPI.link, ["url": link]))
  }

  /// The imports still open, newest first, and how many may be open at once (nil: the server does not say).
  func openImports() async throws -> (imports: [ImportBatch], max: Int?) {
    let j = try await api.json(.get(CardImportAPI.imports))
    return (ImportBatch.list(j), (j["max_open"] as? NSNumber)?.intValue)
  }

  /// Ends an import with nothing left in it: a confirmation that names no draft. The list is sent although it is empty:
  /// without it the server would keep every draft. Nothing is saved or dropped, and an import that got a draft or a post to
  /// read meanwhile stays open: the answer says which.
  func endImport(_ id: Int) async throws -> ImportBatch {
    try Self.batch(try await importCall(.post, CardImportAPI.confirm(id), ["item_ids": [Int]()]))
  }

  /// A new import under a followed creator (`creatorId`), or under a name.
  func startImport(creatorId: Int?, creator: String, platform: String) async throws -> ImportBatch? {
    var body: [String: Any] = [:]
    if let creatorId {
      body["creator_id"] = creatorId
    } else {
      body["creator"] = creator
      if !platform.isEmpty { body["platform"] = platform }
    }
    return ImportBatch.wrapped(try await importCall(.post, CardImportAPI.imports, body))
  }

  func importBatch(_ id: Int) async throws -> ImportBatch {
    try Self.batch(try await api.json(.get(CardImportAPI.batch(id))))
  }

  /// An answer without its import is an error, not "nothing new".
  private static func batch(_ j: [String: Any]) throws -> ImportBatch {
    guard let b = ImportBatch.wrapped(j) else { throw APIError.decoding("import") }
    return b
  }

  /// Which AI would read a post now; throws when the server cannot be asked.
  func importReader() async throws -> ImportReader? {
    ImportLimits.parse(try await api.json(RecordAPI.follow)["import"])?.reader
  }

  /// One post goes to the user's AI; the answer is the item, being read.
  func sendPost(_ batch: Int, body: [String: Any]) async throws -> ImportItem? {
    let j = try await importCall(.post, CardImportAPI.items(batch), body, timeout: 120)
    return (j["item"] as? [String: Any]).flatMap(ImportItem.parse)
  }

  func importDraft(_ batch: Int, _ item: Int) async throws -> ImportDraft? {
    ImportDraft.parse(try await api.json(.get(CardImportAPI.item(batch, item))))
  }

  /// The corrected draft; the answer is the draft as the server now holds it.
  func saveDraft(_ batch: Int, _ item: Int, body: [String: Any]) async throws -> ImportDraft? {
    ImportDraft.parse(try await importCall(.put, CardImportAPI.item(batch, item), body))
  }

  /// Drops one post; the answer is the import as it is now.
  func discardPost(_ batch: Int, _ item: Int) async throws -> ImportBatch {
    try Self.batch(try await importCall(.delete, CardImportAPI.item(batch, item)))
  }

  /// Keeps one draft as a combo: the combo's id, or why the draft stays a draft; and the import as it is now (nil: it cannot
  /// be read, which does not undo the combo).
  func keepPost(_ batch: Int, _ item: Int) async throws -> (cardId: Int?, error: String?, batch: ImportBatch?) {
    let j = try await importCall(.post, CardImportAPI.confirm(batch), ["item_ids": [item]])
    let saved = ((j["saved"] as? [[String: Any]]) ?? []).first { ($0["item_id"] as? NSNumber)?.intValue == item }
    let kept = ((j["kept"] as? [[String: Any]]) ?? []).first { ($0["item_id"] as? NSNumber)?.intValue == item }
    return ((saved?["card_id"] as? NSNumber)?.intValue, kept?["error"] as? String, ImportBatch.wrapped(j))
  }

  // MARK: followed creators (nil = done, else what to show)

  /// Follows a creator (`id` nil) or changes the record.
  func saveCreator(id: Int?, body: [String: Any]) async -> String? {
    await creatorCall(id == nil ? .post : .put, id.map(CardImportAPI.creator) ?? CardImportAPI.creators, body)
  }

  /// The record goes (no more reminders); the creator's combos stay.
  func deleteCreator(_ id: Int) async -> String? {
    await creatorCall(.delete, CardImportAPI.creator(id), nil)
  }

  /// "Looked, nothing new": the reminder starts over.
  func creatorChecked(_ id: Int) async -> String? {
    await creatorCall(.post, CardImportAPI.checked(id), nil)
  }

  private func creatorCall(_ method: APIRequest.Method, _ path: String, _ body: [String: Any]?) async -> String? {
    do {
      _ = try await importCall(method, path, body)
      await reloadFollow()
      return nil
    } catch {
      return Self.message(error)
    }
  }
}

/// One import on the phone: the posts the user adds for a creator, each prepared here, read by the AI on the server,
/// corrected as a draft and kept as a combo, whose explanation clips are then cut from the saved video. The posts go one
/// after another (the server reads one at a time). Posts already handed over are still read when the sheet closes; their
/// drafts wait in the creator's open import (without the saved copy, so without clips).
@MainActor
final class CardImportFlow: ObservableObject {
  enum Stage: Equatable {
    case waiting, frames, listening, reading, draft, saving
    case saved(Int)
    case failed(String)
    case dropped

    /// Still on its way to a draft.
    var working: Bool { self == .frames || self == .listening || self == .reading }
  }

  /// The copy of the post the user saved in the platform's app.
  enum Media {
    case video(ImportedFile, seconds: Int?)
    case pictures([UIImage])

    var name: String {
      switch self {
      case .video(_, let s): return s.map { tr("视频 \(ClipClock.text($0))", "Video \(ClipClock.text($0))") } ?? tr("视频", "Video")
      case .pictures(let p): return p.count == 1 ? tr("1 张图片", "1 picture") : tr("\(p.count) 张图片", "\(p.count) pictures")
      }
    }

    var isVideo: Bool {
      if case .video = self { return true }
      return false
    }
  }

  struct Post: Identifiable {
    let id = UUID()
    /// The post's link as pasted (https), kept as the combo's source.
    var link: String?
    /// The page's text, where the server could read it.
    var pageText: String?
    var media: Media
    var stage: Stage = .waiting
    /// The server's item once the post was sent, and the import it is in.
    var itemId: Int?
    var batchId: Int?
    /// Stay on the phone: the cover, and the pictures of an image post.
    var cover: Data?
    var stills: [Data] = []
    /// Once it is kept as a combo: what to say about clips that are not on this phone (nil: they all are, or it has none).
    var clipNote: String?

    var name: String { link.map { PostLink.shown($0) } ?? media.name }
    /// The line under the name: what was picked, unless that is the name already.
    var detail: String? { link == nil ? nil : media.name }
  }

  let store: TrainingStore
  let creator: FollowCreator
  let limits: ImportLimits

  @Published private(set) var posts: [Post] = []
  @Published private(set) var batch: ImportBatch?
  /// The voice-over of a video is turned into text on this phone.
  @Published var listen = true
  /// The AI the posts go to, as the page names it (nil: the server did not say).
  @Published private(set) var reader: ImportReader?
  /// Why the waiting posts were not sent (no AI of the user's own, another one than the page named, its budget …). They
  /// keep waiting: the user decides and starts again.
  @Published private(set) var held: String?
  /// The posts are being sent, one after another.
  @Published private(set) var started = false
  /// The AI the page named when the user last tapped 开始识别: the only one a post may go to.
  private var agreed: ImportReader?
  /// The AI the page names has the name it had, and other settings: said until the user starts.
  @Published private(set) var edited = false
  /// What the server confirmed: the drafts kept ("saved") or dropped ("discarded") here, and the imports that are over. None
  /// of it is ever undone, so an answer that still says otherwise was asked for before.
  private var decided: [Int: String] = [:]
  private var ended: Set<Int> = []
  /// Drafts being kept: `keep` says what becomes of them, not an answer that comes in meanwhile.
  private var keeping: Set<Int> = []
  /// The open imports, when there are as many as the server allows and so none could be opened for the waiting posts.
  @Published private(set) var blocked: [ImportBatch] = []
  /// The user is ending one of them.
  @Published private(set) var ending = false

  private struct NoRoom: Error {
    var open: [ImportBatch]
  }

  init(store: TrainingStore, creator: FollowCreator, limits: ImportLimits) {
    self.store = store
    self.creator = creator
    self.limits = limits
    reader = limits.reader
  }

  private var waiting: Bool { posts.contains { $0.stage == .waiting } }

  var running: Bool { posts.contains { $0.stage.working } || (started && held == nil && waiting) }

  /// Posts wait for the user to start (again). Has nothing to do with `room`: a full import is still read.
  var canStart: Bool { waiting && !running }

  /// Posts can still be added (the server's limit per import): what the open import holds, and the posts here that are, or
  /// are about to be, in it. The ones of an import that is over do not count for the next.
  var room: Bool {
    let there = Set((batch?.items ?? []).map(\.id))
    let more = posts.filter { p in
      guard let id = p.itemId else { return p.stage == .waiting || p.stage.working }
      return p.batchId == batch?.id && !there.contains(id)
    }
    return there.count + more.count < limits.maxItems
  }

  /// Drafts of this creator's open import that were read earlier (their saved copy is no longer here).
  var earlier: [ImportItem] {
    let mine = Set(posts.compactMap(\.itemId))
    return (batch?.items ?? []).filter { $0.status == "draft" && !mine.contains($0.id) }
  }

  func post(item: Int) -> Post? { posts.first { $0.itemId == item } }

  private func set(_ id: UUID, _ change: (inout Post) -> Void) {
    guard let i = posts.firstIndex(where: { $0.id == id }) else { return }
    change(&posts[i])
  }

  private func mine(_ b: ImportBatch) -> Bool {
    guard !ended.contains(b.id), !b.over(max: limits.maxItems) else { return false }
    if let id = creator.record?.id { return b.creatorId == id }
    return b.creatorId == nil && b.creator == creator.name
  }

  static func message(_ error: Error) -> String {
    if error is CocoaError { return tr("这份视频或图片读不出来，换一份试试", "This video or picture cannot be read; try another copy") }
    if error is CancellationError { return tr("已停止", "Stopped") }
    return TrainingStore.message(error)
  }

  // MARK: the import on the server

  /// The creator's open import, when one is left from earlier (its drafts show again), or what became of the one shown.
  func resume() async {
    await askReader()
    await refresh()
    guard batch == nil, let open = try? await store.openImports().imports else { return }
    if batch == nil, let b = open.first(where: { self.mine($0) }) { adopt(b) }
  }

  /// Which AI is in use now (the user may have changed it in AI settings meanwhile); as before when it cannot be asked.
  func askReader() async {
    guard let now = try? await store.importReader(), now != reader else { return }
    let was = reader
    reader = now
    edited = now.edited(since: was)
    if held != nil { held = Self.ask(now, was: was) }   // the old reason may be over
  }

  /// Why posts wait although nothing was refused: no AI to send them to, or one the page has not named to the user yet.
  private static func ask(_ r: ImportReader, was: ImportReader?) -> String {
    guard r.ready else { return r.message ?? tr("先在「我 → AI 设置」里接入你自己的 AI", "Set up your own AI in Me → AI settings first") }
    if r.edited(since: was) {   // naming it alone would not say what is different
      return tr("「\(r.label)」的设置可能改过，等着的帖子还没发出去。确认还要发给它，再点一次「开始识别」。", "The settings of “\(r.label)” may have changed. The waiting posts have not been sent; to send them to it, tap Start reading again.")
    }
    return tr("现在用的 AI 是「\(r.label)」，等着的帖子还没发出去。再点一次「开始识别」就发给它。", "The AI in use now is “\(r.label)”. The waiting posts have not been sent; tap Start reading again to send them to it.")
  }

  private func ensureBatch() async throws -> ImportBatch {
    if let b = batch, !b.over(max: limits.maxItems) { return b }
    if let b = try await store.openImports().imports.first(where: { self.mine($0) }) {
      adopt(b)
      return b
    }
    do {
      guard let b = try await store.startImport(creatorId: creator.record?.id, creator: creator.name, platform: creator.platform) else {
        throw APIError.decoding("import")
      }
      batch = b
      return b
    } catch let e as APIError {
      // refused because of the limit? The list says so, not the words of the refusal
      guard case .http(422, _) = e, let open = try? await store.openImports(), let max = open.max, open.imports.count >= max else { throw e }
      throw NoRoom(open: open.imports)
    }
  }

  // MARK: no room for another import

  /// The import the user may end to make room: one with nothing left in it, the oldest first; one without any post last (it
  /// may have been opened just now on another phone).
  var idle: ImportBatch? {
    let some = blocked.reversed().filter { $0.state == "open" && $0.idle }
    return some.first { !$0.items.isEmpty } ?? some.first
  }

  /// Why the posts wait while no import can be opened, and what to do when none can be ended.
  private var noRoom: String {
    let n = blocked.count
    if idle != nil { return tr("已经有 \(n) 次导入开着，不能再开新的。等着的帖子还没发出去。", "\(n) imports are open already, so no other can be opened. The waiting posts have not been sent.") }
    var names: [String] = []
    for b in blocked where !names.contains(b.who) { names.append(b.who) }
    let who = names.joined(separator: tr("、", ", "))
    return tr("已经有 \(n) 次导入开着，里面都有草稿或正在识别的帖子：\(who)。先处理那里的草稿，或等识别完，再点一次「开始识别」。离开这一页的话，等着的帖子要重新选。", "\(n) imports are open already, each with a draft or a post being read: \(who). Deal with those drafts, or wait until reading is done, then tap Start reading again. If you leave this page, the waiting posts have to be picked again.")
  }

  /// Ends the import the page named, because the user tapped it. Nothing is sent afterwards: they start again themselves.
  func end(_ b: ImportBatch) async {
    guard !ending, blocked.contains(where: { $0.id == b.id }) else { return }
    ending = true
    defer { ending = false }
    var failed: Error?
    let now: ImportBatch
    do {
      now = try await store.endImport(b.id)
    } catch {
      failed = error   // it may be over all the same (ended before, or only the answer was lost): the server says
      guard let b = try? await store.importBatch(b.id) else {
        if waiting { held = Self.message(error) }
        return
      }
      now = b
    }
    if now.state != "open" { ended.insert(now.id) }
    guard waiting else { return }   // removed meanwhile, and the reason with them
    if ended.contains(now.id) {
      blocked = []
      let done = tr("\(b.who)的那次导入已经结束。", "The import of \(b.who) is over. ")
      if let r = reader, r != agreed {
        held = done + Self.ask(r, was: agreed)   // the AI changed meanwhile: that is still to be said
      } else {
        held = done + tr("再点一次「开始识别」，等着的帖子才会发出去。", "Tap Start reading again to send the waiting posts.")
      }
      return
    }
    blocked = blocked.map { $0.id == now.id ? now : $0 }
    if let failed, now.idle {
      held = Self.message(failed)
    } else {
      held = tr("\(b.who)的那次导入又有了草稿或正在识别的帖子，没有结束它。", "The import of \(b.who) has a draft or a post being read again, so it was not ended. ") + noRoom
    }
  }

  /// The import as the server has it now; the one shown stays when it cannot be asked.
  func refresh() async {
    guard let id = batch?.id else { return }
    _ = try? await load(id)
  }

  private func load(_ id: Int) async throws -> ImportBatch {
    let b = try await store.importBatch(id)
    adopt(b)
    return b
  }

  /// Shows an import as the server answered it. Once nothing is left to do in it, the next post opens a new one.
  private func adopt(_ answer: ImportBatch) {
    var b = answer
    for i in b.items.indices where b.items[i].status == "draft" { b.items[i].status = decided[b.items[i].id] ?? "draft" }
    if b.over(max: limits.maxItems) { ended.insert(b.id) }
    if !ended.contains(b.id) {
      batch = b
    } else if batch?.id == b.id {
      batch = nil
    }
    for p in posts where p.batchId == b.id {
      guard let id = p.itemId, let now = b.item(id) else { continue }
      switch (p.stage, Self.outcome(now.status, card: now.cardId)) {
      case (.failed, .draft): set(p.id) { $0.stage = .draft }   // read after all, once the phone had stopped waiting
      case (.draft, .dropped), (.failed, .dropped): set(p.id) { $0.stage = .dropped }
      case (.draft, .saved(let card)) where !keeping.contains(id):   // kept on another phone
        set(p.id) { $0.stage = .saving }
        Task { await self.saved(p.id, card) }
      default: break
      }
    }
  }

  /// A post that turned out to be a combo already: its cover and clips are still cut from the copy that is here.
  private func saved(_ id: UUID, _ card: Int) async {
    if let p = posts.first(where: { $0.id == id }) {
      set(id) { $0.stage = .saving }
      let note = await Self.clipNote(keepMedia(p, card: card, draft: nil))
      set(id) { $0.clipNote = note }
    }
    set(id) { $0.stage = .saved(card) }
    await store.reloadFollow()
  }

  // MARK: adding and reading posts

  func add(link: String?, pageText: String?, media: Media) {
    posts.append(Post(link: link, pageText: pageText, media: media))
  }

  /// A post that has not been sent yet leaves the list; with the last one goes the reason they were waiting for.
  func remove(_ id: UUID) {
    posts.removeAll { $0.id == id && $0.stage == .waiting }
    if !waiting {
      held = nil
      blocked = []
    }
  }

  /// Reads the waiting posts, one after another, with the AI the page names at this moment.
  func run() {
    agreed = reader
    edited = false
    guard !started, !ending else { return }
    held = nil
    blocked = []
    started = true
    Task { [weak self] in
      await self?.work()
      self?.started = false
    }
  }

  private func work() async {
    while held == nil, let next = posts.first(where: { $0.stage == .waiting }) { await read(next) }
  }

  /// A post goes only to the AI the user was shown when they started; any other one is named first and they start again.
  /// (nil on both sides: a server that does not say which AI it is.)
  private func mayGo(_ id: UUID) -> Bool {
    if let r = reader, !r.ready || r != agreed {
      hold(id, Self.ask(r, was: agreed))
      return false
    }
    return true
  }

  /// The post waits on, with the reason: nothing of it was sent.
  private func hold(_ id: UUID, _ why: String) {
    held = why
    set(id) { $0.stage = .waiting }
  }

  /// Where a post stands when the server's item is in `status`: only a post that was not recognised has failed.
  nonisolated static func outcome(_ status: String, card: Int?) -> Stage {
    switch status {
    case "draft": return .draft
    case "reading": return .reading
    case "discarded": return .dropped
    case "saved": return card.map { .saved($0) } ?? .failed("")
    default: return .failed("")
    }
  }

  private func read(_ p: Post) async {
    if reader?.ready == false { await askReader() }
    guard posts.contains(where: { $0.id == p.id }) else { return }   // removed while the server was asked
    guard mayGo(p.id) else { return }
    set(p.id) { $0.stage = .frames }
    do {
      let b = try await ensureBatch()
      let prepared: CardImportMedia.Prepared
      var transcript: String?
      switch p.media {
      case .video(let file, _):
        prepared = try await CardImportMedia.video(file.url, limits: limits)
        if listen {
          set(p.id) { $0.stage = .listening }
          transcript = await CardImportMedia.transcript(file.url, lang: Lang.isZh ? "zh" : "en", limit: limits.maxTranscript)
        }
      case .pictures(let pictures):
        guard let made = CardImportMedia.pictures(pictures, limits: limits) else { throw CocoaError(.fileReadCorruptFile) }
        prepared = made
      }
      let cover = prepared.cover
      let stills = prepared.stills
      set(p.id) {
        $0.cover = cover
        $0.stills = stills
        $0.stage = .reading
      }
      var body: [String: Any] = ["source_kind": prepared.kind, "images": prepared.images.map { ["media_type": $0.media_type, "data": $0.data] }]
      if let link = p.link { body["source_url"] = link }
      if let d = prepared.durationSec { body["duration_sec"] = d }
      if let transcript { body["transcript"] = transcript }
      if let text = p.pageText { body["page_text"] = text }
      guard mayGo(p.id) else { return }   // changed while the frames were made
      let to = agreed
      if let key = to?.key { body["ai"] = key }
      let item: ImportItem
      do {
        guard let sent = try await store.sendPost(b.id, body: body) else { throw APIError.decoding("item") }
        item = sent
      } catch let e as APIError {
        // refused for the AI's sake (the server keeps nothing of the post then): ask the user, not the next AI
        await askReader()
        if to != nil, let now = reader, now != to {
          hold(p.id, now.ready ? e.userMessage : now.message ?? e.userMessage)
          return
        }
        // refused because the import was ended on another phone: the post was not taken, and is not lost
        guard case .http(422, _) = e, (try? await load(b.id)) != nil, ended.contains(b.id) else { throw e }
        hold(p.id, tr("这次导入已经在别处结束，等着的帖子还没发出去。再点一次「开始识别」，就开一次新的。", "This import was ended elsewhere. The waiting posts have not been sent; tap Start reading again to open a new one."))
        return
      }
      set(p.id) {
        $0.itemId = item.id
        $0.batchId = b.id
      }
      // the AI reads on the server; a few minutes at most
      var status = item.status
      var why: String?
      var card: Int?
      var tries = 0
      while status == "reading", tries < 150 {
        try await Task.sleep(nanoseconds: 2_000_000_000)
        tries += 1
        let now: ImportBatch
        do {
          now = try await load(b.id)
        } catch let e as APIError where e.isRetryable {
          continue   // the AI goes on without the phone
        }
        if let it = now.item(item.id) {
          status = it.status
          why = it.error
          card = it.cardId
        }
      }
      switch CardImportFlow.outcome(status, card: card) {
      case .draft: set(p.id) { $0.stage = .draft }
      case .saved(let card):   // kept already: on another phone, or by the AI of a server that still let it save
        await saved(p.id, card)
      case .dropped: set(p.id) { $0.stage = .dropped }
      case .reading: set(p.id) { $0.stage = .failed(tr("识别还没完成，过一会儿回到这里再看", "Still being read; look again here in a while")) }
      default:
        let text = why ?? tr("没认出来", "Could not be read")
        set(p.id) { $0.stage = .failed(text) }
      }
    } catch let e as NoRoom {
      blocked = e.open
      hold(p.id, noRoom)
    } catch {
      let text = Self.message(error)
      set(p.id) { $0.stage = .failed(text) }
    }
  }

  // MARK: drafts

  /// What became of a draft. The combo is the server's and its clips are this phone's: one can be there without the other.
  enum Kept: Equatable {
    /// Still a draft, and why.
    case no(String)
    /// A combo now; `note` = what to say about clips that are not on this phone (nil: they all are, or it has none).
    case combo(note: String?)
  }

  /// nil: every clip is here. `missing` nil = the combo's marks could not be read, so nothing was cut.
  nonisolated static func clipNote(_ missing: Int?) -> String? {
    guard missing != 0 else { return nil }
    let how = tr("在动作讲解里重选原视频可以补上", "Pick the original video again in an exercise's explanation")
    guard let n = missing else { return tr("讲解片段还没存到手机上。", "Its clips are not on this phone. ") + how }
    return (n == 1 ? tr("还差 1 个讲解片段。", "1 clip is missing. ") : tr("还差 \(n) 个讲解片段。", "\(n) clips are missing. ")) + how
  }

  /// Keeps a draft as a combo; then the cover and the explanation clips are cut from the saved copy and stay here. A draft
  /// that was read earlier has no copy any more: its combo is kept, and the clips it misses are told.
  func keep(_ item: Int, draft: ImportDraft?) async -> Kept {
    guard let b = batch else { return .no(tr("这次导入已经结束了", "This import is over")) }
    keeping.insert(item)
    defer { keeping.remove(item) }
    let card: Int
    do {
      let answer = try await store.keepPost(b.id, item)
      if answer.cardId != nil { decided[item] = "saved" }
      adopt(answer.batch ?? batch ?? b)
      guard let made = answer.cardId else { return .no(answer.error ?? tr("没能存成组合", "Could not be kept as a combo")) }
      card = made
    } catch {
      // the combo may be there and only the answer lost: the server says which
      guard let now = (try? await load(b.id))?.item(item), now.status == "saved", let made = now.cardId else { return .no(Self.message(error)) }
      card = made
    }
    let note: String?
    if let p = post(item: item) {
      set(p.id) { $0.stage = .saving }
      note = Self.clipNote(await keepMedia(p, card: card, draft: draft))
      set(p.id) {
        $0.clipNote = note
        $0.stage = .saved(card)
      }
    } else {
      note = Self.clipNote(await missing(draft?.clipMarks ?? [], card: card))
      if let s = draft?.item.durationSec, note != nil { store.clips?.keep(sourceLength: s, card: card) }
    }
    await store.reloadFollow()
    return .combo(note: note)
  }

  private func missing(_ marks: [ClipMark], card: Int) async -> Int {
    guard let clips = store.clips else { return marks.count }
    return await clips.missing(marks, card: card).count
  }

  /// Keeps the cover, the stills and the clips of a combo on this phone. Returns how many clips are missing afterwards; nil
  /// when the marks could not be read.
  private func keepMedia(_ p: Post, card: Int, draft: ImportDraft?) async -> Int? {
    let clips = store.clips
    if let cover = p.cover { try? clips?.save(still: cover, card: card, slug: TrainingClipStore.cover) }
    switch p.media {
    case .video(let file, let seconds):
      // the marks as the server holds them (it dropped the ones that did not fit the video): the draft is its own answer
      let marks: [ClipMark]
      if let draft {
        marks = draft.clipMarks
      } else {
        guard let saved = try? await store.trainingCard(card) else { return nil }
        marks = saved.clipMarks
      }
      guard let clips else { return marks.count }
      if let s = seconds, !marks.isEmpty { clips.keep(sourceLength: s, card: card) }
      return await clips.fill(marks, card: card, from: file.url).count
    case .pictures:
      guard let clips else { return 0 }
      for r in draft?.rows ?? [] where r.known {
        guard let m = r.mediaIndex, p.stills.indices.contains(m), !p.stills[m].isEmpty else { continue }
        try? clips.save(still: p.stills[m], card: card, slug: r.exercise)
      }
      return 0
    }
  }

  /// A draft (or a post that failed) the user does not want (nil = done, else what to show).
  func drop(_ item: Int) async -> String? {
    guard let b = batch else { return nil }
    do {
      let now = try await store.discardPost(b.id, item)
      decided[item] = "discarded"
      if let p = post(item: item) { set(p.id) { $0.stage = .dropped } }
      adopt(now)
      return nil
    } catch {
      if (try? await load(b.id))?.item(item)?.status == "discarded" { return nil }   // done, only the answer was lost
      return Self.message(error)
    }
  }
}
