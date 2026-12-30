// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/chat/widgets/quote_chip.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: the chip and the line in the bubble only (no attachments, themes or secret masking), the quote is the message's own text and a tap goes to it; strings and comments in Traditional Chinese. The swipe is our own.
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../common/feel.dart';
import '../theme/theme.dart';

/// 引文只畫成一行：換行變空格。
String quoteLine(String text) => text.trim().replaceAll(RegExp(r'\s+'), ' ');

/// 輸入框上方的一行：引號、引文、✕。全圓膠囊，引號和 ✕ 各占一端。
class QuoteChip extends StatelessWidget {
  const QuoteChip({super.key, required this.quote, required this.onRemove});

  final String quote;
  final VoidCallback onRemove;

  static const _minHeight = 32.0;
  static const _glyph = 16.0;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final style = theme.textTheme.bodyMedium?.copyWith(color: colors.onSurfaceVariant, height: 1.3);
    final height = math.max(_minHeight, MediaQuery.textScalerOf(context).scale(style?.fontSize ?? 14) * 1.3 + 12);
    final line = quoteLine(quote);
    return Semantics(
      container: true,
      explicitChildNodes: true,
      label: '引用：$line',
      child: DecoratedBox(
        decoration: ShapeDecoration(color: colors.onSurface.withValues(alpha: 0.05), shape: const StadiumBorder()),
        child: SizedBox(
          height: height,
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              SizedBox.square(
                dimension: height,
                child: Icon(AppIcons.quote, size: _glyph, color: DshColors.of(context).textTertiary),
              ),
              Flexible(
                child: ExcludeSemantics(
                  child: Text(line, maxLines: 1, softWrap: false, overflow: TextOverflow.ellipsis, style: style),
                ),
              ),
              Semantics(
                container: true,
                button: true,
                label: '不引用了',
                child: GestureDetector(
                  onTap: onRemove,
                  behavior: HitTestBehavior.opaque,
                  child: SizedBox.square(
                    dimension: height,
                    child: Icon(AppIcons.close, size: _glyph, color: colors.onSurfaceVariant),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 收起來的途中還畫著最後那一片。
class ClosingChild extends StatefulWidget {
  const ClosingChild(this.child, {super.key});

  final Widget? child;

  @override
  State<ClosingChild> createState() => _ClosingChildState();
}

class _ClosingChildState extends State<ClosingChild> {
  Widget _last = const SizedBox.shrink();

  @override
  Widget build(BuildContext context) => _last = widget.child ?? _last;
}

/// 泡泡最上面的引文：細線加最多兩行淡字，點了到原本那一則。
class BubbleQuote extends StatelessWidget {
  const BubbleQuote(this.quote, {super.key, required this.color, this.onTap});

  final String quote;
  final Color color;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Semantics(
    label: '引用：${quoteLine(quote)}',
    button: onTap != null,
    excludeSemantics: true,
    child: GestureDetector(
      onTap: onTap,
      behavior: HitTestBehavior.opaque,
      child: DecoratedBox(
        decoration: BoxDecoration(
          border: Border(left: BorderSide(color: color.withValues(alpha: 0.45), width: 2)),
        ),
        child: Padding(
          padding: const EdgeInsets.only(left: 8),
          child: Text(
            quoteLine(quote),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: AppType.chatBody(context, scale: 14 / 16, color: color.withValues(alpha: 0.85)),
          ),
        ),
      ),
    ),
  );
}

/// 往右滑一段放開就是引用。滑過那個點時震一下，圖示也變實。
class SwipeToQuote extends StatefulWidget {
  const SwipeToQuote({super.key, required this.onQuote, required this.child});

  /// null 時不能滑。
  final VoidCallback? onQuote;
  final Widget child;

  @override
  State<SwipeToQuote> createState() => _SwipeToQuoteState();
}

class _SwipeToQuoteState extends State<SwipeToQuote> with SingleTickerProviderStateMixin {
  static const _trigger = 56.0;
  static const _limit = 80.0;

  late final _shift = AnimationController.unbounded(vsync: this);
  double _pulled = 0;

  @override
  void dispose() {
    _shift.dispose();
    super.dispose();
  }

  void _update(DragUpdateDetails details) {
    final before = _shift.value;
    _pulled = math.max(0, _pulled + details.delta.dx);
    // 過了觸發點越拉越緊。
    final next = _pulled <= _trigger ? _pulled : _trigger + (_pulled - _trigger) * 0.3;
    _shift.value = math.min(next, _limit);
    if (before < _trigger && _shift.value >= _trigger) Feel.press();
  }

  void _end() {
    final quoted = _shift.value >= _trigger;
    _pulled = 0;
    _shift.animateTo(0, duration: AppMotion.of(context, AppMotion.quick), curve: AppMotion.std);
    if (quoted) widget.onQuote?.call();
  }

  @override
  Widget build(BuildContext context) {
    if (widget.onQuote == null) return widget.child;
    final color = Theme.of(context).colorScheme.primary;
    return GestureDetector(
      onHorizontalDragUpdate: _update,
      onHorizontalDragEnd: (_) => _end(),
      onHorizontalDragCancel: _end,
      child: AnimatedBuilder(
        animation: _shift,
        builder: (context, child) => Stack(
          alignment: Alignment.centerLeft,
          children: [
            if (_shift.value > 1)
              Positioned(
                left: 8,
                child: Icon(
                  AppIcons.reply,
                  size: 20,
                  color: color.withValues(alpha: (_shift.value / _trigger).clamp(0.0, 1.0) * 0.9),
                ),
              ),
            Transform.translate(offset: Offset(_shift.value, 0), child: child),
          ],
        ),
        child: widget.child,
      ),
    );
  }
}
