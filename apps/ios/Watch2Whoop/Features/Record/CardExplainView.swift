import AVKit
import SwiftUI

/// 动作讲解 (docs/training-cards.md section 8): how a creator explains one exercise of a combo. The clip cut from the
/// video the user saved plays here when this phone keeps one (`TrainingClipStore`; it is never uploaded); without one the
/// page still gives the creator's cue, the sets and the link to the post, and where the combo says which seconds of a
/// saved video explain the exercise, the user can pick that video again (`ClipRestore`; with `card_import` on). Opened from a
/// combo's exercise and, during training, from the set editor of an exercise that came from a combo.
struct CardExplainView: View {
  let nav: TrainingNav
  /// The combo whose creator explains it (in the user's own combo: the combo the exercise was taken from).
  let cardId: Int
  let slug: String
  /// The row of that combo whose sets and cue are shown (nil: opened from a workout, or for another combo's exercise). The
  /// clip is one per exercise, whichever row was tapped.
  var row: String? = nil
  @Environment(\.openURL) private var openURL
  @State private var card: TrainingCardDetail?
  @State private var failed: String?
  @State private var player: AVPlayer?
  /// The phone's copy was looked for (and read): only then is a missing clip called missing.
  @State private var checked = false
  /// Importing is on for this account (the follow-along page says so).
  @State private var importing = false

  var body: some View {
    TrainingPage(nav: nav, title: tr("动作讲解", "Explanation")) {
      if let c = card {
        content(c, c.item(slug: slug, row: row))
      } else if let failed {
        RetryNote(text: failed, retry: { Task { await load() } })
      } else {
        EmptyNote(text: "…")
      }
    }
    .task { await load() }
    .onDisappear { player?.pause() }
  }

  /// The seconds to cut again when this phone has no clip of them (nil: nothing to offer).
  private var mark: ClipMark? {
    ClipRestore.offer(card, slug: slug, importing: importing, here: player != nil || !checked)
  }

  private func content(_ c: TrainingCardDetail, _ x: TrainingCardDetail.Item?) -> some View {
    VStack(alignment: .leading, spacing: 12) {
      clip(c)
      VStack(alignment: .leading, spacing: 4) {
        Text(x?.name ?? c.title).font(.system(size: 22, weight: .semibold)).foregroundColor(Palette.text).fixedSize(horizontal: false, vertical: true)
        Text(line(c, x)).font(Typo.caption).foregroundColor(Palette.text2).fixedSize(horizontal: false, vertical: true)
      }
      if let cues = x?.cues, !cues.isEmpty {
        SheetRows {
          VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(cues.enumerated()), id: \.offset) { _, cue in
              HStack(alignment: .firstTextBaseline, spacing: 8) {
                Circle().fill(Palette.text3).frame(width: 4, height: 4).offset(y: -3)
                Text(cue).font(Typo.body).foregroundColor(Palette.text).fixedSize(horizontal: false, vertical: true)
              }
            }
          }
          .frame(maxWidth: .infinity, alignment: .leading)
          .padding(.vertical, 12)
        }
      }
      if let url = c.sourceURL {
        SecondaryButton(icon: .externalLink, title: tr("打开原帖", "Open the post"), background: Palette.inSheet) { openURL(url) }
      }
      NavigationLink { ExerciseDetailView(nav: nav, slug: slug) } label: {
        HStack(spacing: 8) {
          Icon(.bookOpen, size: 16)
          Text(tr("动作库说明", "Library guide")).font(Typo.bodyStrong)
        }
        .foregroundColor(Palette.text)
        .frame(maxWidth: .infinity, minHeight: 48)
        .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Palette.inSheet))
      }
      .buttonStyle(PressScale())
      Text(tr("讲解片段从你保存的视频里截取，只存在这台手机上，不上传。", "A clip is cut from the video you saved. It stays on this phone and is never uploaded."))
        .font(Typo.label).foregroundColor(Palette.text3).fixedSize(horizontal: false, vertical: true)
    }
  }

  /// The clip kept on this phone; else what can be shown of it: the still, the way to cut the clip again, or one quiet
  /// line (a combo made in the chat has no clip).
  @ViewBuilder private func clip(_ c: TrainingCardDetail) -> some View {
    if let player {
      VStack(alignment: .leading, spacing: 6) {
        ClipVideo(player: player)
        HStack(spacing: 4) {
          Icon(.smartphone, size: 12)
          Text(tr("存在这台手机上", "Kept on this phone")).font(Typo.label)
        }
        .foregroundColor(Palette.text3)
      }
    } else if let mark, let clips = nav.store.clips {
      ClipRestoreView(card: c, mark: mark, clips: clips, still: still) { message in
        nav.say(Toast(message))
        Task { await find() }
      }
    } else if let still {
      ClipPicture(image: still)
    } else if checked {
      ClipNote(text: tr("这台手机上还没有这个动作的讲解片段", "No explanation clip on this phone yet"))
    }
  }

  private var still: UIImage? {
    nav.store.clips?.still(card: cardId, slug: slug).flatMap { UIImage(contentsOfFile: $0.path) }
  }

  /// The phone's own copy, when it plays.
  private func find() async {
    if player == nil, let url = await nav.store.clips?.playable(card: cardId, slug: slug) { player = AVPlayer(url: url) }
    checked = true
  }

  /// "4 × 8–12 · rest 90 s · Creator A · Push day".
  private func line(_ c: TrainingCardDetail, _ x: TrainingCardDetail.Item?) -> String {
    var parts: [String] = []
    if let rx = x?.prescription, !rx.isEmpty { parts.append(rx) }
    if !c.creator.isEmpty { parts.append(c.creator) }
    if x != nil { parts.append(c.title) }
    return parts.joined(separator: " · ")
  }

  private func load() async {
    failed = nil
    importing = nav.store.follow?.importing != nil
    await find()
    do {
      guard let c = try await nav.store.trainingCard(cardId) else {
        failed = tr("暂无", "None")
        return
      }
      card = c
    } catch {
      if card == nil { failed = TrainingStore.message(error) } else { nav.say(Toast(TrainingStore.message(error))) }
    }
    if nav.store.follow == nil {   // opened from a workout before that page was ever read
      await nav.store.reloadFollow()
      importing = nav.store.follow?.importing != nil
    }
  }
}
