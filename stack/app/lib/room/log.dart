// Follows DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/companion/companion_log.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only the water, the grip, her ball and how they move; the lines are this App's own chat list, so its search, framing and page switch are left out.
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter/scheduler.dart';

import '../character/character.dart';
import '../common/feel.dart';
import '../theme/app_icons.dart';
import '../theme/motion.dart';
import 'chrome.dart';
import 'log_water.dart';
import 'orb.dart';
import 'tide.dart';

/// Where the half log starts, as a share of the height.
const roomLogHalfTop = 0.42;

/// TA的球離頂列起點多遠：頂列高 56，球在它下面。
const _below = 52.0;

/// 收小的球停在頂列頭像的位置。
const _avatarLeft = 16.0;

/// 房間裡的對話：水漲上來，字寫在水上。
class RoomLog extends StatefulWidget {
  const RoomLog({
    super.key,
    required this.full,
    this.face,
    required this.bottomInset,
    required this.low,
    required this.activity,
    required this.said,
    required this.child,
    required this.onExpand,
    required this.onShrink,
    required this.onClose,
    required this.onPortrait,
    required this.onCarry,
    required this.fold,
  });

  final bool full;

  /// 舞台開不起來時，球裡放這張頭像。
  final Character? face;

  /// 輸入框佔掉的高度。
  final double bottomInset;

  /// 水還沒漲的時候有多高。
  final double Function() low;
  final CompanionActivity activity;

  /// 新的一句：水面盪一圈。
  final Object? said;

  /// 聊天列表。
  final Widget child;
  final VoidCallback onExpand;
  final VoidCallback onShrink;
  final VoidCallback onClose;

  /// TA的球停在哪。
  final void Function(Offset center, double radius) onPortrait;

  /// 球收小時舞台跟著怎麼動。
  final ValueChanged<Matrix4> onCarry;

  /// 球收進頂列多少，頂列的頭像照這個讓位。
  final ValueNotifier<double> fold;

  @override
  State<RoomLog> createState() => _RoomLogState();
}

class _RoomLogState extends State<RoomLog> with TickerProviderStateMixin {
  late final _level = AnimationController(vsync: this, value: widget.full ? 1 : 0)..addListener(_rose);
  late final _fold = AnimationController(vsync: this, value: 0)..addListener(_carry);
  late final _ripple = AnimationController(vsync: this, duration: const Duration(milliseconds: 1500));

  /// Where each is going, so a rebuild on the way doesn't start it over.
  late final _heading = {_level: _level.value, _fold: _fold.value};

  Animation<double> _rise = kAlwaysCompleteAnimation;
  CompanionLogPlace Function({double? fold})? _place;
  (Offset, double)? _portrait;
  bool _afloat = false;

  /// 正在往回看。
  bool _up = false;
  double _keyboard = 0;
  double _pulled = 0;

  /// Her ball is in the bar while the person reads back or types: the lines get its room.
  bool get _folded => _afloat && (_up || _keyboard > 80);

  bool get _risen => widget.full && _rise.value > 0.97 && _level.value > 0.97;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _keyboard = MediaQuery.viewInsetsOf(context).bottom;
    final rise = CompanionTide.riseOf(context) ?? kAlwaysCompleteAnimation;
    if (rise != _rise) {
      _rise.removeListener(_rose);
      _rise = rise..addListener(_rose);
    }
    _settle();
  }

  @override
  void didUpdateWidget(RoomLog old) {
    super.didUpdateWidget(old);
    if (widget.said != null && widget.said != old.said && !AppMotion.reduced(context)) _ripple.forward(from: 0);
    _settle();
  }

  @override
  void dispose() {
    _rise.removeListener(_rose);
    _level.dispose();
    _fold.dispose();
    _ripple.dispose();
    super.dispose();
  }

  void _rose() {
    if (_risen != _afloat) _settle();
    _tellFold();
  }

  void _carry() {
    final place = _place;
    if (place == null) return;
    if (SchedulerBinding.instance.schedulerPhase == SchedulerPhase.persistentCallbacks) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _carry();
      });
      return;
    }
    widget.onCarry(_afloat && widget.face == null ? place().carried : Matrix4.identity());
    _tellFold();
  }

  void _tellFold() {
    final fold = _afloat ? _fold.value : 0.0;
    if (fold == widget.fold.value) return;
    if (SchedulerBinding.instance.schedulerPhase == SchedulerPhase.persistentCallbacks) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _tellFold();
      });
    } else {
      widget.fold.value = fold;
    }
  }

  void _settle() {
    final afloat = _risen;
    if (afloat != _afloat) {
      _afloat = afloat;
      _carry();
    }
    _go(_level, widget.full ? 1 : 0);
    _go(_fold, _folded ? 1 : 0);
  }

  void _go(AnimationController motion, double to) {
    if (AppMotion.reduced(context)) {
      motion.value = to;
    } else if (_heading[motion] != to) {
      motion.animateTo(to, duration: CompanionStageEase.duration, curve: const CompanionStageEase());
    }
    _heading[motion] = to;
  }

  bool _onScroll(ScrollNotification notification) {
    if (notification.metrics.axis != Axis.vertical || notification.depth != 0) return false;
    final up = notification.metrics.extentAfter > (_up ? 16 : 72);
    if (up != _up) {
      _up = up;
      _settle();
    }
    return false;
  }

  /// Where her ball floats: her stage goes there as the water comes up.
  void _tellPortrait(CompanionLogPlace place) {
    final at = (place.ball, place.radius);
    if (_portrait == at) return;
    _portrait = at;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      widget.onPortrait(at.$1, at.$2);
      _carry();
    });
  }

  @override
  Widget build(BuildContext context) {
    final colors = CompanionLogWaterColors.of(context);
    final safeTop = MediaQuery.paddingOf(context).top;
    final inset = widget.bottomInset;
    return LayoutBuilder(
      builder: (context, constraints) {
        final size = constraints.biggest;
        CompanionLogPlace at({double? fold}) => CompanionLogPlace(
          size: size,
          safeTop: safeTop,
          halfTop: roomLogHalfTop,
          bottomInset: inset,
          below: _below,
          leftKeys: _avatarLeft,
          level: _level.value,
          fold: fold ?? _fold.value,
          rise: _rise.value,
          low: widget.low(),
        );
        _place = at;
        if (widget.full) _tellPortrait(at(fold: 0));
        final lines = Stack(
          fit: StackFit.expand,
          children: [
            FadeTransition(
              opacity: _rise.drive(Animatable.fromCallback(CompanionTide.out)),
              child: NotificationListener<ScrollNotification>(onNotification: _onScroll, child: widget.child),
            ),
          ],
        );
        return AnimatedBuilder(
          animation: Listenable.merge([_level, _fold, _rise]),
          child: lines,
          builder: (context, lines) {
            final place = at();
            return Stack(
              fit: StackFit.expand,
              children: [
                // Her stage is above the water, not under it.
                Positioned(
                  left: 0,
                  right: 0,
                  top: widget.full ? 0 : place.surface,
                  bottom: 0,
                  child: const Listener(behavior: HitTestBehavior.opaque, child: SizedBox.expand()),
                ),
                IgnorePointer(
                  child: RepaintBoundary(
                    child: CustomPaint(
                      painter: CompanionLogWaterPainter(
                        motion: Listenable.merge([_level, _fold, _rise, _ripple]),
                        place: at,
                        ripple: _ripple,
                        colors: colors,
                      ),
                    ),
                  ),
                ),
                Positioned(left: 0, right: 0, top: place.list, bottom: 0, child: lines!),
                Positioned(
                  left: 0,
                  right: 0,
                  top: place.list,
                  height: 24,
                  child: Opacity(
                    opacity: CompanionTide.out(place.rise),
                    child: CompanionLogVeil(color: colors.at(place.list - place.surface, size.height - place.surface)),
                  ),
                ),
                Positioned(
                  left: 0,
                  right: 0,
                  bottom: 0,
                  height: inset + 14,
                  child: Opacity(
                    opacity: CompanionTide.out(place.rise),
                    child: CompanionLogVeil(
                      color: colors.deep,
                      up: true,
                      solid: max(0, inset - 20) / (inset + 14),
                    ),
                  ),
                ),
                if (place.level < 1)
                  Positioned(
                    left: 0,
                    right: 0,
                    top: place.surface,
                    child: Opacity(
                      opacity: (1 - place.level) * CompanionTide.out(place.rise),
                      child: IgnorePointer(
                        ignoring: widget.full,
                        child: CompanionLogGrip(label: '對話開到整頁', onUp: widget.onExpand, onDown: widget.onClose),
                      ),
                    ),
                  ),
                if (place.level > 0)
                  Opacity(
                    opacity: CompanionTide.out(min(place.level, place.rise)),
                    child: IgnorePointer(ignoring: !widget.full, child: _header(place)),
                  ),
              ],
            );
          },
        );
      },
    );
  }

  /// TA的球：點一下回房間，往下拉變一半。旁邊一顆收起。
  Widget _header(CompanionLogPlace place) {
    final ball = place.ball, radius = place.radius;
    final loose = 1 - place.fold;
    // 手勢只蓋TA那一塊：蓋到整頁，對話就捲不動。
    return Align(
      alignment: Alignment.topCenter,
      child: GestureDetector(
        behavior: HitTestBehavior.translucent,
        onVerticalDragStart: (_) => _pulled = 0,
        onVerticalDragUpdate: (details) => _pulled += details.delta.dy,
        onVerticalDragEnd: (details) {
          if (_pulled > 40 || (details.primaryVelocity ?? 0) > 400) widget.onShrink();
        },
        child: SizedBox(
          height: place.head,
          child: Stack(
            clipBehavior: Clip.none,
            children: [
              Positioned(
                left: ball.dx - radius,
                top: ball.dy - radius,
                width: radius * 2,
                height: radius * 2,
                child: IgnorePointer(
                  // 收進頂列後，那裡點了是看TA的狀態。
                  ignoring: loose < 0.5,
                  child: Semantics(
                    button: true,
                    label: '回到房間',
                    child: GestureDetector(
                      behavior: HitTestBehavior.opaque,
                      onTap: feelTap(widget.onClose),
                      child: FittedBox(
                        clipBehavior: Clip.none,
                        child: Stack(
                          alignment: Alignment.center,
                          children: [
                            if (widget.face case final face?)
                              ExcludeSemantics(child: CharacterAvatar(face, size: companionOrbSize)),
                            CompanionOrb(activity: widget.activity),
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
              ),
              if (loose > 0)
                Positioned(
                  right: 8,
                  top: place.ballAt(0).dy - 22,
                  child: Opacity(
                    opacity: loose,
                    child: IconButton(
                      tooltip: '收起對話',
                      icon: const Icon(AppIcons.keyDown),
                      onPressed: feelTap(widget.onClose),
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
