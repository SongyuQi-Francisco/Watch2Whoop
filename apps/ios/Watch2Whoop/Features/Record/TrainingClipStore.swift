import Foundation

/// The creators' explanations kept on this phone (docs/training-cards.md section 3b): for a combo's exercise, the clip cut
/// from the video the user saved and a still of it. They live in the account's own folder (not in the photo library, not
/// in a backup), are never uploaded, and go with the combo or the account. A combo made in the chat has none: the
/// explanation then shows the cue and the link to the post.
struct TrainingClipStore {
  let root: URL

  init(account: URL) {
    root = account.appendingPathComponent("training-clips", isDirectory: true)
  }

  /// The name a combo's cover still is kept under (no library slug starts with `_`).
  static let cover = "_cover"

  private var fm: FileManager { .default }

  private func folder(_ card: Int) -> URL { root.appendingPathComponent("\(card)", isDirectory: true) }

  /// A file name for a library slug (letters, digits, `-` and `_` as they are; anything else percent-encoded).
  static func fileName(_ slug: String) -> String {
    let ranges: [ClosedRange<Unicode.Scalar>] = ["a"..."z", "A"..."Z", "0"..."9"]
    var allowed = CharacterSet(charactersIn: "-_")
    for r in ranges { allowed.insert(charactersIn: r) }
    return slug.addingPercentEncoding(withAllowedCharacters: allowed) ?? "exercise"
  }

  func clipURL(card: Int, slug: String) -> URL { folder(card).appendingPathComponent(Self.fileName(slug) + ".mp4") }
  func stillURL(card: Int, slug: String) -> URL { folder(card).appendingPathComponent(Self.fileName(slug) + ".jpg") }

  /// The clip of a combo's exercise; nil when this phone has none.
  func clip(card: Int, slug: String) -> URL? {
    let url = clipURL(card: card, slug: slug)
    return fm.fileExists(atPath: url.path) ? url : nil
  }

  func still(card: Int, slug: String) -> URL? {
    let url = stillURL(card: card, slug: slug)
    return fm.fileExists(atPath: url.path) ? url : nil
  }

  /// Keeps a finished clip (and its still) for a combo's exercise, replacing what was there. `clip` is moved.
  func save(clip: URL, still: Data?, card: Int, slug: String) throws {
    try fm.createDirectory(at: folder(card), withIntermediateDirectories: true,
                           attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
    let target = clipURL(card: card, slug: slug)
    if fm.fileExists(atPath: target.path) { try fm.removeItem(at: target) }
    try fm.moveItem(at: clip, to: target)
    if let still { try still.write(to: stillURL(card: card, slug: slug), options: .atomic) }
  }

  /// Keeps a still alone (the combo's cover, or the picture of an image post that shows an exercise).
  func save(still: Data, card: Int, slug: String) throws {
    try fm.createDirectory(at: folder(card), withIntermediateDirectories: true,
                           attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
    try still.write(to: stillURL(card: card, slug: slug), options: .atomic)
  }

  private func lengthURL(_ card: Int) -> URL { folder(card).appendingPathComponent("_source.txt") }

  /// How long the video the combo was made from was (whole seconds): told apart from another one picked later. Not the video.
  func keep(sourceLength seconds: Int, card: Int) {
    try? fm.createDirectory(at: folder(card), withIntermediateDirectories: true,
                            attributes: [.protectionKey: FileProtectionType.completeUntilFirstUserAuthentication])
    try? Data("\(seconds)".utf8).write(to: lengthURL(card), options: .atomic)
  }

  func sourceLength(card: Int) -> Int? {
    (try? String(contentsOf: lengthURL(card), encoding: .utf8)).flatMap { Int($0) }
  }

  /// A combo went: so do its clips.
  func remove(card: Int) {
    try? fm.removeItem(at: folder(card))
  }

  /// The combos that have a folder here.
  func cards() -> [Int] {
    ((try? fm.contentsOfDirectory(atPath: root.path)) ?? []).compactMap { Int($0) }
  }

  /// Removes the clips of combos that no longer exist (`keeping` = the ids the server just listed).
  func prune(keeping: Set<Int>) {
    for id in cards() where !keeping.contains(id) { remove(card: id) }
  }
}
