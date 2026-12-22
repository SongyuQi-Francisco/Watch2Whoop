import AVFoundation
import CoreTransferable
import PhotosUI
import Speech
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// The copy of a post the user saved, prepared on the phone (docs/training-cards.md section 10). Nothing here uploads:
/// - a video becomes frame sheets (a frame every few seconds, each with its time burned in, a dozen to a sheet), so the AI
///   can say at which second an exercise is explained; the video itself stays on the phone;
/// - its voice-over becomes text with Apple's on-device recognition (optional; the audio never leaves the phone);
/// - after the draft is kept, the explanation of each exercise is cut out of the saved video into the account's folder.
enum CardImportMedia {
  /// One frame of the video and the second it was taken at.
  struct Frame {
    var time: Double
    var image: UIImage
  }

  /// A piece of the voice-over and the second it starts at.
  struct Heard: Equatable {
    var at: Double
    var text: String
  }

  /// What goes to the server for one post, and what stays here.
  struct Prepared {
    /// video or image_text.
    var kind: String
    var images: [ChatImage]
    var durationSec: Int?
    /// Stays on the phone: the combo's cover.
    var cover: Data?
    /// Stays on the phone: the pictures of an image post, in the order they were sent.
    var stills: [Data] = []
  }

  /// The long edge of one frame on a sheet, and of the sheet.
  static let tileEdge: CGFloat = 512
  static let sheetEdge: CGFloat = 1568
  static let stillEdge: CGFloat = 720

  // MARK: pure parts

  /// The seconds the frames are taken at: one every `step` seconds, starting half a step in; for a long video the step
  /// stretches so that the frames still fit `maxImages` sheets of `tiles`.
  static func frameTimes(duration: Double, step: Int, tiles: Int, maxImages: Int) -> [Double] {
    guard duration.isFinite, duration > 0 else { return [0] }
    let room = max(1, tiles * maxImages)
    var gap = Double(max(1, step))
    if duration / gap > Double(room) { gap = duration / Double(room) }
    var out: [Double] = []
    var t = min(gap / 2, duration / 2)
    while t < duration, out.count < room {
      out.append(t)
      t += gap
    }
    return out.isEmpty ? [duration / 2] : out
  }

  static func chunks<T>(_ items: [T], of size: Int) -> [[T]] {
    guard size > 0, !items.isEmpty else { return [] }
    return stride(from: 0, to: items.count, by: size).map { Array(items[$0..<min($0 + size, items.count)]) }
  }

  /// The voice-over as lines "[m:ss] text": a new line after a pause or when the line is full. Whole lines only, within
  /// `limit` characters (what the server takes).
  static func lines(_ words: [Heard], gap: Double = 1.5, width: Int = 36, limit: Int) -> String {
    var out: [String] = []
    var line = ""
    var start = 0.0
    var last = 0.0
    for w in words.sorted(by: { $0.at < $1.at }) {
      let text = w.text.trimmingCharacters(in: .whitespacesAndNewlines)
      if text.isEmpty { continue }
      if !line.isEmpty, w.at - last > gap || line.count >= width {
        out.append("[\(ClipClock.text(Int(start)))] \(line)")
        line = ""
      }
      if line.isEmpty {
        start = w.at
        line = text
      } else {
        // words of a Latin script keep their space; Chinese runs on
        let spaced = (line.last?.isASCII ?? false) && (text.first?.isASCII ?? false)
        line += (spaced ? " " : "") + text
      }
      last = w.at
    }
    if !line.isEmpty { out.append("[\(ClipClock.text(Int(start)))] \(line)") }
    var total = 0
    var kept: [String] = []
    for l in out {
      if total + l.count + 1 > limit { break }
      kept.append(l)
      total += l.count + 1
    }
    return kept.joined(separator: "\n")
  }

  /// Columns and tile size of a sheet for frames of this shape (portrait: four across; landscape: three across).
  static func layout(frame: CGSize) -> (columns: Int, tile: CGSize) {
    guard frame.width > 0, frame.height > 0 else { return (3, CGSize(width: tileEdge, height: tileEdge)) }
    if frame.height >= frame.width {
      return (4, CGSize(width: (tileEdge * frame.width / frame.height).rounded(), height: tileEdge))
    }
    return (3, CGSize(width: tileEdge, height: (tileEdge * frame.height / frame.width).rounded()))
  }

  // MARK: frame sheets

  /// One sheet: the frames in rows, each with its time in the corner.
  static func sheet(_ frames: [Frame], columns: Int, tile: CGSize) -> UIImage {
    let cols = max(1, columns)
    let rows = max(1, (frames.count + cols - 1) / cols)
    let size = CGSize(width: tile.width * CGFloat(cols), height: tile.height * CGFloat(rows))
    let format = UIGraphicsImageRendererFormat.default()
    format.scale = 1
    format.opaque = true
    let attrs: [NSAttributedString.Key: Any] = [.font: UIFont.monospacedDigitSystemFont(ofSize: 24, weight: .bold), .foregroundColor: UIColor.white]
    return UIGraphicsImageRenderer(size: size, format: format).image { ctx in
      UIColor.black.setFill()
      ctx.fill(CGRect(origin: .zero, size: size))
      for (i, f) in frames.enumerated() {
        let cell = CGRect(x: CGFloat(i % cols) * tile.width, y: CGFloat(i / cols) * tile.height, width: tile.width, height: tile.height)
        let s = min(cell.width / max(1, f.image.size.width), cell.height / max(1, f.image.size.height))
        let w = f.image.size.width * s
        let h = f.image.size.height * s
        f.image.draw(in: CGRect(x: cell.midX - w / 2, y: cell.midY - h / 2, width: w, height: h))
        let label = ClipClock.text(Int(f.time)) as NSString
        let ts = label.size(withAttributes: attrs)
        let box = CGRect(x: cell.minX + 6, y: cell.minY + 6, width: ts.width + 12, height: ts.height + 6)
        UIColor.black.withAlphaComponent(0.7).setFill()
        UIBezierPath(roundedRect: box, cornerRadius: 6).fill()
        label.draw(at: CGPoint(x: box.minX + 6, y: box.minY + 3), withAttributes: attrs)
      }
    }
  }

  private static func jpegData(_ image: UIImage, edge: CGFloat, quality: CGFloat) -> Data? {
    JarvisMedia.jpeg(image, edge: edge, quality: quality).flatMap { Data(base64Encoded: $0.data) }
  }

  /// The length of a saved video, whole seconds; nil when it cannot be read.
  static func length(_ url: URL) async -> Int? {
    guard let d = try? await AVURLAsset(url: url).load(.duration).seconds, d.isFinite, d > 0 else { return nil }
    return max(1, Int(d.rounded()))
  }

  /// A saved video as timestamped frame sheets.
  static func video(_ url: URL, limits: ImportLimits) async throws -> Prepared {
    let asset = AVURLAsset(url: url)
    let duration = try await asset.load(.duration).seconds
    guard duration.isFinite, duration > 0 else { throw CocoaError(.fileReadCorruptFile) }
    let gen = AVAssetImageGenerator(asset: asset)
    gen.appliesPreferredTrackTransform = true
    gen.maximumSize = CGSize(width: tileEdge, height: tileEdge)
    gen.requestedTimeToleranceBefore = CMTime(seconds: 0.5, preferredTimescale: 600)
    gen.requestedTimeToleranceAfter = CMTime(seconds: 0.5, preferredTimescale: 600)
    var frames: [Frame] = []
    for t in frameTimes(duration: duration, step: limits.frameSeconds, tiles: limits.sheetTiles, maxImages: limits.maxImages) {
      try Task.checkCancellation()
      // a frame that cannot be decoded is left out; the others keep their own times
      if let cg = try? await gen.image(at: CMTime(seconds: t, preferredTimescale: 600)).image {
        frames.append(Frame(time: t, image: UIImage(cgImage: cg)))
      }
    }
    guard let first = frames.first else { throw CocoaError(.fileReadCorruptFile) }
    let shape = layout(frame: first.image.size)
    var images: [ChatImage] = []
    for group in chunks(frames, of: max(1, limits.sheetTiles)).prefix(max(1, limits.maxImages)) {
      if let j = JarvisMedia.jpeg(sheet(group, columns: shape.columns, tile: shape.tile), edge: sheetEdge, quality: 0.72) { images.append(j) }
    }
    guard !images.isEmpty else { throw CocoaError(.fileReadCorruptFile) }
    return Prepared(kind: "video", images: images, durationSec: max(1, Int(duration.rounded())), cover: jpegData(first.image, edge: stillEdge, quality: 0.8))
  }

  /// The pictures of an image post.
  static func pictures(_ pictures: [UIImage], limits: ImportLimits) -> Prepared? {
    var images: [ChatImage] = []
    var stills: [Data] = []
    for p in pictures.prefix(max(1, limits.maxImages)) {
      guard let j = JarvisMedia.jpeg(p, edge: JarvisMedia.photoEdge, quality: 0.85) else { continue }
      images.append(j)
      stills.append(jpegData(p, edge: stillEdge, quality: 0.8) ?? Data())
    }
    guard !images.isEmpty else { return nil }
    return Prepared(kind: "image_text", images: images, durationSec: nil, cover: stills.first.flatMap { $0.isEmpty ? nil : $0 }, stills: stills)
  }

  // MARK: the voice-over as text (on this phone)

  /// Whether the phone may recognise speech; asks the first time.
  private static func speechAllowed() async -> Bool {
    switch SFSpeechRecognizer.authorizationStatus() {
    case .authorized: return true
    case .notDetermined:
      return await withCheckedContinuation { (c: CheckedContinuation<Bool, Never>) in
        SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0 == .authorized) }
      }
    default: return false
    }
  }

  /// The audio of the video as a temporary file (the recogniser reads an audio file).
  private static func audio(of url: URL) async -> URL? {
    let asset = AVURLAsset(url: url)
    guard let tracks = try? await asset.loadTracks(withMediaType: .audio), !tracks.isEmpty,
          let session = AVAssetExportSession(asset: asset, presetName: AVAssetExportPresetAppleM4A) else { return nil }
    let out = FileManager.default.temporaryDirectory.appendingPathComponent("card-import-\(UUID().uuidString).m4a")
    session.outputURL = out
    session.outputFileType = .m4a
    await session.export()
    guard session.status == .completed else {
      try? FileManager.default.removeItem(at: out)
      return nil
    }
    return out
  }

  /// Collects what the recogniser reports. Each report replaces the pieces at the same time, so both a recogniser that
  /// keeps one growing transcription and one that starts over after a pause end up whole.
  private final class Listener {
    private let lock = NSLock()
    private var heard: [Int: Heard] = [:]
    private var done = false

    func add(_ segments: [SFTranscriptionSegment]) {
      lock.lock()
      for s in segments { heard[Int((s.timestamp * 10).rounded())] = Heard(at: s.timestamp, text: s.substring) }
      lock.unlock()
    }

    /// True the first time only: the continuation resumes once.
    func finish() -> Bool {
      lock.lock()
      defer { lock.unlock() }
      if done { return false }
      done = true
      return true
    }

    var words: [Heard] {
      lock.lock()
      defer { lock.unlock() }
      return heard.values.sorted { $0.at < $1.at }
    }
  }

  /// The voice-over of a saved video as timed lines, recognised on this phone only (`requiresOnDeviceRecognition`); nil
  /// when the phone has no on-device recogniser for the language, the user did not allow it, or nothing was heard.
  static func transcript(_ url: URL, lang: String, limit: Int) async -> String? {
    guard await speechAllowed(), let locale = JarvisVoice.locale(for: lang), let recogniser = SFSpeechRecognizer(locale: locale),
          recogniser.isAvailable, recogniser.supportsOnDeviceRecognition, let file = await audio(of: url) else { return nil }
    let seconds = Double(await length(file) ?? 60)
    let request = SFSpeechURLRecognitionRequest(url: file)
    request.requiresOnDeviceRecognition = true
    request.shouldReportPartialResults = true
    let listener = Listener()
    let words: [Heard] = await withCheckedContinuation { (c: CheckedContinuation<[Heard], Never>) in
      let task = recogniser.recognitionTask(with: request) { result, error in
        if let result { listener.add(result.bestTranscription.segments) }
        if error != nil || result?.isFinal == true, listener.finish() { c.resume(returning: listener.words) }
      }
      // a recogniser that never ends does not hold the import: what was heard so far is used
      DispatchQueue.global().asyncAfter(deadline: .now() + min(600, 45 + seconds)) {
        if listener.finish() {
          task.cancel()
          c.resume(returning: listener.words)
        }
      }
    }
    try? FileManager.default.removeItem(at: file)
    let text = lines(words, limit: limit)
    return text.isEmpty ? nil : text
  }

  // MARK: the explanation clips

  /// A still of the saved video at a second.
  static func still(_ url: URL, at seconds: Double) async -> Data? {
    let gen = AVAssetImageGenerator(asset: AVURLAsset(url: url))
    gen.appliesPreferredTrackTransform = true
    gen.maximumSize = CGSize(width: stillEdge, height: stillEdge)
    guard let cg = try? await gen.image(at: CMTime(seconds: max(0, seconds), preferredTimescale: 600)).image else { return nil }
    return UIImage(cgImage: cg).jpegData(compressionQuality: 0.8)
  }

  private static func export(_ asset: AVAsset, preset: String, range: CMTimeRange) async -> URL? {
    guard let session = AVAssetExportSession(asset: asset, presetName: preset) else { return nil }
    let out = FileManager.default.temporaryDirectory.appendingPathComponent("card-clip-\(UUID().uuidString).mp4")
    session.outputURL = out
    session.outputFileType = .mp4
    session.timeRange = range
    await session.export()
    if session.status == .completed { return out }
    try? FileManager.default.removeItem(at: out)
    return nil
  }

  /// Why a clip could not be cut. Nothing was kept then.
  enum ClipProblem: Error, Equatable {
    /// Not a video this phone can play.
    case unreadable
    /// The video ends before the explanation does (its length, whole seconds).
    case tooShort(Int)
    /// The cut, or reading it back, did not work.
    case failed

    func message(_ m: ClipMark) -> String {
      switch self {
      case .unreadable: return tr("这份视频读不出来，换一份试试", "This video can't be read; try another copy")
      case .tooShort(let s):
        return tr("这份视频只有 \(ClipClock.text(s))，讲解在 \(m.text)，应该不是同一条。换一份试试", "This video is only \(ClipClock.text(s)) long and the explanation is at \(m.text), so it looks like another one. Try another copy")
      case .failed: return tr("片段没切出来，什么都没存。再选一次试试", "The clip could not be cut and nothing was kept. Pick the video again")
      }
    }
  }

  /// The length of a file whose picture this phone really plays; nil for anything else (no video in it, damaged, cut short).
  static func playable(_ url: URL) async -> Double? {
    let asset = AVURLAsset(url: url)
    guard let (plays, duration) = try? await asset.load(.isPlayable, .duration), plays, duration.seconds.isFinite, duration.seconds > 0,
          let tracks = try? await asset.loadTracks(withMediaType: .video), !tracks.isEmpty else { return nil }
    let gen = AVAssetImageGenerator(asset: asset)
    gen.maximumSize = CGSize(width: 64, height: 64)
    guard (try? await gen.image(at: CMTime(seconds: duration.seconds / 2, preferredTimescale: 600))) != nil else { return nil }
    return duration.seconds
  }

  /// The part of the saved video an exercise is explained in, as a file of its own (the caller moves it into the clip store).
  /// The picture is copied as it is where the format allows it, and re-encoded otherwise; either way the result is read
  /// back, and a part that is not all in the video is refused instead of coming out shorter.
  static func clip(_ url: URL, _ mark: ClipMark) async throws -> URL {
    guard let length = await playable(url) else { throw ClipProblem.unreadable }
    // the marks were set against the length rounded to a whole second
    guard mark.start >= 0, mark.end > mark.start, mark.start < length, mark.end <= length + 0.5 else { throw ClipProblem.tooShort(Int(length.rounded())) }
    let end = min(mark.end, length)
    let range = CMTimeRange(start: CMTime(seconds: mark.start, preferredTimescale: 600), end: CMTime(seconds: end, preferredTimescale: 600))
    for preset in [AVAssetExportPresetPassthrough, AVAssetExportPreset1280x720] {
      guard let out = await export(AVURLAsset(url: url), preset: preset, range: range) else { continue }
      if let got = await playable(out), abs(got - (end - mark.start)) <= 1 { return out }
      try? FileManager.default.removeItem(at: out)
    }
    throw ClipProblem.failed
  }

  /// The still of a clip: two seconds in, or its middle when it is shorter than that.
  static func still(_ url: URL, of mark: ClipMark) async -> Data? {
    await still(url, at: mark.start + min(2, (mark.end - mark.start) / 2))
  }
}

/// A saved video the user picked, copied to a temporary file that lives until the post's draft is kept or dropped (the
/// frames and the clips are read from it).
struct ImportedMovie: Transferable {
  let url: URL

  static var transferRepresentation: some TransferRepresentation {
    FileRepresentation(contentType: .movie) { m in SentTransferredFile(m.url) } importing: { received in
      let dst = FileManager.default.temporaryDirectory.appendingPathComponent("card-import-\(UUID().uuidString).\(received.file.pathExtension)")
      try FileManager.default.copyItem(at: received.file, to: dst)
      return ImportedMovie(url: dst)
    }
  }
}

extension PhotosPickerItem {
  /// The picked video as a temporary copy of its own; nil when the library could not hand it over.
  func movie() async -> ImportedFile? {
    (try? await loadTransferable(type: ImportedMovie.self)).flatMap { $0 }.map { ImportedFile($0.url) }
  }
}

/// Owns the temporary copy of a picked video: the file goes when nothing holds it any more.
final class ImportedFile {
  let url: URL
  init(_ url: URL) { self.url = url }
  deinit { try? FileManager.default.removeItem(at: url) }
}
