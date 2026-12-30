// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/common/expand_reveal.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: imports and Traditional Chinese comments only.
import 'package:flutter/widgets.dart';

import '../theme/motion.dart';

/// 展開 / 收起:**高度從上往下長 + 內容淡入**,收起時內容先淡出、高度再收。
///
/// 和 `AnimatedSize` + 條件子樹的區別:收起的整個過程裡內容一直在,高度
/// 平滑地收回去,而不是內容"啪"地消失後留一塊空白再縮。完全收起後子樹
/// 才從樹上拿掉(不佔佈局、不跑裡面的動畫)。
///
/// 時長走 [AppMotion.of]:系統關閉動畫時直接到位。
class ExpandReveal extends StatefulWidget {
  const ExpandReveal({
    super.key,
    required this.open,
    required this.child,
    this.duration = AppMotion.collapse,
    this.curve = AppMotion.collapseCurve,
    this.clipWhenOpen = true,
  });

  final bool open;
  final Widget child;
  final Duration duration;

  /// 高度的緩動;要和別處同時動的東西(比如輸入條上的膠囊)同步時換掉。
  final Curve curve;

  /// 帶外投影的控制元件可在完全展開後解除裁剪,收展期間始終裁剪。
  final bool clipWhenOpen;

  @override
  State<ExpandReveal> createState() => _ExpandRevealState();
}

class _ExpandRevealState extends State<ExpandReveal> with SingleTickerProviderStateMixin {
  late final AnimationController _controller =
      AnimationController(vsync: this, duration: widget.duration, value: widget.open ? 1 : 0)
        ..addStatusListener((status) {
          if (status == AnimationStatus.dismissed && mounted) setState(() {});
        });

  // 收起也是先快後慢(不是展開倒放),和同時在動的東西同一節奏。
  late final Animation<double> _size = CurvedAnimation(
    parent: _controller,
    curve: widget.curve,
    reverseCurve: widget.curve.flipped,
  );

  // 展開時後 70% 才淡入(先讓出空間);收起時前 70% 就淡完(先藏內容)。
  late final Animation<double> _fade = CurvedAnimation(
    parent: _controller,
    curve: const Interval(0.3, 1, curve: Curves.easeOut),
  );

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _controller.duration = AppMotion.of(context, widget.duration);
  }

  @override
  void didUpdateWidget(ExpandReveal oldWidget) {
    super.didUpdateWidget(oldWidget);
    _controller.duration = AppMotion.of(context, widget.duration);
    if (widget.open != oldWidget.open) {
      if (widget.open) {
        _controller.forward();
      } else {
        _controller.reverse();
      }
    }
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    if (!widget.open && _controller.isDismissed) {
      return const SizedBox.shrink();
    }
    // SizeTransition 內部用 Align 擺放子元件,橫向約束會被放鬆;這裡把
    // 寬度釘回父級的寬度,內容不會縮成一團居中。
    return LayoutBuilder(
      builder: (context, constraints) {
        Widget child = FadeTransition(opacity: _fade, child: widget.child);
        if (constraints.hasBoundedWidth) {
          child = SizedBox(width: constraints.maxWidth, child: child);
        }
        if (widget.clipWhenOpen) {
          return SizeTransition(sizeFactor: _size, alignment: AlignmentDirectional.topStart, child: child);
        }
        // SizeTransition keeps its rectangular clip even at full height. Keep
        // the child mounted and switch only the clip, not the widget tree.
        return AnimatedBuilder(
          animation: _size,
          builder: (context, child) => ClipRect(
            clipBehavior: _size.isCompleted ? Clip.none : Clip.hardEdge,
            child: Align(alignment: AlignmentDirectional.topStart, heightFactor: _size.value, child: child),
          ),
          child: child,
        );
      },
    );
  }
}
