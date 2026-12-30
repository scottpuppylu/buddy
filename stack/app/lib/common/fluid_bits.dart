// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/common/fluid_bits.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only RollingCount and QuietArc.
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../theme/motion.dart';
import 'edge_fade.dart';

/// The number [text] stands for; a capped badge's `99+` is more than 99.
@visibleForTesting
int? rollingCountValue(String text) => text.endsWith('+')
    ? switch (int.tryParse(text.substring(0, text.length - 1))) {
        final n? => n + 1,
        null => null,
      }
    : int.tryParse(text);

/// Text that holds a number: when it changes, the digits that changed roll, up for
/// more and down for less. At rest, and on the standard tier, it is plain [Text].
class RollingCount extends StatefulWidget {
  const RollingCount(this.text, {super.key, this.style, this.textScaler});

  final String text;
  final TextStyle? style;
  final TextScaler? textScaler;

  @override
  State<RollingCount> createState() => _RollingCountState();
}

class _RollingCountState extends State<RollingCount> with SingleTickerProviderStateMixin {
  late final AnimationController _roll = AnimationController(vsync: this, duration: AppMotion.thumbCurve.duration)
    ..addStatusListener((status) {
      if (status == AnimationStatus.completed && mounted) setState(() => _from = null);
    });
  late final Animation<double> _curved = CurvedAnimation(parent: _roll, curve: AppMotion.thumbCurve);

  /// What it rolls from; null at rest.
  String? _from;
  bool _up = true;

  @override
  void didUpdateWidget(RollingCount old) {
    super.didUpdateWidget(old);
    if (old.text == widget.text || !AppMotion.fluid(context)) return;
    final before = rollingCountValue(old.text);
    final after = rollingCountValue(widget.text);
    _up = before == null || after == null || after >= before;
    _from = old.text;
    unawaited(_roll.forward(from: 0));
  }

  @override
  void dispose() {
    _roll.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final style = widget.style;
    Widget text(String value) => Text(value, style: style, textScaler: widget.textScaler);
    final from = _from;
    if (from == null) return text(widget.text);
    // Lined up from the right, as digits are.
    final to = widget.text;
    final length = math.max(from.length, to.length);
    final oldChars = from.padLeft(length);
    final newChars = to.padLeft(length);
    final distance = (style?.fontSize ?? DefaultTextStyle.of(context).style.fontSize ?? 14) * 1.2;
    final sign = _up ? 1.0 : -1.0;
    return AnimatedBuilder(
      animation: _curved,
      builder: (context, _) {
        final t = _curved.value;
        return Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (var i = 0; i < length; i++)
              if (oldChars[i] == newChars[i])
                if (newChars[i] != ' ') text(newChars[i]) else const SizedBox.shrink()
              else
                // Faded out past the line rather than cut at it.
                RollFade(
                  child: Stack(
                    alignment: Alignment.center,
                    children: [
                      if (oldChars[i] != ' ')
                        Transform.translate(offset: Offset(0, -sign * distance * t), child: text(oldChars[i])),
                      if (newChars[i] != ' ')
                        Transform.translate(offset: Offset(0, sign * distance * (1 - t)), child: text(newChars[i])),
                    ],
                  ),
                ),
          ],
        );
      },
    );
  }
}

/// Something quietly going on: a thin quarter arc turning at one slow, even speed. No
/// growing and shrinking like Material's indicator, nothing for the eye to chase.
class QuietArc extends StatefulWidget {
  const QuietArc({super.key, this.size = 14, required this.color});

  final double size;
  final Color color;

  @override
  State<QuietArc> createState() => _QuietArcState();
}

class _QuietArcState extends State<QuietArc> with SingleTickerProviderStateMixin {
  static const _turn = Duration(milliseconds: 1100);
  late final AnimationController _spin = AnimationController(vsync: this, duration: _turn);

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (AppMotion.reduced(context)) {
      _spin.stop();
    } else if (!_spin.isAnimating) {
      unawaited(_spin.repeat());
    }
  }

  @override
  void dispose() {
    _spin.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => RepaintBoundary(
    child: CustomPaint(
      size: Size.square(widget.size),
      painter: _ArcPainter(turn: _spin, color: widget.color),
    ),
  );
}

class _ArcPainter extends CustomPainter {
  _ArcPainter({required this.turn, required this.color}) : super(repaint: turn);

  final Animation<double> turn;
  final Color color;

  static const _stroke = 1.6;
  static const _sweep = math.pi * 0.6;

  @override
  void paint(Canvas canvas, Size size) {
    final rect = (Offset.zero & size).deflate(_stroke / 2);
    canvas.drawArc(
      rect,
      turn.value * 2 * math.pi - math.pi / 2,
      _sweep,
      false,
      Paint()
        ..color = color
        ..style = PaintingStyle.stroke
        ..strokeWidth = _stroke
        ..strokeCap = StrokeCap.round,
    );
  }

  @override
  bool shouldRepaint(_ArcPainter old) => old.color != color || old.turn != turn;
}
