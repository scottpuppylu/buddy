// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/companion/companion_chrome.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only what she says, the short lines over the input and how they come; her words as plain text; no name plate, top bar, invitations or welcome.
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../common/edge_fade.dart';
import '../common/pressable.dart';
import '../theme/app_icons.dart';
import '../theme/motion.dart';
import '../theme/semantic_colors.dart';
import '../theme/typography.dart';

/// Screen edge to floating controls.
const companionEdge = 12.0;

/// What she's doing, for the line under her name.
enum CompanionActivity { idle, listening, thinking, speaking, sleeping, away, snacking, playing, resting }

/// Fades in and rises softly; uses the fluid rise spring when fluid motion is enabled.
class CompanionRise extends StatelessWidget {
  const CompanionRise({super.key, required this.child});

  final Widget? child;

  @override
  Widget build(BuildContext context) {
    final fluid = AppMotion.fluid(context);
    final duration = AppMotion.of(context, fluid ? AppMotion.riseCurve.duration : AppMotion.standard);
    final fadeDuration = AppMotion.of(context, AppMotion.standard);
    final content = child ?? const SizedBox(key: ValueKey('nothing'), width: double.infinity);
    // Avoid zero-duration AnimatedSize's RenderAnimatedSize performLayout assertion under reduced motion.
    if (fadeDuration == Duration.zero) return content;
    return AnimatedSize(
      duration: fadeDuration,
      curve: AppMotion.glide,
      alignment: Alignment.bottomCenter,
      child: AnimatedSwitcher(
        duration: duration,
        switchInCurve: AppMotion.enter,
        switchOutCurve: AppMotion.exit,
        layoutBuilder: (current, previous) =>
            Stack(alignment: Alignment.bottomCenter, children: [...previous, ?current]),
        transitionBuilder: (child, animation) {
          final opacity = CurvedAnimation(
            parent: animation,
            curve: const Interval(0.0, 0.72, curve: AppMotion.enter),
          );
          final slide = fluid ? CurvedAnimation(parent: animation, curve: AppMotion.riseCurve) : animation;
          return FadeTransition(
            opacity: opacity,
            child: SlideTransition(
              position: Tween(begin: Offset(0, fluid ? 0.12 : 0.06), end: Offset.zero).animate(slide),
              child: child,
            ),
          );
        },
        child: content,
      ),
    );
  }
}

/// What she says, on her stage: words on the water, no card round them. A tap on them or a pull
/// past their top reads further back.
///
/// Must not depend on [L10n] directly so standalone tests without localization
/// delegates can mount it safely.
class CompanionSpeech extends StatelessWidget {
  const CompanionSpeech({super.key, this.text, this.thinking = false, this.onPullBack});

  final String? text;
  final bool thinking;

  /// Read further back.
  final VoidCallback? onPullBack;

  @override
  Widget build(BuildContext context) {
    final words = text;
    Widget? shown;
    if (words == null && thinking) {
      shown = const Align(
        key: ValueKey('thinking'),
        alignment: Alignment.centerLeft,
        child: Padding(padding: _inset, child: _Pondering()),
      );
    } else if (words != null) {
      shown = Semantics(
        key: const ValueKey('words'),
        liveRegion: true,
        child: GestureDetector(
          behavior: HitTestBehavior.opaque,
          onTap: onPullBack,
          child: ConstrainedBox(
            constraints: BoxConstraints(maxHeight: math.max(56, MediaQuery.sizeOf(context).height * 0.26)),
            child: EdgeFadeMask(
              axis: Axis.vertical,
              start: 1,
              end: 0,
              extent: 14,
              child: _PullBack(
                onPull: onPullBack,
                child: SingleChildScrollView(
                  reverse: true,
                  // Even a short line can be pulled on.
                  physics: onPullBack == null
                      ? null
                      : const AlwaysScrollableScrollPhysics(parent: ClampingScrollPhysics()),
                  child: SizedBox(
                    width: double.infinity,
                    child: Padding(
                      padding: _inset,
                      child: Text(
                        words,
                        style: AppType.chatBody(context, color: Theme.of(context).colorScheme.onSurface),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      );
    }
    return CompanionRise(child: shown);
  }

  static const _inset = EdgeInsets.fromLTRB(10, 14, 10, 6);
}

/// TA在想：三顆慢慢亮起來的點，和聊天裡「輸入中」同一個意思。
class _Pondering extends StatefulWidget {
  const _Pondering();

  @override
  State<_Pondering> createState() => _PonderingState();
}

class _PonderingState extends State<_Pondering> with SingleTickerProviderStateMixin {
  late final _beat = AnimationController(vsync: this, duration: AppMotion.breath);

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    AppMotion.reduced(context) ? _beat.stop() : _beat.repeat();
  }

  @override
  void dispose() {
    _beat.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final color = Theme.of(context).colorScheme.primary;
    return Semantics(
      label: 'TA在想',
      child: SizedBox(
        height: 24,
        child: AnimatedBuilder(
          animation: _beat,
          builder: (_, _) => Row(
            mainAxisSize: MainAxisSize.min,
            spacing: 7,
            children: [
              for (var i = 0; i < 3; i++)
                Container(
                  width: 8,
                  height: 8,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: color.withValues(
                      alpha: 0.35 + 0.55 * (0.5 + 0.5 * math.sin((_beat.value - i * 0.16) * 2 * math.pi)),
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

/// A finger dragging past the oldest end of a reversed scroll view, far enough
/// to mean it: [onPull], once per drag.
class _PullBack extends StatefulWidget {
  const _PullBack({required this.onPull, required this.child});

  final VoidCallback? onPull;
  final Widget child;

  @override
  State<_PullBack> createState() => _PullBackState();
}

class _PullBackState extends State<_PullBack> {
  static const _far = 48.0;
  double _pulled = 0;
  bool _fired = false;

  bool _onNotification(ScrollNotification notification) {
    final pull = widget.onPull;
    if (pull == null) return false;
    switch (notification) {
      case ScrollStartNotification():
        _pulled = 0;
        _fired = false;
      // In a reversed view the oldest end is the far end: past it is positive.
      case OverscrollNotification(:final overscroll, :final dragDetails?):
        // Down past the edge adds; any way back takes it off again.
        final dy = dragDetails.delta.dy;
        _pulled = math.max(0.0, _pulled + (dy > 0 && overscroll > 0 ? overscroll : -dy.abs()));
        if (!_fired && _pulled > _far) {
          _fired = true;
          pull();
        }
      case ScrollUpdateNotification(:final dragDetails?) when dragDetails.delta.dy < 0:
        _pulled = math.max(0.0, _pulled + dragDetails.delta.dy);
      default:
        break;
    }
    return false;
  }

  @override
  Widget build(BuildContext context) =>
      NotificationListener<ScrollNotification>(onNotification: _onNotification, child: widget.child);
}

/// A short line over the input: a first-time hint, or, with [onTap], a way to something she
/// found or is at.
class CompanionPill extends StatelessWidget {
  const CompanionPill({
    super.key,
    required this.icon,
    required this.label,
    this.onTap,
    this.error = false,
    this.lines = 1,
  });

  final IconData icon;
  final String label;
  final VoidCallback? onTap;
  final bool error;

  /// How many lines [label] may take before it is cut short.
  final int lines;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final quiet = DshColors.of(context).textTertiary;
    final color = error
        ? DshColors.of(context).danger
        : onTap == null
        ? quiet
        : scheme.onSurface;
    final line = Row(
      mainAxisSize: MainAxisSize.min,
      spacing: 7,
      children: [
        Icon(icon, size: 15, color: onTap == null ? color : scheme.primary),
        Flexible(
          child: Text(
            label,
            maxLines: lines,
            overflow: TextOverflow.ellipsis,
            style: theme.textTheme.bodySmall?.copyWith(color: color),
          ),
        ),
        if (onTap != null) Icon(AppIcons.disclosure, size: 13, color: quiet),
      ],
    );
    if (onTap == null) return Padding(padding: const EdgeInsets.fromLTRB(10, 5, 10, 8), child: line);
    return Align(
      alignment: Alignment.centerLeft,
      child: Pressable(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.only(bottom: 8),
          child: DecoratedBox(
            decoration: ShapeDecoration(
              color: scheme.primary.withValues(alpha: theme.brightness == Brightness.dark ? 0.16 : 0.1),
              shape: const StadiumBorder(),
            ),
            child: Padding(padding: const EdgeInsets.fromLTRB(12, 7, 11, 7), child: line),
          ),
        ),
      ),
    );
  }
}
