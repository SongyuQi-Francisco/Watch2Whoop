import SwiftUI
import UIKit
import UserNotifications

@main
struct Watch2WhoopApp: App {
  @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
  @StateObject private var model = AppModel()
  @Environment(\.scenePhase) private var scenePhase

  private var root: some View {
    RootView()
      .environmentObject(model)
      .task { await model.start() }
      .onOpenURL { model.handle(url: $0) }
  }

  var body: some Scene {
    WindowGroup {
      #if DEBUG
      if UnitTestHost.active {
        Color.clear
      } else if let shot = SyncDevShot.state {
        SyncDevShotView(state: shot)   // simulator screenshots of the sync center with made-up data (Debug only)
      } else {
        root
      }
      #else
      root
      #endif
    }
    .onChange(of: scenePhase) { phase in
      // Every return to the foreground: one sync round (the phone is unlocked, so Health can be read), at most every
      // 3 minutes (HealthSyncService.syncOnOpen); the engine's observers and BGTasks cover the time in between.
      guard phase == .active, model.phase == .signedIn else { return }
      Task { await HealthSyncService.shared.syncOnOpen() }
    }
  }
}

#if DEBUG
/// The unit tests run inside the app. Its own pages stay off then: signed in on this simulator, they would take the
/// shared page links the tests set, put sheets up, and talk to the server the simulator is signed in to.
enum UnitTestHost {
  static let active = NSClassFromString("XCTestCase") != nil
}
#endif

/// UIKit hooks the sync needs before any view exists. Both BGTask handlers must be registered before launch finishes;
/// HealthKit's observers are set up again on every launch, including the background launches HealthKit makes for them.
final class AppDelegate: NSObject, UIApplicationDelegate {
  func application(_ application: UIApplication,
                   didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
    // Evidence that background work really runs (BackgroundWakes, docs/ios-native-app.md "Background sync: evidence, not
    // the flag"): the engine reports its BGTask launches and HealthKit observer wakes, before it registers.
    BackgroundWakes.start()
    SyncEngine.onWake = { BackgroundWakes.wake($0) }
    // History backfill (Backfill.swift): its BGProcessingTask, and its background URLSession re-attached so iOS can
    // deliver uploads that finished while the app was not running.
    Backfill.register()
    Backfill.shared.attach()
    // The app's own sync engine (#219): BGAppRefresh `watch2whoop.sync.refresh`, BGProcessing `watch2whoop.sync.process`,
    // HealthKit observers + background delivery, unlock / network-back resumes. It keeps its own configuration (server,
    // token in the Keychain, registry, mode), so background rounds run without any view or account session.
    SyncEngine.register()
    // #340 local history: the history download and a full recompute, BGProcessing `watch2whoop.history.download`
    HistoryBackground.register()
    #if DEBUG
    HistoryBackground.devHook()
    #endif
    Appearance.apply()
    UNUserNotificationCenter.current().delegate = NotificationTaps.shared   // taps → the post (N7); set before launch ends
    return true
  }

  func application(_ application: UIApplication, handleEventsForBackgroundURLSession identifier: String,
                   completionHandler: @escaping () -> Void) {
    BackgroundWakes.wake(BackgroundWakes.Kind.transfer.rawValue)   // iOS relaunched the app for a finished transfer
    if identifier == Backfill.sessionId {
      Backfill.shared.sessionCompletion = completionHandler
      Backfill.shared.attach()
    } else {
      completionHandler()
    }
  }

  func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
    Task { @MainActor in PushRegistration.shared.received(deviceToken) }
  }

  func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
    Task { @MainActor in PushRegistration.shared.failed() }
  }

  /// A background push (the server's `data_changed`, notify/silent.py) or any other remote notification: in the
  /// background it is evidence that iOS wakes the app (BackgroundWakes). Nothing is fetched here yet, so the answer is
  /// `.noData`, which is what happened.
  func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any],
                   fetchCompletionHandler completionHandler: @escaping (UIBackgroundFetchResult) -> Void) {
    BackgroundWakes.wake(BackgroundWakes.Kind.push.rawValue)
    completionHandler(.noData)
  }
}

/// UIKit appearance that SwiftUI does not expose on iOS 16 (tab bar colours of the page's `.tab`).
enum Appearance {
  static func apply() {
    let tab = UITabBarAppearance()
    tab.configureWithDefaultBackground()
    let normal = Palette.uiColor(0xA3A3AA, 0x55555B, slim: .init(light: 0x9D998D, dark: 0x5D5B53))     // --text-3
    let selected = Palette.uiColor(0x111113, 0xF4F4F6, slim: .init(light: 0xD93F0B, dark: 0xFF5A1F))   // --text, --accent in slim
    for layout in [tab.stackedLayoutAppearance, tab.inlineLayoutAppearance, tab.compactInlineLayoutAppearance] {
      layout.normal.iconColor = normal
      layout.normal.titleTextAttributes = [.foregroundColor: normal, .font: UIFont.systemFont(ofSize: 10.5, weight: .medium)]
      layout.selected.iconColor = selected
      layout.selected.titleTextAttributes = [.foregroundColor: selected, .font: UIFont.systemFont(ofSize: 10.5, weight: .medium)]
    }
    UITabBar.appearance().standardAppearance = tab
    UITabBar.appearance().scrollEdgeAppearance = tab
  }
}
