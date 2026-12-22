import SwiftUI
import UIKit

/// The Jarvis key at the bottom centre, above the tab bar, and what it opens. MainTabView lays it over the tabs:
/// `.overlay { JarvisLayer(tab: $selection) }`.
///
/// 2.2.0: the key does one thing. A tap opens the conversation, full screen and in the next frame; closing it is back on
/// the tab and level it was opened from.
struct JarvisLayer: View {
  @Binding var tab: AppTab
  @EnvironmentObject private var session: AccountSession
  @EnvironmentObject private var app: AppModel
  @StateObject private var router = JarvisRouter()

  static let keySize: CGFloat = 58
  /// The height a tab's pages keep free above the tab bar for the key: the key, its 10 pt lift, and the gap iOS leaves
  /// between the content's safe area and the bar's own frame (measured on iOS 26: the key's top is 81 pt above it).
  static let keyClearance: CGFloat = keySize + 30

  var body: some View {
    GeometryReader { g in
      let c = Self.keyCenter(in: g.size, bottomInset: g.safeAreaInsets.bottom)
      ZStack(alignment: .topLeading) {
        JarvisKey { router.tapKey() }
        .position(c)
        JarvisToast(text: router.toast)
          .frame(maxWidth: g.size.width)
          .position(x: c.x, y: c.y - Self.keySize / 2 - 34)
      }
      .frame(width: g.size.width, height: g.size.height, alignment: .topLeading)
    }
    .fullScreenCover(isPresented: shows(.chat), onDismiss: { router.chatLeft() }) {
      if let chat = router.chat {
        JarvisChatView(chat: chat, router: router).environmentObject(session)
      }
    }
    .sheet(isPresented: shows(.camera)) {   // 一键小票 (采购): the camera, then the conversation with the picture
      CameraPicker { img in
        router.sheet = nil
        guard let img else { router.cancelPhoto(); return }
        DispatchQueue.main.asyncAfter(deadline: .now() + JarvisRouter.leaving) { router.sendPhoto(img) }
      }
      .ignoresSafeArea()
    }
    // A detail page opened while the conversation is closed; over an open one JarvisChatView presents it itself, so the
    // conversation stays underneath.
    .sheet(item: Binding(get: { router.sheet == nil ? router.detail : nil },
                         set: { if $0 == nil && router.sheet == nil { router.detail = nil } })) { d in
      JarvisDetailSheet(detail: d) { router.detail = nil }.environmentObject(session)
    }
    .onAppear {
      router.attach(session)
      router.page = tab.rawValue
      router.selectTab = { t in tab = t }
      router.openAppRoute = { r in app.route = r }
      #if DEBUG
      JarvisDemo.run(router: router)
      #endif
    }
    .onChange(of: tab) { t in router.page = t.rawValue }
    // didBecomeActive, not willEnterForeground: a stream that drops while the app is only inactive (Control Center, a call
    // banner, the moment between background and active) is then picked up too, instead of waiting for the next return
    .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
      Task { await router.chat?.resume() }
      if router.ai.mode == .unknown { Task { await router.chat?.loadChoices() } }   // the start had no connection
    }
  }

  private func shows(_ s: JarvisRouter.Sheet) -> Binding<Bool> {
    Binding(get: { router.sheet == s }, set: { if !$0 && router.sheet == s { router.sheet = nil } })
  }

  /// Above the tab bar, centred. Before iOS 26 the bar is 49 pt high above the home indicator. iOS 26's floating bar keeps
  /// its place against the screen's bottom edge: on a phone with a home button (no home indicator, `bottomInset` 0, the
  /// iPhone SE) it reaches 34 pt further into the safe area, and a key placed against the safe area sat on the bar's top
  /// edge and over the faces above it.
  static func keyCenter(in size: CGSize, bottomInset: CGFloat) -> CGPoint {
    CGPoint(x: size.width / 2, y: size.height - barHeight(bottomInset: bottomInset) - keySize / 2 - 10)
  }

  /// How far the tab bar reaches above the bottom of the safe area.
  static func barHeight(bottomInset: CGFloat) -> CGFloat {
    guard #available(iOS 26.0, *) else { return 49 }
    return 62 + max(0, homeIndicator - bottomInset)
  }

  /// The home indicator's safe-area height on the phones that have one.
  static let homeIndicator: CGFloat = 34
}

/// Feedback generators made once and warmed up when a finger lands on the key, so the first tick does not stall a frame.
@MainActor
enum JarvisHaptics {
  static let light = UIImpactFeedbackGenerator(style: .light)
  static let notice = UINotificationFeedbackGenerator()

  static func prepare() { light.prepare() }
}
