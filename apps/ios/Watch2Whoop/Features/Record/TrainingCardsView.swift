import SwiftUI

// 动作库 → 训练卡片 (docs/training-cards.md section 8, prototype docs/training-cards/prototype.html, flag `training_cards`):
// the user's cards under who they came from, one card in its two phases, and putting it into the weekly plan. Numbers,
// names and short labels only; making a card is a conversation with the user's AI (the button at the end of the list).

/// The door on the exercise library's first screen: one row under the search field, with the number of cards.
struct TrainingCardsDoor: View {
  let count: Int?
  let action: () -> Void

  var body: some View {
    Button(action: action) {
      HStack(spacing: 14) {
        Icon(.copy, size: 20).foregroundColor(Palette.text)
          .frame(width: 44, height: 44)
          .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Palette.surface2))
        VStack(alignment: .leading, spacing: 2) {
          Text(tr("训练卡片", "Training cards")).font(.system(size: 18, weight: .medium)).foregroundColor(Palette.text)
          Text(tr("热身 + 训练的整套组合", "Warm-up + training, as one set")).font(.system(size: 14)).foregroundColor(Palette.text2).lineLimit(1)
        }
        Spacer(minLength: 4)
        if let count { Text("\(count)").font(.system(size: 19, weight: .medium)).monospacedDigit().foregroundColor(Palette.text2) }
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
      .padding(.horizontal, 16).padding(.vertical, 14)
      .background(RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous).fill(Palette.surface))
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
    .accessibilityLabel(count.map { tr("训练卡片，\($0) 张", "Training cards, \($0)") } ?? tr("训练卡片", "Training cards"))
  }
}

/// The list: cards grouped by creator, the weekday badge of the ones in the weekly plan.
struct TrainingCardsView: View {
  let nav: TrainingNav
  @State private var cards: [TrainingCardSummary]?
  @State private var failed: String?

  private static var askPrompt: String {
    tr("帮我把一个跟练视频或图文做成训练卡片，我把截图发给你", "Help me turn a follow-along video or post into a training card. I'll send you the screenshots")
  }

  var body: some View {
    TrainingPage(nav: nav, title: tr("训练卡片", "Training cards")) {
      if let cards {
        VStack(alignment: .leading, spacing: 8) {
          if cards.isEmpty {
            EmptyNote(text: tr("还没有训练卡片。把跟练视频的截图或图文发给 Jarvis，说「做成训练卡片」，它会认出动作和组数。", "No training cards yet. Send Jarvis screenshots of a follow-along video or post and say “make a training card”."))
              .padding(.top, 40)
          }
          ForEach(TrainingCardGroup.groups(cards)) { g in
            HStack(alignment: .firstTextBaseline, spacing: 6) {
              Text(g.title).font(Typo.section).foregroundColor(Palette.text2)
              if !g.platformName.isEmpty { Text(g.platformName).font(Typo.caption).foregroundColor(Palette.text3) }
            }
            .padding(.top, 8).padding(.horizontal, 2)
            .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader)
            SheetRows {
              ForEach(Array(g.cards.enumerated()), id: \.element.id) { i, c in
                if i > 0 { RowDivider(inset: 0) }
                row(c)
              }
            }
          }
          AskJarvisButton(title: tr("让 Jarvis 从视频或图文做一张", "Ask Jarvis to make one from a post"), prompt: Self.askPrompt, ask: nav.ask)
            .padding(.top, 6)
        }
      } else if let failed {
        RetryNote(text: failed, retry: reload)
      } else {
        EmptyNote(text: "…")
      }
    }
    .task { await load() }
  }

  private func row(_ c: TrainingCardSummary) -> some View {
    NavigationLink { TrainingCardView(nav: nav, id: c.id, title: c.title, changed: reload) } label: {
      HStack(spacing: 8) {
        VStack(alignment: .leading, spacing: 3) {
          HStack(spacing: 6) {
            Text(c.title).font(Typo.bodyStrong).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
            ForEach(c.inPlan) { p in Badge(label: p.weekday, tone: .good) }
          }
          Text(c.subtitle).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(2).multilineTextAlignment(.leading)
        }
        Spacer(minLength: 4)
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
      .padding(.vertical, 11)
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
  }

  private func reload() { Task { await load() } }

  private func load() async {
    failed = nil
    do {
      cards = try await nav.store.trainingCards()
    } catch {
      if cards == nil { failed = TrainingStore.message(error) } else { nav.say(Toast(TrainingStore.message(error))) }
    }
  }
}

/// One card: where it came from, what to know before planning it, the warm-up and the training, its sets per muscle group.
struct TrainingCardView: View {
  let nav: TrainingNav
  let id: Int
  let title: String
  /// The list reloads (a weekday badge changed, the card went).
  let changed: () -> Void
  @Environment(\.dismiss) private var dismiss
  @Environment(\.openURL) private var openURL
  @State private var card: TrainingCardDetail?
  @State private var failed: String?
  @State private var asking: Ask?

  private enum Ask: String, Identifiable {
    case delete, unplan
    var id: String { rawValue }
  }

  var body: some View {
    TrainingPage(nav: nav, title: tr("训练卡片", "Training card")) {
      if let c = card {
        content(c)
      } else if let failed {
        RetryNote(text: failed, retry: reload)
      } else {
        EmptyNote(text: "…")
      }
    }
    .task { await load() }
    .confirmationDialog(askTitle, isPresented: Binding(get: { asking != nil }, set: { if !$0 { asking = nil } }),
                        titleVisibility: .visible, presenting: asking) { a in
      switch a {
      case .delete: Button(tr("删除卡片", "Delete card"), role: .destructive) { delete() }
      case .unplan: Button(tr("移出周计划", "Remove from the plan"), role: .destructive) { unplan() }
      }
      Button(tr("取消", "Cancel"), role: .cancel) {}
    }
  }

  private var askTitle: String {
    switch asking {
    case .unplan: return tr("把「\(title)」移出周计划？卡片还在。", "Remove “\(title)” from the weekly plan? The card stays.")
    default: return tr("删掉「\(title)」？已经排进计划的训练不受影响。", "Delete “\(title)”? What is already in the plan stays.")
    }
  }

  private func content(_ c: TrainingCardDetail) -> some View {
    VStack(alignment: .leading, spacing: 12) {
      VStack(alignment: .leading, spacing: 6) {
        Text(c.title).font(.system(size: 22, weight: .semibold)).foregroundColor(Palette.text).fixedSize(horizontal: false, vertical: true)
        if c.attribution != nil || c.sourceURL != nil { source(c) }
      }
      checks(c)
      if let n = c.notes { Text(n).font(Typo.caption).foregroundColor(Palette.text2).fixedSize(horizontal: false, vertical: true) }
      if !c.warmup.isEmpty {
        phase(tr("热身组合", "Warm-up"), tr("\(c.warmup.count) 个动作", "\(c.warmup.count) exercises"), c.warmup)
      }
      phase(tr("训练组合", "Training"), tr("\(c.main.count) 个动作 · \(c.mainSets) 组", "\(c.main.count) exercises · \(c.mainSets) sets"), c.main)
      if !c.setsByGroup.isEmpty {
        WrapLayout(spacing: 6) {
          ForEach(c.setsByGroup) { g in Badge(label: tr("\(g.name) \(g.sets) 组", "\(g.name) \(g.sets) sets")) }
        }
      }
      NavigationLink { CardToPlanView(nav: nav, card: c, done: { reload(); changed() }) } label: {
        Text(tr("排进周计划", "Add to weekly plan")).font(Typo.bodyStrong).foregroundColor(Palette.onAccent)
          .frame(maxWidth: .infinity, minHeight: 48)
          .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Palette.accent))
      }
      .buttonStyle(PressScale())
      if !c.inPlan.isEmpty {
        let days = c.inPlan.map(\.weekday).joined(separator: tr("、", ", "))
        SecondaryButton(title: tr("移出周计划（\(days)）", "Remove from the plan (\(days))"), background: Palette.inSheet) { asking = .unplan }
      }
      SecondaryButton(icon: .trash, title: tr("删除卡片", "Delete card"), tone: .bad, background: Palette.inSheet) { asking = .delete }
    }
  }

  private func source(_ c: TrainingCardDetail) -> some View {
    HStack(spacing: 6) {
      if let a = c.attribution { Text(a).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(2) }
      if let url = c.sourceURL {
        Button { openURL(url) } label: {
          HStack(spacing: 4) {
            Icon(.link, size: 11)
            Text(tr("原帖", "Post")).font(Typo.label)
          }
          .foregroundColor(Palette.text2)
          .padding(.vertical, 3).padding(.horizontal, 8)
          .background(Capsule().fill(Palette.surface2))
          .frame(minHeight: 28).contentShape(Rectangle())
        }
        .buttonStyle(PressScale())
        .accessibilityLabel(tr("打开原帖", "Open the post"))
      }
    }
  }

  @ViewBuilder private func checks(_ c: TrainingCardDetail) -> some View {
    if !c.banned.isEmpty {
      let names = c.banned.map(\.name).joined(separator: tr("、", ", "))
      Banner(text: tr("有 \(c.banned.count) 个禁用动作（\(names)）。排进计划时会拦住，或者换成安全的替代动作。", "\(c.banned.count) banned (\(names)). The plan refuses it, or swaps in a safe alternative."), tone: .bad)
    }
    if !c.unresolved.isEmpty {
      let names = c.unresolved.joined(separator: tr("、", ", "))
      Banner(text: tr("动作库里没有：\(names)。可以让 Jarvis 换成库里的动作。", "Not in the library: \(names). Jarvis can swap in a library exercise."), tone: .mid)
    }
  }

  private func phase(_ name: String, _ note: String, _ items: [TrainingCardDetail.Item]) -> some View {
    VStack(alignment: .leading, spacing: 8) {
      HStack(alignment: .firstTextBaseline, spacing: 6) {
        Text(name).font(Typo.section).foregroundColor(Palette.text2)
        Text(note).font(Typo.caption).foregroundColor(Palette.text3)
      }
      .padding(.top, 4).padding(.horizontal, 2)
      .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader)
      SheetRows {
        ForEach(Array(items.enumerated()), id: \.element.id) { i, x in
          if i > 0 { RowDivider(inset: 0) }
          if let slug = x.slug {
            NavigationLink { ExerciseDetailView(nav: nav, slug: slug) } label: { itemRow(x, door: true) }
              .buttonStyle(PressScale())
          } else {
            itemRow(x, door: false)
          }
        }
      }
    }
  }

  private func itemRow(_ x: TrainingCardDetail.Item, door: Bool) -> some View {
    HStack(spacing: 8) {
      Text(x.name).font(Typo.body).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
      if x.slug == nil { Badge(label: tr("库里没有", "Not in library"), tone: .mid) } else { ExerciseStatusBadge(status: x.status) }
      Spacer(minLength: 4)
      Text(x.setsText).font(Typo.body).monospacedDigit().foregroundColor(Palette.text2).lineLimit(1)
      Icon(.chevronRight, size: 14).foregroundColor(Palette.text3).opacity(door ? 1 : 0)
    }
    .padding(.vertical, 11)
    .contentShape(Rectangle())
  }

  private func reload() { Task { await load() } }

  private func load() async {
    failed = nil
    do {
      guard let c = try await nav.store.trainingCard(id) else {
        failed = tr("暂无", "None")
        return
      }
      card = c
    } catch {
      if card == nil { failed = TrainingStore.message(error) } else { nav.say(Toast(TrainingStore.message(error))) }
    }
  }

  private func delete() {
    Task {
      if let error = await nav.store.deleteCard(id) {
        nav.say(Toast(error))
        return
      }
      nav.say(Toast(tr("已删除", "Deleted")))
      changed()
      dismiss()
    }
  }

  private func unplan() {
    Task {
      if let error = await nav.store.removeCardFromPlan(id) {
        nav.say(Toast(error))
        return
      }
      nav.say(Toast(tr("已移出周计划", "Removed from the plan")))
      changed()
      await load()
    }
  }
}

/// 排进周计划: a weekday every week or one date, instead of that day's training or next to it.
struct CardToPlanView: View {
  let nav: TrainingNav
  let card: TrainingCardDetail
  let done: () -> Void
  @Environment(\.dismiss) private var dismiss
  @State private var form: CardPlanForm
  @State private var busy = false

  init(nav: TrainingNav, card: TrainingCardDetail, done: @escaping () -> Void) {
    self.nav = nav
    self.card = card
    self.done = done
    // opens on the weekday that already holds the card, so "replace" refreshes it
    _form = State(initialValue: CardPlanForm(dayOfWeek: card.inPlan.first?.dayOfWeek))
  }

  var body: some View {
    TrainingPage(nav: nav, title: tr("排进周计划", "Add to weekly plan")) {
      VStack(alignment: .leading, spacing: 12) {
        Text(card.title).font(Typo.bodyStrong).foregroundColor(Palette.text).fixedSize(horizontal: false, vertical: true)
        SegmentedControl(items: [(CardPlanForm.Scope.weekly, tr("每周固定", "Every week")), (CardPlanForm.Scope.day, tr("只排一天", "One day"))],
                         selection: $form.scope)
        SheetRows {
          if form.scope == .weekly {
            ForEach(1...7, id: \.self) { d in
              if d > 1 { RowDivider(inset: 0) }
              option(title: ExerciseVocab.weekday(d), subtitle: holds(CardPlanForm.planned(nav.store.week, dayOfWeek: d)), on: form.dayOfWeek == d) { form.dayOfWeek = d }
            }
          } else {
            ForEach(Array(CardPlanForm.days(from: nav.store.today).enumerated()), id: \.element) { i, d in
              if i > 0 { RowDivider(inset: 0) }
              option(title: "\(ExerciseVocab.weekday(RecordDay.weekday(d))) · \(RecordDay.short(d))",
                     subtitle: CardPlanForm.planned(nav.store.week, date: d).map(holds) ?? "", on: form.day == d) { form.day = d }
            }
          }
        }
        SegmentedControl(items: [(CardPlanForm.Mode.replace, tr("替换当天训练", "Replace that day")), (CardPlanForm.Mode.add, tr("加在后面", "Add after it"))],
                         selection: $form.mode)
        if !card.banned.isEmpty {
          SheetRows { ToggleRow(title: tr("换掉禁用动作", "Swap banned exercises"), subtitle: swaps, isOn: $form.swapBanned) }
        }
        PrimaryButton(title: buttonTitle, busy: busy) { submit() }
      }
    }
  }

  private var buttonTitle: String {
    if busy { return tr("排入中…", "Adding…") }
    return form.target.map { tr("排到\($0)", "Add to \($0)") } ?? tr("排进周计划", "Add to weekly plan")
  }

  /// "Upright row → Lateral raise" for each banned exercise; the name alone when the server has no alternative.
  private var swaps: String {
    card.banned.map { b in b.alternative.map { "\(b.name) → \($0)" } ?? b.name }.joined(separator: tr("、", ", "))
  }

  private func holds(_ names: [String]) -> String {
    names.isEmpty ? tr("休息日", "Rest day") : names.joined(separator: " / ")
  }

  private func option(title: String, subtitle: String, on: Bool, action: @escaping () -> Void) -> some View {
    Button(action: action) {
      HStack(spacing: 10) {
        Icon(.circleCheck, size: 18).foregroundColor(Palette.good).opacity(on ? 1 : 0)
        VStack(alignment: .leading, spacing: 2) {
          Text(title).font(Typo.body).foregroundColor(Palette.text).multilineTextAlignment(.leading)
          if !subtitle.isEmpty { Text(subtitle).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(2).multilineTextAlignment(.leading) }
        }
        Spacer(minLength: 0)
      }
      .padding(.vertical, 10)
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
    .accessibilityAddTraits(on ? .isSelected : [])
  }

  private func submit() {
    let req = form.request(hasBanned: !card.banned.isEmpty)
    guard let body = req.body else {
      if let e = req.error { nav.say(Toast(e)) }
      return
    }
    let target = form.target ?? ""
    busy = true
    Task {
      let error = await nav.store.addCardToPlan(card.id, body: body)
      busy = false
      if let error {
        nav.say(Toast(error))
      } else {
        nav.say(Toast(tr("已排到\(target)", "Added to \(target)")))
        done()
        dismiss()
      }
    }
  }
}
