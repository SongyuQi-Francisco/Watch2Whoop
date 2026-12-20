import SwiftUI

/// 跟练 (docs/training-cards.md section 8, flag `training_cards`), pushed from the third face of 记录 → 训练: the creators
/// the user trains along with (name, platform, combos, days a week, body parts, who the week follows), then the user's
/// own combos, then the question that builds a new one with Jarvis. The exercise library stays reachable from the last
/// row (restrictions and custom exercises are managed there). A creator and a combo open as sheets. With `card_import`
/// on, a creator whose reminder is due says so, and 「添加博主」 follows a new one (posts are added on the creator's page).
struct FollowPage: View {
  @ObservedObject var store: TrainingStore
  @Binding var toast: Toast?
  /// A page and the door it grows out of (`.zoomDoor`).
  let push: (RecordRoute, String?) -> Void
  @State private var sheet: TrainingSheet?

  /// The request Jarvis gets for a combo of the user's own; the user finishes the sentence in the chat.
  static var comboPrompt: String {
    tr("帮我拼一套自己的训练组合：从我跟练的博主的组合里挑动作，先问我想练哪些部位、想要哪几位博主的哪些动作", "Help me build my own combo from the exercises of the creators I follow. Ask me first which body parts and whose exercises I want")
  }

  /// The request that turns a creator's post into a combo.
  static var postPrompt: String {
    tr("帮我把一条跟练视频或图文做成训练组合，我把截图发给你", "Help me turn a follow-along video or post into a combo. I'll send you the screenshots")
  }

  var body: some View {
    RecordPage(title: tr("跟练", "Follow along")) {
      VStack(alignment: .leading, spacing: 12) {
        if let f = store.follow {
          if f.creators.isEmpty && f.mine.isEmpty { empty } else { lists(f) }
        } else {
          EmptyNote(text: store.refreshing ? "…" : tr("暂无", "None")).padding(.top, 40)
        }
        libraryRow.padding(.top, 8)
      }
      .padding(.top, 12)
    }
    .task {
      await store.refresh()
      await store.pruneClips()
    }
    .trainingSheets(store: store, sheet: $sheet, toast: $toast)
  }

  // MARK: creators, my combos

  @ViewBuilder private func lists(_ f: FollowOverview) -> some View {
    if !f.creators.isEmpty {
      SectionHeader(title: tr("跟练博主", "Creators")).padding(.leading, 4)
      ForEach(f.creators) { c in creatorCard(c) }
    }
    if f.importing != nil { addCreator }
    if !f.mine.isEmpty {
      RowGroup(title: tr("我的组合", "My combos")) {
        ForEach(Array(f.mine.enumerated()), id: \.element.id) { i, c in
          if i > 0 { RowDivider(inset: 0) }
          mineRow(c)
        }
      }
      .padding(.top, 8)
    }
    AskJarvisButton(title: tr("让 Jarvis 拼一套新组合", "Ask Jarvis to build a combo"), prompt: Self.comboPrompt, background: Palette.surface)
  }

  private func creatorCard(_ c: FollowCreator) -> some View {
    Button { sheet = .creator(c.key) } label: {
      VStack(alignment: .leading, spacing: 12) {
        HStack(spacing: 12) {
          CreatorAvatar(letter: c.initial, side: 44)
          VStack(alignment: .leading, spacing: 2) {
            Text(c.name).font(.system(size: 19, weight: .medium)).foregroundColor(Palette.text).lineLimit(1)
            Text(c.subtitle).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(1)
          }
          Spacer(minLength: 4)
          if c.following { Badge(label: tr("正在跟练", "Following"), tone: .good) } else { Icon(.chevronRight, size: 14).foregroundColor(Palette.text3) }
        }
        if let r = c.record, r.due {
          // time to look for new posts (the reminder of a followed creator)
          HStack(spacing: 6) {
            Icon(.bell, size: 13)
            Text(r.lastLook.map { tr("\($0)，看看有没有新帖子", "\($0). Look for new posts") } ?? tr("看看有没有新帖子", "Look for new posts")).font(Typo.caption).lineLimit(1)
          }
          .foregroundColor(Palette.mid)
        }
        if !c.groups.isEmpty {
          WrapLayout(spacing: 6) {
            ForEach(c.groups, id: \.self) { g in Badge(label: CardGroups.name(g)) }
          }
        }
      }
      .padding(16)
      .frame(maxWidth: .infinity, alignment: .leading)
      .background(RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous).fill(Palette.surface))
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
    .accessibilityElement(children: .combine)
    .accessibilityAddTraits(.isButton)
  }

  private func mineRow(_ c: TrainingCardSummary) -> some View {
    Button { sheet = .combo(c.id, c.title) } label: {
      HStack(spacing: 8) {
        VStack(alignment: .leading, spacing: 3) {
          HStack(spacing: 6) {
            Text(c.title).font(Typo.bodyStrong).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
            ForEach(c.inPlan) { p in Badge(label: p.weekday, tone: .good) }
          }
          Text(c.ownSubtitle).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(2).multilineTextAlignment(.leading)
        }
        Spacer(minLength: 4)
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
      .padding(.vertical, 12)
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
  }

  /// Follows a new creator (flag `card_import`).
  private var addCreator: some View {
    SecondaryButton(icon: .userPlus, title: tr("添加博主", "Add a creator")) { sheet = .addCreator }
  }

  // MARK: nobody followed yet

  @ViewBuilder private var empty: some View {
    EmptyNote(text: tr("还没有跟练的博主。把跟练视频或图文交给 Jarvis，它会认出热身和训练两段的动作与组数，按博主归好。", "No creators yet. Give Jarvis a follow-along video or post: it reads the warm-up and the training, with sets, and files them under the creator."))
      .padding(.top, 40).padding(.bottom, 8)
    if store.follow?.importing != nil { addCreator }
    AskJarvisButton(title: tr("从一条视频或图文开始", "Start from a video or post"), prompt: Self.postPrompt, background: Palette.surface)
    AskJarvisButton(title: tr("让 Jarvis 拼一套新组合", "Ask Jarvis to build a combo"), prompt: Self.comboPrompt, background: Palette.surface)
  }

  // MARK: the exercise library (restrictions, custom exercises)

  private var libraryRow: some View {
    Button { push(.library, nil) } label: {
      HStack(spacing: 8) {
        Text(tr("动作库", "Exercise library")).font(Typo.body).foregroundColor(Palette.text2)
        Spacer(minLength: 4)
        Text(tr("禁用 · 自定义", "Restrictions · custom")).font(Typo.body).foregroundColor(Palette.text2).lineLimit(1)
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
      .padding(.vertical, 12).padding(.horizontal, 4)
      .frame(minHeight: 44)
      .contentShape(Rectangle())
    }
    .buttonStyle(PressScale())
    .accessibilityLabel(tr("动作库", "Exercise library"))
  }
}

/// A creator's letter in a circle (the app keeps no picture of a creator).
struct CreatorAvatar: View {
  let letter: String
  var side: CGFloat = 44
  var background = Palette.surface2

  var body: some View {
    Text(letter).font(.system(size: side * 0.4, weight: .semibold)).foregroundColor(Palette.text2)
      .frame(width: side, height: side)
      .background(Circle().fill(background))
      .accessibilityHidden(true)
  }
}

/// The still of a clip kept on this phone, or a quiet tile with an icon when there is none.
struct ClipThumb: View {
  let url: URL?
  var icon: Icon.Name = .dumbbell
  var side: CGFloat = 44
  var background = Palette.surface2

  var body: some View {
    Group {
      if let url, let image = UIImage(contentsOfFile: url.path) {
        Image(uiImage: image).resizable().scaledToFill()
      } else {
        Icon(icon, size: side * 0.4).foregroundColor(Palette.text2)
          .frame(width: side, height: side)
          .background(self.background)
      }
    }
    .frame(width: side, height: side)
    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    .accessibilityHidden(true)
  }
}
