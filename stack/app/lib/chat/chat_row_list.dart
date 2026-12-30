// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/chat/chat_row_list.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: StatefulWidget instead of Riverpod; own row types; no turns, folds, theme packs or pets; landing on a message; the jump button, scroll physics and controller come from chat_list.dart at the same commit.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT
// Local changes: chat_list.dart's viewport, following and row frames for rows
// that are not a DSH session's (an external agent's conversation).

import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/scheduler.dart';

import '../common/fluid_bits.dart';
import '../theme/theme.dart';
import 'message_stamp.dart';
import 'rows.dart';
import 'stream_motion.dart';

part 'chat_list_follow.dart';
part 'chat_list_landing.dart';

/// The conversation's list.
///
/// What was there when the list opened grows up from the center, what arrives
/// later grows down from it, so a new message never moves what is being read
/// further up. Pinned to the bottom, new content is followed in the layout it
/// arrives in; a finger on the list makes it wait; leaving the bottom brings
/// the jump button with its unread count.
///
/// Hand over the same [rows] list (identical) while nothing changed.
class ChatRowList extends StatefulWidget {
  const ChatRowList({
    super.key,
    required this.rows,
    required this.buildRow,
    this.waiting = 0,
    this.topInset = 0,
    this.bottomInset = 0,
    this.scrolledUnder,
    this.onNearTop,
  });

  final List<ChatRow> rows;
  final Widget Function(ChatRow row) buildRow;

  /// Approvals and questions waiting on the person: the jump button names them.
  final int waiting;

  /// As [ChatRowList.topInset]: the header's height.
  final double topInset;

  /// As [ChatRowList.bottomInset]: how far the viewport reaches below the
  /// composer's top edge.
  final double bottomInset;

  /// As [ChatRowList.scrolledUnder].
  final ValueNotifier<double>? scrolledUnder;

  /// Near the top: older messages can be loaded.
  final VoidCallback? onNearTop;

  @override
  State<ChatRowList> createState() => ChatRowListState();
}

class ChatRowListState extends State<ChatRowList>
    with TickerProviderStateMixin, _Following<ChatRowList>, _Landing {
  @override
  late final _scroll = _TopBoundedScrollController(_leadingBoundary, () => 0);
  @override
  final _centerKey = GlobalKey();
  @override
  final _beforeKey = GlobalKey();
  @override
  double _anchorPixels = 0;
  double? _lastViewport;

  /// [ChatRowList.rows] as last taken.
  List<ChatRow>? _taken;
  @override
  List<ChatRow> _rows = const [];
  @override
  Map<String, int> _index = const {};

  /// The last row before the center (null: none).
  String? _splitKey;
  bool _splitChosen = false;

  /// Rows to fade in (by their order).
  final Map<String, int> _fresh = {};

  @override
  ValueNotifier<double>? get _scrolledUnder => widget.scrolledUnder;

  /// The center's real leading edge for a short history.
  double? _leadingBoundary() {
    final before = _beforeKey.currentContext?.findRenderObject();
    if (before is! RenderSliver) return null;
    final rows = before.geometry?.scrollExtent;
    if (rows == null) return null;
    return _anchorPixels - rows - widget.topInset - AppSpace.sm;
  }

  @override
  void _maybeLoadOlder(ScrollMetrics metrics) {
    if (metrics.pixels - metrics.minScrollExtent <= 800) widget.onNearTop?.call();
  }

  @override
  void _leaveBottom() {
    _stopGlide();
    _pinned = false;
    _goingUp = false;
    _followWaiting = false;
  }

  @override
  void _startAt(int index) => setState(() {
    // Null: no row before the center, everything after it.
    _splitKey = index == 0 ? null : _rows[index - 1].key;
    _splitChosen = true;
  });

  bool has(String key) => _index.containsKey(key);

  /// Goes to one message and lights it up.
  Future<void> landOn(String key) => _landOn(key);

  @override
  void dispose() {
    _disposeLanding();
    _glide.dispose();
    _scroll.dispose();
    _showJump.dispose();
    _hasNew.dispose();
    _newCount.dispose();
    super.dispose();
  }

  @override
  void didUpdateWidget(ChatRowList oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.bottomInset != widget.bottomInset && _pinned) _follow();
  }

  @override
  int get _split {
    final key = _splitKey;
    if (key == null) return 0;
    final i = _index[key];
    return i == null ? 0 : i + 1;
  }

  /// What is new, where the center is, and whether to follow.
  void _take(List<ChatRow> rows) {
    if (identical(rows, _taken)) return;
    _taken = rows;
    _held = false;
    final previousRows = _rows;
    final previousKeys = _index;
    final hadSplit = _splitChosen;
    final previousBelow = previousRows.length - ((previousKeys[_splitKey] ?? -1) + 1);
    _rows = rows;
    _index = {for (var i = 0; i < rows.length; i++) rows[i].key: i};

    // Another conversation in the same place: it opens as if new.
    if (previousRows.isNotEmpty && rows.isNotEmpty && !previousRows.any((row) => _index.containsKey(row.key))) {
      _splitChosen = false;
      _splitKey = null;
      _fresh.clear();
      _stopGlide();
      _pinned = true;
      _goingUp = false;
      _followNow = true;
      _afterFrame(() {
        _showJump.value = false;
        _hasNew.value = false;
        _newCount.value = 0;
      });
    }

    _fresh.removeWhere((key, _) => !_index.containsKey(key));
    if (_splitChosen) _markFreshRows(_fresh, _rows, _split, previousKeys);

    if (_splitChosen && rows.skip(_split).any((row) => row is UserRow && row.local && !previousKeys.containsKey(row.key))) {
      // 自己剛發了訊息:無論之前翻到哪,都回到底部。
      _pinned = true;
      _goingUp = false;
      _followNow = true;
      _afterFrame(() {
        _hasNew.value = false;
        _newCount.value = 0;
      });
    }
    if (!_splitChosen) {
      _splitChosen = true;
      _splitKey = _lastStableKeyIn(_rows);
      _snapNext = true;
    } else if (_splitKey != null && !_index.containsKey(_splitKey)) {
      // 錨點行被替換(重新同步後結構變了):重新分界,貼底時跟上。
      _splitKey = _lastStableKeyIn(_rows);
    }

    if (_pinned) {
      _follow();
    } else {
      final added = hadSplit
          ? _addedRows(_rows, _split, previousKeys)
          : 0;
      // Older rows go above the split: they are not news.
      if (added > 0 || _rows.length - _split != previousBelow) {
        _afterFrame(() {
          if (_pinned) return;
          _hasNew.value = true;
          if (added > 0) _newCount.value += added;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    _take(widget.rows);
    _fluid = AppMotion.fluid(context);
    Widget frameAt(int index) {
      final row = _rows[index];
      final previous = index > 0 ? _rows[index - 1] : null;
      return _chatRowFrame(
        context,
        row,
        gap: _gapBefore(row, previous),
        fresh: _fresh.remove(row.key),
        child: LandingGlow(id: row.key, glow: _glow, child: widget.buildRow(row)),
      );
    }

    final rows = _rows;
    final split = _split;
    return LayoutBuilder(
      builder: (context, constraints) {
        final viewport = constraints.maxHeight;
        if (_lastViewport != null && _lastViewport != viewport && _pinned) _follow();
        // The last line stops clear of the composer.
        final bottomPad = widget.bottomInset + AppSpace.sm;
        final anchor = viewport <= 0 ? 1.0 : ((viewport - bottomPad) / viewport).clamp(0.0, 1.0);
        final anchorPixels = viewport * anchor;
        if (_lastViewport != null && !_pinned && _scroll.hasClients) {
          // The composer can shrink when a turn ends: the same history stays in view.
          final shift = anchorPixels - _anchorPixels;
          if (shift != 0) _scroll.position.correctBy(shift);
        }
        _lastViewport = viewport;
        _anchorPixels = anchorPixels;

        return Stack(
          children: [
            Listener(
              onPointerDown: (_) {
                _fingers++;
                // The list stops where it is, under the finger.
                if (_gliding) {
                  _stopGlide();
                  _followWaiting = true;
                }
                _held = true;
              },
              onPointerUp: (_) => _onFingerUp(),
              onPointerCancel: (_) => _onFingerUp(),
              child: NotificationListener<ScrollMetricsNotification>(
                onNotification: _onMetrics,
                child: NotificationListener<ScrollNotification>(
                  onNotification: _onScroll,
                  child: _veiled(CustomScrollView(
                    controller: _scroll,
                    physics: _physics,
                    scrollBehavior: ScrollConfiguration.of(context).copyWith(overscroll: false),
                    center: _centerKey,
                    anchor: anchor,
                    keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.manual,
                    slivers: [
                      SliverToBoxAdapter(child: SizedBox(height: widget.topInset + AppSpace.sm)),
                      SliverList(
                        key: _beforeKey,
                        delegate: SliverChildBuilderDelegate(
                          (context, i) => frameAt(split - 1 - i),
                          childCount: split,
                          findChildIndexCallback: (key) {
                            final i = key is ValueKey<String> ? _index[key.value] : null;
                            return i == null || i >= split ? null : split - 1 - i;
                          },
                        ),
                      ),
                      SliverList(
                        key: _centerKey,
                        delegate: SliverChildBuilderDelegate(
                          (context, i) => frameAt(split + i),
                          childCount: rows.length - split,
                          findChildIndexCallback: (key) {
                            final i = key is ValueKey<String> ? _index[key.value] : null;
                            return i == null || i < split ? null : i - split;
                          },
                        ),
                      ),
                      SliverToBoxAdapter(child: SizedBox(height: bottomPad)),
                    ],
                  )),
                ),
              ),
            ),
            Positioned(
              right: math.max(0.0, (constraints.maxWidth - AppSpace.readingWidth) / 2) + AppSpace.floatInset,
              bottom: widget.bottomInset + 12,
              child: _jumpButtonFor(widget.waiting),
            ),
          ],
        );
      },
    );
  }

  static bool _isUser(ChatRow? row) => row is UserRow;

  /// 換人 24、同一人連著說 8、卡片 12(全是 4 的倍數)。
  static double _gapBefore(ChatRow row, ChatRow? previous) {
    if (previous == null) return 0;
    if (row is DayRow || previous is DayRow) return AppSpace.lg;
    if (row is ApprovalRow) return AppSpace.md;
    return _isUser(row) == _isUser(previous) ? AppSpace.inTurn : AppSpace.betweenTurns;
  }

  /// [rows] after [split] that are really new messages.
  static int _addedRows(List<ChatRow> rows, int split, Map<String, int> previous) {
    var added = 0;
    for (var i = split; i < rows.length; i++) {
      if (!previous.containsKey(rows[i].key) && rows[i].isMessage) added++;
    }
    return added;
  }

  /// The new rows of [rows] after [split] that fade in, into [fresh].
  static void _markFreshRows(
    Map<String, int> fresh,
    List<ChatRow> rows,
    int split,
    Map<String, int> previous) {
    var order = 0;
    for (var i = split; i < rows.length; i++) {
      if (previous.containsKey(rows[i].key)) continue;
      fresh[rows[i].key] = order++;
    }
  }

  static String? _lastStableKeyIn(List<ChatRow> rows) {
    for (var i = rows.length - 1; i >= 0; i--) {
      if (rows[i].stable) return rows[i].key;
    }
    return null;
  }
}

/// A row in the reading column: [gap] above it, the gutter on both sides, and
/// its first appearance ([fresh]: its place in this batch) fading in.
Widget _chatRowFrame(
  BuildContext context,
  ChatRow row, {
  required double gap,
  required int? fresh,
  required Widget child,
}) {
  const gutter = AppSpace.gutter;
  final padding = EdgeInsets.fromLTRB(gutter, gap, gutter, 0);
  final body = StreamFadeIn(
    enabled: fresh != null,
    index: fresh ?? 0,
    rise: row is UserRow,
    child: child,
  );
  return KeyedSubtree(
    key: ValueKey<String>(row.key),
    child: Center(
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: AppSpace.readingWidth),
        // 撐滿閱讀寬度:否則短行(使用者氣泡、提示行)會被 Center 居中。
        child: Container(width: double.infinity, padding: padding, child: body),
      ),
    ),
  );
}

/// 回到底部:輸入條右上方的 chrome 玻璃圓鈕(44 / 圖示 22,與頂欄圓鈕
/// 同規格);離開期間有新內容加主色角標。有待確認的審批 / 提問時換成一枚
/// 同高的膠囊。兩種形態之間交叉淡變。
class _JumpToBottom extends StatelessWidget {
  const _JumpToBottom({
    required this.visible,
    required this.hasNew,
    required this.newCount,
    required this.waiting,
    required this.onTap,
  });

  final ValueListenable<bool> visible;
  final ValueListenable<bool> hasNew;
  final ValueListenable<int> newCount;
  final int waiting;
  final VoidCallback onTap;

  static const _size = 44.0;
  static const _fluidOffset = 10.0;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final dsh = DshColors.of(context);
    final quick = AppMotion.of(context, AppMotion.quick);
    final fluid = AppMotion.fluid(context);
    final popDuration = AppMotion.of(context, AppMotion.popCurve.duration);

    final pill = GlassSurface(
      key: const ValueKey('waiting'),
      tier: GlassTier.chrome,
      // 懸在滾動 / 流式內容上:每幀重取樣背景太貴,這兩顆懸浮膠囊直接不模糊。
      blur: false,
      stadium: true,
      onTap: onTap,
      child: SizedBox(
        height: _size,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(AppIcons.approval, size: 18, color: dsh.warning),
              const SizedBox(width: 8),
              RollingCount('$waiting 件等你決定', style: AppType.tabular(theme.textTheme.labelLarge!)),
              const SizedBox(width: 4),
              Icon(AppIcons.scrollToBottom, size: 18, color: colors.onSurfaceVariant),
            ],
          ),
        ),
      ),
    );

    final circle = SizedBox.square(
      key: const ValueKey('jump'),
      dimension: _size,
      child: Stack(
        clipBehavior: Clip.none,
        children: [
          Positioned.fill(
            child: GlassSurface(
              tier: GlassTier.chrome,
              blur: false,
              circle: true,
              onTap: onTap,
              child: Center(child: Icon(AppIcons.scrollToBottom, size: 22, color: colors.onSurface)),
            ),
          ),
          // 無新增計數但有流式續寫時，角標圓心落在圓鈕 45° 的邊上(離右上角 22·(1−cos45°) ≈ 6.4)。
          Positioned(
            top: 2,
            right: 2,
            child: ValueListenableBuilder<bool>(
              valueListenable: hasNew,
              builder: (context, fresh, _) => ValueListenableBuilder<int>(
                valueListenable: newCount,
                builder: (context, count, _) {
                  final showDot = fresh && count == 0;
                  return AnimatedScale(
                    key: const ValueKey('news'),
                    scale: showDot ? 1 : 0,
                    duration: fluid && showDot ? popDuration : quick,
                    curve: fluid && showDot ? AppMotion.popCurve : AppMotion.std,
                    child: Container(
                      width: 9,
                      height: 9,
                      decoration: BoxDecoration(
                        color: colors.primary,
                        shape: BoxShape.circle,
                        border: Border.all(color: colors.surface, width: 1.5),
                      ),
                    ),
                  );
                },
              ),
            ),
          ),
          // 非貼底收到新訊息行時顯示未讀數小徽章（>99 記 99+），靈動檔滾動數字。
          Positioned(
            top: -4,
            right: -4,
            child: ValueListenableBuilder<int>(
              valueListenable: newCount,
              builder: (context, count, _) {
                final showBadge = count > 0;
                return AnimatedScale(
                  scale: showBadge ? 1 : 0.9,
                  duration: fluid && showBadge ? popDuration : quick,
                  curve: fluid && showBadge ? AppMotion.popCurve : AppMotion.enter,
                  child: AnimatedOpacity(
                    opacity: showBadge ? 1 : 0,
                    duration: quick,
                    child: showBadge ? _UnreadCountBadge(count: count) : const SizedBox.shrink(),
                  ),
                );
              },
            ),
          ),
        ],
      ),
    );

    return ValueListenableBuilder<bool>(
      valueListenable: visible,
      builder: (context, show, _) {
        final offsetY = fluid && !show ? _fluidOffset : 0.0;
        return IgnorePointer(
            ignoring: !show,
            child: TweenAnimationBuilder<double>(
              tween: Tween<double>(end: offsetY),
              duration: fluid && show ? popDuration : quick,
              curve: fluid && show ? AppMotion.popCurve : AppMotion.exit,
              builder: (context, dy, child) => Transform.translate(offset: Offset(0, dy), child: child),
              child: AnimatedScale(
                scale: show ? 1 : (fluid ? 0.6 : 0.8),
                duration: fluid && show ? popDuration : quick,
                curve: fluid && show ? AppMotion.popCurve : AppMotion.enter,
                child: AnimatedOpacity(
                  opacity: show ? 1 : 0,
                  duration: quick,
                  child: Semantics(
                    button: true,
                    label: waiting > 0 ? '$waiting 件等你決定，回到最新' : '回到最新',
                    excludeSemantics: true,
                    onTap: onTap,
                    child: AnimatedSwitcher(
                      duration: quick,
                      layoutBuilder: (current, previous) =>
                          Stack(alignment: Alignment.centerRight, children: [...previous, ?current]),
                      child: waiting > 0 ? pill : circle,
                    ),
                  ),
                ),
              ),
            ),
        );
      },
    );
  }
}

/// 回到底部圓鈕右上角的緊湊未讀數徽章（超 99 記 `99+`）。
class _UnreadCountBadge extends StatelessWidget {
  const _UnreadCountBadge({required this.count});

  final int count;

  static const _height = 18.0;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final label = count > 99 ? '99+' : '$count';
    return ConstrainedBox(
      constraints: const BoxConstraints(minWidth: _height, minHeight: _height, maxHeight: _height),
      child: DecoratedBox(
        decoration: ShapeDecoration(
          color: colors.primary,
          shape: StadiumBorder(side: BorderSide(color: colors.surface, width: 1.5)),
        ),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 5),
          child: Center(
            widthFactor: 1,
            child: RollingCount(
              label,
              textScaler: TextScaler.noScaling,
              style: AppType.tabular(
                theme.textTheme.labelSmall!.copyWith(
                  fontSize: 10.5,
                  color: colors.onPrimary,
                  fontWeight: FontWeight.w600,
                  height: 1,
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// 貼底跟隨:跟隨中(且這一刻本來就停在末尾)內容高度一變,在同一次佈局
/// 裡把位置放到新的末尾。拖動、慣性滾動中不插手。
///
/// 預設的 [RangeMaintainingScrollPhysics] 只在"變矮且越界"時夾回範圍,而
/// 且上一幀剛 `jumpTo` 過就不夾:那一幀末尾露出一道縫,再由回彈動畫收回,
/// 看起來像被往上推了一下。
class _FollowPhysics extends ScrollPhysics {
  const _FollowPhysics(this.follows, {required this.glides, super.parent});

  final bool Function() follows;

  /// A taller list is left for the glide to catch up with. Shorter still lands at once:
  /// a gap at the bottom can't wait.
  final bool Function() glides;

  @override
  _FollowPhysics applyTo(ScrollPhysics? ancestor) =>
      _FollowPhysics(follows, glides: glides, parent: buildParent(ancestor));

  @override
  double adjustPositionForNewDimensions({
    required ScrollMetrics oldPosition,
    required ScrollMetrics newPosition,
    required bool isScrolling,
    required double velocity,
  }) {
    final adjusted = super.adjustPositionForNewDimensions(
      oldPosition: oldPosition,
      newPosition: newPosition,
      isScrolling: isScrolling,
      velocity: velocity,
    );
    if (isScrolling || velocity != 0 || !follows()) return adjusted;
    // 上一幀之後可能剛追過底(幀後 jumpTo):看當前位置,也看上次記下的。
    final at = newPosition.pixels > oldPosition.pixels ? newPosition.pixels : oldPosition.pixels;
    if (oldPosition.maxScrollExtent - at > 1 && !glides()) return adjusted;
    if (glides() && newPosition.maxScrollExtent >= at) return adjusted;
    return newPosition.maxScrollExtent;
  }
}

/// Keeps the center anchor while removing the viewport's artificial leading
/// gap using the same (possibly estimated) sliver geometry as the viewport.
/// Near the leading edge, a short reverse segment is fully laid out and its
/// extent is exact. Long reverse segments keep Flutter's original extent.
/// If all content fits, the bounds coincide and dragging cannot move it away
/// from the top.
class _TopBoundedScrollController extends ScrollController {
  _TopBoundedScrollController(this.leadingBoundary, this.prependCorrection);

  final double? Function() leadingBoundary;
  final double Function() prependCorrection;

  @override
  ScrollPosition createScrollPosition(ScrollPhysics physics, ScrollContext context, ScrollPosition? oldPosition) =>
      _TopBoundedScrollPosition(
        leadingBoundary: leadingBoundary,
        prependCorrection: prependCorrection,
        physics: physics,
        context: context,
        initialPixels: initialScrollOffset,
        keepScrollOffset: keepScrollOffset,
        oldPosition: oldPosition,
        debugLabel: debugLabel,
      );
}

class _TopBoundedScrollPosition extends ScrollPositionWithSingleContext {
  _TopBoundedScrollPosition({
    required this.leadingBoundary,
    required this.prependCorrection,
    required super.physics,
    required super.context,
    super.initialPixels,
    super.keepScrollOffset,
    super.oldPosition,
    super.debugLabel,
  });

  final double? Function() leadingBoundary;
  final double Function() prependCorrection;

  @override
  bool applyContentDimensions(double minScrollExtent, double maxScrollExtent) {
    // The slivers now have actual geometry. Retry this layout at the same
    // readable row, without estimating heights or ending a drag/fling.
    final correction = prependCorrection();
    if (correction.abs() > precisionErrorTolerance) {
      correctBy(correction);
      return false;
    }
    if (minScrollExtent == 0) {
      final leading = leadingBoundary();
      if (leading != null && leading.isFinite && leading > 0) {
        minScrollExtent = leading;
        maxScrollExtent = math.max(leading, maxScrollExtent);
      }
    }
    // ScrollPosition skips dimension correction on its first layout. Correct
    // that initial position here and ask the same viewport layout to retry;
    // otherwise a short chat would paint at the old anchor for one frame.
    // A collapsed range is also non-scrollable while a fling is active.
    // RangeMaintainingScrollPhysics otherwise retains an out-of-range offset
    // at nonzero velocity and springs a now-short chat back over later frames.
    if (!hasContentDimensions || minScrollExtent == maxScrollExtent) {
      // The initial running turn can fill the forward segment: land at its
      // end in this layout, without painting the center for one frame first.
      final initial = hasContentDimensions ? pixels.clamp(minScrollExtent, maxScrollExtent) : maxScrollExtent;
      if (initial != pixels) {
        correctPixels(initial);
        return false;
      }
    }
    return super.applyContentDimensions(minScrollExtent, maxScrollExtent);
  }
}
