import PhotosUI
import SwiftUI
import UniformTypeIdentifiers

// 导入帖子 (docs/training-cards.md section 11, flag `card_import`), opened from a creator's page: paste the post's link,
// pick the copy saved in the platform's app, let the AI read it, correct the draft, keep it as a combo. And the form of
// a followed creator (name, platform, profile link, reminder). Names, numbers and short labels only.

/// A section title on an import page, with a quiet note next to it.
private struct ImportSection: View {
  let title: String
  var note = ""

  var body: some View {
    HStack(alignment: .firstTextBaseline, spacing: 6) {
      Text(title).font(Typo.section).foregroundColor(Palette.text2)
      if !note.isEmpty { Text(note).font(Typo.caption).foregroundColor(Palette.text3) }
    }
    .padding(.top, 4).padding(.horizontal, 2)
    .accessibilityElement(children: .combine).accessibilityAddTraits(.isHeader)
  }
}

/// A quiet line of explanation under a field or a list.
private struct ImportNote: View {
  let text: String
  var tone: Tone = .text

  var body: some View {
    Text(text).font(Typo.label).foregroundColor(tone == .text ? Palette.text3 : tone.color)
      .fixedSize(horizontal: false, vertical: true).padding(.horizontal, 2)
  }
}

/// The steps a post goes through until its draft is there.
private struct ImportSteps: View {
  let stage: CardImportFlow.Stage
  let video: Bool
  let listen: Bool

  private var steps: [(title: String, at: CardImportFlow.Stage)] {
    var out: [(title: String, at: CardImportFlow.Stage)] = []
    out.append((title: video ? tr("抽帧，每帧带上时间", "Frames, each with its time") : tr("准备图片", "Preparing the pictures"), at: .frames))
    if video && listen { out.append((title: tr("讲解转成文字（在手机上）", "Voice-over to text (on this phone)"), at: .listening)) }
    out.append((title: tr("AI 认动作、组数和讲解的位置", "The AI reads exercises, sets and where each is explained"), at: .reading))
    return out
  }

  private static func order(_ s: CardImportFlow.Stage) -> Int {
    switch s {
    case .frames: return 0
    case .listening: return 1
    case .reading: return 2
    default: return 3
    }
  }

  var body: some View {
    VStack(alignment: .leading, spacing: 6) {
      ForEach(Array(steps.enumerated()), id: \.offset) { _, step in
        let done = Self.order(stage) > Self.order(step.at)
        let now = stage == step.at
        HStack(spacing: 8) {
          if now {
            ProgressView().controlSize(.small).frame(width: 16, height: 16)
          } else {
            Icon(.circleCheck, size: 16).foregroundColor(done ? Palette.good : Palette.text3).opacity(done ? 1 : 0.35)
          }
          Text(step.title).font(Typo.caption).foregroundColor(now ? Palette.text : Palette.text2)
        }
      }
    }
    .accessibilityElement(children: .combine)
  }
}

/// 导入帖子: the posts of this import with where each stands, and the form for the next one.
struct AddPostView: View {
  let nav: TrainingNav
  @StateObject private var flow: CardImportFlow
  @State private var link = ""
  @State private var linked: LinkState = .none
  @State private var picked: [PhotosPickerItem] = []
  @State private var media: CardImportFlow.Media?
  @State private var loading = false

  private enum LinkState: Equatable {
    case none, checking
    case ok(PostLinkAnswer)
    case bad(String)
  }

  init(nav: TrainingNav, creator: FollowCreator, limits: ImportLimits) {
    self.nav = nav
    _flow = StateObject(wrappedValue: CardImportFlow(store: nav.store, creator: creator, limits: limits))
  }

  var body: some View {
    TrainingPage(nav: nav, title: tr("导入帖子", "Import a post")) {
      VStack(alignment: .leading, spacing: 12) {
        Text(tr("来自 \(flow.creator.name)", "From \(flow.creator.name)")).font(Typo.caption).foregroundColor(Palette.text2)
        if !flow.posts.isEmpty { progress }
        if !flow.room {   // the limit stops new posts, not the ones that wait
          if flow.canStart { start }
          ImportNote(text: tr("一次导入最多 \(flow.limits.maxItems) 条，这次已经满了。处理完这里的帖子和草稿，就能再加新的。", "An import takes at most \(flow.limits.maxItems) posts, and this one is full. Once its posts and drafts are dealt with, new ones can be added."))
        }
        if !flow.earlier.isEmpty { earlier }
        if flow.room { compose }
      }
    }
    .keyboardDoneBar()
    .task { await flow.resume() }
    .onChange(of: picked) { items in
      guard !items.isEmpty else { return }
      picked = []
      Task { await load(items) }
    }
  }

  // MARK: this import

  @ViewBuilder private var progress: some View {
    ImportSection(title: tr("这次导入", "This import"))
    SheetRows {
      ForEach(Array(flow.posts.enumerated()), id: \.element.id) { i, p in
        if i > 0 { RowDivider(inset: 0) }
        postRow(p)
      }
    }
    if let held = flow.held { Banner(text: held, tone: .mid) }
    if let idle = flow.idle {   // only while no import can be opened for the waiting posts
      ImportNote(text: tr("\(idle.who)的那次导入里没有草稿，也没有正在识别的帖子。结束它可以空出位置，已经存好的组合不受影响。", "The import of \(idle.who) has no draft and nothing being read. Ending it makes room; the combos already kept stay."))
      SecondaryButton(title: flow.ending ? tr("正在结束…", "Ending…") : tr("结束\(idle.who)的那次导入", "End the import of \(idle.who)"), background: Palette.inSheet) { Task { await flow.end(idle) } }
        .disabled(flow.ending)
    }
  }

  @ViewBuilder private func postRow(_ p: CardImportFlow.Post) -> some View {
    if p.stage == .draft, let item = p.itemId {
      NavigationLink { ImportDraftView(nav: nav, flow: flow, itemId: item) } label: { postLabel(p) }
        .buttonStyle(PressScale())
    } else {
      postLabel(p)
    }
  }

  private func postLabel(_ p: CardImportFlow.Post) -> some View {
    VStack(alignment: .leading, spacing: 8) {
      HStack(spacing: 10) {
        PostThumb(cover: p.cover, video: p.media.isVideo)
        VStack(alignment: .leading, spacing: 2) {
          Text(p.name).font(Typo.body).foregroundColor(Palette.text).lineLimit(1)
          if let detail = p.detail { Text(detail).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(1) }
        }
        Spacer(minLength: 4)
        stageMark(p)
      }
      if p.stage.working { ImportSteps(stage: p.stage, video: p.media.isVideo, listen: flow.listen) }
      if case .failed(let why) = p.stage { ImportNote(text: why, tone: .bad) }
      if let note = p.clipNote { ImportNote(text: note, tone: .mid) }
    }
    .padding(.vertical, 12)
    .contentShape(Rectangle())
  }

  @ViewBuilder private func stageMark(_ p: CardImportFlow.Post) -> some View {
    switch p.stage {
    case .waiting:
      Button { flow.remove(p.id) } label: { Icon(.x, size: 16).foregroundColor(Palette.text3).frame(width: 44, height: 44).contentShape(Rectangle()) }
        .accessibilityLabel(tr("移除这条帖子", "Remove this post"))
    case .frames, .listening, .reading: Badge(label: tr("识别中", "Reading"))
    case .draft:
      HStack(spacing: 6) {
        Badge(label: tr("草稿", "Draft"), tone: .mid)
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
    case .saving: Badge(label: tr("切片段中", "Cutting clips"))
    case .saved: Badge(label: tr("已存成组合", "Kept"), tone: .good)
    case .failed: Badge(label: tr("没认出来", "Not read"), tone: .bad)
    case .dropped: Badge(label: tr("已放弃", "Dropped"))
    }
  }

  /// Drafts of this creator's open import that were read earlier.
  @ViewBuilder private var earlier: some View {
    ImportSection(title: tr("之前识别好的草稿", "Drafts read earlier"))
    SheetRows {
      ForEach(Array(flow.earlier.enumerated()), id: \.element.id) { i, it in
        if i > 0 { RowDivider(inset: 0) }
        NavigationLink { ImportDraftView(nav: nav, flow: flow, itemId: it.id) } label: {
          HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
              Text(it.title ?? it.label).font(Typo.body).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
              Text(tr("热身 \(it.warmupCount) · 训练 \(it.mainCount)", "Warm-up \(it.warmupCount) · training \(it.mainCount)")).font(Typo.caption).foregroundColor(Palette.text2)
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
  }

  // MARK: the next post

  @ViewBuilder private var compose: some View {
    ImportSection(title: flow.posts.isEmpty ? tr("帖子链接", "The post's link") : tr("再加一条帖子", "Another post"))
    HStack(alignment: .bottom, spacing: 8) {
      FormField(label: "", text: $link, placeholder: tr("贴上小红书或抖音的帖子链接", "Paste the post's link"), keyboard: .URL, background: Palette.inSheet)
        .onSubmit { check() }
      Button { paste() } label: {
        HStack(spacing: 4) {
          Icon(.clipboardPaste, size: 16)
          Text(tr("粘贴", "Paste")).font(Typo.bodyStrong)
        }
        .foregroundColor(Palette.text)
        .padding(.horizontal, 14).frame(minHeight: 46)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Palette.inSheet))
      }
      .buttonStyle(PressScale())
    }
    linkNote
    ImportSection(title: tr("保存到手机的那一份", "The copy saved on this phone"))
    PhotosPicker(selection: $picked, maxSelectionCount: flow.limits.maxImages, matching: .any(of: [.images, .videos])) { pickerRow }
      .buttonStyle(PressScale())
    ImportNote(text: tr("先在小红书或抖音里把这条帖子的视频或图片保存到相册，再在这里选它。视频只在手机上抽帧和切片段，不会上传。", "Save the post's video or pictures to Photos in the platform's app first, then pick it here. The video is only read on this phone (frames and clips); it is not uploaded."))
    if media?.isVideo == true {
      SheetRows {
        ToggleRow(title: tr("把讲解转成文字", "Voice-over to text"),
                  subtitle: tr("在这台手机上识别，声音不上传；能帮 AI 找到每个动作的讲解位置", "Recognised on this phone, the audio is not uploaded; it helps the AI find where each exercise is explained"), isOn: $flow.listen)
      }
    }
    start
    if !flow.running {
      SecondaryButton(icon: .plus, title: tr("再加一条帖子", "Add another post"), background: Palette.inSheet) { submit(start: false) }
    }
  }

  /// Which AI gets the posts and on whose bill, right above the button that sends them.
  @ViewBuilder private var start: some View {
    if let r = flow.reader, !r.ready {
      if flow.held == nil { Banner(text: r.message ?? tr("先在「我 → AI 设置」里接入你自己的 AI", "Set up your own AI in Me → AI settings first"), tone: .mid) }
    } else {
      ImportNote(text: ImportReader.note(flow.reader))
      if flow.edited, flow.held == nil { ImportNote(text: tr("它的设置可能改过，确认后再开始。", "Its settings may have changed; check before you start."), tone: .mid) }
    }
    PrimaryButton(title: tr("开始识别", "Start reading"), busy: loading || flow.ending) { submit(start: true) }
  }

  @ViewBuilder private var linkNote: some View {
    switch linked {
    case .none: ImportNote(text: tr("链接用来注明出处，以后可以从组合里打开原帖。没有链接也能导入。", "The link credits the source and opens the post from the combo later. A post can be imported without one."))
    case .checking: ImportNote(text: tr("正在看这个链接…", "Checking the link…"))
    case .ok(let a):
      Badge(label: a.platformName.map { tr("已贴上 · \($0)", "Pasted · \($0)") } ?? tr("已贴上", "Pasted"), tone: .good)
      ImportNote(text: a.note)
    case .bad(let why): ImportNote(text: why, tone: .bad)
    }
  }

  private var pickerRow: some View {
    HStack(spacing: 10) {
      Icon(media?.isVideo == false ? .image : .video, size: 18).foregroundColor(Palette.text2)
      Text(media?.name ?? tr("选视频或图片", "Pick the video or pictures")).font(Typo.body).foregroundColor(Palette.text)
      Spacer(minLength: 4)
      if loading {
        ProgressView().controlSize(.small)
      } else if media != nil {
        Text(tr("换一份", "Change")).font(Typo.caption).foregroundColor(Palette.text2)
      } else {
        Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
      }
    }
    .padding(.vertical, 14).padding(.horizontal, 14)
    .frame(minHeight: 48)
    .background(RoundedRectangle(cornerRadius: Metrics.cardRadius, style: .continuous).fill(Palette.inSheet))
    .contentShape(Rectangle())
  }

  private func paste() {
    guard let text = UIPasteboard.general.string, !text.isEmpty else {
      nav.say(Toast(tr("剪贴板里没有文字", "Nothing to paste")))
      return
    }
    link = text
    check()
  }

  /// Takes the link out of what was pasted and asks the server which platform it is (and for the page's text where it
  /// may read that page).
  private func check() {
    let typed = link.trimmingCharacters(in: .whitespacesAndNewlines)
    if typed.isEmpty {
      linked = .none
      return
    }
    guard let url = PostLink.url(in: typed) else {
      linked = .bad(tr("没找到以 https:// 开头的链接", "No link starting with https:// was found"))
      return
    }
    link = url
    linked = .checking
    Task {
      do {
        let answer = try await nav.store.readLink(url)
        guard link == url else { return }
        linked = answer.map { LinkState.ok($0) } ?? LinkState.bad(tr("这个链接没看懂", "This link was not understood"))
      } catch {
        if link == url { linked = .bad(TrainingStore.message(error)) }
      }
    }
  }

  /// What the photo library picker returned: one video, or the pictures of an image post.
  private func load(_ items: [PhotosPickerItem]) async {
    loading = true
    defer { loading = false }
    if let movie = items.first(where: { $0.supportedContentTypes.contains { $0.conforms(to: .movie) } }) {
      guard let file = await movie.movie() else {
        nav.say(Toast(tr("这份视频读不出来", "This video cannot be read")))
        return
      }
      let seconds = await CardImportMedia.length(file.url)
      media = .video(file, seconds: seconds)
      return
    }
    var pictures: [UIImage] = []
    for item in items {
      if let d = try? await item.loadTransferable(type: Data.self), let image = UIImage(data: d) { pictures.append(image) }
    }
    if pictures.isEmpty {
      nav.say(Toast(tr("这些图片读不出来", "These pictures cannot be read")))
    } else {
      media = .pictures(pictures)
    }
  }

  /// Hands the post in the form over; `start` also begins reading.
  private func submit(start: Bool) {
    if let m = media, flow.room {
      var url: String?
      var text: String?
      if !link.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
        switch linked {
        case .ok(let a):
          url = a.url
          text = a.pageText
        case .bad(let why):
          nav.say(Toast(why))
          return
        case .none, .checking:
          if linked == .none { check() }
          nav.say(Toast(tr("链接还在检查，稍等一下再点", "The link is still being checked; try again in a moment")))
          return
        }
      }
      flow.add(link: url, pageText: text, media: m)
      media = nil
      link = ""
      linked = .none
    } else if !start || !flow.posts.contains(where: { $0.stage == .waiting }) {
      nav.say(Toast(tr("先选保存到手机的视频或图片", "Pick the saved video or pictures first")))
      return
    }
    if start { flow.run() }
  }
}

/// The cover of a post once its frames are read, or a quiet tile.
private struct PostThumb: View {
  let cover: Data?
  let video: Bool

  var body: some View {
    Group {
      if let cover, let image = UIImage(data: cover) {
        Image(uiImage: image).resizable().scaledToFill()
      } else {
        Icon(video ? .video : .image, size: 18).foregroundColor(Palette.text2)
          .frame(width: 44, height: 44)
          .background(Palette.surface2)
      }
    }
    .frame(width: 44, height: 44)
    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
    .accessibilityHidden(true)
  }
}

/// 确认草稿: what the AI read from one post (its two phases, sets, where each exercise is explained), for the user to
/// correct; 「存成组合」 keeps it, and the explanation clips are then cut from the saved video.
struct ImportDraftView: View {
  let nav: TrainingNav
  @ObservedObject var flow: CardImportFlow
  let itemId: Int
  @Environment(\.dismiss) private var dismiss
  @Environment(\.openURL) private var openURL
  @State private var draft: ImportDraft?
  @State private var title = ""
  @State private var failed: String?
  /// It is not a draft any more, and why: nothing to try again.
  @State private var gone: String?
  @State private var busy = false
  @State private var asking = false

  var body: some View {
    TrainingPage(nav: nav, title: tr("确认草稿", "Check the draft")) {
      if let d = draft {
        content(d)
      } else if let gone {
        ImportNote(text: gone)
      } else if let failed {
        RetryNote(text: failed, retry: { Task { await load() } })
      } else {
        EmptyNote(text: "…")
      }
    }
    .keyboardDoneBar()
    .task { if draft == nil { await load() } }
    .confirmationDialog(tr("放弃这份草稿？这条帖子不会存成组合。", "Drop this draft? The post will not become a combo."), isPresented: $asking, titleVisibility: .visible) {
      Button(tr("放弃草稿", "Drop the draft"), role: .destructive) { drop() }
      Button(tr("取消", "Cancel"), role: .cancel) {}
    }
  }

  private func content(_ d: ImportDraft) -> some View {
    VStack(alignment: .leading, spacing: 12) {
      FormField(label: tr("组合名称", "Name"), text: $title, background: Palette.inSheet)
      source(d)
      checks(d)
      if !d.warmup.isEmpty { phase(d, tr("热身组合", "Warm-up"), tr("\(d.warmup.count) 个动作", "\(d.warmup.count) exercises"), d.warmup) }
      phase(d, tr("训练组合", "Training"), tr("\(d.main.count) 个动作", "\(d.main.count) exercises"), d.main)
      ImportNote(text: tr("点一个动作可以改组数、调片段的起止时间，或删掉它。", "Tap an exercise to change its sets, move its clip, or remove it."))
      PrimaryButton(title: busy ? tr("保存中…", "Saving…") : tr("存成组合", "Keep as a combo"), busy: busy) { keep() }
      SecondaryButton(title: tr("放弃", "Drop"), tone: .bad, background: Palette.inSheet) { asking = true }
    }
  }

  /// "From A · Douyin · video 0:58", and the post's link.
  private func source(_ d: ImportDraft) -> some View {
    var kind = TrainingCardDetail.kindName(d.item.sourceKind)
    if let s = d.item.durationSec, !kind.isEmpty { kind += " " + ClipClock.text(s) }
    let parts = [flow.creator.name, flow.creator.platformName, kind].filter { !$0.isEmpty }
    let url = d.item.sourceURL.flatMap { URL(string: $0) }.flatMap { $0.scheme == "https" ? $0 : nil }
    return HStack(spacing: 6) {
      Text(tr("来自 ", "From ") + parts.joined(separator: " · ")).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(2)
      if let url {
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

  @ViewBuilder private func checks(_ d: ImportDraft) -> some View {
    if d.item.sameLinkCardId != nil {
      Banner(text: tr("这条链接已经做成过一套组合，再存会多出一套。", "This link already became a combo; keeping the draft adds another one."), tone: .mid)
    }
    if d.item.sameNameCardId != nil {
      Banner(text: tr("已经有同名的组合，改个名字再存。", "A combo of this name exists; change the name first."), tone: .mid)
    }
    if !d.banned.isEmpty {
      let names = d.banned.map(\.name).joined(separator: tr("、", ", "))
      Banner(text: tr("有 \(d.banned.count) 个禁用动作（\(names)）。排进计划时会拦住，或者换成安全的替代动作。", "\(d.banned.count) banned (\(names)). The plan refuses it, or swaps in a safe alternative."), tone: .bad)
    }
    if !d.unresolved.isEmpty {
      let names = d.unresolved.joined(separator: tr("、", ", "))
      Banner(text: tr("动作库里没有：\(names)。可以先存，再让 Jarvis 换成库里的动作。", "Not in the library: \(names). Keep it and let Jarvis swap in a library exercise."), tone: .mid)
    }
  }

  private func phase(_ d: ImportDraft, _ name: String, _ note: String, _ rows: [ImportDraft.Row]) -> some View {
    VStack(alignment: .leading, spacing: 8) {
      ImportSection(title: name, note: note)
      SheetRows {
        ForEach(Array(rows.enumerated()), id: \.element.id) { i, r in
          if i > 0 { RowDivider(inset: 0) }
          NavigationLink { ImportRowEditView(nav: nav, flow: flow, draft: d, row: r, done: { draft = $0 }) } label: { rowLabel(d, r) }
            .buttonStyle(PressScale())
        }
      }
    }
  }

  private func rowLabel(_ d: ImportDraft, _ r: ImportDraft.Row) -> some View {
    HStack(spacing: 10) {
      VStack(alignment: .leading, spacing: 2) {
        HStack(spacing: 6) {
          Text(r.name).font(Typo.body).foregroundColor(Palette.text).lineLimit(2).multilineTextAlignment(.leading)
          if r.known { ExerciseStatusBadge(status: r.status) } else { Badge(label: tr("库里没有", "Not in library"), tone: .mid) }
        }
        if let clip = r.clip {
          Text(tr("讲解片段 \(clip)", "Clip \(clip)")).font(Typo.caption).monospacedDigit().foregroundColor(Palette.text2).lineLimit(1)
        } else if let m = r.mediaIndex {
          Text(tr("第 \(m + 1) 张图", "Picture \(m + 1)")).font(Typo.caption).foregroundColor(Palette.text2).lineLimit(1)
        }
      }
      Spacer(minLength: 4)
      if r.group != nil { Badge(label: tr("超级组", "Superset")) }
      Text(r.setsText).font(Typo.body).monospacedDigit().foregroundColor(Palette.text2).lineLimit(1)
      Icon(.chevronRight, size: 14).foregroundColor(Palette.text3)
    }
    .padding(.vertical, 10)
    .contentShape(Rectangle())
  }

  private func load() async {
    failed = nil
    guard let batch = flow.batch else {
      gone = tr("这次导入已经结束了", "This import is over")
      return
    }
    do {
      guard let d = try await nav.store.importDraft(batch.id, itemId) else {
        await flow.refresh()   // kept or dropped elsewhere: it leaves the list too
        guard flow.batch?.item(itemId)?.status != "draft" else { throw APIError.decoding("item") }
        gone = flow.batch == nil ? tr("这次导入已经结束了", "This import is over") : tr("这份草稿已经处理过了", "This draft was dealt with already")
        return
      }
      draft = d
      title = d.title
    } catch {
      failed = CardImportFlow.message(error)
    }
  }

  private func keep() {
    guard let current = draft else { return }
    guard let batch = flow.batch else {
      nav.say(Toast(tr("这次导入已经结束了", "This import is over")))
      return
    }
    let name = title.trimmingCharacters(in: .whitespaces)
    guard !name.isEmpty else {
      nav.say(Toast(tr("先给组合起个名字", "Give the combo a name first")))
      return
    }
    busy = true
    Task {
      var d = current
      if name != d.title {
        // the name goes to the server first: the combo is kept as the server holds the draft
        d.title = name
        do {
          guard let saved = try await nav.store.saveDraft(batch.id, itemId, body: d.body()) else { throw APIError.decoding("item") }
          d = saved
          draft = saved
        } catch {
          busy = false
          nav.say(Toast(CardImportFlow.message(error)))
          return
        }
      }
      let kept = await flow.keep(itemId, draft: d)
      busy = false
      switch kept {
      case .no(let why): nav.say(Toast(why))
      case .combo(let note):
        nav.say(Toast(note.map { tr("组合已存好，", "Kept. ") + $0 } ?? tr("已存成组合", "Kept as a combo")))
        dismiss()
      }
    }
  }

  private func drop() {
    Task {
      if let error = await flow.drop(itemId) {
        nav.say(Toast(error))
      } else {
        dismiss()
      }
    }
  }
}

/// One exercise of a draft: its sets, reps and rest, the clip's start and end in the saved video; or out of the draft.
struct ImportRowEditView: View {
  let nav: TrainingNav
  @ObservedObject var flow: CardImportFlow
  let draft: ImportDraft
  let row: ImportDraft.Row
  let done: (ImportDraft) -> Void
  @Environment(\.dismiss) private var dismiss
  @State private var form: ImportRowForm
  @State private var busy = false

  init(nav: TrainingNav, flow: CardImportFlow, draft: ImportDraft, row: ImportDraft.Row, done: @escaping (ImportDraft) -> Void) {
    self.nav = nav
    self.flow = flow
    self.draft = draft
    self.row = row
    self.done = done
    _form = State(initialValue: ImportRowForm(row: row))
  }

  private var video: Bool { draft.item.sourceKind == "video" }
  /// The exercises the page changes: one, or a superset as a whole.
  private var set: [ImportDraft.Row] { draft.together(row) }

  var body: some View {
    TrainingPage(nav: nav, title: set.count > 1 ? tr("改超级组", "Edit superset") : tr("改动作", "Edit exercise")) {
      VStack(alignment: .leading, spacing: 12) {
        ForEach(set) { r in
          HStack(spacing: 6) {
            Text(r.name).font(.system(size: 22, weight: .semibold)).foregroundColor(Palette.text).fixedSize(horizontal: false, vertical: true)
            if r.known { ExerciseStatusBadge(status: r.status) } else { Badge(label: tr("库里没有", "Not in library"), tone: .mid) }
          }
        }
        if set.count > 1 {
          ImportNote(text: tr("这 \(set.count) 个动作连着做。下面改的是整组：组数、次数、休息和片段对每个动作都一样。", "These \(set.count) exercises are done back to back. What you set below is for the whole set: the same sets, reps, rest and clip for each."))
        }
        HStack(alignment: .bottom, spacing: 8) {
          FormField(label: tr("组数", "Sets"), text: $form.sets, keyboard: .numberPad, background: Palette.inSheet)
          FormField(label: tr("最少次数", "Reps from"), text: $form.repLow, keyboard: .numberPad, background: Palette.inSheet)
          FormField(label: tr("最多次数", "Reps to"), text: $form.repHigh, keyboard: .numberPad, background: Palette.inSheet)
        }
        FormField(label: tr("组间休息（秒）", "Rest (s)"), text: $form.rest, keyboard: .numberPad, background: Palette.inSheet)
        if video {
          HStack(alignment: .bottom, spacing: 8) {
            FormField(label: tr("讲解片段开始", "Clip from"), text: $form.clipStart, placeholder: "0:19", keyboard: .numbersAndPunctuation, background: Palette.inSheet)
            FormField(label: tr("讲解片段结束", "Clip to"), text: $form.clipEnd, placeholder: "0:31", keyboard: .numbersAndPunctuation, background: Palette.inSheet)
          }
          ImportNote(text: clipNote)
        }
        PrimaryButton(title: busy ? tr("保存中…", "Saving…") : tr("保存", "Save"), busy: busy) { save() }
        SecondaryButton(icon: .trash, title: set.count > 1 ? tr("从组里删掉「\(row.name)」", "Take “\(row.name)” out of the set") : tr("删掉这个动作", "Remove this exercise"), tone: .bad, background: Palette.inSheet) { send(draft.replacing(row.key, with: nil)) }
      }
    }
    .keyboardDoneBar()
  }

  private var clipNote: String {
    let length = draft.item.durationSec.map { tr("视频全长 \(ClipClock.text($0))。", "The video is \(ClipClock.text($0)) long. ") } ?? ""
    return length + tr("写成 分:秒；两格都留空就不切这个动作的片段。", "Write m:ss; leave both empty for no clip of this exercise.")
  }

  private func save() {
    let out = form.apply(to: row, maxClip: flow.limits.maxClipSec, duration: draft.item.durationSec)
    guard let changed = out.row else {
      if let e = out.error { nav.say(Toast(e)) }
      return
    }
    send(draft.replacing(row.key, with: changed), check: row.key)
  }

  /// The corrected draft goes to the server; the page behind shows the server's answer. `check`: the row whose values must
  /// be in that answer, or the user is told.
  private func send(_ next: ImportDraft?, check key: Int? = nil) {
    guard let next else {
      nav.say(Toast(tr("训练组合至少留一个动作", "The training phase needs at least one exercise")))
      return
    }
    guard let batch = flow.batch else {
      nav.say(Toast(tr("这次导入已经结束了", "This import is over")))
      return
    }
    busy = true
    Task {
      do {
        guard let saved = try await nav.store.saveDraft(batch.id, draft.item.id, body: next.body()) else { throw APIError.decoding("item") }
        busy = false
        done(saved)
        if let key, !next.kept(key, in: saved) {
          nav.say(Toast(tr("存下来的和你填的不完全一样，看一眼再存成组合", "What was saved differs from what you set; check it before keeping the combo")))
        }
        dismiss()
      } catch {
        busy = false
        nav.say(Toast(CardImportFlow.message(error)))
      }
    }
  }
}

/// A followed creator: name, platform, the profile link the user pastes (opened on the phone only) and how often to be
/// reminded to look for new posts. A new one (`creator` nil), or the record of a creator that has combos.
struct CreatorEditView: View {
  let nav: TrainingNav
  let creator: FollowCreator?
  /// Pushed from the creator's page: saving goes back to it instead of closing the sheet.
  var pushed = false
  @Environment(\.dismiss) private var dismiss
  @State private var form: CreatorForm
  @State private var busy = false
  @State private var asking = false

  init(nav: TrainingNav, creator: FollowCreator?, pushed: Bool = false) {
    self.nav = nav
    self.creator = creator
    self.pushed = pushed
    let limits = nav.store.follow?.importing ?? ImportLimits()
    _form = State(initialValue: CreatorForm(name: creator?.name ?? "", platform: creator?.platform ?? "",
                                            profile: creator?.record?.profileURL?.absoluteString ?? "",
                                            remindDays: creator?.record?.remindDays ?? limits.remindDefaultDays))
  }

  private var limits: ImportLimits { nav.store.follow?.importing ?? ImportLimits() }

  var body: some View {
    TrainingPage(nav: nav, title: creator == nil ? tr("添加博主", "Add a creator") : tr("跟练博主", "Creator")) {
      VStack(alignment: .leading, spacing: 12) {
        if let c = creator {
          Text(c.name).font(.system(size: 22, weight: .semibold)).foregroundColor(Palette.text).fixedSize(horizontal: false, vertical: true)
        } else {
          FormField(label: tr("博主名字", "Creator's name"), text: $form.name, background: Palette.inSheet)
        }
        ImportSection(title: tr("平台", "Platform"))
        WrapLayout(spacing: 6) {
          ForEach(nav.store.follow?.platforms ?? []) { p in
            ToggleChip(title: p.name, on: form.platform == p.key) { form.platform = form.platform == p.key ? "" : p.key }
          }
        }
        FormField(label: tr("主页链接（可不填）", "Profile link (optional)"), text: $form.profile, placeholder: "https://", keyboard: .URL, background: Palette.inSheet)
        ImportNote(text: tr("只在你点「去主页看看」时在手机上打开；服务器不会去读这个主页。", "Opened on this phone only when you tap “Open the profile”; the server never reads the profile."))
        ImportSection(title: tr("提醒我去看新帖子", "Remind me to look for new posts"))
        WrapLayout(spacing: 6) {
          ForEach(CreatorForm.intervals(limits, current: creator?.record?.remindDays ?? limits.remindDefaultDays), id: \.self) { d in
            ToggleChip(title: CreatorForm.intervalName(d), on: form.remindDays == d) { form.remindDays = d }
          }
        }
        PrimaryButton(title: busy ? tr("保存中…", "Saving…") : tr("保存", "Save"), busy: busy) { save() }
        if creator?.record != nil {
          SecondaryButton(title: tr("不再关注", "Stop following"), tone: .bad, background: Palette.inSheet) { asking = true }
        }
      }
    }
    .keyboardDoneBar()
    .confirmationDialog(tr("不再关注这位博主？不会再提醒，已有的组合还在。", "Stop following this creator? No more reminders; the combos stay."), isPresented: $asking, titleVisibility: .visible) {
      Button(tr("不再关注", "Stop following"), role: .destructive) { unfollow() }
      Button(tr("取消", "Cancel"), role: .cancel) {}
    }
  }

  private func save() {
    let req = form.request()
    guard let body = req.body else {
      if let e = req.error { nav.say(Toast(e)) }
      return
    }
    busy = true
    Task {
      let error = await nav.store.saveCreator(id: creator?.record?.id, body: body)
      busy = false
      if let error {
        nav.say(Toast(error))
      } else if pushed {
        nav.say(Toast(tr("已保存", "Saved")))
        dismiss()
      } else {
        nav.finish(Toast(tr("已添加，点开博主就能导入帖子", "Added. Open the creator to import a post")))
      }
    }
  }

  private func unfollow() {
    guard let id = creator?.record?.id else { return }
    Task {
      if let error = await nav.store.deleteCreator(id) {
        nav.say(Toast(error))
      } else {
        nav.finish(Toast(tr("已不再关注", "No longer following")))
      }
    }
  }
}
