import Foundation
import SwiftUI

/// One actionable button on a cockpit reply card or proactive inbox card (`do`, `open`, or `send`).
enum CockpitCardAction: Equatable {
  case doAction(JarvisDoAction, card: JSONValue?)
  case open(title: String, page: String, card: JSONValue?)
  case send(title: String, text: String)

  var title: String {
    switch self {
    case .doAction(let act, _): return act.label
    case .open(let title, _, _): return title
    case .send(let title, _): return title
    }
  }

  /// Parses `actions[]` from a Jarvis card payload into ordered cockpit actions (`do` first, then `open`, then `send`).
  static func parse(from card: JSONValue) -> [CockpitCardAction] {
    var doActs: [CockpitCardAction] = []
    var openActs: [CockpitCardAction] = []
    var sendActs: [CockpitCardAction] = []
    for a in card["actions"]?.array ?? [] {
      switch a["kind"]?.string {
      case "do":
        if let act = JarvisDoAction(json: a) { doActs.append(.doAction(act, card: card)) }
      case "open":
        guard let page = a["page"]?.string else { continue }
        let label = page == "record.training" ? tr("开始训练", "Start workout") : JarvisCards.openLabel(page)
        if let label { openActs.append(.open(title: label, page: page, card: card)) }
      case "send":
        if let key = a["key"]?.string, let (label, text) = JarvisCards.send(key, card) {
          sendActs.append(.send(title: label, text: text))
        } else if let label = a["label"]?.string, let text = a["text"]?.string, !label.isEmpty, !text.isEmpty {
          sendActs.append(.send(title: label, text: text))
        }
      default:
        break
      }
    }
    return doActs + openActs + sendActs
  }
}

/// One proactive or MCP-pushed interactive card held by the cockpit inbox (docs/jarvis-actions-design.md §5.2 & §9 Option 1).
/// Stage 2c feeds `/v1/users/me/cards/inbox` items straight into `CockpitInboxCard(json:)`.
struct CockpitInboxCard: Identifiable, Equatable {
  enum Status: String, Equatable {
    case unread, seen, acted, dismissed, expired
  }

  let id: Int
  let source: String
  let sourceLabelZh: String?
  let sourceLabelEn: String?
  let priority: Int
  var status: Status
  let headlineZh: String
  let headlineEn: String
  let subZh: String?
  let subEn: String?
  let gauge: CockpitReply.Gauge?
  let readings: [CockpitReply.Reading]
  let actions: [CockpitCardAction]
  let rawCard: JSONValue

  init(
    id: Int,
    source: String,
    sourceLabelZh: String? = nil,
    sourceLabelEn: String? = nil,
    priority: Int = 50,
    status: Status = .unread,
    headlineZh: String,
    headlineEn: String,
    subZh: String? = nil,
    subEn: String? = nil,
    gauge: CockpitReply.Gauge? = nil,
    readings: [CockpitReply.Reading] = [],
    actions: [CockpitCardAction] = [],
    rawCard: JSONValue = .object([:])
  ) {
    self.id = id
    self.source = source
    self.sourceLabelZh = sourceLabelZh
    self.sourceLabelEn = sourceLabelEn
    self.priority = priority
    self.status = status
    self.headlineZh = headlineZh
    self.headlineEn = headlineEn
    self.subZh = subZh
    self.subEn = subEn
    self.gauge = gauge
    self.readings = readings
    self.actions = actions
    self.rawCard = rawCard
  }

  /// Decodes one item of `GET /v1/users/me/cards/inbox` (`items[]`).
  init?(json: JSONValue) {
    guard let id = json["id"]?.int else { return nil }
    let source = json["source"]?.string ?? "rule"
    let card = json["card"] ?? .object([:])
    let cardType = card["type"]?.string ?? ""
    let srcZh = json["source_label_zh"]?.string
    let srcEn = json["source_label_en"]?.string
    let titleFallback = JarvisCards.title(cardType)
    let headZh = card["headline_zh"]?.string ?? card["title_zh"]?.string ?? titleFallback
    let headEn = card["headline_en"]?.string ?? card["title_en"]?.string ?? titleFallback
    let subZh = card["sub_zh"]?.string ?? card["note_zh"]?.string
    let subEn = card["sub_en"]?.string ?? card["note_en"]?.string
    let status = Status(rawValue: json["status"]?.string ?? "unread") ?? .unread
    let priority = json["priority"]?.int ?? 50
    let gauge = Self.extractGauge(from: card)
    let readings = TurnReading.readings(from: card)
    let actions = CockpitCardAction.parse(from: card)
    self.init(
      id: id,
      source: source,
      sourceLabelZh: srcZh,
      sourceLabelEn: srcEn,
      priority: priority,
      status: status,
      headlineZh: headZh,
      headlineEn: headEn,
      subZh: subZh,
      subEn: subEn,
      gauge: gauge,
      readings: readings,
      actions: actions,
      rawCard: card
    )
  }

  var sourceLabel: String {
    if Lang.isZh, let z = sourceLabelZh, !z.isEmpty { return z }
    if !Lang.isZh, let e = sourceLabelEn, !e.isEmpty { return e }
    if let fallback = Lang.isZh ? sourceLabelEn : sourceLabelZh, !fallback.isEmpty { return fallback }
    switch source {
    case "sync": return tr("规则 · 同步完成", "Rule · Sync complete")
    case "mcp": return tr("外部 AI 推入", "External AI")
    case "briefing": return tr("晨报", "Briefing")
    default: return tr("规则提醒", "Rule reminder")
    }
  }
  var headline: String { Lang.isZh ? headlineZh : headlineEn }
  var sub: String? {
    let preferred = Lang.isZh ? (subZh ?? subEn) : (subEn ?? subZh)
    return preferred?.isEmpty == false ? preferred : nil
  }

  var isActive: Bool { status == .unread || status == .seen }

  private static func extractGauge(from card: JSONValue) -> CockpitReply.Gauge? {
    if let r = card["recovery"]?.double {
      let tone: Tone = r >= 67 ? .good : (r >= 34 ? .mid : .bad)
      return CockpitReply.Gauge(value: "\(Int(r.rounded()))", fraction: min(1, max(0, r / 100)), tone: tone)
    }
    if card["type"]?.string == "sleep", let s = card["score"]?.double {
      return CockpitReply.Gauge(value: "\(Int(s.rounded()))", fraction: min(1, max(0, s / 100)), tone: .sleep)
    }
    return nil
  }
}

/// Protocol for the cockpit proactive card inbox store (Stage 2c binds `/v1/users/me/cards/inbox`).
@MainActor
protocol JarvisInboxStoreProtocol: AnyObject {
  var activeCards: [CockpitInboxCard] { get }
  var unreadCount: Int { get }
  var activeIndex: Int { get }
  func next()
  func previous()
  func select(_ index: Int)
  func dismiss(id: Int, reason: String)
  func markSeen(id: Int)
  func markActed(id: Int, action: String, outcome: JarvisActionExecutor.Outcome)
}

/// Observable in-memory inbox state machine backing UI Option 1 (badge + swipeable HUD deck above the 5 satellites).
/// Stage 2c connects network fetch/seen/dismiss/act hooks without changing the cockpit UI layer.
@MainActor
final class JarvisInboxStore: ObservableObject, JarvisInboxStoreProtocol {
  @Published private(set) var cards: [CockpitInboxCard] = []
  @Published private(set) var activeIndex: Int = 0
  /// Optional lightweight count from `/v1/web/me` (`card_inbox.unread`) before full card list is fetched.
  @Published var serverUnreadCount: Int?

  /// Stage 2c server sync hooks (no-op by default in Stage 2b).
  var onSeen: ((Int) async -> Void)?
  var onDismiss: ((Int, String) async -> Void)?
  var onAct: ((Int, String, JarvisActionExecutor.Outcome) async -> Void)?

  var activeCards: [CockpitInboxCard] { cards.filter(\.isActive) }

  var unreadCount: Int {
    let localUnread = cards.filter { $0.status == .unread }.count
    if cards.isEmpty, let serverUnreadCount { return max(0, serverUnreadCount) }
    return localUnread
  }

  var currentCard: CockpitInboxCard? {
    let list = activeCards
    guard !list.isEmpty else { return nil }
    return list[min(max(0, activeIndex), list.count - 1)]
  }

  func replace(with newCards: [CockpitInboxCard]) {
    cards = newCards
    serverUnreadCount = nil
    clampIndex()
  }

  func next() {
    let n = activeCards.count
    guard n > 1 else { return }
    activeIndex = (activeIndex + 1) % n
  }

  func previous() {
    let n = activeCards.count
    guard n > 1 else { return }
    activeIndex = (activeIndex - 1 + n) % n
  }

  func select(_ index: Int) {
    let n = activeCards.count
    guard n > 0 else { activeIndex = 0; return }
    activeIndex = min(max(0, index), n - 1)
  }

  func markSeen(id: Int) {
    guard let i = cards.firstIndex(where: { $0.id == id }), cards[i].status == .unread else { return }
    cards[i].status = .seen
    if let onSeen { Task { await onSeen(id) } }
  }

  func dismiss(id: Int, reason: String = "button") {
    guard let i = cards.firstIndex(where: { $0.id == id }) else { return }
    cards[i].status = .dismissed
    clampIndex()
    if let onDismiss { Task { await onDismiss(id, reason) } }
  }

  func markActed(id: Int, action: String, outcome: JarvisActionExecutor.Outcome) {
    guard let i = cards.firstIndex(where: { $0.id == id }) else { return }
    if case .succeeded = outcome {
      cards[i].status = .acted
      clampIndex()
    }
    if let onAct { Task { await onAct(id, action, outcome) } }
  }

  private func clampIndex() {
    let n = activeCards.count
    if n == 0 {
      activeIndex = 0
    } else if activeIndex >= n {
      activeIndex = n - 1
    }
  }
}

/// Lightweight ice-blue-stroked unread badge overlaid at the top-right of the original Jarvis core (Option 1).
/// Never modifies `CockpitCanvas.drawCore`.
struct CockpitCoreUnreadBadge: View {
  let count: Int

  var body: some View {
    Text(count > 9 ? "9+" : "\(count)")
      .font(.system(size: 10.5, weight: .bold).monospacedDigit())
      .foregroundColor(CockpitPalette.accent)
      .frame(minWidth: 18, minHeight: 18)
      .padding(.horizontal, count > 9 ? 3 : 0)
      .background(Capsule().fill(CockpitPalette.core))
      .overlay(Capsule().stroke(CockpitPalette.accent, lineWidth: 1.2))
      .shadow(color: CockpitPalette.accent.opacity(0.45), radius: 4)
      .accessibilityHidden(true)
  }
}

/// Option 1 proactive card deck floating directly above the 5 satellite keys in `mode == .menu` (`level == 1`).
/// Reuses 100% of the 2.1.0 `CockpitCardFrame` HUD styling (`#0B0E12`, ice-blue 30% 1pt stroke, 44pt accent bar,
/// `CockpitTriangle`, ice-blue stroked capsule primary CTA).
struct CockpitInboxDeck: View {
  @ObservedObject var controller: CockpitController
  let width: CGFloat
  let reduceMotion: Bool
  @State private var dragX: CGFloat = 0

  private var cards: [CockpitInboxCard] { controller.inboxCards }
  private var index: Int { min(max(0, controller.activeInboxIndex), max(0, cards.count - 1)) }

  var body: some View {
    if !cards.isEmpty {
      let card = cards[index]
      let corner = CockpitGeometry.cardCorner
      ZStack(alignment: .top) {
        if cards.count > 1 {
          RoundedRectangle(cornerRadius: corner, style: .continuous)
            .fill(CockpitPalette.panel.opacity(0.65))
            .overlay(RoundedRectangle(cornerRadius: corner, style: .continuous).stroke(CockpitPalette.accent.opacity(0.18), lineWidth: 1))
            .frame(width: max(0, width - 22), height: 26)
            .offset(y: -8)
        }
        cardBody(card, corner: corner)
          .offset(x: reduceMotion ? 0 : dragX * 0.35)
          .gesture(swipeGesture)
      }
      .frame(width: width)
      .shadow(color: CockpitPalette.accent.opacity(0.25), radius: 6)
      .environment(\.colorScheme, .dark)
    }
  }

  private func cardBody(_ card: CockpitInboxCard, corner: CGFloat) -> some View {
    VStack(alignment: .leading, spacing: 0) {
      HStack(spacing: 8) {
        CockpitTriangle()
          .stroke(CockpitPalette.accent, style: StrokeStyle(lineWidth: 1.4, lineJoin: .round))
          .frame(width: 12, height: 10)
        Text(card.sourceLabel)
          .font(.system(size: 12, weight: .medium))
          .foregroundColor(CockpitPalette.dim)
          .lineLimit(1)
        Spacer(minLength: 8)
        if cards.count > 1 {
          pager
        }
      }
      .padding(.top, 14)

      HStack(alignment: .center, spacing: 12) {
        VStack(alignment: .leading, spacing: 5) {
          Text(card.headline)
            .font(.system(size: 20, weight: .semibold))
            .foregroundColor(CockpitPalette.ink)
            .lineLimit(2)
            .minimumScaleFactor(0.8)
          if let sub = card.sub {
            Text(sub)
              .font(.system(size: 12.5, weight: .medium))
              .foregroundColor(CockpitPalette.dim)
              .lineLimit(2)
          }
        }
        Spacer(minLength: 0)
        if let g = card.gauge {
          ZStack {
            Circle().stroke(Color.white.opacity(0.14), lineWidth: 3.5)
            Circle().trim(from: 0, to: CGFloat(g.fraction))
              .stroke(g.tone == .text ? CockpitPalette.good : g.tone.color, style: StrokeStyle(lineWidth: 3.5, lineCap: .round))
              .rotationEffect(.degrees(-90))
            Text(g.value).font(.system(size: 15, weight: .semibold).monospacedDigit()).foregroundColor(CockpitPalette.ink)
          }
          .frame(width: 46, height: 46)
          .accessibilityHidden(true)
        }
      }
      .padding(.top, 10)

      if !card.readings.isEmpty {
        Rectangle().fill(Color.white.opacity(0.1)).frame(height: 1).padding(.top, 10)
        HStack(spacing: 0) {
          ForEach(Array(card.readings.prefix(3).enumerated()), id: \.offset) { _, r in
            HStack(alignment: .firstTextBaseline, spacing: 4) {
              Text(r.value).font(.system(size: 14, weight: .semibold).monospacedDigit()).foregroundColor(CockpitPalette.ink)
              Text(r.label).font(.system(size: 10, weight: .medium)).foregroundColor(CockpitPalette.dim)
            }
            .lineLimit(1).minimumScaleFactor(0.75)
            .frame(maxWidth: .infinity, alignment: .leading)
          }
        }
        .padding(.top, 8)
      }

      HStack(spacing: 8) {
        if let primary = card.actions.first {
          Button {
            controller.runCardAction(primary, source: .inboxCard(card.id))
          } label: {
            Text(primary.title)
              .font(.system(size: 12.5, weight: .semibold))
              .foregroundColor(CockpitPalette.accent)
              .lineLimit(1)
              .padding(.horizontal, 12).frame(minHeight: 32)
              .background(Capsule().fill(CockpitPalette.accent.opacity(0.1)))
              .overlay(Capsule().stroke(CockpitPalette.accent.opacity(0.8), lineWidth: 1))
          }
          .buttonStyle(PressScale())
        }
        if card.actions.count > 1 {
          let secondary = card.actions[1]
          Button {
            controller.runCardAction(secondary, source: .inboxCard(card.id))
          } label: {
            Text(secondary.title)
              .font(.system(size: 12.5, weight: .medium))
              .foregroundColor(CockpitPalette.ink)
              .lineLimit(1)
              .padding(.horizontal, 12).frame(minHeight: 32)
              .overlay(Capsule().stroke(Color.white.opacity(0.25), lineWidth: 1))
          }
          .buttonStyle(PressScale())
        }
        Spacer(minLength: 4)
        Button {
          controller.dismissInboxCard(card.id, reason: "button")
        } label: {
          Text(tr("忽略", "Dismiss"))
            .font(.system(size: 12, weight: .medium))
            .foregroundColor(CockpitPalette.dim)
            .frame(minHeight: 32)
            .contentShape(Rectangle())
        }
        .buttonStyle(PressScale())
      }
      .padding(.top, 12).padding(.bottom, 14)
    }
    .padding(.horizontal, 18)
    .frame(width: width, alignment: .leading)
    .background(
      RoundedRectangle(cornerRadius: corner, style: .continuous)
        .fill(CockpitPalette.panel.opacity(0.97))
    )
    .overlay(
      RoundedRectangle(cornerRadius: corner, style: .continuous)
        .stroke(CockpitPalette.accent.opacity(0.3), lineWidth: 1)
    )
    .overlay(alignment: .topLeading) {
      Capsule()
        .fill(CockpitPalette.accent)
        .frame(width: 44, height: 1.5)
        .offset(x: corner + 2, y: -0.75)
    }
  }

  private var pager: some View {
    Button { controller.nextInboxCard() } label: {
      HStack(spacing: 5) {
        Text("\(index + 1) / \(cards.count)")
          .font(.system(size: 11, weight: .medium).monospacedDigit())
          .foregroundColor(CockpitPalette.dim)
        HStack(spacing: 3) {
          ForEach(0..<min(cards.count, 5), id: \.self) { i in
            Capsule()
              .fill(i == index ? CockpitPalette.accent : Color.white.opacity(0.22))
              .frame(width: i == index ? 12 : 4, height: 4)
          }
        }
      }
      .contentShape(Rectangle())
    }
    .buttonStyle(.plain)
    .accessibilityLabel(tr("切换下一张卡片，第 \(index + 1) 张，共 \(cards.count) 张", "Next card, \(index + 1) of \(cards.count)"))
  }

  private var swipeGesture: some Gesture {
    DragGesture(minimumDistance: 16)
      .onChanged { v in
        guard abs(v.translation.width) > abs(v.translation.height) else { return }
        dragX = v.translation.width
      }
      .onEnded { v in
        let dx = v.translation.width
        withAnimation(.easeOut(duration: 0.18)) { dragX = 0 }
        guard abs(dx) > 36, cards.count > 1 else { return }
        JarvisHaptics.selection.selectionChanged()
        if dx < 0 { controller.nextInboxCard() } else { controller.previousInboxCard() }
      }
  }
}
