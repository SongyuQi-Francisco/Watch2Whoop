import Foundation

// Training cards (docs/training-cards.md, rollout flag `training_cards`): one training on top of the exercise library, in
// two phases (warm-up, training), usually read by the user's AI from a creator's post and kept with its attribution.
// The phone lists them, shows one, puts it into the weekly plan and deletes it; making one stays a conversation.

enum TrainingCardAPI {
  private static let base = "/v1/users/me/training/cards"
  static let list = base
  static func card(_ id: Int) -> String { "\(base)/\(id)" }
  static func plan(_ id: Int) -> String { "\(base)/\(id)/plan" }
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

/// One row of the list (`GET /training/cards`).
struct TrainingCardSummary: Equatable, Identifiable {
  var id: Int
  var title: String
  var creator: String
  var platformName: String
  var warmupCount: Int
  var mainCount: Int
  var mainNames: [String]
  var inPlan: [CardPlacement]

  /// "Warm-up 4 · training 6 · A, B, C…" (the server sends at most six names).
  var subtitle: String {
    let counts = tr("热身 \(warmupCount) · 训练 \(mainCount)", "Warm-up \(warmupCount) · training \(mainCount)")
    guard !mainNames.isEmpty else { return counts }
    let more = mainCount > mainNames.count ? "…" : ""
    return counts + " · " + mainNames.joined(separator: tr("、", ", ")) + more
  }

  static func list(_ j: [String: Any]?) -> [TrainingCardSummary] {
    ((j?["cards"] as? [[String: Any]]) ?? []).compactMap { c in
      guard let id = (c["id"] as? NSNumber)?.intValue, let title = c["title"] as? String else { return nil }
      return TrainingCardSummary(id: id, title: title, creator: c["creator"] as? String ?? "", platformName: c["platform_name"] as? String ?? "",
                                 warmupCount: (c["warmup_count"] as? NSNumber)?.intValue ?? 0, mainCount: (c["main_count"] as? NSNumber)?.intValue ?? 0,
                                 mainNames: (c["main_names"] as? [String]) ?? [], inPlan: CardPlacement.list(c["in_plan"]))
    }
  }
}

/// The list's cards under who they came from, in the server's order (newest first); the user's own (no creator) last.
struct TrainingCardGroup: Equatable, Identifiable {
  var creator: String
  var platformName: String
  var cards: [TrainingCardSummary]
  var id: String { "\(creator)|\(platformName)" }
  var title: String { creator.isEmpty ? tr("我自己的", "My own") : creator }

  static func groups(_ cards: [TrainingCardSummary]) -> [TrainingCardGroup] {
    var out: [TrainingCardGroup] = []
    for c in cards {
      // a card without a creator is the user's own, whatever platform it names
      let platform = c.creator.isEmpty ? "" : c.platformName
      if let i = out.firstIndex(where: { $0.creator == c.creator && $0.platformName == platform }) {
        out[i].cards.append(c)
      } else {
        out.append(TrainingCardGroup(creator: c.creator, platformName: platform, cards: [c]))
      }
    }
    return out.filter { !$0.creator.isEmpty } + out.filter { $0.creator.isEmpty }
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
    var id: String { "\(phase):\(index)" }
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
        return Item(phase: phase, index: i, slug: known ? slug : nil, name: x["name"] as? String ?? slug ?? "",
                    setsText: x["sets_text"] as? String ?? "", sets: (x["sets"] as? NSNumber)?.intValue ?? 0, status: x["status"] as? String ?? "active")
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
    if hasBanned && !swapBanned { return (nil, tr("卡片里有禁用动作：打开「换掉禁用动作」，或先让 Jarvis 改卡片", "The card has a banned exercise: turn on “Swap banned exercises”, or ask Jarvis to change the card first")) }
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
