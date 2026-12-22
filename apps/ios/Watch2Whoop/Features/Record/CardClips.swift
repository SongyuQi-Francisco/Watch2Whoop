import AVKit
import PhotosUI
import SwiftUI

// The explanation clips of a combo on this phone (docs/training-cards.md sections 3b and 11). The combo is the server's; its
// clips are this phone's, cut from the video the user saved. One can be there without the other: a draft kept without the
// video at hand, a cut that failed, a new phone. This file says which clips are missing, cuts them, and cuts them later
// from the same video when the user picks it again. Nothing here talks to the server or to an AI.

/// Where the creator explains an exercise in the saved video (whole seconds, as the combo holds them).
struct ClipMark: Equatable {
  var slug: String
  var start: Double
  var end: Double

  /// "0:10–0:15".
  var text: String { ClipClock.range(Int(start), Int(end)) }

  /// The usable marks, one per exercise: clips are kept by exercise, and the first one named wins.
  static func list(_ items: [(slug: String?, start: Double?, end: Double?)]) -> [ClipMark] {
    var out: [ClipMark] = []
    for x in items {
      guard let slug = x.slug, let a = x.start, let z = x.end, a >= 0, z > a, !out.contains(where: { $0.slug == slug }) else { continue }
      out.append(ClipMark(slug: slug, start: a, end: z))
    }
    return out
  }
}

extension TrainingCardDetail {
  /// The clips this combo should have on the phone: only a combo made from one saved video has any. An exercise taken from
  /// another combo has its clip there.
  var clipMarks: [ClipMark] {
    guard sourceKind == "video" else { return [] }
    return ClipMark.list((main + warmup).filter { $0.from == nil }.map { ($0.slug, $0.clipStart, $0.clipEnd) })
  }
}

extension ImportDraft {
  /// The clips the combo kept from this draft should have.
  var clipMarks: [ClipMark] {
    guard item.sourceKind == "video" else { return [] }
    return ClipMark.list((main + warmup).filter(\.known).map { ($0.exercise, $0.clipStart.map(Double.init), $0.clipEnd.map(Double.init)) })
  }
}

extension TrainingClipStore {
  /// The clip of an exercise when it really plays; a damaged file counts as none.
  func playable(card: Int, slug: String) async -> URL? {
    guard let url = clip(card: card, slug: slug), await CardImportMedia.playable(url) != nil else { return nil }
    return url
  }

  func missing(_ marks: [ClipMark], card: Int) async -> [ClipMark] {
    var out: [ClipMark] = []
    for m in marks where await playable(card: card, slug: m.slug) == nil { out.append(m) }
    return out
  }

  /// Cuts the clips that are missing out of the saved video; the ones that play stay as they are. Returns what is still
  /// missing afterwards, read back from the store.
  func fill(_ marks: [ClipMark], card: Int, from video: URL) async -> [ClipMark] {
    for m in await missing(marks, card: card) {
      guard let cut = try? await CardImportMedia.clip(video, m) else { continue }
      do {
        try save(clip: cut, still: await CardImportMedia.still(video, of: m), card: card, slug: m.slug)
      } catch {
        try? FileManager.default.removeItem(at: cut)
      }
    }
    return await missing(marks, card: card)
  }
}

/// 重选原视频: cuts an exercise's missing clip from the video the user picks again. The cut is shown first and kept only when
/// the user says so (a wrong video of the right length can only be told by looking); the other clips the combo misses
/// are then cut from the same video.
@MainActor
final class ClipRestore: ObservableObject {
  /// A clip cut from the picked video, not kept yet: both files go when nothing holds this any more.
  struct Take {
    var mark: ClipMark
    var video: ImportedFile
    var clip: ImportedFile
    var still: Data?
    /// The length of the picked video, whole seconds.
    var seconds: Int?
    /// The picked video is not as long as the one the combo was made from.
    var doubt: String?
  }

  enum Stage {
    case idle, cutting, saving
    case preview(Take)
    case failed(String)
  }

  @Published private(set) var stage: Stage = .idle

  var busy: Bool {
    switch stage {
    case .cutting, .saving: return true
    default: return false
    }
  }

  /// The mark to cut again, or nil when there is nothing to offer: importing is off, no usable seconds, or the clip is here.
  static func offer(_ card: TrainingCardDetail?, slug: String, importing: Bool, here: Bool) -> ClipMark? {
    guard importing, !here else { return nil }
    return card?.clipMarks.first { $0.slug == slug }
  }

  /// Cuts the exercise's part out of the picked video (nil: it could not be read from the library). Nothing is kept yet.
  func cut(_ mark: ClipMark, card: Int, from picked: () async -> ImportedFile?, clips: TrainingClipStore) async {
    guard !busy else { return }
    stage = .cutting
    guard let video = await picked() else {
      stage = .failed(CardImportMedia.ClipProblem.unreadable.message(mark))
      return
    }
    do {
      let clip = ImportedFile(try await CardImportMedia.clip(video.url, mark))
      let seconds = await CardImportMedia.length(video.url)
      stage = .preview(Take(mark: mark, video: video, clip: clip, still: await CardImportMedia.still(video.url, of: mark), seconds: seconds,
                            doubt: Self.doubt(was: clips.sourceLength(card: card), now: seconds)))
    } catch {
      stage = .failed(((error as? CardImportMedia.ClipProblem) ?? .failed).message(mark))
    }
  }

  /// Two saves of the same post may differ by the second or two a platform adds at the end.
  static func doubt(was: Int?, now: Int?) -> String? {
    guard let was, let now, abs(was - now) > 3 else { return nil }
    return tr("这份视频长 \(ClipClock.text(now))，导入时那份是 \(ClipClock.text(was))，可能不是同一条。", "This video is \(ClipClock.text(now)) long and the imported one was \(ClipClock.text(was)): it may be another one.")
  }

  /// Keeps the clip shown, then cuts the combo's other missing ones. Returns how many are still missing; nil = not kept.
  func keep(_ card: TrainingCardDetail, clips: TrainingClipStore) async -> Int? {
    guard case .preview(let t) = stage else { return nil }
    stage = .saving
    if await clips.playable(card: card.id, slug: t.mark.slug) == nil {   // never over a clip that plays
      try? clips.save(clip: t.clip.url, still: t.still, card: card.id, slug: t.mark.slug)
      guard await clips.playable(card: card.id, slug: t.mark.slug) != nil else {
        stage = .failed(tr("没存下来，看看手机空间够不够，再选一次", "It could not be kept. Check the phone's free space and pick the video again"))
        return nil
      }
    }
    if let s = t.seconds, clips.sourceLength(card: card.id) == nil { clips.keep(sourceLength: s, card: card.id) }
    let left = await clips.fill(card.clipMarks, card: card.id, from: t.video.url)
    stage = .idle
    return left.count
  }
}

// MARK: on the explanation page

/// The clip should be on this phone and is not: pick the video again, look at the cut, keep it.
struct ClipRestoreView: View {
  let card: TrainingCardDetail
  let mark: ClipMark
  let clips: TrainingClipStore
  var still: UIImage?
  /// The clip is kept; what to tell the user.
  let kept: (String) -> Void
  @StateObject private var restore = ClipRestore()
  @State private var picked: PhotosPickerItem?

  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      switch restore.stage {
      case .cutting, .saving:
        HStack(spacing: 8) {
          ProgressView().controlSize(.small)
          Text(tr("正在切片段…", "Cutting the clip…")).font(Typo.caption).foregroundColor(Palette.text2)
        }
        .frame(minHeight: 48)
      case .preview(let t):
        ClipTrial(url: t.clip.url).id(t.clip.url)
        ClipNote(text: tr("从你选的视频里切出的 \(t.mark.text)。看一眼是不是这个动作，存下才会留在手机上。", "Cut at \(t.mark.text) of the video you picked. Check it shows this exercise; it stays on the phone only once you keep it."), tone: Palette.text2)
        if let doubt = t.doubt { Banner(text: doubt, tone: .mid) }
        PrimaryButton(title: tr("存下这段", "Keep this clip")) { keep() }
        pick(tr("换一份视频", "Pick another video"))
      case .idle:
        gone
        pick(tr("重选原视频", "Pick the original video"))
      case .failed(let why):
        gone
        Banner(text: why, tone: .bad)
        pick(tr("重选原视频", "Pick the original video"))
      }
    }
    .onChange(of: picked) { item in
      guard let item else { return }   // closing the picker without a choice changes nothing
      picked = nil
      Task { await restore.cut(mark, card: card.id, from: { await item.movie() }, clips: clips) }
    }
  }

  @ViewBuilder private var gone: some View {
    if let still { ClipPicture(image: still) }
    ClipNote(text: tr("博主的讲解在视频的 \(mark.text)，这台手机上没有这段片段。", "The creator explains it at \(mark.text) of the video. This phone has no clip of it."), tone: Palette.text2)
  }

  /// The library's picker drawn as one of the page's buttons.
  private func pick(_ title: String) -> some View {
    PhotosPicker(selection: $picked, matching: .videos) {
      HStack(spacing: 8) {
        Icon(.video, size: 18)
        Text(title).font(Typo.bodyStrong)
      }
      .foregroundColor(Palette.text)
      .frame(maxWidth: .infinity, minHeight: 48)
      .background(RoundedRectangle(cornerRadius: 14, style: .continuous).fill(Palette.inSheet))
    }
    .buttonStyle(PressScale())
  }

  private func keep() {
    Task {
      guard let left = await restore.keep(card, clips: clips) else { return }
      kept(left == 0 ? tr("讲解片段已存在这台手机上", "The clip is kept on this phone")
                     : tr("这段已存好，这套组合里还有 \(left) 个没切出来", "This clip is kept; \(left) more of this combo could not be cut"))
    }
  }
}

/// A clip in the page's frame.
struct ClipVideo: View {
  let player: AVPlayer

  var body: some View {
    VideoPlayer(player: player)
      .aspectRatio(16 / 9, contentMode: .fit)
      .clipShape(RoundedRectangle(cornerRadius: Metrics.tileRadius, style: .continuous))
  }
}

/// The clip just cut, before it is kept.
private struct ClipTrial: View {
  @State private var player: AVPlayer

  init(url: URL) { _player = State(initialValue: AVPlayer(url: url)) }

  var body: some View {
    ClipVideo(player: player).onDisappear { player.pause() }
  }
}

struct ClipPicture: View {
  let image: UIImage

  var body: some View {
    Image(uiImage: image).resizable().scaledToFit()
      .frame(maxWidth: .infinity)
      .clipShape(RoundedRectangle(cornerRadius: Metrics.tileRadius, style: .continuous))
      .accessibilityHidden(true)
  }
}

struct ClipNote: View {
  let text: String
  var tone = Palette.text3

  var body: some View {
    HStack(alignment: .firstTextBaseline, spacing: 8) {
      Icon(.video, size: 15)
      Text(text).font(Typo.caption).fixedSize(horizontal: false, vertical: true)
    }
    .foregroundColor(tone)
  }
}
