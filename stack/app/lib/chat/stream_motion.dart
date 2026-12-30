// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/chat/widgets/stream_motion.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: imports and Traditional Chinese comments only.
import 'package:flutter/widgets.dart';

import '../theme/motion.dart';

/// 第一次出現:淡入 + 上移 8,高度從 0 長到全高,只播一次;[index] 每項晚
/// 30ms(最多 8 項)。[enabled] 為 false 時直接是終態。
///
/// 高度也跟著長:貼底跟隨時,上面的內容隨之平滑上移,而不是新行一出現
/// 整列"頓"地跳上去一截(卡片、整段回覆尤其明顯)。
///
/// [rise]:剛發出的氣泡。靈動檔下它從輸入框方向彈著升起來,高度還是原來的節奏。
class StreamFadeIn extends StatefulWidget {
  const StreamFadeIn({super.key, required this.child, this.enabled = true, this.index = 0, this.rise = false});

  final Widget child;
  final bool enabled;
  final int index;
  final bool rise;

  @override
  State<StreamFadeIn> createState() => _StreamFadeInState();
}

class _StreamFadeInState extends State<StreamFadeIn> with SingleTickerProviderStateMixin {
  AnimationController? _controller;
  Animation<double>? _t;

  /// 升起的進度,會超過 1;不升起時是 null,整棵樹都不多這一層。
  Animation<double>? _lift;

  /// 氣泡升起的距離,大約從輸入框到列表底。
  static const _riseBy = 36.0;
  static const _riseScale = 0.94;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_controller != null || !widget.enabled || AppMotion.reduced(context)) {
      return;
    }
    final delay = Duration(milliseconds: 30 * widget.index.clamp(0, 7));
    final rise = widget.rise && AppMotion.fluid(context);
    final total = delay + (rise ? AppMotion.riseCurve.duration : AppMotion.standard);
    final controller = AnimationController(vsync: this, duration: total);
    _controller = controller;
    final start = delay.inMicroseconds / total.inMicroseconds;
    if (rise) {
      _lift = CurvedAnimation(
        parent: controller,
        curve: Interval(start, 1, curve: AppMotion.riseCurve),
      );
    }
    _t = CurvedAnimation(
      parent: controller,
      curve: Interval(
        start,
        // 高度和透明度還是原來那麼長,只有升起的彈簧走完全程。
        rise ? (delay + AppMotion.standard).inMicroseconds / total.inMicroseconds : 1,
        // 與輸入條上膠囊的升降同一條曲線:新行長高、膠囊收回同時發生時
        // 內容只朝一個方向走,不會先頂上去再落回來。
        curve: AppMotion.std,
      ),
    );
    controller.forward();
  }

  @override
  void dispose() {
    _controller?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final t = _t;
    if (t == null) return widget.child;
    return AnimatedBuilder(
      animation: t,
      child: widget.child,
      builder: (context, child) {
        // Same wrappers before and after the end: swapping them for the bare
        // child would rebuild the row and lose its state (an open tool row,
        // a bubble easing out of "傳送中"). At rest they paint nothing extra.
        final v = t.value.clamp(0.0, 1.0);
        final lift = _lift?.value;
        return ClipRect(
          // 升起的氣泡從下面露出來,不能被自己正在長高的行裁掉。
          clipBehavior: v < 1 && lift == null ? Clip.hardEdge : Clip.none,
          child: Align(
            alignment: Alignment.topCenter,
            heightFactor: v,
            // Align loosens the row's full width; give it back, or a narrow
            // row (the user bubble) drifts to the middle.
            child: SizedBox(
              width: double.infinity,
              child: Opacity(
                opacity: v,
                child: lift == null
                    ? Transform.translate(offset: Offset(0, 8 * (1 - v)), child: child)
                    : Transform.translate(
                        offset: Offset(0, _riseBy * (1 - lift)),
                        child: Transform.scale(
                          scale: _riseScale + (1 - _riseScale) * lift,
                          alignment: AlignmentDirectional.bottomEnd,
                          child: child,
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
