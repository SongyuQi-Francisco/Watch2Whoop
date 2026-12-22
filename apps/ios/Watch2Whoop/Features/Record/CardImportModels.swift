import Foundation

// Adding a creator's post (docs/training-cards.md sections 10 and 11, rollout flag `card_import`): the user pastes the
// post's link and picks the copy they saved in the platform's app (a video, or the pictures of an image post). The phone
// prepares that copy (timestamped frame sheets, the voice-over as text; the video itself is never uploaded), the user's
// AI reads it into a draft, the user corrects the draft and keeps it as a combo; the explanation clips are then cut from
// the saved video and stay on this phone. The followed creators carry a reminder to look for new posts.

enum CardImportAPI {
  private static let base = "/v1/users/me/training"
  static let creators = base + "/creators"
  static func creator(_ id: Int) -> String { "\(creators)/\(id)" }
  static func checked(_ id: Int) -> String { "\(creators)/\(id)/checked" }
  static let imports = base + "/card-imports"
  static let link = imports + "/link"
  static func batch(_ id: Int) -> String { "\(imports)/\(id)" }
  static func items(_ id: Int) -> String { "\(imports)/\(id)/items" }
  static func item(_ id: Int, _ item: Int) -> String { "\(imports)/\(id)/items/\(item)" }
  static func confirm(_ id: Int) -> String { "\(imports)/\(id)/confirm" }
}

/// The followed-creator record of a creator on the follow-along page (`follow`): the profile link the user pasted, the
/// reminder interval and whether it is time to look for new posts.
struct FollowRecord: Equatable {
  var id: Int
  /// Opened on the phone only (https, as the server stores it).
  var profileURL: URL?
  /// Days between reminders; 0 = never.
  var remindDays: Int
  var due: Bool
  var daysSinceCheck: Int?

  /// "Last look: 8 days ago"; nil when the server gave no count.
  var lastLook: String? {
    guard let d = daysSinceCheck else { return nil }
    if d <= 0 { return tr("今天看过", "Looked today") }
    return tr("上次看是 \(d) 天前", "Last look: \(d) days ago")
  }

  /// The line shown when it is time to look for new posts.
  var dueNote: String {
    guard let d = daysSinceCheck, d > 0 else { return tr("可以去主页看看有没有新帖子。", "Time to look for new posts.") }
    return tr("上次看是 \(d) 天前，可以去主页看看有没有新帖子。", "Last look: \(d) days ago. Time to look for new posts.")
  }

  static func parse(_ v: Any?) -> FollowRecord? {
    guard let f = v as? [String: Any], let id = (f["id"] as? NSNumber)?.intValue else { return nil }
    let url = (f["profile_url"] as? String).flatMap { URL(string: $0) }.flatMap { $0.scheme == "https" ? $0 : nil }
    return FollowRecord(id: id, profileURL: url, remindDays: (f["remind_days"] as? NSNumber)?.intValue ?? 0,
                        due: (f["due"] as? Bool) ?? false, daysSinceCheck: (f["days_since_check"] as? NSNumber)?.intValue)
  }
}

/// A platform a creator posts on (`platforms[]` of the follow-along page).
struct PlatformOption: Equatable, Identifiable {
  var key: String
  var name: String
  var id: String { key }

  static func list(_ v: Any?) -> [PlatformOption] {
    ((v as? [[String: Any]]) ?? []).compactMap { p in
      guard let key = p["key"] as? String, !key.isEmpty else { return nil }
      return PlatformOption(key: key, name: p["name"] as? String ?? key)
    }
  }
}

/// The AI a post is sent to (`import.ai` of the follow-along page): one the user set up themselves, never the built-in one.
struct ImportReader: Equatable {
  /// A post can be read now; otherwise `message` says what is missing.
  var ready: Bool
  /// Goes back with a post: the server asks again when another AI is in use by then.
  var key: String?
  var name: String
  var model: String? = nil
  /// nil = depends on the model (an OpenAI-compatible endpoint).
  var sees: Bool?
  var message: String?

  static func parse(_ v: Any?) -> ImportReader? {
    guard let j = v as? [String: Any], let ready = j["ready"] as? Bool else { return nil }
    return ImportReader(ready: ready, key: j["key"] as? String, name: j["name"] as? String ?? tr("你的 AI", "your AI"),
                        model: (j["model"] as? String).flatMap { $0.isEmpty ? nil : $0 }, sees: j["sees"] as? Bool, message: j["message"] as? String)
  }

  /// "Example AI · m-1".
  var label: String { model.map { $0 == name ? name : "\(name) · \($0)" } ?? name }

  /// The same AI by its name, with settings saved since `was` (another model, address, account …): the server's key changed.
  func edited(since was: ImportReader?) -> Bool {
    guard let was, was.ready, ready else { return false }
    return was.name == name && was.key != key
  }

  /// What leaves the phone, to whom and on whose bill, before anything is sent. A server that does not say yet which AI: nil.
  static func note(_ r: ImportReader?) -> String {
    guard let r, r.ready else {
      return tr("识别时，截图和转出的文字会发给你在「我 → AI 设置」里用的 AI。", "To be read, the frames and the text go to the AI you use in Me → AI settings.")
    }
    let base = tr("识别时，截图和转出的文字会发给你自己的 AI「\(r.label)」，费用算在你自己的账户里。", "To be read, the frames and the text go to your own AI, “\(r.label)”, on your own account's bill.")
    return r.sees == nil ? base + tr("它能不能看图要看你选的模型。", " Whether it can read pictures depends on its model.") : base
  }
}

/// The numbers a post is prepared by (`import` of the follow-along page; present only with `card_import` on). The
/// defaults are the server's values of 2026-12 and only stand in for a field an older server does not send.
struct ImportLimits: Equatable {
  var maxItems = 20
  /// Pictures per post (frame sheets of a video, or the pictures of an image post).
  var maxImages = 8
  /// Seconds between two frames of a video (stretched for a long one, so the sheets still fit).
  var frameSeconds = 2
  /// Frames on one sheet.
  var sheetTiles = 12
  var remindDefaultDays = 7
  var remindMaxDays = 90
  var maxTranscript = 6000
  /// The longest explanation clip, seconds.
  var maxClipSec = 300
  var maxLabel = 120
  /// The hosts a platform's post links use.
  var platformHosts: [String: [String]] = [:]
  /// Which AI would read a post; nil from a server that does not say.
  var reader: ImportReader?

  /// The platform a link belongs to, by its host; nil for a host no platform lists.
  func platform(of link: String) -> String? {
    guard let host = URL(string: link)?.host?.lowercased() else { return nil }
    for (key, hosts) in platformHosts.sorted(by: { $0.key < $1.key }) {
      if hosts.contains(where: { host == $0 || host.hasSuffix("." + $0) }) { return key }
    }
    return nil
  }

  static func parse(_ v: Any?) -> ImportLimits? {
    guard let j = v as? [String: Any] else { return nil }
    var out = ImportLimits()
    func int(_ key: String, _ fallback: Int) -> Int {
      guard let n = (j[key] as? NSNumber)?.intValue, n > 0 else { return fallback }
      return n
    }
    out.maxItems = int("max_items", out.maxItems)
    out.maxImages = int("max_images", out.maxImages)
    out.frameSeconds = int("frame_seconds", out.frameSeconds)
    out.sheetTiles = int("sheet_tiles", out.sheetTiles)
    out.remindDefaultDays = int("remind_default_days", out.remindDefaultDays)
    out.remindMaxDays = int("remind_max_days", out.remindMaxDays)
    out.maxTranscript = int("max_transcript", out.maxTranscript)
    out.maxClipSec = int("max_clip_sec", out.maxClipSec)
    out.maxLabel = int("max_label", out.maxLabel)
    out.platformHosts = (j["platform_hosts"] as? [String: [String]]) ?? [:]
    out.reader = ImportReader.parse(j["ai"])
    return out
  }
}

/// A post's link as the user pasted it. A share text of the platforms carries words around the link, so the link is
/// taken out of it; only https is kept (the server stores nothing else).
enum PostLink {
  static let maxLength = 500
  private static let scheme = "https://"

  static func url(in text: String) -> String? {
    guard let start = text.range(of: scheme, options: .caseInsensitive) else { return nil }
    var rest = ""
    for ch in text[start.upperBound...] {
      if !ch.isASCII || ch.isWhitespace || "\"<>".contains(ch) { break }
      rest.append(ch)
    }
    while let last = rest.last, ".,;:!?)]}'".contains(last) { rest.removeLast() }
    let link = scheme + rest
    guard !rest.isEmpty, link.count <= maxLength, let host = URL(string: link)?.host, host.contains(".") else { return nil }
    return link
  }

  /// The link without its scheme, cut for one line.
  static func shown(_ link: String, limit: Int = 38) -> String {
    let bare = link.hasPrefix(scheme) ? String(link.dropFirst(scheme.count)) : link
    return bare.count > limit ? String(bare.prefix(limit)) + "\u{2026}" : bare
  }
}

/// What the server made of a pasted link (`POST /training/card-imports/link`): always the platform; the page's title and
/// text only where the product's web rule lets the server read that one page.
struct PostLinkAnswer: Equatable {
  var url: String
  var platform: String?
  var platformName: String?
  /// ok, not_read, blocked, failed, off.
  var read: String
  var title: String?
  var text: String?

  /// The page's text to send along with the post; nil when nothing was read.
  var pageText: String? { read == "ok" ? text.flatMap { $0.isEmpty ? nil : $0 } : nil }

  /// The line under the link.
  var note: String {
    let name = platformName ?? tr("这个网站", "this site")
    if read == "ok" { return tr("已读到帖子页面上的文字，会和你保存的那份一起识别。", "The post page's text was read; it goes with the copy you saved.") }
    return tr("\(name)的帖子页面读不到（要登录或不让读），链接只用来注明出处。内容从你保存到手机的那份视频或图片里识别。", "The post page of \(name) cannot be read (it needs a login or does not allow it), so the link only credits the source. The content is read from the video or pictures you saved on this phone.")
  }

  static func parse(_ j: [String: Any]?) -> PostLinkAnswer? {
    guard let j, let url = j["url"] as? String else { return nil }
    return PostLinkAnswer(url: url, platform: j["platform"] as? String, platformName: j["platform_name"] as? String,
                          read: j["read"] as? String ?? "failed", title: j["title"] as? String, text: j["text"] as? String)
  }
}

/// Seconds of a video as the screens show them: "0:19", "1:02:05", "0:19–0:31".
enum ClipClock {
  static func text(_ seconds: Int) -> String {
    let s = max(0, seconds)
    let two = { (n: Int) in n < 10 ? "0\(n)" : "\(n)" }
    return s >= 3600 ? "\(s / 3600):\(two(s % 3600 / 60)):\(two(s % 60))" : "\(s / 60):\(two(s % 60))"
  }

  static func range(_ start: Int, _ end: Int) -> String { text(start) + "\u{2013}" + text(end) }

  /// "1:05" or "65" typed by the user, as seconds; nil for anything else.
  static func seconds(_ typed: String) -> Int? {
    let parts = typed.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: "\u{FF1A}", with: ":").split(separator: ":", omittingEmptySubsequences: false)
    guard (1...3).contains(parts.count) else { return nil }
    var total = 0
    for p in parts {
      guard let n = Int(p), n >= 0, total <= 100_000 else { return nil }
      total = total * 60 + n
    }
    return total
  }
}

/// One post of an import (`items[]` of a batch): being read, a draft, kept as a combo, failed or discarded.
struct ImportItem: Equatable, Identifiable {
  var id: Int
  var position: Int
  var sourceKind: String
  var label: String
  /// reading, draft, failed, saved, discarded.
  var status: String
  var error: String?
  var cardId: Int?
  var title: String?
  var sourceURL: String?
  var durationSec: Int?
  var warmupCount = 0
  var mainCount = 0
  var bannedCount = 0
  var unresolvedCount = 0
  /// A combo that was already made from the same link.
  var sameLinkCardId: Int?
  /// A combo of the same name (keeping the draft needs another title).
  var sameNameCardId: Int?

  static func parse(_ x: [String: Any]) -> ImportItem? {
    guard let id = (x["id"] as? NSNumber)?.intValue else { return nil }
    func int(_ key: String) -> Int? { (x[key] as? NSNumber)?.intValue }
    func text(_ key: String) -> String? { (x[key] as? String).flatMap { $0.isEmpty ? nil : $0 } }
    return ImportItem(id: id, position: int("position") ?? 0, sourceKind: x["source_kind"] as? String ?? "", label: x["label"] as? String ?? "",
                      status: x["status"] as? String ?? "", error: text("error"), cardId: int("card_id"), title: text("title"),
                      sourceURL: text("source_url"), durationSec: int("duration_sec"), warmupCount: int("warmup_count") ?? 0,
                      mainCount: int("main_count") ?? 0, bannedCount: int("banned_count") ?? 0, unresolvedCount: int("unresolved_count") ?? 0,
                      sameLinkCardId: int("same_link_card_id"), sameNameCardId: int("same_name_card_id"))
  }
}

/// An import (`GET /training/card-imports/{id}`): the posts added for one creator until their drafts are kept or discarded.
struct ImportBatch: Equatable, Identifiable {
  var id: Int
  var creator: String
  var creatorId: Int?
  var platformName: String
  /// open or closed.
  var state: String
  var items: [ImportItem]
  var canConfirm: Bool

  func item(_ id: Int) -> ImportItem? { items.first { $0.id == id } }

  /// No draft to decide on and no post being read.
  var idle: Bool { !items.contains { $0.status == "draft" || $0.status == "reading" } }

  /// Nothing can be done with it any more: closed, or idle with as many posts as an import takes (`max`; the server counts
  /// the kept, dropped and unread ones too).
  func over(max: Int) -> Bool { state != "open" || (items.count >= max && idle) }

  /// Whose posts it takes, as the page names it.
  var who: String { creator.isEmpty ? tr("没写名字的博主", "a creator without a name") : tr("「\(creator)」", "“\(creator)”") }

  static func parse(_ j: [String: Any]?) -> ImportBatch? {
    guard let j, let id = (j["id"] as? NSNumber)?.intValue else { return nil }
    return ImportBatch(id: id, creator: j["creator"] as? String ?? "", creatorId: (j["creator_id"] as? NSNumber)?.intValue,
                       platformName: j["platform_name"] as? String ?? "", state: j["state"] as? String ?? "",
                       items: ((j["items"] as? [[String: Any]]) ?? []).compactMap(ImportItem.parse), canConfirm: (j["can_confirm"] as? Bool) ?? false)
  }

  /// `{"import": batch}`: every answer about one import (new, asked for, a draft kept or dropped).
  static func wrapped(_ j: [String: Any]?) -> ImportBatch? { parse(j?["import"] as? [String: Any]) }

  /// The open imports of a list (`GET /training/card-imports`).
  static func list(_ j: [String: Any]?) -> [ImportBatch] { ((j?["imports"] as? [[String: Any]]) ?? []).compactMap { parse($0) } }
}

/// The draft of one post, resolved against the library now (`GET /training/card-imports/{id}/items/{item}`): what the AI
/// read, for the user to correct before it becomes a combo.
struct ImportDraft: Equatable {
  struct Row: Equatable, Identifiable {
    /// Its place in the draft as it was read (stable while the page shows this draft).
    var key: Int
    /// warmup or main.
    var phase: String
    /// What goes back to the server: the library's slug, or the name as read when the library does not know it.
    var exercise: String
    var name: String
    var setsText: String
    var status: String
    /// The library knows the exercise.
    var known: Bool
    /// The superset it is part of ("A + B" as read).
    var group: String?
    var sets: Int?
    var repLow: Int?
    var repHigh: Int?
    var restSec: Int?
    var durationSec: Int?
    var note: String?
    /// Where the creator explains it in the saved video, seconds.
    var clipStart: Int?
    var clipEnd: Int?
    /// Or the picture of an image post that shows it.
    var mediaIndex: Int?
    var id: Int { key }

    /// "0:19–0:31"; nil without a mark.
    var clip: String? {
      guard let a = clipStart, let b = clipEnd, b > a else { return nil }
      return ClipClock.range(a, b)
    }

    func body() -> [String: Any] {
      var out: [String: Any] = ["exercise": exercise]
      if let sets { out["sets"] = sets }
      if let repLow { out["rep_low"] = repLow }
      if let repHigh { out["rep_high"] = repHigh }
      if let restSec { out["rest_sec"] = restSec }
      if let durationSec { out["duration_sec"] = durationSec }
      if let note, !note.isEmpty { out["note"] = note }
      if let a = clipStart, let b = clipEnd, b > a {
        out["clip_start_sec"] = a
        out["clip_end_sec"] = b
      }
      if let mediaIndex { out["media_index"] = mediaIndex }
      return out
    }
  }

  var item: ImportItem
  var title: String
  var focus: String?
  var notes: String?
  var rows: [Row]
  var banned: [TrainingCardDetail.Banned]
  var unresolved: [String]

  var warmup: [Row] { rows.filter { $0.phase == "warmup" } }
  var main: [Row] { rows.filter { $0.phase == "main" } }

  /// A draft can be kept with at least one training exercise and a title.
  var keepable: Bool { !main.isEmpty && !title.trimmingCharacters(in: .whitespaces).isEmpty }

  /// The rows of a phase as the server takes them: the parts of a superset go back as one "A + B" item with one
  /// prescription and one clip. `replacing` keeps those the same on every part, so none of them is lost here.
  static func items(_ rows: [Row]) -> [[String: Any]] {
    var out: [[String: Any]] = []
    var last: String?
    for r in rows {
      if let g = r.group, g == last, var joined = out.popLast() {
        joined["exercise"] = "\(joined["exercise"] as? String ?? "") + \(r.exercise)"
        out.append(joined)
      } else {
        out.append(r.body())
      }
      last = r.group
    }
    return out
  }

  /// The corrected draft (`PUT …/items/{item}`); the attribution stays the import's.
  func body() -> [String: Any] {
    var out: [String: Any] = ["title": title.trimmingCharacters(in: .whitespaces), "warmup": Self.items(warmup), "main": Self.items(main)]
    if let focus, !focus.isEmpty { out["focus"] = focus }
    if let notes, !notes.isEmpty { out["notes"] = notes }
    return out
  }

  /// The superset tag of a row, whatever JSON type the server used for it.
  private static func group(_ v: Any?) -> String? {
    if let s = v as? String { return s.isEmpty ? nil : s }
    if let n = v as? NSNumber { return n.stringValue }
    return nil
  }

  static func parse(_ j: [String: Any]?) -> ImportDraft? {
    guard let x = j?["item"] as? [String: Any], let item = ImportItem.parse(x), let c = x["card"] as? [String: Any] else { return nil }
    var rows: [Row] = []
    for phase in ["warmup", "main"] {
      for r in (c[phase] as? [[String: Any]]) ?? [] {
        func int(_ key: String) -> Int? { (r[key] as? NSNumber)?.intValue }
        let known = (r["unresolved"] as? Bool) != true
        let name = r["name"] as? String ?? ""
        let slug = (r["exercise"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        let exercise = known ? (slug ?? name) : (name.isEmpty ? (slug ?? "") : name)
        guard !exercise.isEmpty else { continue }
        rows.append(Row(key: rows.count, phase: phase, exercise: exercise, name: name.isEmpty ? exercise : name,
                        setsText: r["sets_text"] as? String ?? "", status: r["status"] as? String ?? "active", known: known,
                        group: Self.group(r["group"]), sets: int("sets"), repLow: int("rep_low"), repHigh: int("rep_high"),
                        restSec: int("rest_sec"), durationSec: int("duration_sec"), note: (r["note"] as? String).flatMap { $0.isEmpty ? nil : $0 },
                        clipStart: int("clip_start_sec"), clipEnd: int("clip_end_sec"), mediaIndex: int("media_index")))
      }
    }
    let banned = ((x["banned"] as? [[String: Any]]) ?? []).compactMap { b -> TrainingCardDetail.Banned? in
      guard let name = b["name"] as? String else { return nil }
      return TrainingCardDetail.Banned(name: name, alternative: ((b["alternatives"] as? [[String: Any]]) ?? []).first?["name"] as? String)
    }
    return ImportDraft(item: item, title: c["title"] as? String ?? item.title ?? "", focus: (c["focus"] as? String).flatMap { $0.isEmpty ? nil : $0 },
                       notes: (c["notes"] as? String).flatMap { $0.isEmpty ? nil : $0 }, rows: rows, banned: banned,
                       unresolved: ((x["unresolved"] as? [[String: Any]]) ?? []).compactMap { $0["name"] as? String })
  }
}

/// A creator to follow, as the form holds it (`POST` / `PUT /training/creators`).
struct CreatorForm: Equatable {
  var name = ""
  var platform = ""
  var profile = ""
  var remindDays = 7

  /// The choices of the reminder, in days (0 = never), within the server's limit; the creator's own interval is one of them.
  static func intervals(_ limits: ImportLimits, current: Int) -> [Int] {
    Array(Set([0, limits.remindDefaultDays, 7, 14, 30, current])).filter { $0 >= 0 && $0 <= limits.remindMaxDays }.sorted()
  }

  static func intervalName(_ days: Int) -> String {
    days == 0 ? tr("不提醒", "Never") : tr("每 \(days) 天", "Every \(days) days")
  }

  func request() -> (body: [String: Any]?, error: String?) {
    let n = name.trimmingCharacters(in: .whitespaces)
    if n.isEmpty { return (nil, tr("先填博主的名字", "Enter the creator's name first")) }
    var body: [String: Any] = ["name": n, "remind_days": remindDays]
    if !platform.isEmpty { body["platform"] = platform }
    let p = profile.trimmingCharacters(in: .whitespaces)
    if !p.isEmpty {
      guard let link = PostLink.url(in: p) else { return (nil, tr("主页链接要以 https:// 开头", "The profile link has to start with https://")) }
      body["profile_url"] = link
    }
    return (body, nil)
  }
}

/// One exercise of a draft as the user corrects it: sets, reps, rest, and where the creator explains it in the video.
struct ImportRowForm: Equatable {
  var sets: String
  var repLow: String
  var repHigh: String
  var rest: String
  /// "m:ss" in the saved video; both empty = no clip.
  var clipStart: String
  var clipEnd: String

  init(row: ImportDraft.Row) {
    func text(_ n: Int?) -> String { n.map { "\($0)" } ?? "" }
    sets = text(row.sets)
    repLow = text(row.repLow)
    repHigh = text(row.repHigh)
    rest = text(row.restSec)
    clipStart = row.clipStart.map { ClipClock.text($0) } ?? ""
    clipEnd = row.clipEnd.map { ClipClock.text($0) } ?? ""
  }

  /// A typed whole number: empty = not set; nil in `bad` = fine.
  private static func number(_ typed: String, _ range: ClosedRange<Int>) -> (value: Int?, bad: Bool) {
    let t = typed.trimmingCharacters(in: .whitespaces)
    if t.isEmpty { return (nil, false) }
    guard let n = Int(t), range.contains(n) else { return (nil, true) }
    return (n, false)
  }

  /// The row with what was typed, or why it cannot be (the limits are the server's: sets 1–20, reps 1–100, rest up to
  /// 600 s, a clip inside the video and no longer than `maxClip`).
  func apply(to row: ImportDraft.Row, maxClip: Int, duration: Int?) -> (row: ImportDraft.Row?, error: String?) {
    var r = row
    let s = Self.number(sets, 1...20)
    let lo = Self.number(repLow, 1...100)
    let hi = Self.number(repHigh, 1...100)
    let pause = Self.number(rest, 0...600)
    if s.bad { return (nil, tr("组数填 1 到 20", "Sets: 1 to 20")) }
    if lo.bad || hi.bad { return (nil, tr("次数填 1 到 100", "Reps: 1 to 100")) }
    if let a = lo.value, let b = hi.value, b < a { return (nil, tr("最多次数不能比最少次数小", "The top of the rep range is below its bottom")) }
    if pause.bad { return (nil, tr("组间休息填 0 到 600 秒", "Rest: 0 to 600 s")) }
    r.sets = s.value
    r.repLow = lo.value
    r.repHigh = hi.value
    r.restSec = pause.value
    let a = clipStart.trimmingCharacters(in: .whitespaces)
    let b = clipEnd.trimmingCharacters(in: .whitespaces)
    if a.isEmpty && b.isEmpty {
      r.clipStart = nil
      r.clipEnd = nil
      return (r, nil)
    }
    guard let x = ClipClock.seconds(a), let y = ClipClock.seconds(b) else { return (nil, tr("片段的起止时间写成 分:秒，比如 0:19", "Write the clip's start and end as m:ss, like 0:19")) }
    if y <= x { return (nil, tr("片段的结束要晚于开始", "The clip has to end after it starts")) }
    if y - x > maxClip { return (nil, tr("一个片段最长 \(ClipClock.text(maxClip))", "A clip is at most \(ClipClock.text(maxClip)) long")) }
    if let total = duration, y > total { return (nil, tr("片段超出了视频的长度（\(ClipClock.text(total))）", "The clip runs past the end of the video (\(ClipClock.text(total)))")) }
    r.clipStart = x
    r.clipEnd = y
    return (r, nil)
  }
}

extension ImportDraft.Row {
  /// This exercise with the sets, reps, rest and clip of another: those belong to a superset as a whole.
  func sharing(_ r: Self) -> Self {
    var out = self
    out.sets = r.sets
    out.repLow = r.repLow
    out.repHigh = r.repHigh
    out.restSec = r.restSec
    out.clipStart = r.clipStart
    out.clipEnd = r.clipEnd
    return out
  }

  /// What the server answered holds everything that was filled in here (it fills in what was left empty by itself).
  func kept(in r: Self) -> Bool {
    func same(_ mine: Int?, _ theirs: Int?) -> Bool { mine == nil || mine == theirs }
    return same(sets, r.sets) && same(repLow, r.repLow) && same(repHigh, r.repHigh) && same(restSec, r.restSec)
      && clipStart == r.clipStart && clipEnd == r.clipEnd
  }
}

extension ImportDraft {
  /// The exercises done together with this one, itself included (a superset); just the one otherwise.
  func together(_ row: Row) -> [Row] {
    guard let g = row.group else { return [row] }
    let all = rows.filter { $0.phase == row.phase && $0.group == g }
    return all.isEmpty ? [row] : all
  }

  /// Is what was set on this exercise (and its superset) in the draft the server answered with?
  func kept(_ key: Int, in saved: ImportDraft) -> Bool {
    guard let row = rows.first(where: { $0.key == key }), rows.count == saved.rows.count else { return false }
    return together(row).allSatisfy { r in
      guard let i = rows.firstIndex(where: { $0.key == r.key }) else { return false }
      return r.kept(in: saved.rows[i])
    }
  }

  /// The draft with one row replaced (by its key), or without it (`row` nil); nil when that would leave no training
  /// exercise. In a superset the change is the whole set's, whichever of its exercises it was made on.
  func replacing(_ key: Int, with row: Row?) -> ImportDraft? {
    var out = self
    if let row {
      guard let i = out.rows.firstIndex(where: { $0.key == key }) else { return nil }
      let set = Set(together(out.rows[i]).map(\.key))
      out.rows = out.rows.map { $0.key == key ? row : set.contains($0.key) ? $0.sharing(row) : $0 }
    } else {
      out.rows.removeAll { $0.key == key }
    }
    return out.main.isEmpty ? nil : out
  }
}
