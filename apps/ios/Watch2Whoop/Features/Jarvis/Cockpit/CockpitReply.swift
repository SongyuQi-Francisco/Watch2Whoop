import CoreGraphics
import Foundation

/// The structured card that unfolds above the core when a flow ends (jarvis-cockpit.html `cardBody`): one graphic, a few
/// numbers, one or two actions. The full answer stays in the conversation (「展开对话 ›」).
enum CockpitReply: Equatable {
  case answer(Answer)
  case meal(Meal)

  /// The card's height before it unfolds (the prototype's CARDH).
  var height: CGFloat {
    switch self {
    case .answer(let a): return a.gauge == nil && a.readings.isEmpty ? 150 : 214
    case .meal: return 190
    }
  }

  /// A question's verdict: the answer's first words, today's recovery as the gauge, three readings.
  struct Answer: Equatable {
    var question: String
    var verdict: String
    var sub: String?
    var gauge: Gauge?
    var readings: [Reading] = []
    /// Primary action on the answer card (`do`, `open`, or `send`).
    var primary: Primary?
    /// Optional secondary action (`open` or `send`) shown alongside the primary button.
    var secondary: Primary? = nil
    /// Optional SSE `event: navigate` emitted during this turn (for direct cockpit navigation).
    var navigate: JarvisNavigateEvent? = nil
    /// The answer logged something the app has no id of (the AI's own write): 撤销 asks the AI, who undoes it after a yes
    /// in the conversation. The sentence sent.
    var undoText: String?
  }

  struct Gauge: Equatable {
    var value: String
    var fraction: Double
    var tone: Tone
  }

  struct Reading: Equatable {
    var value: String
    var label: String
  }

  struct Primary: Equatable {
    var title: String
    var page: String
    var card: JSONValue? = nil
    var doAction: JarvisDoAction? = nil
    var sendText: String? = nil

    init(title: String, page: String, card: JSONValue? = nil, doAction: JarvisDoAction? = nil, sendText: String? = nil) {
      self.title = title
      self.page = page
      self.card = card
      self.doAction = doAction
      self.sendText = sendText
    }

    init(action: CockpitCardAction) {
      switch action {
      case .doAction(let act, let card):
        self.init(title: act.label, page: act.fallbackPage ?? "", card: card, doAction: act, sendText: nil)
      case .open(let title, let page, let card):
        self.init(title: title, page: page, card: card, doAction: nil, sendText: nil)
      case .send(let title, let text):
        self.init(title: title, page: "", card: nil, doAction: nil, sendText: text)
      }
    }
  }

  /// 「已记到午餐」: what was logged, its kcal and macros, and the day's kcal before and after.
  struct Meal: Equatable {
    var slot: String
    var name: String
    var kcal: Double?
    var macros: [Macro]
    var dayBefore: Double
    var dayAfter: Double
    var goal: Double?
  }

  struct Macro: Equatable {
    var label: String
    var grams: Double?
    /// Of the day's goal for this macro (nil = no goal: no bar).
    var fraction: Double?
  }
}

/// Pure helpers the controller uses (tested in JarvisCockpitTests).
enum CockpitText {
  /// The verdict and the line under it, from the AI's answer: the first bold run if the answer starts with one
  /// (「**可以练**，恢复在正常范围。」), otherwise the first clause; the rest of the first sentence is the sub line.
  static func verdict(from answer: String) -> (verdict: String, sub: String?) {
    let text = answer.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !text.isEmpty else { return ("…", nil) }
    let firstLine = text.split(whereSeparator: \.isNewline).first.map(String.init) ?? text
    let enders: Set<Character> = ["。", "！", "？", ".", "!", "?", "；", ";"]
    let breaks: Set<Character> = ["，", ",", "：", ":", "、", "—"]
    var sentence = String(firstLine.prefix { !enders.contains($0) })
    if sentence.isEmpty { sentence = firstLine }
    var verdict: String
    var rest: String
    if sentence.hasPrefix("**"), let end = sentence.dropFirst(2).range(of: "**") {
      verdict = String(sentence[sentence.index(sentence.startIndex, offsetBy: 2)..<end.lowerBound])
      rest = String(sentence[end.upperBound...])
    } else {
      let head = sentence.prefix { !breaks.contains($0) }
      verdict = String(head)
      rest = String(sentence.dropFirst(head.count))
    }
    verdict = clean(verdict)
    rest = clean(String(rest.drop { breaks.contains($0) || $0 == " " }))
    if verdict.isEmpty { verdict = clean(sentence) }
    return (short(verdict, 12), rest.isEmpty ? nil : short(rest, 22))
  }

  /// Markdown marks out, spaces trimmed.
  static func clean(_ s: String) -> String {
    s.replacingOccurrences(of: "**", with: "").replacingOccurrences(of: "__", with: "").replacingOccurrences(of: "`", with: "")
      .trimmingCharacters(in: .whitespacesAndNewlines)
  }

  /// At most `n` characters, with an ellipsis when cut.
  static func short(_ s: String, _ n: Int) -> String {
    s.count > n ? String(s.prefix(n - 1)) + "…" : s
  }

  /// `990 / 2,300 kcal`.
  static func kcal(_ v: Double) -> String {
    let f = NumberFormatter()
    f.numberStyle = .decimal
    f.maximumFractionDigits = 0
    return f.string(from: NSNumber(value: v.rounded())) ?? "\(Int(v.rounded()))"
  }
}
