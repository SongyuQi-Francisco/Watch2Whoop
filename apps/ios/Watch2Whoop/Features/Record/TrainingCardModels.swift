import Foundation

// Follow-along training (docs/training-cards.md, rollout flag `training_cards`): the creators the user trains along with,
// each with combos (a training card: warm-up + training on top of the exercise library, kept with its attribution) and
// plans (which combos a week, in which order), and the user's own combos. The phone shows them, follows a plan, puts one
// combo into the weekly plan and deletes one; making a combo stays a conversation with the user's AI.

enum TrainingCardAPI {
  private static let base = "/v1/users/me/training/cards"
  static let list = base
  static func card(_ id: Int) -> String { "\(base)/\(id)" }
  static func plan(_ id: Int) -> String { "\(base)/\(id)/plan" }
  /// The follow-along page: creators (combos, plans), the user's own combos.
  static let follow = "/v1/users/me/training/follow"
  static func followPlan(_ id: Int) -> String { "/v1/users/me/training/card-plans/\(id)/follow" }
}

/// The major muscle groups a combo trains, as the server names them (`groups`), in the words of the library's filter.
enum CardGroups {
  static func name(_ key: String) -> String { ExerciseVocab.groupFilters.first { $0.key == key }?.title ?? key }
  static func names(_ keys: [String]) -> String { keys.map(name).joined(separator: " · ") }
}

/// A weekday of the weekly plan that holds a card (`in_plan`; one-date placements are not listed by the server).
struct CardPlacement: Equatable, Identifiable {
  var dayOfWeek: Int
  var weekday: String
  var id: Int { dayOfWeek }

  static func list(_ v: Any?) -> [CardPlacement] {
    ((v as? [[String: Any]]) ?? []).compactMap { p in
      guard let d = (p["day_of_week"] as? NSNumber)?.intValue else { return nil }
      return CardPlacement(dayOfWeek: d, weekday: p["weekday"] as? String ?? ExerciseVocab.weekday(d))
    }
  }
}

/// One combo as a row (`GET /training/follow`, `GET /training/cards`).
struct TrainingCardSummary: Equatable, Identifiable {
  var id: Int
  var title: String
  var creator: String
  var platformName: String
  var warmupCount: Int
  var mainCount: Int
  var mainNames: [String]
  var inPlan: [CardPlacement]
  /// The major muscle groups its training phase works, most sets first.
  var groups: [String] = []
  /// The user's own combo: the creators whose combos its exercises were taken from.
  var fromCreators: [String] = []

  var counts: String { tr("热身 \(warmupCount) · 训练 \(mainCount)", "Warm-up \(warmupCount) · training \(mainCount)") }

  /// A creator's combo: "Chest · Shoulders · Warm-up 3 · training 5".
  var subtitle: String { groups.isEmpty ? counts : CardGroups.names(groups) + " · " + counts }

  /// The user's own combo: "From A, B · Warm-up 3 · training 6"; "My own" when nothing was taken from a creator.
  var ownSubtitle: String {
    let from = fromCreators.isEmpty ? tr("自己建的", "My own") : tr("来自 ", "From ") + fromCreators.joined(separator: tr("、", ", "))
    return from + " · " + counts
  }

  static func parse(_ c: [String: Any]) -> TrainingCardSummary? {
    guard let id = (c["id"] as? NSNumber)?.intValue, let title = c["title"] as? String else { return nil }
    return TrainingCardSummary(id: id, title: title, creator: c["creator"] as? String ?? "", platformName: c["platform_name"] as? String ?? "",
                               warmupCount: (c["warmup_count"] as? NSNumber)?.intValue ?? 0, mainCount: (c["main_count"] as? NSNumber)?.intValue ?? 0,
                               mainNames: (c["main_names"] as? [String]) ?? [], inPlan: CardPlacement.list(c["in_plan"]),
                               groups: (c["groups"] as? [String]) ?? [], fromCreators: (c["from_creators"] as? [String]) ?? [])
  }

  static func list(_ v: Any?) -> [TrainingCardSummary] { ((v as? [[String: Any]]) ?? []).compactMap(parse) }
}

/// A creator's plan: which combos a week and in which order (`plans[]` of a creator).
struct CreatorPlan: Equatable, Identifiable {
  struct Day: Equatable, Identifiable {
    var cardId: Int
    var title: String
    /// The weekday the plan puts it on (what it remembers from the last follow, else an even spread).
    var dayOfWeek: Int
    var id: Int { cardId }
  }

  var id: Int
  var name: String
  var notes: String?
  var days: [Day]
  /// The weekly plan follows this one now.
  var following: Bool

  var perWeek: Int { days.count }

  /// "4 days a week · Push / Pull / Legs / Arms".
  var subtitle: String {
    let n = tr("每周 \(perWeek) 练", "\(perWeek) days a week")
    return days.isEmpty ? n : n + " · " + days.map(\.title).joined(separator: " / ")
  }

  static func parse(_ p: [String: Any]) -> CreatorPlan? {
    guard let id = (p["id"] as? NSNumber)?.intValue, let name = p["name"] as? String else { return nil }
    let days = ((p["days"] as? [[String: Any]]) ?? []).compactMap { d -> Day? in
      guard let cid = (d["card_id"] as? NSNumber)?.intValue, let dow = (d["day_of_week"] as? NSNumber)?.intValue else { return nil }
      return Day(cardId: cid, title: d["title"] as? String ?? "", dayOfWeek: dow)
    }
    return CreatorPlan(id: id, name: name, notes: (p["notes"] as? String).flatMap { $0.isEmpty ? nil : $0 }, days: days,
                       following: (p["following"] as? Bool) ?? false)
  }
}

/// One creator of the follow-along page (`creators[]`): their combos and plans.
struct FollowCreator: Equatable, Identifiable {
  /// The server's key of the name (the creator screen is opened by it).
  var key: String
  var name: String
  var platformName: String
  var cards: [TrainingCardSummary]
  var plans: [CreatorPlan]
  /// The body parts their combos train, most combos first.
  var groups: [String]
  /// Training days a week of the followed plan, else of their first plan; nil without a plan.
  var perWeek: Int?
  /// The weekly plan follows one of their plans.
  var following: Bool
  /// The platform's key (`douyin`, …); "" when the server knows none.
  var platform = ""
  /// The followed-creator record (flag `card_import`): profile link, reminder, whether it is time to look for new posts.
  var record: FollowRecord? = nil
  var id: String { key }

  /// The avatar's letter.
  var initial: String { String(name.prefix(1)).uppercased() }

  /// "Douyin · 6 combos · 4 days a week".
  var subtitle: String {
    var parts = platformName.isEmpty ? [] : [platformName]
    parts.append(cards.count == 1 ? tr("1 套组合", "1 combo") : tr("\(cards.count) 套组合", "\(cards.count) combos"))
    if let n = perWeek { parts.append(tr("每周 \(n) 练", "\(n) days a week")) }
    return parts.joined(separator: " · ")
  }

  /// Their combos that train a body part ("" = all).
  func combos(group: String) -> [TrainingCardSummary] { group.isEmpty ? cards : cards.filter { $0.groups.contains(group) } }

  static func parse(_ c: [String: Any]) -> FollowCreator? {
    guard let key = c["key"] as? String, let name = c["creator"] as? String, !name.isEmpty else { return nil }
    return FollowCreator(key: key, name: name, platformName: c["platform_name"] as? String ?? "", cards: TrainingCardSummary.list(c["cards"]),
                         plans: ((c["plans"] as? [[String: Any]]) ?? []).compactMap(CreatorPlan.parse), groups: (c["groups"] as? [String]) ?? [],
                         perWeek: (c["per_week"] as? NSNumber)?.intValue, following: (c["following"] as? Bool) ?? false,
                         platform: c["platform"] as? String ?? "", record: FollowRecord.parse(c["follow"]))
  }
}

/// The follow-along page (`GET /training/follow`): creators (the followed one first), then the user's own combos.
struct FollowOverview: Equatable {
  var creators: [FollowCreator]
  var mine: [TrainingCardSummary]
  /// With `card_import` on: the numbers a post is prepared by. nil = this account cannot add posts on the phone.
  var importing: ImportLimits? = nil
  /// The platforms a creator can be filed under.
  var platforms: [PlatformOption] = []

  var followed: FollowCreator? { creators.first { $0.following } }
  func creator(_ key: String) -> FollowCreator? { creators.first { $0.key == key } }

  /// The creators it is time to look at for new posts.
  var due: [FollowCreator] { creators.filter { $0.record?.due == true } }

  /// The creator a combo belongs to; nil for the user's own.
  func creator(ofCard id: Int) -> FollowCreator? { creators.first { $0.cards.contains { $0.id == id } } }

  static func parse(_ j: [String: Any]?) -> FollowOverview? {
    guard let j, j["creators"] != nil || j["mine"] != nil else { return nil }
    return FollowOverview(creators: ((j["creators"] as? [[String: Any]]) ?? []).compactMap(FollowCreator.parse), mine: TrainingCardSummary.list(j["mine"]),
                          importing: ImportLimits.parse(j["import"]), platforms: PlatformOption.list(j["platforms"]))
  }
}

/// 跟这套计划练: each of the plan's combos on a weekday, in the plan's order.
struct FollowPlanForm: Equatable {
  /// One weekday (1 = Monday) per plan day.
  var weekdays: [Int]
  /// Swap banned exercises for safe alternatives (the server refuses a banned exercise otherwise).
  var swapBanned = true

  init(plan: CreatorPlan) { weekdays = plan.days.map(\.dayOfWeek) }

  /// Two combos cannot share a weekday.
  var clash: Bool { Set(weekdays).count != weekdays.count }

  /// The weekdays that would rest.
  var restDays: [Int] { (1...7).filter { !weekdays.contains($0) } }

  /// Which plan day (index) trains on a weekday; nil = rest.
  func index(on weekday: Int) -> Int? { weekdays.firstIndex(of: weekday) }

  /// Puts plan day `i` on a weekday; the combo that was there takes the day `i` leaves.
  mutating func put(_ i: Int, on weekday: Int) {
    guard weekdays.indices.contains(i), (1...7).contains(weekday), weekdays[i] != weekday else { return }
    if let other = index(on: weekday) { weekdays[other] = weekdays[i] }
    weekdays[i] = weekday
  }

  /// A weekday can rest when another one is free: its combo moves to the first free weekday.
  func canRest(_ weekday: Int) -> Bool { index(on: weekday) != nil && !restDays.isEmpty }

  mutating func rest(_ weekday: Int) {
    guard let i = index(on: weekday), let free = restDays.first else { return }
    weekdays[i] = free
  }

  func request() -> (body: [String: Any]?, error: String?) {
    if weekdays.isEmpty { return (nil, tr("这套计划里还没有训练组合", "This plan has no combos yet")) }
    if clash { return (nil, tr("两套组合排在了同一天，换一天", "Two combos are on the same day; move one")) }
    return (["weekdays": weekdays, "auto_swap_banned": swapBanned], nil)
  }
}

/// One card with its items resolved against the library now (`GET /training/cards/{id}`), so today's restrictions show.
struct TrainingCardDetail: Equatable {
  struct Item: Equatable, Identifiable {
    var phase: String
    var index: Int
    /// The library's slug; nil for a name the library does not know.
    var slug: String?
    var name: String
    var setsText: String
    var sets: Int
    var status: String
    /// The creator's cue for this exercise, as the card keeps it.
    var note: String? = nil
    var restSec: Int? = nil
    /// Where the creator explains it in the saved video (seconds); the phone's clip is cut from there.
    var clipStart: Double? = nil
    var clipEnd: Double? = nil
    /// The user's own combo: the combo this exercise was taken from.
    var from: Source? = nil
    /// The muscles to draw on its row (the library's keys).
    var primaryMuscles: [String] = []
    var id: String { "\(phase):\(index)" }

    /// "4 × 8–12 · rest 90 s".
    var prescription: String {
      guard let r = restSec, r > 0 else { return setsText }
      let rest = tr("组间休息 \(r) 秒", "rest \(r) s")
      return setsText.isEmpty ? rest : setsText + " · " + rest
    }

    /// The cue as points: one per line or sentence.
    var cues: [String] {
      (note ?? "").split(whereSeparator: { "\n;\u{FF1B}\u{3002}".contains($0) }).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
  }

  /// The combo an exercise of the user's own combo was taken from (`from`).
  struct Source: Equatable {
    var cardId: Int
    var title: String
    var creator: String
  }

  /// A banned exercise of the card and the first safe alternative the server offers.
  struct Banned: Equatable, Identifiable {
    var name: String
    var alternative: String?
    var id: String { name }
  }

  struct GroupSets: Equatable, Identifiable {
    var key: String
    var sets: Int
    var id: String { key }
    var name: String { ExerciseVocab.groupFilters.first { $0.key == key }?.title ?? key }
  }

  var id: Int
  var title: String
  var creator: String
  var platformName: String
  var sourceKind: String
  var sourceURL: URL?
  var notes: String?
  var warmup: [Item]
  var main: [Item]
  var banned: [Banned]
  var cautions: [String]
  var unresolved: [String]
  var setsByGroup: [GroupSets]
  var inPlan: [CardPlacement]

  /// Working sets of the training phase (the warm-up is not counted, as on the server).
  var mainSets: Int { main.reduce(0) { $0 + $1.sets } }

  /// The card's item for a library exercise: the row that was tapped (`Item.id`), else the training phase first (the session
  /// logs that one). An exercise can be in both phases with other sets and another cue. A row that moved since is still
  /// looked for in its phase.
  func item(slug: String, row: String? = nil) -> Item? {
    let all = (main + warmup).filter { $0.slug == slug }
    guard let row else { return all.first }
    return all.first { $0.id == row } ?? all.first { row.hasPrefix($0.phase + ":") } ?? all.first
  }

  /// The combo that explains a row, and the row there. In the user's own combo that is the combo the exercise was taken
  /// from: this combo's rows are not its rows, so none is named.
  func explained(_ x: Item) -> (card: Int, row: String?) {
    if let from = x.from { return (from.cardId, nil) }
    return (id, x.id)
  }

  /// Whose combo the exercise comes from: the card's creator, or in the user's own combo the creator it was taken from.
  func credit(_ x: Item) -> String? {
    let name = x.from?.creator ?? creator
    return name.isEmpty ? nil : name
  }

  /// "From A · Douyin · video"; nil for a card the user typed in with no source.
  var attribution: String? {
    let parts = [creator, platformName, Self.kindName(sourceKind)].filter { !$0.isEmpty }
    guard !parts.isEmpty else { return nil }
    return tr("来自 ", "From ") + parts.joined(separator: " · ")
  }

  static func kindName(_ key: String) -> String {
    switch key {
    case "video": return tr("视频", "video")
    case "image_text": return tr("图文", "post")
    case "text": return tr("文字", "text")
    default: return ""
    }
  }

  static func parse(_ j: [String: Any]?) -> TrainingCardDetail? {
    guard let j, let c = j["card"] as? [String: Any], let id = (c["id"] as? NSNumber)?.intValue, let title = c["title"] as? String else { return nil }
    func items(_ phase: String) -> [Item] {
      ((c[phase] as? [[String: Any]]) ?? []).enumerated().map { i, x in
        let known = (x["unresolved"] as? Bool) != true
        let slug = (x["exercise"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        let from = (x["from"] as? [String: Any]).flatMap { f -> Source? in
          guard let cid = (f["card_id"] as? NSNumber)?.intValue else { return nil }
          return Source(cardId: cid, title: f["title"] as? String ?? "", creator: f["creator"] as? String ?? "")
        }
        return Item(phase: phase, index: i, slug: known ? slug : nil, name: x["name"] as? String ?? slug ?? "",
                    setsText: x["sets_text"] as? String ?? "", sets: (x["sets"] as? NSNumber)?.intValue ?? 0, status: x["status"] as? String ?? "active",
                    note: (x["note"] as? String).flatMap { $0.isEmpty ? nil : $0 }, restSec: (x["rest_sec"] as? NSNumber)?.intValue,
                    clipStart: (x["clip_start_sec"] as? NSNumber)?.doubleValue, clipEnd: (x["clip_end_sec"] as? NSNumber)?.doubleValue, from: from,
                    primaryMuscles: (x["primary_muscles"] as? [String]) ?? [])
      }
    }
    let banned = ((j["banned"] as? [[String: Any]]) ?? []).compactMap { b -> Banned? in
      guard let name = b["name"] as? String else { return nil }
      return Banned(name: name, alternative: ((b["alternatives"] as? [[String: Any]]) ?? []).first?["name"] as? String)
    }
    let groups = (j["sets_by_group"] as? [String: Any]) ?? [:]
    let order = ExerciseVocab.groupFilters.map(\.key)
    let sets = groups.compactMap { k, v in (v as? NSNumber).map { GroupSets(key: k, sets: $0.intValue) } }
      .sorted { (order.firstIndex(of: $0.key) ?? order.count, $0.key) < (order.firstIndex(of: $1.key) ?? order.count, $1.key) }
    // only an https link is offered to open (the server stores nothing else)
    let url = (c["source_url"] as? String).flatMap { URL(string: $0) }.flatMap { $0.scheme == "https" ? $0 : nil }
    return TrainingCardDetail(id: id, title: title, creator: c["creator"] as? String ?? "", platformName: c["platform_name"] as? String ?? "",
                              sourceKind: c["source_kind"] as? String ?? "", sourceURL: url,
                              notes: (c["notes"] as? String).flatMap { $0.isEmpty ? nil : $0 },
                              warmup: items("warmup"), main: items("main"), banned: banned,
                              cautions: ((j["cautions"] as? [[String: Any]]) ?? []).compactMap { $0["name"] as? String },
                              unresolved: ((j["unresolved"] as? [[String: Any]]) ?? []).compactMap { $0["name"] as? String },
                              setsByGroup: sets, inPlan: CardPlacement.list(j["in_plan"]))
  }
}

/// 排进周计划: a weekday of the weekly plan (every week) or one date; instead of what that day holds, or next to it.
struct CardPlanForm: Equatable {
  enum Scope: Hashable { case weekly, day }
  enum Mode: String, Hashable { case replace, add }

  var scope: Scope = .weekly
  var dayOfWeek: Int?
  var day: String?
  var mode: Mode = .replace
  /// Swap the card's banned exercises for safe alternatives (the server refuses a banned exercise otherwise).
  var swapBanned = true

  /// The dates "one day" offers: today and the six days after it.
  static func days(from today: String) -> [String] { (0..<7).map { RecordDay.add(today, $0) } }

  /// What the chosen day is called, for the button and the message; nil until one is chosen.
  var target: String? {
    switch scope {
    case .weekly: return dayOfWeek.map { ExerciseVocab.weekday($0) }
    case .day: return day.map { "\(ExerciseVocab.weekday(RecordDay.weekday($0))) \(RecordDay.short($0))" }
    }
  }

  func request(hasBanned: Bool) -> (body: [String: Any]?, error: String?) {
    var body: [String: Any] = ["mode": mode.rawValue, "auto_swap_banned": hasBanned && swapBanned]
    switch scope {
    case .weekly:
      guard let d = dayOfWeek else { return (nil, tr("先选星期几", "Pick a weekday first")) }
      body["day_of_week"] = d
    case .day:
      guard let d = day else { return (nil, tr("先选一天", "Pick a day first")) }
      body["day"] = d
    }
    if hasBanned && !swapBanned { return (nil, tr("组合里有禁用动作：打开「换掉禁用动作」，或先让 Jarvis 改组合", "The combo has a banned exercise: turn on “Swap banned exercises”, or ask Jarvis to change the combo first")) }
    return (body, nil)
  }

  /// What a weekday of the weekly plan holds now, from the week the training page already has; empty = a rest day.
  static func planned(_ week: TrainingWeek?, dayOfWeek: Int) -> [String] {
    guard let d = week?.days.first(where: { RecordDay.weekday($0.date) == dayOfWeek }) else { return [] }
    if let before = d.changedFrom { return before }
    let template = d.sessions.filter { !$0.addedForDay }.map(\.name)
    return d.sessions.isEmpty ? d.planned : template
  }

  /// What one date holds, when it is in the loaded week; nil = not known here.
  static func planned(_ week: TrainingWeek?, date: String) -> [String]? {
    week?.days.first { $0.date == date }?.planned
  }
}
