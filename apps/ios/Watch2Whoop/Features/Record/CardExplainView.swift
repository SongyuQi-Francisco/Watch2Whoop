import AVKit
import SwiftUI

/// 动作讲解 (docs/training-cards.md section 8): how a creator explains one exercise of a combo. The clip cut from the
/// video the user saved plays here when this phone keeps one (`TrainingClipStore`; it is never uploaded); without one the
/// page still gives the creator's cue, the sets and the link to the post. Opened from a combo's exercise and, during
/// training, from the set editor of an exercise that came from a combo.
struct CardExplainView: View {
  let nav: TrainingNav
  /// The combo whose creator explains it (in the user's own combo: the combo the exercise was taken from).
  let cardId: Int
  let slug: String
  @Environment(\.openURL) private var openURL
  @State private var card: TrainingCardDetail?
  @State private var failed: String?
  @State private var player: AVPlayer?

  var body: some View {
    TrainingPage(nav: nav, title: tr("动作讲解", "Explanation")) {
      if let c = card {
        content(c, c.item(slug: slug))
      } else if let failed {
        RetryNote(text: failed, retry: { Task { await load() } })
      } else {
        EmptyNote(text: "…")
      }
    }
    .task { await load() }
    .onDisappear { player?.pause() }
  }

  private func content(_ c: TrainingCardDetail, _ x: TrainingCardDetail.Item?) -> some View {
    VStack(alignment: .leading, spacing: 12) {
      clip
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

  /// The clip kept on this phone; else its still; else one quiet line (a combo made in the chat has no clip).
  @ViewBuilder private var clip: some View {
    if let player {
      VStack(alignment: .leading, spacing: 6) {
        VideoPlayer(player: player)
          .aspectRatio(16 / 9, contentMode: .fit)
          .clipShape(RoundedRectangle(cornerRadius: Metrics.tileRadius, style: .continuous))
        HStack(spacing: 4) {
          Icon(.smartphone, size: 12)
          Text(tr("存在这台手机上", "Kept on this phone")).font(Typo.label)
        }
        .foregroundColor(Palette.text3)
      }
    } else if let still = nav.store.clips?.still(card: cardId, slug: slug), let image = UIImage(contentsOfFile: still.path) {
      Image(uiImage: image).resizable().scaledToFit()
        .frame(maxWidth: .infinity)
        .clipShape(RoundedRectangle(cornerRadius: Metrics.tileRadius, style: .continuous))
        .accessibilityHidden(true)
    } else {
      HStack(spacing: 8) {
        Icon(.video, size: 15)
        Text(tr("这台手机上还没有这个动作的讲解片段", "No explanation clip on this phone yet")).font(Typo.caption)
      }
      .foregroundColor(Palette.text3)
    }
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
    if player == nil, let url = nav.store.clips?.clip(card: cardId, slug: slug) { player = AVPlayer(url: url) }
    do {
      guard let c = try await nav.store.trainingCard(cardId) else {
        failed = tr("暂无", "None")
        return
      }
      card = c
    } catch {
      if card == nil { failed = TrainingStore.message(error) } else { nav.say(Toast(TrainingStore.message(error))) }
    }
  }
}
