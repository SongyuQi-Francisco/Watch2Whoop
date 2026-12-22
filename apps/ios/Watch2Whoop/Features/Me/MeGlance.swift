import SwiftUI

/// What the AI face of 我 shows: the AI in use, and the fallback AI's allowance left this month when that is the one.
struct MeAIFace: Equatable {
  /// The AI in use (its label); nil = none chosen.
  var name: String?
  var fallback = false
  /// The fallback AI's allowance left this month, 0–100 (`/ai-providers` → fallback.remaining_pct).
  var remainingPct: Int?
  /// The share of this month's allowance used, 0–100 (2.1.0: `spent_cny` / `quota_cny` of the ai-choice option or of
  /// fallback). Users see a percentage only, never the money (owner, 2.1.0 acceptance); nil = an older server, the face
  /// then shows `remainingPct`.
  var usedPct: Int? = nil

  /// Pure (unit-tested in `Phase3GlanceTests`).
  static func of(choice: AIChoice?, list: AIProviderList?) -> MeAIFace? {
    guard let choice else { return nil }
    guard let cur = choice.options.first(where: { $0.current }) else { return MeAIFace() }
    guard cur.key == "fallback" else { return MeAIFace(name: cur.label, fallback: false, remainingPct: nil) }
    var face = MeAIFace(name: cur.label, fallback: true, remainingPct: list?.fallback?.remainingPct)
    let spent = cur.spentCny ?? list?.fallback?.spentCny
    let quota = cur.quotaCny ?? list?.fallback?.quotaCny
    face.usedPct = usedPct(spent: spent, quota: quota)
    return face
  }

  /// spent / quota as a whole percentage, capped to 0–100; nil without both or with no quota.
  static func usedPct(spent: Double?, quota: Double?) -> Int? {
    guard let spent, let quota, quota > 0 else { return nil }
    return max(0, min(100, Int((100 * spent / quota).rounded())))
  }

  /// Little left (under a fifth): the gauge turns `mid`.
  var low: Bool {
    if let usedPct { return usedPct > 80 }
    return (remainingPct ?? 100) < 20
  }
}

/// Pure view-model for the body-age centerpiece on 我: pace-of-aging dial state plus the top four contributors ranked by
/// absolute impact in years (unit-tested in `Phase3GlanceTests`).
struct MeBodyAgeSummary: Equatable {
  static let paceMin: Double = 0.5
  static let paceMax: Double = 1.5
  static let maxFactors = 4

  var bodyAge: Double?
  var chronoAge: Double?
  var delta: Double?
  var pace: Double?
  var topContributors: [BodyAgeModel.Contributor] = []
  var totalContributors: Int = 0
  var scale: Double = 0.5
  var insufficient: [String] = []

  static func of(_ model: BodyAgeModel?) -> MeBodyAgeSummary {
    guard let m = model else { return MeBodyAgeSummary() }
    let all = m.groups.flatMap(\.items)
    let ranked = all.enumerated()
      .sorted { a, b in
        let l = abs(a.element.years), r = abs(b.element.years)
        return l == r ? a.offset < b.offset : l > r
      }
      .prefix(maxFactors)
      .map(\.element)
    return MeBodyAgeSummary(
      bodyAge: m.bodyAge,
      chronoAge: m.chronoAge,
      delta: m.delta,
      pace: m.pace,
      topContributors: ranked,
      totalContributors: all.count,
      scale: m.scale,
      insufficient: m.insufficient)
  }

  /// Position of `pace` on the 0.5×–1.5× open dial, clamped to 0…1 (0 when pace is absent).
  var paceFraction: Double {
    guard let p = pace else { return 0 }
    return max(0, min(1, (p - Self.paceMin) / (Self.paceMax - Self.paceMin)))
  }

  var paceTone: Tone { BodyAgeModel.paceTone(pace) }

  /// Younger than calendar age = green, older = red, equal or unknown = neutral text.
  var deltaTone: Tone {
    guard let d = delta else { return .text }
    if d < 0 { return .good }
    if d > 0 { return .bad }
    return .text
  }

  var paceText: String? { pace.map { TodayModel.fmt($0, digits: 2) + "×" } }

  var deltaBadge: String? {
    delta.map { tr("比实际 \(BodyAgeModel.signed($0)) 岁", "\(BodyAgeModel.signed($0)) y vs actual") }
  }

  /// True when the server returned neither body age nor calendar age (birthday not set yet).
  var needsBirthday: Bool { bodyAge == nil && chronoAge == nil && insufficient.isEmpty }
}

/// What the 我 first glance asks of the page around it.
struct MeGlanceActions {
  var profile: () -> Void
  var bodyAge: () -> Void = {}
  var syncCenter: () -> Void
  var syncNow: () -> Void
  var inbox: () -> Void
  var ai: () -> Void
  /// 共享给我的 (the people who share with me).
  var shared: () -> Void
  /// 谁能看我 (2.1.0 `audience`).
  var audience: () -> Void = {}
}

/// The first glance of 我: avatar + name (tap = profile) and the sync capsule, the body-age pace dial with its top
/// four contributing sub-metrics underneath (tap = full body-age sheet), and one row of faces 消息 · AI · 共享.
/// The rows of 我 (including 同步中心) follow right below.
struct MeGlance: View {
  let session: AccountSession
  @ObservedObject var inbox: InboxStore
  let run: MeGlanceActions
  /// Incremented when a sheet on 我 closes (e.g. after setting a birthday in Profile) so body age refreshes immediately.
  var refreshTick: Int = 0

  @StateObject private var bodyAgeStore = DetailStore<BodyAgeModel>()
  @State private var ai: MeAIFace?
  @Environment(\.askAI) private var askAI

  static var dialSide: CGFloat { min(240, max(188, UIScreen.main.bounds.height * 0.275)) }

  private var summary: MeBodyAgeSummary { MeBodyAgeSummary.of(bodyAgeStore.model) }

  var body: some View {
    VStack(spacing: 0) {
      header
      dial.padding(.top, Rhythm.gap(16))
      if !summary.topContributors.isEmpty {
        MeBodyAgeFactors(summary: summary, open: run.bodyAge)
          .padding(.top, Rhythm.gap(18))
      } else if !summary.insufficient.isEmpty {
        insufficientRow.padding(.top, Rhythm.gap(14))
      }
      faces.padding(.top, Rhythm.gap(16))
    }
    .task(id: refreshTick) {
      bodyAgeStore.start(session, fetch: BodyAgeDetail.fetch, parse: BodyAgeModel.init(json:)) { try BodyAgeDetail.read($0) }
      await loadAI()
    }
  }

  private var header: some View {
    HStack(spacing: 8) {
      Button(action: run.profile) {
        HStack(spacing: 10) {
          Text(String((session.displayName ?? "?").prefix(1)).uppercased())
            .font(.system(size: 15, weight: .semibold)).foregroundColor(Palette.text)
            .frame(width: 30, height: 30)
            .background(Circle().fill(Palette.surface2))
          Text(session.displayName ?? tr("我的账号", "My account")).font(Typo.header).foregroundColor(Palette.text).lineLimit(1)
          Icon(.chevronRight, size: 13).foregroundColor(Palette.text3)
        }
        .frame(minHeight: 44)
        .contentShape(Rectangle())
      }
      .buttonStyle(PressScale())
      .accessibilityLabel(tr("打开个人资料", "Open your profile"))
      Spacer(minLength: 0)
      TodaySyncCapsule(card: nil, page: session.sync, tap: run.syncNow, center: run.syncCenter)
    }
    .frame(height: 44)
  }

  private var dial: some View {
    let s = summary
    let side = Self.dialSide
    let k = side / 240
    let action: () -> Void = (!bodyAgeStore.loading && s.needsBirthday) ? run.profile : run.bodyAge
    return Button(action: action) {
      BodyAgePaceDial(fraction: s.paceFraction, hasPace: s.pace != nil, tone: s.paceTone, side: side) {
        VStack(spacing: 0) {
          HStack(spacing: 3) {
            Text(tr("身体年龄", "Body age"))
              .font(.system(size: 12.5 * k, weight: .medium)).tracking(2).foregroundColor(Palette.text2)
            DoorMark()
          }
          if let age = s.bodyAge {
            Text(TodayModel.fmt(age, digits: 1))
              .font(Typo.hero(68 * k)).tracking(-2.5 * k).foregroundColor(Palette.text)
              .lineLimit(1).minimumScaleFactor(0.6)
              .overlay(alignment: .topTrailing) {
                Text(tr("岁", "y")).font(.system(size: 16 * k, weight: .light)).foregroundColor(Palette.text2)
                  .fixedSize().offset(x: 20 * k, y: 8 * k)
              }
              .padding(.top, 2 * k)
            if let badge = s.deltaBadge {
              Text(badge)
                .font(.system(size: 11 * k, weight: .semibold).monospacedDigit())
                .foregroundColor(s.deltaTone == .text ? Palette.text2 : s.deltaTone.color)
                .padding(.horizontal, 8 * k).padding(.vertical, 2.5 * k)
                .background(Capsule().fill(deltaSoftFill(s.deltaTone)))
                .padding(.top, 6 * k)
            }
            if s.paceText != nil || s.chronoAge != nil {
              paceChronoLine(s, k: k).padding(.top, 6 * k)
            }
          } else if bodyAgeStore.loading {
            ProgressView().tint(Palette.text3).padding(.vertical, 34 * k)
          } else {
            Rectangle().fill(Palette.text2).frame(width: 36 * k, height: 2).padding(.vertical, 28 * k)
            Text(s.needsBirthday
                 ? tr("补充生日以计算", "Add birthday to compute")
                 : tr("持续记录后解锁", "Keep syncing to unlock"))
              .font(.system(size: 12 * k, weight: .medium)).foregroundColor(Palette.text2)
              .lineLimit(1).minimumScaleFactor(0.8)
          }
        }
        .padding(.bottom, 12 * k)
        .frame(width: side * 0.72)
      }
    }
    .buttonStyle(PressScale())
    .frame(maxWidth: .infinity)
    .contextMenu {
      Button { askAI(bodyAgePrompt(s)) } label: { Text(tr("问 Jarvis：身体年龄", "Ask Jarvis: body age")) }
      Button(action: run.bodyAge) { Text(tr("身体年龄详情", "Body age details")) }
      Button(action: run.syncCenter) { Text(tr("同步中心", "Sync center")) }
    }
    .accessibilityElement(children: .ignore)
    .accessibilityLabel(dialLabel(s))
    .accessibilityAddTraits(.isButton)
  }

  @ViewBuilder private func paceChronoLine(_ s: MeBodyAgeSummary, k: CGFloat) -> some View {
    HStack(spacing: 4) {
      if let pace = s.paceText {
        Text(tr("衰老", "Pace")).foregroundColor(Palette.text2)
        Text(pace).fontWeight(.semibold).foregroundColor(Palette.text)
      }
      if s.paceText != nil, s.chronoAge != nil {
        Text("·").foregroundColor(Palette.text3)
      }
      if let chrono = s.chronoAge {
        Text(tr("实际 \(TodayModel.fmt(chrono, digits: 1))", "Actual \(TodayModel.fmt(chrono, digits: 1))"))
          .foregroundColor(Palette.text2)
      }
    }
    .font(.system(size: 11 * k).monospacedDigit())
    .lineLimit(1)
    .minimumScaleFactor(0.8)
  }

  private func deltaSoftFill(_ tone: Tone) -> Color {
    switch tone {
    case .good: return Palette.goodSoft
    case .bad: return Palette.badSoft
    case .mid: return Palette.midSoft
    default: return Palette.surface2
    }
  }

  private func bodyAgePrompt(_ s: MeBodyAgeSummary) -> String {
    guard let age = s.bodyAge else { return tr("为什么我还没有身体年龄？需要哪些数据？", "Why don't I have a body age yet, and what data does it need?") }
    let ageStr = TodayModel.fmt(age, digits: 1)
    return tr("我现在的身体年龄是 \(ageStr) 岁，帮我拆解一下主要影响因子和改善建议", "My body age is \(ageStr). Break down the main factors and what I can improve.")
  }

  private func dialLabel(_ s: MeBodyAgeSummary) -> String {
    guard let age = s.bodyAge else {
      return s.needsBirthday ? tr("身体年龄 —，补充生日以计算", "Body age —, add birthday to compute") : tr("身体年龄 —", "Body age —")
    }
    var parts = [tr("身体年龄 \(TodayModel.fmt(age, digits: 1)) 岁", "Body age \(TodayModel.fmt(age, digits: 1))")]
    if let badge = s.deltaBadge { parts.append(badge) }
    if let p = s.paceText { parts.append(tr("衰老速度 \(p)", "Pace \(p)")) }
    return parts.joined(separator: tr("，", ", "))
  }

  private var insufficientRow: some View {
    Button(action: run.bodyAge) {
      HStack(spacing: 8) {
        Text(tr("待补齐数据", "Needs more data")).font(.system(size: 12, weight: .semibold)).foregroundColor(Palette.text2)
        Text(summary.insufficient.prefix(3).joined(separator: " · "))
          .font(Typo.caption).foregroundColor(Palette.text3).lineLimit(1)
        Spacer(minLength: 4)
        DoorMark()
      }
      .padding(.horizontal, 12).padding(.vertical, 10)
      .background(RoundedRectangle(cornerRadius: 13).fill(Palette.surface))
    }
    .buttonStyle(PressScale())
  }

  private var faces: some View {
    HStack(spacing: 8) {
      if inbox.on {
        Button(action: run.inbox) {
          // 2.1.0: who the unread are from (`unread_from`); none from an older server
          Face(icon: .inbox, label: tr("消息", "Messages"), number: "\(inbox.unread)", unit: tr("条未读", "unread"),
               dot: inbox.unread > 0 ? .bad : nil) { FaceRow(people: inbox.unreadFaces, max: 3) }
        }
        .buttonStyle(PressScale())
      }
      if let ai {
        Button(action: run.ai) {
          if let used = ai.usedPct {
            Face(icon: .orbit, label: tr("AI 额度", "AI allowance"), number: "\(used)", unit: tr("% 已用", "% used")) {
              BulletGauge(value: Double(used), max: 100, step: 25, majors: [50], tone: ai.low ? .mid : .text)
            }
          } else if let pct = ai.remainingPct {
            Face(icon: .orbit, label: tr("AI 额度", "AI allowance"), number: "\(pct)", unit: tr("% 剩余", "% left")) {
              BulletGauge(value: Double(pct), max: 100, step: 25, majors: [50], tone: pct < 20 ? .mid : .text)
            }
          } else {
            Face(icon: .orbit, label: "AI", number: ai.name ?? tr("未设置", "Not set"), dimmed: ai.name == nil) { Color.clear }
          }
        }
        .buttonStyle(PressScale())
      }
      if let a = session.audience {
        // 2.1.0 (`07-me`): who can see me, their faces; 共享给我的 stays a row of 我 below
        Button(action: run.audience) {
          Face(icon: .users, label: tr("共享", "Sharing"), number: "\(a.count)", unit: tr("人可看", "can see"), dimmed: a.count == 0) {
            FaceRow(people: a.people, max: 5)
          }
        }
        .buttonStyle(PressScale())
      } else if !session.viewable.isEmpty {
        Button(action: run.shared) {
          Face(icon: .users, label: tr("共享", "Shared"), number: "\(session.viewable.count)", unit: tr("人给我看", "people")) {
            HStack(spacing: -6) {
              ForEach(session.viewable.prefix(4)) { p in
                AvatarView(url: p.avatar, name: p.shownName, size: 24).overlay(Circle().stroke(Palette.surface, lineWidth: 1.5))
              }
            }
          }
        }
        .buttonStyle(PressScale())
      }
    }
  }

  private func loadAI() async {
    let choice = try? await session.api.send(.get(Endpoint.aiChoice), as: AIChoice.self)
    var list: AIProviderList?
    if let cur = choice?.options.first(where: { $0.current }), cur.key == "fallback", cur.spentCny == nil {
      list = try? await session.api.send(.get(Endpoint.aiProviders), as: AIProviderList.self)
    }
    ai = MeAIFace.of(choice: choice, list: list)
  }
}

/// Open 270° instrument dial for Pace of Aging (0.5×–1.5×, with 1.0× anchored at 12 o'clock).
struct BodyAgePaceDial<Center: View>: View {
  /// 0…1 along the 0.5×–1.5× scale.
  let fraction: Double
  let hasPace: Bool
  let tone: Tone
  let side: CGFloat
  @ViewBuilder var center: () -> Center
  @Environment(\.accessibilityReduceMotion) private var reduceMotion

  var body: some View {
    let arcW: CGFloat = 5.5, r = side / 2 - arcW / 2
    ZStack {
      // 270° background track from 7:30 (135°) clockwise to 4:30 (45°)
      Circle().trim(from: 0, to: 0.75)
        .stroke(Palette.track, style: StrokeStyle(lineWidth: 2, lineCap: .round))
        .rotationEffect(.degrees(135))
        .frame(width: r * 2, height: r * 2)

      // Precision tick scale inside the 270° arc (1.0× = index 20 at 12 o'clock)
      Canvas { ctx, size in
        let c = CGPoint(x: size.width / 2, y: size.height / 2)
        let steps = 40
        let outer = r - 8
        for i in 0...steps {
          let deg = -135.0 + (Double(i) / Double(steps)) * 270.0
          let a = Angle.degrees(deg - 90).radians
          let isAnchor = i == 20
          let isMajor = i % 10 == 0
          let len: CGFloat = isAnchor ? 11 : (isMajor ? 9.5 : 5)
          let lw: CGFloat = isAnchor ? 2 : (isMajor ? 1.4 : 0.9)
          let color = isAnchor ? Palette.text : (isMajor ? Palette.tickMajor : Palette.tick)
          var p = Path()
          p.move(to: CGPoint(x: c.x + cos(a) * outer, y: c.y + sin(a) * outer))
          p.addLine(to: CGPoint(x: c.x + cos(a) * (outer - len), y: c.y + sin(a) * (outer - len)))
          ctx.stroke(p, with: .color(color), lineWidth: lw)
        }
      }
      .frame(width: side, height: side)

      // Active pace arc from 0.5× up to the current pace
      Circle().trim(from: 0, to: hasPace ? max(0.008, fraction) * 0.75 : 0)
        .stroke(tone == .text ? Palette.text : tone.color, style: StrokeStyle(lineWidth: arcW, lineCap: .round))
        .rotationEffect(.degrees(135))
        .frame(width: r * 2, height: r * 2)
        .opacity(hasPace ? 1 : 0)
        .animation(reduceMotion ? nil : .spring(response: 0.6, dampingFraction: 0.9), value: fraction)

      center()

      // Scale endpoints at the bottom opening
      VStack {
        Spacer(minLength: 0)
        HStack {
          Text("0.5×")
          Spacer()
          Text("1.5×")
        }
        .font(Typo.axis)
        .foregroundColor(Palette.text3)
        .padding(.horizontal, side * 0.14)
        .padding(.bottom, side * 0.03)
      }
      .frame(width: side, height: side)
      .accessibilityHidden(true)
    }
    .frame(width: side, height: side)
  }
}

/// 2×2 matrix of the top four body-age contributors right beneath the dial.
private struct MeBodyAgeFactors: View {
  let summary: MeBodyAgeSummary
  let open: () -> Void

  private let columns = [GridItem(.flexible(), spacing: 8), GridItem(.flexible(), spacing: 8)]

  var body: some View {
    VStack(alignment: .leading, spacing: 8) {
      HStack {
        Text(tr("核心影响因子", "Key factors"))
          .font(.system(size: 12, weight: .semibold)).tracking(0.4).foregroundColor(Palette.text2)
        Spacer(minLength: 8)
        Button(action: open) {
          HStack(spacing: 3) {
            Text(tr("全部 \(summary.totalContributors) 项", "All \(summary.totalContributors)"))
              .font(.system(size: 12, weight: .medium)).foregroundColor(Palette.text2)
            DoorMark()
          }
          .contentShape(Rectangle())
        }
        .buttonStyle(PressScale())
      }
      LazyVGrid(columns: columns, spacing: 8) {
        ForEach(summary.topContributors) { item in
          MeBodyAgeFactorTile(item: item, scale: summary.scale, open: open)
        }
      }
    }
  }
}

/// One compact factor tile: label, signed impact in years, measured reading, and a zero-centered divergence bar.
private struct MeBodyAgeFactorTile: View {
  let item: BodyAgeModel.Contributor
  let scale: Double
  let open: () -> Void

  var body: some View {
    Button(action: open) {
      VStack(alignment: .leading, spacing: 5) {
        HStack(alignment: .firstTextBaseline, spacing: 4) {
          Text(item.label)
            .font(.system(size: 12.5, weight: .medium)).foregroundColor(Palette.text)
            .lineLimit(1).minimumScaleFactor(0.85)
          Spacer(minLength: 4)
          Text(tr("\(BodyAgeModel.signed(item.years))年", "\(BodyAgeModel.signed(item.years)) y"))
            .font(.system(size: 13, weight: .semibold).monospacedDigit())
            .foregroundColor(item.tone == .text ? Palette.text2 : item.tone.color)
            .fixedSize()
        }
        Text(item.value ?? (item.partial ? tr("记录可能不全", "May be incomplete") : "—"))
          .font(.system(size: 11).monospacedDigit()).foregroundColor(Palette.text2)
          .lineLimit(1).minimumScaleFactor(0.85)
        MeFactorDiffBar(fraction: max(-1, min(1, item.years / scale)), tone: item.tone)
          .padding(.top, 1)
      }
      .padding(.horizontal, 11).padding(.vertical, 9)
      .frame(maxWidth: .infinity, alignment: .leading)
      .background(RoundedRectangle(cornerRadius: 13).fill(Palette.surface))
      .contentShape(RoundedRectangle(cornerRadius: 13))
    }
    .buttonStyle(PressScale())
    .accessibilityElement(children: .combine)
  }
}

/// Zero-centered divergence bar with a crisp hairline track and centre anchor tick (left = younger, right = older).
private struct MeFactorDiffBar: View {
  let fraction: Double
  let tone: Tone

  var body: some View {
    GeometryReader { g in
      let half = g.size.width / 2
      let w = min(half, abs(fraction) * half)
      ZStack(alignment: .leading) {
        Rectangle().fill(Palette.track).frame(height: 1.5)
        if w > 0.5 {
          Capsule()
            .fill(tone == .text ? Palette.text3 : tone.color)
            .frame(width: max(3, w), height: 3.5)
            .offset(x: fraction >= 0 ? half : half - max(3, w))
        }
        Rectangle().fill(Palette.tickMajor).frame(width: 1, height: 7).offset(x: half - 0.5)
      }
      .frame(maxHeight: .infinity)
    }
    .frame(height: 7)
    .accessibilityHidden(true)
  }
}
