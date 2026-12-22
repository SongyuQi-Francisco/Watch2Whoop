import SwiftUI

/// The Jarvis key: a plain button. It answers on the way down (the press) and acts on the way up; no hold, no double tap and
/// no menu, so there is nothing to wait for before it acts.
struct JarvisKey: View {
  let action: () -> Void

  /// The round area that takes the tap (68 pt).
  static let hit: CGFloat = 68

  var body: some View {
    Button {
      action()
      JarvisHaptics.light.impactOccurred()
    } label: {
      JarvisCore()
        .frame(width: Self.hit, height: Self.hit)
        .contentShape(Circle())
    }
    .buttonStyle(Press())
    .accessibilityLabel("Jarvis")
    .accessibilityHint(tr("打开对话", "Opens the conversation"))
  }

  private struct Press: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
      configuration.label
        .scaleEffect(configuration.isPressed ? 0.94 : 1)
        .animation(configuration.isPressed ? PressScale.down : PressScale.up, value: configuration.isPressed)
        .onChange(of: configuration.isPressed) { if $0 { JarvisHaptics.prepare() } }
    }
  }
}

/// The key's mark, unchanged since 2.1.0 (docs/design/2.0.1/jarvis-cockpit.html): tick ring, three segments, inverted
/// triangle with a lit inner triangle, soft glow. Drawn once; it does not move.
struct JarvisCore: View {
  private static let accent = Color(red: 0x8F / 255, green: 0xDC / 255, blue: 0xFF / 255)
  private static let ink = Color(red: 0xF4 / 255, green: 0xF4 / 255, blue: 0xF6 / 255)
  private static let disc = Color(red: 0x08 / 255, green: 0x09 / 255, blue: 0x0B / 255)
  /// Room around the key for its glow.
  private static let canvas: CGFloat = 130

  var body: some View {
    Canvas { ctx, size in
      let c = CGPoint(x: size.width / 2, y: size.height / 2), a = Self.accent
      ctx.drawLayer { g in
        g.addFilter(.shadow(color: a.opacity(0.6), radius: 5))
        g.addFilter(.shadow(color: a.opacity(0.27), radius: 14))
        let r = JarvisLayer.keySize / 2
        let disc = Path(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r))
        g.fill(disc, with: .color(Self.disc))
        g.stroke(disc, with: .color(a.opacity(0.5)), lineWidth: 1)
        for i in 0..<24 {
          let major = i % 6 == 0
          var p = Path()
          p.move(to: Self.point(22, Double(i) * 15, c))
          p.addLine(to: Self.point(major ? 26.5 : 25, Double(i) * 15, c))
          g.stroke(p, with: .color(a.opacity(major ? 0.95 : 0.5)), style: Self.round(1))
        }
        for i in 0..<3 {
          var p = Path()
          for k in 0...29 {
            let q = Self.point(17.5, Double(i) * 120 + 84 * Double(k) / 29, c)
            if k == 0 { p.move(to: q) } else { p.addLine(to: q) }
          }
          g.stroke(p, with: .color(a.opacity(0.85)), style: Self.round(1.5))
        }
        g.stroke(Self.triangle(11.5, c), with: .color(Self.ink), style: StrokeStyle(lineWidth: 1.6, lineJoin: .round))
        let inner = Self.triangle(4.6, c)
        g.fill(inner, with: .color(a.opacity(0.6)))
        g.stroke(inner, with: .color(a.opacity(0.6)), style: StrokeStyle(lineWidth: 1, lineJoin: .round))
      }
    }
    .frame(width: Self.canvas, height: Self.canvas)
    .allowsHitTesting(false)
    .accessibilityHidden(true)
  }

  private static func round(_ w: CGFloat) -> StrokeStyle { StrokeStyle(lineWidth: w, lineCap: .round, lineJoin: .round) }

  /// `deg` clockwise from the top.
  private static func point(_ r: CGFloat, _ deg: Double, _ c: CGPoint) -> CGPoint {
    let a = deg * .pi / 180
    return CGPoint(x: c.x + r * CGFloat(sin(a)), y: c.y - r * CGFloat(cos(a)))
  }

  /// The inverted triangle (vertices at 60°, 180°, 300°).
  private static func triangle(_ r: CGFloat, _ c: CGPoint) -> Path {
    var p = Path()
    for (i, d) in [60.0, 180, 300].enumerated() {
      let q = point(r, d, c)
      if i == 0 { p.move(to: q) } else { p.addLine(to: q) }
    }
    p.closeSubpath()
    return p
  }
}
