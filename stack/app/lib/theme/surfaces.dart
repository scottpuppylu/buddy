// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/themes/surfaces.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: removed the wallpaper variant.
import 'dart:ui' show lerpDouble;

import 'package:flutter/foundation.dart' show listEquals;
import 'package:flutter/material.dart';

import 'accent.dart';
import 'palette.dart';

/// 玻璃層級。決定填充透明度、是否模糊、描邊與陰影。
///
/// | 層級 | 用在哪 | 模糊 |
/// |---|---|---|
/// | [chrome] | 頂欄膠囊、圓鈕、輸入條、底欄 —— 浮在滾動內容上的 | 有 |
/// | [sheet] | 底部彈層、選單、抽屜 | 有 |
/// | [card] | 設定卡、審批卡、工具組 —— 躺在頁面背景上的 | 無 |
/// | [pill] | 思考膠囊、模型膠囊、狀態 chip —— 滾動列表裡的小件 | 無 |
///
/// 只有 chrome / sheet 真模糊:它們背後是會滾動的內容,模糊才有意義;
/// card / pill 背後只是靜態漸變,半透明白(或白光)就已經讀作"磨砂",
/// 再上 `BackdropFilter` 只是白白燒 GPU(列表裡幾十個就是幾十次模糊)。
enum GlassTier { chrome, sheet, card, pill }

/// 一種玻璃材質的全部引數。
@immutable
class GlassStyle {
  const GlassStyle({
    required this.fill,
    required this.fallbackFill,
    required this.hairline,
    required this.rim,
    this.blurSigma = 0,
    this.saturation = 1,
    this.hairlineWidth = 0.5,
    this.shadows = const [],
  });

  /// 開啟模糊時的填充(帶透明度)。
  final Color fill;

  /// 關閉模糊時的填充(低端機、省電、"減少透明度"、高對比度模式)。
  /// 必須接近不透明,否則沒有模糊時背後的字會透出來干擾閱讀。
  final Color fallbackFill;

  /// 髮絲描邊:界定玻璃邊緣。淺色是冷墨 8%,深色是白 9%。
  final Color hairline;
  final double hairlineWidth;

  /// 頂邊高光起始色,向下 45% 處漸隱到透明 —— 光從上方打在玻璃邊上。
  final Color rim;

  /// 高斯模糊 σ(邏輯畫素)。0 = 不模糊。
  final double blurSigma;

  /// 模糊後的飽和度增益(1 = 不變)。iOS 式"透色":背後的顏色透過來更鮮一點。
  final double saturation;

  /// 只畫在形狀**外部**的投影(玻璃內部不被陰影弄髒)。
  final List<BoxShadow> shadows;

  bool get blurs => blurSigma > 0;

  GlassStyle copyWith({
    Color? fill,
    Color? fallbackFill,
    Color? hairline,
    Color? rim,
    double? blurSigma,
    double? saturation,
    double? hairlineWidth,
    List<BoxShadow>? shadows,
  }) {
    return GlassStyle(
      fill: fill ?? this.fill,
      fallbackFill: fallbackFill ?? this.fallbackFill,
      hairline: hairline ?? this.hairline,
      rim: rim ?? this.rim,
      blurSigma: blurSigma ?? this.blurSigma,
      saturation: saturation ?? this.saturation,
      hairlineWidth: hairlineWidth ?? this.hairlineWidth,
      shadows: shadows ?? this.shadows,
    );
  }

  static GlassStyle lerp(GlassStyle a, GlassStyle b, double t) {
    return GlassStyle(
      fill: Color.lerp(a.fill, b.fill, t)!,
      fallbackFill: Color.lerp(a.fallbackFill, b.fallbackFill, t)!,
      hairline: Color.lerp(a.hairline, b.hairline, t)!,
      rim: Color.lerp(a.rim, b.rim, t)!,
      blurSigma: lerpDouble(a.blurSigma, b.blurSigma, t)!,
      saturation: lerpDouble(a.saturation, b.saturation, t)!,
      hairlineWidth: lerpDouble(a.hairlineWidth, b.hairlineWidth, t)!,
      shadows: BoxShadow.lerpList(a.shadows, b.shadows, t) ?? const [],
    );
  }

  @override
  bool operator ==(Object other) =>
      other is GlassStyle &&
      other.fill == fill &&
      other.fallbackFill == fallbackFill &&
      other.hairline == hairline &&
      other.hairlineWidth == hairlineWidth &&
      other.rim == rim &&
      other.blurSigma == blurSigma &&
      other.saturation == saturation &&
      listEquals(other.shadows, shadows);

  @override
  int get hashCode =>
      Object.hash(fill, fallbackFill, hairline, hairlineWidth, rim, blurSigma, saturation, Object.hashAll(shadows));
}

/// 頁面材質擴充套件:背景漸變、光暈、使用者氣泡、四種玻璃。
///
/// 與 `DshColors` 不同,這裡**隨 accent 變**(光暈與氣泡帶主色調),
/// 也隨"是否允許模糊"變。
class DshSurfaces extends ThemeExtension<DshSurfaces> {
  const DshSurfaces({
    required this.backdropTop,
    required this.backdropBottom,
    required this.glowPrimary,
    required this.glowSecondary,
    required this.userBubble,
    required this.onUserBubble,
    required this.scrim,
    required this.chrome,
    required this.sheet,
    required this.card,
    required this.pill,
    this.accent = AppAccent.mist,
    this.blurEnabled = true,
    this.hasWallpaper = false,
    this.wallpaperGuarded = false,
  });

  /// 頁面豎向漸變的頂 / 底。
  final Color backdropTop;
  final Color backdropBottom;

  /// 右上角主色光暈(已含透明度)。
  final Color glowPrimary;

  /// 左下角光暈(已含透明度):配主色的鄰近色,霧藍配暮紫。
  final Color glowSecondary;

  /// 使用者氣泡:比頁面深一檔的主色調("按進去"的軟氣泡)。
  final Color userBubble;
  final Color onUserBubble;

  /// 抽屜 / 模態遮罩(已含透明度)。
  final Color scrim;

  final GlassStyle chrome;
  final GlassStyle sheet;
  final GlassStyle card;
  final GlassStyle pill;

  /// 這套材質出自哪套配色。主題之外另起主題的地方(分享卡、終端頁)
  /// 用它照著當前配色重建,而不是退回預設。
  final AppAccent accent;

  /// 總開關。關掉後所有 [GlassTier] 都走 `fallbackFill`,不再建立
  /// `BackdropFilter`。由設定裡的"減少透明效果"或效能探測決定。
  final bool blurEnabled;

  /// 當前頁面是否鋪著自定義桌布(由 `WallpaperBackdrop` 向下注入)。
  /// 為真時卡片、程式碼塊與卡內輸入框改用更柔和的半透表面。
  final bool hasWallpaper;

  /// 自定義桌布且啟用了自動文字保護(`guard`)。僅在受保護桌布下將行內程式碼與表格表頭
  /// 切換為低透明微霧底，避免未保護極端明暗桌布上文字對比度不足。
  final bool wallpaperGuarded;

  static DshSurfaces of(BuildContext context) => Theme.of(context).extension<DshSurfaces>()!;

  static DshSurfaces? maybeOf(BuildContext context) => Theme.of(context).extension<DshSurfaces>();

  GlassStyle glass(GlassTier tier) => switch (tier) {
    GlassTier.chrome => chrome,
    GlassTier.sheet => sheet,
    GlassTier.card => card,
    GlassTier.pill => pill,
  };

  /// 淺色:晨霧漸變 + 白玻璃。漸變、陰影、實色兜底跟配色的中性色走;
  /// 玻璃本身是白的,高光也是白的 —— 換了配色,玻璃還是玻璃。
  factory DshSurfaces.light(AppAccent accent, {bool blurEnabled = true, bool hasWallpaper = false}) {
    final n = NeutralTones.forAccent(accent);
    final ink = n.shadowInk;
    const white = Color(0xFFFFFFFF);
    return DshSurfaces(
      backdropTop: n.mistTop,
      backdropBottom: n.mistBottom,
      glowPrimary: accent.glow.withValues(alpha: 0.42),
      glowSecondary: accent.haze.withValues(alpha: 0.38),
      userBubble: accent.bubble,
      onUserBubble: n.ink,
      scrim: n.scrim.withValues(alpha: 0.32),
      accent: accent,
      blurEnabled: blurEnabled,
      hasWallpaper: hasWallpaper,
      chrome: GlassStyle(
        fill: white.withValues(alpha: 0.70),
        fallbackFill: n.mistLowest.withValues(alpha: 0.96),
        hairline: ink.withValues(alpha: 0.08),
        rim: white.withValues(alpha: 0.85),
        blurSigma: 18,
        saturation: 1.3,
        shadows: [
          BoxShadow(color: ink.withValues(alpha: 0.08), blurRadius: 24, offset: const Offset(0, 8)),
          BoxShadow(color: ink.withValues(alpha: 0.05), blurRadius: 3, offset: const Offset(0, 1)),
        ],
      ),
      sheet: GlassStyle(
        fill: n.mistLow.withValues(alpha: 0.82),
        fallbackFill: n.mistLow,
        hairline: ink.withValues(alpha: 0.07),
        rim: white.withValues(alpha: 0.90),
        blurSigma: 24,
        saturation: 1.4,
        shadows: [BoxShadow(color: ink.withValues(alpha: 0.10), blurRadius: 32, offset: const Offset(0, 8))],
      ),
      card: GlassStyle(
        fill: white.withValues(alpha: 0.62),
        fallbackFill: white.withValues(alpha: 0.72),
        hairline: ink.withValues(alpha: 0.06),
        rim: white.withValues(alpha: 0.70),
      ),
      pill: GlassStyle(
        fill: white.withValues(alpha: 0.55),
        fallbackFill: white.withValues(alpha: 0.66),
        hairline: ink.withValues(alpha: 0.07),
        rim: white.withValues(alpha: 0.75),
      ),
    );
  }

  /// 深色:深海石板漸變 + 菸灰玻璃(石板與菸灰跟配色的中性色走)。
  factory DshSurfaces.dark(AppAccent accent, {bool blurEnabled = true, bool hasWallpaper = false}) {
    final n = NeutralTones.forAccent(accent);
    const white = Color(0xFFFFFFFF);
    const black = Color(0xFF000000);
    // 霧藍裡是 OKLCH(0.30, 0.022, 266):比頁面高一檔的石板灰。
    final smoke = n.smoke;
    return DshSurfaces(
      backdropTop: n.nightTop,
      backdropBottom: n.nightBottom,
      glowPrimary: accent.glowDark.withValues(alpha: 0.28),
      glowSecondary: accent.hazeDark.withValues(alpha: 0.24),
      userBubble: accent.bubbleDark,
      onUserBubble: n.paper,
      scrim: black.withValues(alpha: 0.48),
      accent: accent,
      blurEnabled: blurEnabled,
      hasWallpaper: hasWallpaper,
      chrome: GlassStyle(
        fill: smoke.withValues(alpha: 0.72),
        fallbackFill: smoke.withValues(alpha: 0.97),
        hairline: white.withValues(alpha: 0.09),
        rim: white.withValues(alpha: 0.12),
        blurSigma: 18,
        saturation: 1.2,
        shadows: [
          BoxShadow(color: black.withValues(alpha: 0.35), blurRadius: 24, offset: const Offset(0, 8)),
          BoxShadow(color: black.withValues(alpha: 0.25), blurRadius: 3, offset: const Offset(0, 1)),
        ],
      ),
      sheet: GlassStyle(
        fill: n.sheetDark.withValues(alpha: 0.86),
        fallbackFill: n.sheetDark,
        hairline: white.withValues(alpha: 0.08),
        rim: white.withValues(alpha: 0.10),
        blurSigma: 24,
        saturation: 1.2,
        shadows: [BoxShadow(color: black.withValues(alpha: 0.40), blurRadius: 32, offset: const Offset(0, 8))],
      ),
      card: GlassStyle(
        fill: white.withValues(alpha: 0.05),
        fallbackFill: white.withValues(alpha: 0.06),
        hairline: white.withValues(alpha: 0.07),
        rim: white.withValues(alpha: 0.06),
      ),
      pill: GlassStyle(
        fill: white.withValues(alpha: 0.06),
        fallbackFill: white.withValues(alpha: 0.07),
        hairline: white.withValues(alpha: 0.08),
        rim: white.withValues(alpha: 0.08),
      ),
    );
  }

  @override
  DshSurfaces copyWith({
    Color? backdropTop,
    Color? backdropBottom,
    Color? glowPrimary,
    Color? glowSecondary,
    Color? userBubble,
    Color? onUserBubble,
    Color? scrim,
    GlassStyle? chrome,
    GlassStyle? sheet,
    GlassStyle? card,
    GlassStyle? pill,
    AppAccent? accent,
    bool? blurEnabled,
    bool? hasWallpaper,
    bool? wallpaperGuarded,
  }) {
    return DshSurfaces(
      backdropTop: backdropTop ?? this.backdropTop,
      backdropBottom: backdropBottom ?? this.backdropBottom,
      glowPrimary: glowPrimary ?? this.glowPrimary,
      glowSecondary: glowSecondary ?? this.glowSecondary,
      userBubble: userBubble ?? this.userBubble,
      onUserBubble: onUserBubble ?? this.onUserBubble,
      scrim: scrim ?? this.scrim,
      chrome: chrome ?? this.chrome,
      sheet: sheet ?? this.sheet,
      card: card ?? this.card,
      pill: pill ?? this.pill,
      accent: accent ?? this.accent,
      blurEnabled: blurEnabled ?? this.blurEnabled,
      hasWallpaper: hasWallpaper ?? this.hasWallpaper,
      wallpaperGuarded: wallpaperGuarded ?? this.wallpaperGuarded,
    );
  }

  @override
  DshSurfaces lerp(DshSurfaces? other, double t) {
    if (other is! DshSurfaces) return this;
    Color mix(Color a, Color b) => Color.lerp(a, b, t)!;
    return DshSurfaces(
      backdropTop: mix(backdropTop, other.backdropTop),
      backdropBottom: mix(backdropBottom, other.backdropBottom),
      glowPrimary: mix(glowPrimary, other.glowPrimary),
      glowSecondary: mix(glowSecondary, other.glowSecondary),
      userBubble: mix(userBubble, other.userBubble),
      onUserBubble: mix(onUserBubble, other.onUserBubble),
      scrim: mix(scrim, other.scrim),
      chrome: GlassStyle.lerp(chrome, other.chrome, t),
      sheet: GlassStyle.lerp(sheet, other.sheet, t),
      card: GlassStyle.lerp(card, other.card, t),
      pill: GlassStyle.lerp(pill, other.pill, t),
      accent: t < 0.5 ? accent : other.accent,
      blurEnabled: t < 0.5 ? blurEnabled : other.blurEnabled,
      hasWallpaper: t < 0.5 ? hasWallpaper : other.hasWallpaper,
      wallpaperGuarded: t < 0.5 ? wallpaperGuarded : other.wallpaperGuarded,
    );
  }

  @override
  bool operator ==(Object other) =>
      other is DshSurfaces &&
      other.backdropTop == backdropTop &&
      other.backdropBottom == backdropBottom &&
      other.glowPrimary == glowPrimary &&
      other.glowSecondary == glowSecondary &&
      other.userBubble == userBubble &&
      other.onUserBubble == onUserBubble &&
      other.scrim == scrim &&
      other.chrome == chrome &&
      other.sheet == sheet &&
      other.card == card &&
      other.pill == pill &&
      other.accent == accent &&
      other.blurEnabled == blurEnabled &&
      other.hasWallpaper == hasWallpaper &&
      other.wallpaperGuarded == wallpaperGuarded;

  @override
  int get hashCode => Object.hash(
    backdropTop,
    backdropBottom,
    glowPrimary,
    glowSecondary,
    userBubble,
    onUserBubble,
    scrim,
    chrome,
    sheet,
    card,
    pill,
    accent,
    blurEnabled,
    hasWallpaper,
    wallpaperGuarded,
  );
}
