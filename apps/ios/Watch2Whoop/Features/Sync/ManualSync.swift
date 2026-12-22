import Foundation

/// What a sync the user asked for came to (Jarvis 「立即同步」): said as it is, never 「同步完成」 for a round that did not run
/// or left something behind. Pure (unit-tested), from the facts of the round that just ended.
enum ManualSync: Equatable {
  case done
  /// The round ran, part of it is still to come.
  case partial(String)
  /// No round ran (not set up, no permission, one is already running).
  case notRun(String)
  /// The round stopped (offline, signed out, the phone locked).
  case failed(String)

  struct Facts: Equatable {
    var permission: SyncDiagnosis.Permission = .asked
    var consentRequired = false
    var serverProblem: String?
    var engineActive = true
    /// The engine's own stop in this round, nil = it finished.
    var stop: String?
    /// The stop and the read problem of the beat-to-beat / ECG / drinks pass, nil = it finished.
    var rawStop: String?
    var rawReadProblem: String?
    /// Types the phone has newer data of than the server, after the round.
    var behind: [String] = []
  }

  static func of(_ f: Facts) -> ManualSync {
    if f.serverProblem == "unauthorized" { return .failed(tr("登录失效，没有同步", "Signed out; nothing was synced")) }
    if f.serverProblem != nil { return .failed(tr("连不上服务器，没有同步", "Can't reach the server; nothing was synced")) }
    if f.consentRequired { return .notRun(tr("确认同意书后才能同步", "Accept the consent first, then sync")) }
    switch f.permission {
    case .notAsked: return .notRun(tr("还没允许读取「健康」，没有同步", "Health access isn't allowed yet; nothing was synced"))
    case .unavailable: return .notRun(tr("这台设备没有「健康」，没有同步", "This device has no Health; nothing was synced"))
    default: break
    }
    guard f.engineActive else { return .notRun(tr("这台手机的同步还没开启", "Sync isn't on for this phone yet")) }
    switch f.stop {
    case nil: break
    case "budget": return .partial(tr("传了一部分，剩下的会接着传", "Part of it is uploaded; the rest follows"))
    case "busy": return .notRun(tr("已经有一次同步在进行", "A sync is already running"))
    case "consent_required": return .notRun(tr("确认同意书后才能同步", "Accept the consent first, then sync"))
    case "unauthorized": return .failed(tr("登录失效，没有同步完", "Signed out; the sync didn't finish"))
    case "offline": return .failed(tr("网络断了，没有同步完", "The connection dropped; the sync didn't finish"))
    case "locked": return .failed(tr("手机锁着读不到「健康」，解锁后再试", "Health can't be read while the phone is locked; unlock and try again"))
    case "off": return .notRun(tr("这台手机的同步还没开启", "Sync isn't on for this phone yet"))
    default: return .failed(tr("同步没有完成，请稍后重试", "The sync didn't finish; try again shortly"))
    }
    if !f.behind.isEmpty {
      let sep = tr("、", ", ")
      let names = f.behind.prefix(3).joined(separator: sep) + (f.behind.count > 3 ? tr(" 等", " and more") : "")
      return .partial(tr("同步过了，还有没传上去的：\(names)", "Synced, but not everything arrived: \(names)"))
    }
    if f.rawStop != nil || f.rawReadProblem != nil {
      return .partial(tr("主要数据已同步，还有一部分没传完", "The main data is synced; part of the rest is still to come"))
    }
    return .done
  }
}
