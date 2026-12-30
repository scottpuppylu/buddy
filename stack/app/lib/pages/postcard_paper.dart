// The stamp, the postmark, the dashed rule, the paper and its inks are copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/companion/social/social_glyphs.dart (and porch_style.dart, postcard.dart)
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only what a card she writes needs; visits, neighbours, islands, gifts and everything that goes online are left out.
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../theme/theme.dart';

/// A postcard's paper: the theme's lightest surface in light, a soft raised
/// grey in dark, tinted a breath toward the accent so it belongs to the room.
Color cardPaper(BuildContext context) {
  final theme = Theme.of(context);
  final scheme = theme.colorScheme;
  return theme.brightness == Brightness.dark
      ? Color.alphaBlend(scheme.primary.withValues(alpha: 0.05), scheme.surfaceContainerHigh)
      : Color.alphaBlend(scheme.primary.withValues(alpha: 0.025), scheme.surfaceContainerLowest);
}

/// Postage ink: stamps, postmarks and ruled lines.
Color cardInk(BuildContext context) {
  final theme = Theme.of(context);
  return theme.colorScheme.onSurfaceVariant.withValues(alpha: theme.brightness == Brightness.dark ? 0.62 : 0.56);
}

/// Paper with a hairline edge and, in light, the faint lift of a card on a desk.
class PostcardPaper extends StatelessWidget {
  const PostcardPaper({super.key, required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) {
    final dark = Theme.of(context).brightness == Brightness.dark;
    return DecoratedBox(
      decoration: ShapeDecoration(
        color: cardPaper(context),
        shape: AppShape.outlined(DshSurfaces.of(context).card.hairline, radius: AppShape.lg, width: 0.75),
        shadows: dark
            ? const []
            : [
                BoxShadow(color: Colors.black.withValues(alpha: 0.05), blurRadius: 18, offset: const Offset(0, 6)),
                BoxShadow(color: Colors.black.withValues(alpha: 0.03), blurRadius: 3, offset: const Offset(0, 1)),
              ],
      ),
      child: ClipPath(clipper: ShapeBorderClipper(shape: AppShape.outlined(Colors.transparent, radius: AppShape.lg)), child: child),
    );
  }
}

/// A row of short dashes: where a postcard would be perforated or folded.
class DashedRule extends StatelessWidget {
  const DashedRule({super.key, this.color});

  final Color? color;

  @override
  Widget build(BuildContext context) => CustomPaint(
    size: const Size.fromHeight(1),
    painter: _DashPainter(color ?? cardInk(context).withValues(alpha: 0.5)),
  );
}
class _DashPainter extends CustomPainter {
  _DashPainter(this.color);

  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..strokeWidth = 0.75;
    const dash = 4.0;
    const gap = 3.5;
    for (var x = 0.0; x < size.width; x += dash + gap) {
      canvas.drawLine(Offset(x, 0.5), Offset(math.min(x + dash, size.width), 0.5), paint);
    }
  }

  @override
  bool shouldRepaint(_DashPainter old) => old.color != color;
}

class PostageStamp extends StatelessWidget {
  const PostageStamp({super.key, required this.ink, required this.child, this.paper, this.tilt = 0});

  final Color ink;

  /// Fills the stamp so it reads as laid on top of whatever is under it.
  final Color? paper;

  /// Radians; a stamp is never stuck on quite straight.
  final double tilt;
  final Widget child;

  @override
  Widget build(BuildContext context) => Transform.rotate(
    angle: tilt,
    child: CustomPaint(
      painter: _StampPainter(ink, paper),
      child: Padding(padding: const EdgeInsets.all(_StampPainter.edge + 5), child: child),
    ),
  );
}

class _StampPainter extends CustomPainter {
  _StampPainter(this.ink, this.paper);

  final Color ink;
  final Color? paper;

  /// Depth of the perforated margin.
  static const edge = 4.0;
  static const _hole = 1.6;

  @override
  void paint(Canvas canvas, Size size) {
    final outer = Offset.zero & size;
    final perforated = Path()..addRect(outer);
    final holes = Path();
    void row(Offset from, Offset to) {
      final length = (to - from).distance;
      final count = math.max(2, (length / (_hole * 3.2)).round());
      for (var i = 0; i <= count; i++) {
        holes.addOval(Rect.fromCircle(center: Offset.lerp(from, to, i / count)!, radius: _hole));
      }
    }

    row(outer.topLeft, outer.topRight);
    row(outer.bottomLeft, outer.bottomRight);
    row(outer.topLeft, outer.bottomLeft);
    row(outer.topRight, outer.bottomRight);
    final sheet = Path.combine(PathOperation.difference, perforated, holes);
    if (paper case final paper?) canvas.drawPath(sheet, Paint()..color = paper);
    final line = Paint()
      ..color = ink
      ..style = PaintingStyle.stroke
      ..strokeWidth = 0.75;
    canvas.drawPath(sheet, line);
    canvas.drawRect(outer.deflate(edge + 1.5), line);
  }

  @override
  bool shouldRepaint(_StampPainter old) => old.ink != ink || old.paper != paper;
}

/// The round cancellation mark with its wavy lines, as a post office leaves
/// it across a stamp. [label] runs along the ring's top, [center] in the middle.
class Postmark extends StatelessWidget {
  const Postmark({super.key, required this.ink, required this.center, required this.label, this.size = 64});

  final Color ink;
  final String center;
  final String label;
  final double size;

  @override
  Widget build(BuildContext context) => CustomPaint(
    size: Size(size * 1.9, size),
    painter: _PostmarkPainter(ink, center, label, DefaultTextStyle.of(context).style),
  );
}

class _PostmarkPainter extends CustomPainter {
  _PostmarkPainter(this.ink, this.center, this.label, this.base);

  final Color ink;
  final String center;
  final String label;
  final TextStyle base;

  @override
  void paint(Canvas canvas, Size size) {
    final r = size.height / 2;
    final c = Offset(size.width - r, r);
    final line = Paint()
      ..color = ink
      ..style = PaintingStyle.stroke
      ..strokeWidth = 0.9;
    canvas.drawCircle(c, r - 0.5, line);
    canvas.drawCircle(c, r * 0.62, line..strokeWidth = 0.6);
    // Wavy cancellation lines off to the left of the ring.
    line.strokeWidth = 0.9;
    for (var i = -1; i <= 1; i++) {
      final y = c.dy + i * r * 0.36;
      final wave = Path()..moveTo(0, y);
      const steps = 4;
      final span = (size.width - r * 2 - 4) / steps;
      for (var s = 0; s < steps; s++) {
        final x0 = s * span;
        wave.quadraticBezierTo(x0 + span / 4, y - 2.2, x0 + span / 2, y);
        wave.quadraticBezierTo(x0 + span * 3 / 4, y + 2.2, x0 + span, y);
      }
      canvas.drawPath(wave, line);
    }
    // The date in the middle.
    final mid = TextPainter(
      text: TextSpan(
        text: center,
        style: base.copyWith(color: ink, fontSize: r * 0.3, height: 1),
      ),
      textDirection: TextDirection.ltr,
      textAlign: TextAlign.center,
    )..layout(maxWidth: r * 1.2);
    mid.paint(canvas, c - Offset(mid.width / 2, mid.height / 2));
    // The town along the ring, letter by letter.
    final style = base.copyWith(color: ink, fontSize: r * 0.2, height: 1, letterSpacing: 0);
    final glyphs = [
      for (final ch in label.characters)
        TextPainter(
          text: TextSpan(text: ch, style: style),
          textDirection: TextDirection.ltr,
        )..layout(),
    ];
    final radius = r * 0.81;
    final total = glyphs.fold<double>(0, (sum, g) => sum + g.width + r * 0.05);
    var angle = -math.pi / 2 - total / radius / 2;
    for (final g in glyphs) {
      final half = (g.width + r * 0.05) / 2 / radius;
      angle += half;
      canvas.save();
      canvas.translate(c.dx + radius * math.cos(angle), c.dy + radius * math.sin(angle));
      canvas.rotate(angle + math.pi / 2);
      g.paint(canvas, Offset(-g.width / 2, -g.height / 2));
      canvas.restore();
      angle += half;
    }
  }

  @override
  bool shouldRepaint(_PostmarkPainter old) =>
      old.ink != ink || old.center != center || old.label != label || old.base != base;
}
