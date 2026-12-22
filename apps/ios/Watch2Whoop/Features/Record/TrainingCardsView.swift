import SwiftUI

// 跟练 (docs/training-cards.md section 8, prototype docs/training-cards/prototype.html, flag `training_cards`): a creator
// with their plans and combos, following a plan, one combo in its two phases, and putting a combo into the weekly plan.
// Names, numbers and short labels only; making a combo is a conversation with the user's AI.

/// A section title on a sheet, with a quiet note next to it.
@MainActor private func sheetSection(_ title: String, _ note: String = "") -> some View {
  HStack(alignment: .firstTextBaseline, spacing: 6) {
    Text(title).font(Typo.section).foregroundColor(Palette.text2)
    if !note.isEmpty { Text(note).font(Typo.caption).foregroundColor(Palette.text3) }
  }
  .padding(.top, 4).padding(.horizontal, 2)
  .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader)
}

/// One creator: the plans they recommend (which combos a week, in which order), then their combos by body part.
struct CreatorView: View {
  let nav: TrainingNav
  /// The server's key of the creator's name.
  let key: String
  /// The body part the combos are filtered by ("" = all).
  @State private var group = ""
  @Environment(\.openURL) private var openURL

  var body: some View {
    let c = nav.store.follow?.creator(key)
    TrainingPage(nav: nav, title: tr("跟练博主", "Creator")) {
      if let c {
        content(c)
      } else {
        EmptyNote(text: nav.store.follow == nil ? "…" : tr("暂无", "None"))
      }
    }
    .task { if nav.store.follow == nil { await nav.store.reloadFollow() } }
  }

  private func content(_ c: FollowCreator) -> some View {
    VStack(alignment: .leading, spacing: 12) {
      HStack(spacing: 12) {
        CreatorAvatar(letter: c.initial, side: 56, background: Palette.inSheet)
        VStack(alignment: .leading, spacing: 3) {
          Text(c.name).font(.system(size: 22, weight: .semibold)).foregroundColor(Palette.text).lineLimit(2)
          Text(c.subtitle).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(1)
        }
        Spacer(minLength: 4)
        if c.following { Badge(label: tr("正在跟练", "Following"), tone: .good) }
        if nav.store.follow?.importing != nil {
          // the followed-creator record: platform, profile link, reminder
          NavigationLink { CreatorEditView(nav: nav, creator: c, pushed: true) } label: {
            Text(c.record == nil ? tr("关注", "Follow") : tr("编辑", "Edit")).font(Typo.bodyStrong).foregroundColor(Palette.text)
              .padding(.horizontal, 12).frame(minHeight: 44).contentShape(Rectangle())
          }
          .buttonStyle(PressScale())
        }
      }
      if let limits = nav.store.follow?.importing { posts(c, limits) }
      if !c.plans.isEmpty {
        sheetSection(tr("训练计划", "Plans"), tr("博主推荐的频率和顺序", "The creator's days and order"))
        SheetRows {
          ForEach(Array(c.plans.enumerated()), id: \.element.id) { i, p in
            if i > 0 { RowDivider(inset: 0) }
            planRow(c, p)
          }
        }
      }
      sheetSection(tr("训练组合", "Combos"))
      if c.groups.count > 1 {
        WrapLayout(spacing: 6) {
          ToggleChip(title: tr("全部", "All"), on: group.isEmpty) { group = "" }
          ForEach(c.groups, id: \.self) { g in
            ToggleChip(title: CardGroups.name(g), on: group == g) { group = g }
          }
        }
      }
      let cards = c.combos(group: group)
      if cards.isEmpty {
        EmptyNote(text: tr("暂无", "None"))
      } else {
        SheetRows {
          ForEach(Array(cards.enumerated()), id: \.element.id) { i, card in
            if i > 0 { RowDivider(inset: 0) }
            comboRow(card)
          }
        }
      }
    }
  }

  /// Flag `card_import`: the door to adding a post, and the reminder to look for new ones (the profile opens on the
  /// phone; the server never reads it).
  @ViewBuilder private func posts(_ c: FollowCreator, _ limits: ImportLimits) -> some View {
    if let r = c.record, r.due { Banner(text: r.dueNote, tone: .mid) }
    NavigationLink { AddPostView(nav: nav, creator: c, limits: limits) } label: {
      HStack(spacing: 8) {
        Icon(.plus, size: 18)
        Text(tr("导入新帖子", "Import a post")).font(Typo.bodyStrong)
      }
      .foregroundColor(Palette.onAccent)
      .frame(maxWidth: .infinity, minHeight: 48)
      .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Palette.accent))
    }
    .buttonStyle(PressScale())
    if let url = c.record?.profileURL {
      SecondaryButton(icon: .externalLink, title: tr("去主页看看", "Open the profile"), background: Palette.inSheet) { openURL(url) }
    }
    if let r = c.record, r.due {
      SecondaryButton(icon: .check, title: tr("看过了，没有新的", "Looked, nothing new"), background: Palette.inSheet) { looked(r.id) }
    }
  }

  private func looked(_ id: Int) {
    Task {
      if let error = await nav.store.creatorChecked(id) {
        nav.say(Toast(error))
      } else {
        nav.say(Toast(tr("好，下次再提醒你", "Noted. I'll remind you next time")))
      }
    }
  }

  private func planRow(_ c: FollowCreator, _ p: CreatorPlan) -> some View {
    NavigationLink { FollowPlanView(nav: nav, creator: c.name, plan: p) } label: {
      HStack(spacing: 8) {
        VStack(alignment: .leading, spacing: 3) {
          HStack(spacing: 6) {
            Text(p.name).font(Typo.bodyStrong).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
            if p.following { Badge(label: tr("正在跟练", "Following"), tone: .good) }
          }
          Text(p.subtitle).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(2).multilineTextAlignment(.leading)
        }
        Spacer(minLength: 4)
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
      .padding(.vertical, 12)
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
  }

  private func comboRow(_ card: TrainingCardSummary) -> some View {
    NavigationLink { TrainingCardView(nav: nav, id: card.id, title: card.title, root: false) } label: {
      HStack(spacing: 10) {
        // the cover of the video the combo was read from, when this phone keeps one
        if let still = nav.store.clips?.still(card: card.id, slug: TrainingClipStore.cover) { ClipThumb(url: still, icon: .video) }
        VStack(alignment: .leading, spacing: 3) {
          HStack(spacing: 6) {
            Text(card.title).font(Typo.bodyStrong).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
            ForEach(card.inPlan) { p in Badge(label: p.weekday, tone: .good) }
          }
          Text(card.subtitle).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(2).multilineTextAlignment(.leading)
        }
        Spacer(minLength: 4)
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
      .padding(.vertical, 12)
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
  }
}

/// 跟练这套计划: the plan's combos on weekdays (each weekday can take another combo or rest), then the weekly plan
/// becomes this plan.
struct FollowPlanView: View {
  let nav: TrainingNav
  let creator: String
  let plan: CreatorPlan
  @State private var form: FollowPlanForm
  @State private var busy = false

  init(nav: TrainingNav, creator: String, plan: CreatorPlan) {
    self.nav = nav
    self.creator = creator
    self.plan = plan
    _form = State(initialValue: FollowPlanForm(plan: plan))
  }

  var body: some View {
    TrainingPage(nav: nav, title: tr("跟练这套计划", "Follow this plan")) {
      VStack(alignment: .leading, spacing: 12) {
        VStack(alignment: .leading, spacing: 4) {
          Text(plan.name).font(.system(size: 22, weight: .semibold)).foregroundColor(Palette.text).fixedSize(horizontal: false, vertical: true)
          Text(tr("来自 \(creator) · 每周 \(plan.perWeek) 练", "From \(creator) · \(plan.perWeek) days a week")).font(Typo.caption).foregroundColor(Palette.text2)
        }
        if let n = plan.notes { Text(n).font(Typo.caption).foregroundColor(Palette.text2).fixedSize(horizontal: false, vertical: true) }
        SheetRows {
          ForEach(1...7, id: \.self) { d in
            if d > 1 { RowDivider(inset: 0) }
            dayRow(d)
          }
        }
        SheetRows {
          ToggleRow(title: tr("换掉禁用动作", "Swap banned exercises"),
                    subtitle: tr("有禁用动作时换成安全的替代动作", "A banned exercise is swapped for a safe alternative"), isOn: $form.swapBanned)
        }
        PrimaryButton(title: busy ? tr("排入中…", "Adding…") : tr("开始跟练，排进每周", "Start following"), busy: busy) { submit() }
        Text(tr("点某一天可以换成别的组合或休息。会替换现在每周的训练安排，之后随时能换别的计划。", "Tap a day to give it another combo or a rest. This replaces the current weekly plan; you can switch to another plan any time."))
          .font(Typo.label).foregroundColor(Palette.text3).fixedSize(horizontal: false, vertical: true)
      }
    }
  }

  /// A weekday: the combo it trains or a rest; the menu gives it another combo of the plan (the two swap days) or a rest.
  private func dayRow(_ d: Int) -> some View {
    let i = form.index(on: d)
    let title = i.map { plan.days[$0].title } ?? tr("休息", "Rest")
    return Menu {
      ForEach(plan.days.indices, id: \.self) { k in
        Button { form.put(k, on: d) } label: { Text(plan.days[k].title) }
      }
      if form.canRest(d) { Button { form.rest(d) } label: { Text(tr("休息", "Rest")) } }
    } label: {
      HStack(spacing: 10) {
        Text(ExerciseVocab.weekday(d)).font(Typo.body).foregroundColor(Palette.text2).frame(minWidth: 44, alignment: .leading)
        Text(title).font(i == nil ? Typo.body : Typo.bodyStrong).foregroundColor(i == nil ? Palette.text3 : Palette.text)
          .lineLimit(2).multilineTextAlignment(.leading)
        Spacer(minLength: 4)
        Icon(.chevronDown, size: 14).foregroundColor(Palette.text3)
      }
      .padding(.vertical, 12)
      .frame(minHeight: 44)
      .contentShape(Rectangle())
    }
    .accessibilityLabel("\(ExerciseVocab.weekday(d)) \(title)")
  }

  private func submit() {
    let req = form.request()
    guard let body = req.body else {
      if let e = req.error { nav.say(Toast(e)) }
      return
    }
    busy = true
    Task {
      let error = await nav.store.followPlan(plan.id, body: body)
      busy = false
      if let error {
        nav.say(Toast(error))
      } else {
        nav.finish(Toast(tr("已开始跟练，每周 \(plan.perWeek) 练", "Following: \(plan.perWeek) days a week")))
      }
    }
  }
}

/// One combo: where it came from, what to know before planning it, the warm-up and the training (each exercise opens the
/// creator's explanation), its sets per muscle group; 「排进周计划」 stays at the bottom.
struct TrainingCardView: View {
  let nav: TrainingNav
  let id: Int
  let title: String
  /// The first page of its sheet (opened from 我的组合): deleting it closes the sheet.
  var root = true
  @Environment(\.dismiss) private var dismiss
  @Environment(\.openURL) private var openURL
  @State private var card: TrainingCardDetail?
  @State private var failed: String?
  @State private var asking: Ask?

  private enum Ask: String, Identifiable {
    case delete, unplan
    var id: String { rawValue }
  }

  private var name: String { card?.title ?? title }

  var body: some View {
    TrainingPage(nav: nav, title: tr("训练组合", "Combo")) {
      if let c = card {
        content(c)
      } else if let failed {
        RetryNote(text: failed, retry: reload)
      } else {
        EmptyNote(text: "…")
      }
    }
    .safeAreaInset(edge: .bottom) {
      if let c = card { planButton(c) }
    }
    .task { await load() }
    .confirmationDialog(askTitle, isPresented: Binding(get: { asking != nil }, set: { if !$0 { asking = nil } }),
                        titleVisibility: .visible, presenting: asking) { a in
      switch a {
      case .delete: Button(tr("删除组合", "Delete combo"), role: .destructive) { delete() }
      case .unplan: Button(tr("移出周计划", "Remove from the plan"), role: .destructive) { unplan() }
      }
      Button(tr("取消", "Cancel"), role: .cancel) {}
    }
  }

  private var askTitle: String {
    switch asking {
    case .unplan: return tr("把「\(name)」移出周计划？组合还在。", "Remove “\(name)” from the weekly plan? The combo stays.")
    default: return tr("删掉「\(name)」？已经排进计划的训练不受影响。", "Delete “\(name)”? What is already in the plan stays.")
    }
  }

  private func planButton(_ c: TrainingCardDetail) -> some View {
    NavigationLink { CardToPlanView(nav: nav, card: c, done: reload) } label: {
      Text(tr("排进周计划", "Add to weekly plan")).font(Typo.bodyStrong).foregroundColor(Palette.onAccent)
        .frame(maxWidth: .infinity, minHeight: 48)
        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Palette.accent))
    }
    .buttonStyle(PressScale())
    .padding(.horizontal, Metrics.gutter).padding(.top, 8).padding(.bottom, 8)
    .background(Palette.sheet)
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
        phase(c, tr("热身组合", "Warm-up"), tr("\(c.warmup.count) 个动作", "\(c.warmup.count) exercises"), c.warmup)
      }
      phase(c, tr("训练组合", "Training"), tr("\(c.main.count) 个动作 · \(c.mainSets) 组", "\(c.main.count) exercises · \(c.mainSets) sets"), c.main)
      if !c.setsByGroup.isEmpty {
        WrapLayout(spacing: 6) {
          ForEach(c.setsByGroup) { g in Badge(label: tr("\(g.name) \(g.sets) 组", "\(g.name) \(g.sets) sets")) }
        }
      }
      if !c.inPlan.isEmpty {
        let days = c.inPlan.map(\.weekday).joined(separator: tr("、", ", "))
        SecondaryButton(title: tr("移出周计划（\(days)）", "Remove from the plan (\(days))"), background: Palette.inSheet) { asking = .unplan }
      }
      SecondaryButton(icon: .trash, title: tr("删除组合", "Delete combo"), tone: .bad, background: Palette.inSheet) { asking = .delete }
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

  private func phase(_ c: TrainingCardDetail, _ name: String, _ note: String, _ items: [TrainingCardDetail.Item]) -> some View {
    VStack(alignment: .leading, spacing: 8) {
      sheetSection(name, note)
      SheetRows {
        ForEach(Array(items.enumerated()), id: \.element.id) { i, x in
          if i > 0 { RowDivider(inset: 0) }
          if let slug = x.slug {
            // the creator's explanation; in the user's own combo, of the combo the exercise was taken from
            let at = c.explained(x)
            NavigationLink { CardExplainView(nav: nav, cardId: at.card, slug: slug, row: at.row) } label: { itemRow(c, x, door: true) }
              .buttonStyle(PressScale())
          } else {
            itemRow(c, x, door: false)
          }
        }
      }
    }
  }

  private func itemRow(_ c: TrainingCardDetail, _ x: TrainingCardDetail.Item, door: Bool) -> some View {
    HStack(spacing: 10) {
      if let slug = x.slug, let still = nav.store.clips?.still(card: x.from?.cardId ?? c.id, slug: slug) {
        ClipThumb(url: still, icon: .video)
      } else {
        PlanExerciseThumb(thumb: nil, primary: x.primaryMuscles, secondary: [], base: nav.store.api.baseURL,
                          sex: nav.store.muscle?.sex ?? "male", side: 44)
      }
      VStack(alignment: .leading, spacing: 2) {
        HStack(spacing: 6) {
          Text(x.name).font(Typo.body).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
          if x.slug == nil { Badge(label: tr("库里没有", "Not in library"), tone: .mid) } else { ExerciseStatusBadge(status: x.status) }
        }
        if let cue = x.cues.first { Text(cue).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(1) }
        // the user's own combo: whose combo the exercise was taken from
        if let from = x.from, !from.creator.isEmpty { Text(from.creator).font(Typo.label).foregroundColor(Palette.text3).lineLimit(1) }
      }
      Spacer(minLength: 4)
      Text(x.setsText).font(Typo.body).monospacedDigit().foregroundColor(Palette.text2).lineLimit(1)
      Icon(.chevronRight, size: 14).foregroundColor(Palette.text3).opacity(door ? 1 : 0)
    }
    .padding(.vertical, 10)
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
      let done = Toast(tr("已删除", "Deleted"))
      if root {
        nav.finish(done)
      } else {
        nav.say(done)
        dismiss()
      }
    }
  }

  private func unplan() {
    Task {
      if let error = await nav.store.removeCardFromPlan(id) {
        nav.say(Toast(error))
        return
      }
      nav.say(Toast(tr("已移出周计划", "Removed from the plan")))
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
