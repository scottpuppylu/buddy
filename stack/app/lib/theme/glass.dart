// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/theme/glass.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: removed the desktop filter, tracing, theme packs, SlidingGlass and GlassOverNativeView.
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../common/feel.dart';
import '../common/pressable.dart';

import 'shapes.dart';
import 'surfaces.dart';

/// Shared by the normal surface and cropped glass that samples its backdrop separately.
typedef GlassFinish = ({
  ShapeBorder shape,
  GlassStyle style,
  TextDirection? direction,
  Color fill,
  ImageFilterConfig? filter,
});

extension GlassFinishPainters on GlassFinish {
  CustomPainter get edge => _GlassEdgePainter(
    shape: shape,
    hairline: style.hairline,
    hairlineWidth: style.hairlineWidth,
    rim: style.rim,
    textDirection: direction,
  );

  CustomPainter? get shadow => style.shadows.isEmpty
      ? null
      : _GlassShadowPainter(shape: shape, shadows: style.shadows, textDirection: direction);
}

/// 玻璃表面:**模糊背後的內容 → 疊半透明填充 → 髮絲描邊 + 頂邊高光 → 外投影**。
///
/// ```dart
/// GlassSurface(
///   tier: GlassTier.chrome,
///   stadium: true,
///   onTap: openSessions,
///   padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
///   child: Text('修復登入重複提交'),
/// )
/// ```
///
/// ## 效能約定
///
/// - 只有 [GlassTier.chrome] / [GlassTier.sheet] 預設真模糊;同屏真模糊的
///   元素控制在 3 個以內(頂欄、輸入條、彈層)。
/// - 同屏多個**互不重疊**的模糊件(頂欄左圓鈕 + 標題膠囊 + 右圓鈕)放進同一個
///   `BackdropGroup`,並傳 [grouped] = true,引擎只採一次背景。
/// - 模糊用 `ImageFilterConfig.blur(bounded: true)`:取樣不越出形狀邊界,
///   邊緣不會被外面的顏色"滲"進來(iOS 同款)。
/// - 降級:主題裡 `DshSurfaces.blurEnabled == false`(設定"減少透明效果"/
///   低端機)或系統高對比度時,不建立 `BackdropFilter`,改用近乎不透明的
///   `fallbackFill` —— 觀感是"磨砂紙",可讀性不降。
///
/// ## 為什麼陰影要單獨畫
///
/// 玻璃內部是半透明的,普通 `BoxShadow` 畫在形狀下方會透過玻璃、又被模糊
/// 一次,玻璃中間發灰。這裡用 even-odd 裁剪,只在形狀**外部**畫投影。
class GlassSurface extends StatelessWidget {
  const GlassSurface({
    super.key,
    this.tier = GlassTier.card,
    this.borderRadius,
    this.circle = false,
    this.stadium = false,
    this.padding,
    this.blur,
    this.grouped = false,
    this.settled,
    this.style,
    this.onTap,
    this.onLongPress,
    this.child,
  }) : assert(!(circle && stadium), 'circle 與 stadium 只能二選一' /* l10n:keep developer-only assertion */);

  /// 材質層級,決定預設的填充 / 模糊 / 陰影 / 圓角。
  final GlassTier tier;

  /// 連續圓角半徑。預設按層級:chrome / sheet 用 xl(28)、card 用 md(14)、
  /// pill 用膠囊。
  final BorderRadiusGeometry? borderRadius;

  /// 圓形(頂欄圓鈕、傳送鍵底座)。
  final bool circle;

  /// 膠囊(半徑永遠等於高度一半)。
  final bool stadium;

  final EdgeInsetsGeometry? padding;

  /// 強制開 / 關模糊。null = 跟隨層級預設值與主題總開關。
  final bool? blur;

  /// 與同一 `BackdropGroup` 下的其他玻璃共享一次背景取樣。
  final bool grouped;

  /// 會動的玻璃(升起、被拖動的彈層)。0 = 在動:不取樣背景,用不透明填充。
  /// 停穩後走向 1:模糊立刻開,藏在近乎不透明的填充後面,填充漸變回玻璃,所以
  /// 模糊出現時不跳。和 `blur: false` 不同,切換時模糊層留在樹裡,子樹不重建。
  /// null = 一直是玻璃。
  final double? settled;

  /// 覆蓋主題給的材質(極少用;例如審批卡要換警示色描邊)。
  final GlassStyle? style;

  final VoidCallback? onTap;
  final VoidCallback? onLongPress;
  final Widget? child;

  BorderRadiusGeometry get _radius =>
      borderRadius ??
      switch (tier) {
        GlassTier.chrome || GlassTier.sheet => AppShape.radiusXl,
        GlassTier.card => AppShape.radiusMd,
        GlassTier.pill => AppShape.radiusLg,
      };

  bool get _isStadium => stadium || (!circle && borderRadius == null && tier == GlassTier.pill);

  ShapeBorder _shape() {
    if (circle) return const CircleBorder();
    if (_isStadium) return const StadiumBorder();
    return RoundedSuperellipseBorder(borderRadius: _radius);
  }

  GlassFinish resolveFinish(BuildContext context) {
    final surfaces = DshSurfaces.of(context);
    final s = style ?? surfaces.glass(tier);
    final highContrast = MediaQuery.maybeHighContrastOf(context) ?? false;
    final reduce = !surfaces.blurEnabled || highContrast;
    final useBlur = !reduce && (blur ?? s.blurs);
    final fill = useBlur
        ? Color.lerp(s.fallbackFill, s.fill, settled ?? 1)!
        : (reduce || s.blurs ? s.fallbackFill : s.fill);
    final textDirection = Directionality.maybeOf(context);
    return (
      shape: _shape(),
      style: s,
      direction: textDirection,
      fill: fill,
      filter: useBlur ? _filterFor(s.blurs ? s.blurSigma : 14, s.saturation) : null,
    );
  }

  @override
  Widget build(BuildContext context) {
    final finish = resolveFinish(context);
    final shape = finish.shape;
    final config = finish.filter;
    final useBlur = config != null;
    final tappable = onTap != null || onLongPress != null;

    Widget content = child ?? const SizedBox.shrink();
    if (padding != null) content = Padding(padding: padding!, child: content);
    if (tappable) {
      // Press feedback on the content when blurring: scaling a surface that
      // blurs would re-sample what is behind it at a new size every frame.
      // Non-blurring cards and pills scale as a whole shell below.
      content = Material(
        type: MaterialType.transparency,
        child: InkWell(
          customBorder: shape,
          // A tap felt light, a long press firmer, unless the handler feels its own way.
          onTap: feelTap(onTap),
          onLongPress: feelPress(onLongPress),
          // InkWell's own long-press buzz would come on top of it.
          enableFeedback: onLongPress == null,
          child: useBlur ? Pressable(behavior: HitTestBehavior.translucent, child: content) : content,
        ),
      );
    }

    content = CustomPaint(
      foregroundPainter: finish.edge,
      child: DecoratedBox(
        decoration: ShapeDecoration(shape: shape, color: finish.fill),
        child: content,
      ),
    );

    if (config != null) {
      final sampling = settled != 0;
      content = grouped
          ? BackdropFilter.grouped(filterConfig: config, enabled: sampling, child: content)
          : BackdropFilter(filterConfig: config, enabled: sampling, child: content);
      content = _clip(content, shape);
    }

    if (finish.shadow case final painter?) {
      content = CustomPaint(painter: painter, child: content);
    }
    if (tappable && !useBlur) {
      content = Pressable(behavior: HitTestBehavior.translucent, child: content);
    }
    return content;
  }

  Widget _clip(Widget child, ShapeBorder shape) {
    if (circle) return ClipOval(child: child);
    if (_isStadium) {
      return ClipRRect(borderRadius: const BorderRadius.all(Radius.circular(999)), child: child);
    }
    if (shape is RoundedSuperellipseBorder) {
      return ClipRSuperellipse(borderRadius: shape.borderRadius, child: child);
    }
    return ClipPath(clipper: ShapeBorderClipper(shape: shape), child: child);
  }

  static final _filters = <(double, double), ImageFilterConfig>{};

  static ImageFilterConfig _filterFor(double sigma, double saturation) {
    final key = (sigma, saturation);
    final cached = _filters[key];
    if (cached != null) return cached;
    if (_filters.length >= 32) _filters.clear();
    final blur = ImageFilterConfig.blur(sigmaX: sigma, sigmaY: sigma, bounded: true);
    final config = saturation == 1
        ? blur
        : ImageFilterConfig.compose(outer: ImageFilterConfig(ColorFilter.matrix(_saturate(saturation))), inner: blur);
    return _filters[key] = config;
  }

  /// 保亮度的飽和度矩陣(Rec. 709 權重)。
  static List<double> _saturate(double s) {
    final r = 0.2126 * (1 - s);
    final g = 0.7152 * (1 - s);
    final b = 0.0722 * (1 - s);
    return <double>[
      r + s, g, b, 0, 0, //
      r, g + s, b, 0, 0, //
      r, g, b + s, 0, 0, //
      0, 0, 0, 1, 0, //
    ];
  }
}

final _glassPaths = <(ShapeBorder, Rect, TextDirection?), Path>{};
const _glassPathCacheLimit = 64;

Path _cachedOuterPath(ShapeBorder shape, Rect rect, TextDirection? textDirection) {
  final key = (shape, rect, textDirection);
  final cached = _glassPaths.remove(key);
  if (cached != null) {
    _glassPaths[key] = cached;
    return cached;
  }
  final path = shape.getOuterPath(rect, textDirection: textDirection);
  if (_glassPaths.length >= _glassPathCacheLimit) _glassPaths.remove(_glassPaths.keys.first);
  _glassPaths[key] = path;
  return path;
}

/// 髮絲描邊 + 頂邊高光。描邊畫在形狀內側,裁剪時不會被切掉一半。
class _GlassEdgePainter extends CustomPainter {
  _GlassEdgePainter({
    required this.shape,
    required this.hairline,
    required this.hairlineWidth,
    required this.rim,
    required this.textDirection,
  });

  final ShapeBorder shape;
  final Color hairline;
  final double hairlineWidth;
  final Color rim;
  final TextDirection? textDirection;

  @override
  void paint(Canvas canvas, Size size) {
    if (size.isEmpty) return;
    final rect = Offset.zero & size;
    final width = math.max(hairlineWidth, 0.5);
    final insetRect = rect.deflate(width / 2);
    final path = _cachedOuterPath(shape, insetRect, textDirection);
    if (hairline.a > 0) {
      final stroke = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = width
        ..color = hairline;
      canvas.drawPath(path, stroke);
    }
    if (rim.a > 0) {
      final highlight = Paint()
        ..style = PaintingStyle.stroke
        ..strokeWidth = math.max(width, 0.8)
        ..shader = LinearGradient(
          begin: Alignment.topCenter,
          end: Alignment.bottomCenter,
          colors: [rim, rim.withValues(alpha: 0)],
          stops: const [0, 0.45],
        ).createShader(rect);
      canvas.drawPath(path, highlight);
    }
  }

  @override
  bool shouldRepaint(_GlassEdgePainter old) =>
      old.shape != shape ||
      old.hairline != hairline ||
      old.hairlineWidth != hairlineWidth ||
      old.rim != rim ||
      old.textDirection != textDirection;
}

/// 只在形狀外部畫的投影。
class _GlassShadowPainter extends CustomPainter {
  _GlassShadowPainter({required this.shape, required this.shadows, required this.textDirection});

  final ShapeBorder shape;
  final List<BoxShadow> shadows;
  final TextDirection? textDirection;

  @override
  void paint(Canvas canvas, Size size) {
    if (size.isEmpty) return;
    final rect = Offset.zero & size;
    var extent = 0.0;
    for (final s in shadows) {
      extent = math.max(extent, s.blurRadius * 2 + s.spreadRadius.abs() + s.offset.distance);
    }
    final outside = Path()
      ..fillType = PathFillType.evenOdd
      ..addRect(rect.inflate(extent + 2))
      ..addPath(_cachedOuterPath(shape, rect, textDirection), Offset.zero);
    canvas.save();
    canvas.clipPath(outside);
    for (final s in shadows) {
      final shadowRect = rect.shift(s.offset).inflate(s.spreadRadius);
      final paint = s.toPaint();
      canvas.drawPath(_cachedOuterPath(shape, shadowRect, textDirection), paint);
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(_GlassShadowPainter old) =>
      old.shape != shape || !_sameShadows(old.shadows, shadows) || old.textDirection != textDirection;

  static bool _sameShadows(List<BoxShadow> a, List<BoxShadow> b) {
    if (identical(a, b)) return true;
    if (a.length != b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (a[i] != b[i]) return false;
    }
    return true;
  }
}
