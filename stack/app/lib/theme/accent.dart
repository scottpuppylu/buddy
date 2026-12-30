// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/themes/accent.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: no theme packs, no display names.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT

import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'oklch.dart';
import 'palette.dart';

/// 一套配色:強調色的淺深兩套色階,加上中性色(頁面、玻璃、文字)往哪個
/// 色調上染。列舉不了的(自定義、跟隨桌布)由 [AppAccent.derive] 現推。
///
/// ## 推導規則(OKLCH,所有色相同一把尺子)
///
/// DeepSeek 品牌藍 `#4D6BFE` 是 OKLCH(0.59, 0.22, 270):飽和度幾乎頂格,
/// 大面積看久了刺眼。預設 [mist] 保留它的色相(267°),彩度壓到 0.125,
/// 明度 0.53,白字 5.39。其餘每套只換色相和彩度,明度沿用:
///
/// | 角色 | 明度 L | 彩度(× 強調彩度) |
/// |---|---|---|
/// | seed / pressed | 0.53 / 0.47 | 1 / 0.95 |
/// | container / onContainer | 0.93 / 0.33 | 0.26 / 0.70 |
/// | bubble / glow | 0.918 / 0.819 | 0.29 / 0.68 |
/// | seedDark / pressedDark | 0.764 / 0.704 | 0.76 |
/// | onSeedDark | 0.231 | 0.39 |
/// | containerDark / onContainerDark | 0.361 / 0.909 | 0.51 / 0.24 |
/// | bubbleDark / glowDark | 0.314 / 0.52 | 0.29 / 0.72 |
///
/// - 淺色主色上用白字(≥ 4.5),深色主色上用同色相的深墨字(≥ 7)。
/// - 中性色:霧藍那條中性色階原樣轉到 [tintHue],彩度乘 [tintChroma]
///   (見 `NeutralTones`)。明度不動,所以各級文字的對比度不隨配色變。
/// - [haze]:頁面左下角那團光,配主色的鄰近色,給玻璃一點可透的顏色。
///
/// 每套預設都在 `test/theme/palette_contrast_test.dart` 裡逐條驗對比度。
@immutable
class AppAccent {
  const AppAccent({
    required this.id,
    required this.seed,
    required this.pressed,
    required this.container,
    required this.onContainer,
    required this.bubble,
    required this.glow,
    required this.seedDark,
    required this.pressedDark,
    required this.onSeedDark,
    required this.containerDark,
    required this.onContainerDark,
    required this.bubbleDark,
    required this.glowDark,
    required this.tintHue,
    required this.tintChroma,
    required this.haze,
    required this.hazeDark,
  });

  /// 持久化鍵:預設名,或 [customId] / [wallpaperId]。
  final String id;

  /// 淺色主色(色板上顯示的顏色)。白字 ≥ 4.5。
  final Color seed;

  /// 淺色按下態。
  final Color pressed;

  /// 淺色:強調容器 / 其上前景(≥ 7)。
  final Color container;
  final Color onContainer;

  /// 淺色使用者氣泡:比頁面深一檔(OKLCH L 0.918),像輕輕按進紙裡的一塊。
  /// 氣泡裡只用主文字 / 次級文字(≥ 5.8),三級文字和主色在這裡不過 AA。
  final Color bubble;

  /// 淺色背景光暈(使用時再乘透明度)。
  final Color glow;

  /// 深色主色:提亮版,配 [onSeedDark] 深墨字。
  final Color seedDark;
  final Color pressedDark;
  final Color onSeedDark;
  final Color containerDark;
  final Color onContainerDark;
  final Color bubbleDark;
  final Color glowDark;

  /// 中性色轉到的色相(度)。霧藍的中性色在 [NeutralTones.baseHue]。
  final double tintHue;

  /// 中性色的彩度倍數(霧藍 = 1;石墨接近 0)。
  final double tintChroma;

  /// 左下角光暈(淺 / 深;使用時再乘透明度)。
  final Color haze;
  final Color hazeDark;

  /// 淺色主色上的文字。所有配色都是白字。
  Color get onSeed => const Color(0xFFFFFFFF);

  /// 按亮度取主色。
  Color seedFor(Brightness brightness) => brightness == Brightness.dark ? seedDark : seed;

  // ══ 預設 ══════════════════════════════════════════════════════════════

  /// 預設:霧藍。DeepSeek 色相,低彩度。
  static const mist = AppAccent(
    id: 'mist',
    seed: Color(0xFF4B67B4),
    pressed: Color(0xFF3D569D),
    container: Color(0xFFDEE8FF),
    onContainer: Color(0xFF213262),
    bubble: Color(0xFFD9E4FD),
    glow: Color(0xFFABC3FC),
    seedDark: Color(0xFF97B1F0),
    pressedDark: Color(0xFF859EDC),
    onSeedDark: Color(0xFF121C34),
    containerDark: Color(0xFF2E3C5F),
    onContainerDark: Color(0xFFD8E1F6),
    bubbleDark: Color(0xFF293144),
    glowDark: Color(0xFF51679D),
    tintHue: NeutralTones.baseHue,
    tintChroma: 1,
    haze: Color(0xFFD5CBEB),
    hazeDark: Color(0xFF514765),
  );

  /// 黛青:墨藍偏青(238°),比霧藍沉一檔(L 0.47),彩度收到 0.085。
  /// 中性色帶一點湖青,光暈配長春花藍。
  static const daiqing = AppAccent(
    id: 'daiqing',
    seed: Color(0xFF236185),
    pressed: Color(0xFF145071),
    container: Color(0xFFDBEAF5),
    onContainer: Color(0xFF123950),
    bubble: Color(0xFFD6E7F3),
    glow: Color(0xFFA2CAE5),
    seedDark: Color(0xFF8CB9D7),
    pressedDark: Color(0xFF79A6C4),
    onSeedDark: Color(0xFF0D1F2B),
    containerDark: Color(0xFF274152),
    onContainerDark: Color(0xFFD5E3ED),
    bubbleDark: Color(0xFF26333C),
    glowDark: Color(0xFF466E88),
    tintHue: 238,
    tintChroma: 0.9,
    haze: Color(0xFFC7D0EC),
    hazeDark: Color(0xFF444C66),
  );

  /// 暮紫:灰調薰衣草(300°,彩度 0.075)。光暈配一點灰玫瑰。
  static const dusk = AppAccent(
    id: 'dusk',
    seed: Color(0xFF726291),
    pressed: Color(0xFF61517D),
    container: Color(0xFFEAE5F4),
    onContainer: Color(0xFF392F4C),
    bubble: Color(0xFFE6E1F1),
    glow: Color(0xFFC8BDE1),
    seedDark: Color(0xFFB8ABD2),
    pressedDark: Color(0xFFA598BF),
    onSeedDark: Color(0xFF1F1A29),
    containerDark: Color(0xFF40394F),
    onContainerDark: Color(0xFFE2DEEC),
    bubbleDark: Color(0xFF332F3B),
    glowDark: Color(0xFF6D6284),
    tintHue: 295,
    tintChroma: 0.85,
    haze: Color(0xFFE6C7D7),
    hazeDark: Color(0xFF5F4353),
  );

  /// 松石:低飽和青綠(186°,彩度 0.068)。中性色只帶三成青,免得發綠發灰;
  /// 光暈配天青。
  static const turquoise = AppAccent(
    id: 'turquoise',
    seed: Color(0xFF34766F),
    pressed: Color(0xFF296760),
    container: Color(0xFFDBECE9),
    onContainer: Color(0xFF123D39),
    bubble: Color(0xFFD6E8E6),
    glow: Color(0xFFA3CEC8),
    seedDark: Color(0xFF8DBEB7),
    pressedDark: Color(0xFF7BABA4),
    onSeedDark: Color(0xFF0D211F),
    containerDark: Color(0xFF274340),
    onContainerDark: Color(0xFFD6E5E2),
    bubbleDark: Color(0xFF263533),
    glowDark: Color(0xFF47726D),
    tintHue: 190,
    tintChroma: 0.7,
    haze: Color(0xFFB9D7E3),
    hazeDark: Color(0xFF34525E),
  );

  /// 琥珀:剋制的金棕(70°,彩度 0.082,L 0.54)。頁面轉成米白紙、深色轉成
  /// 暖炭,彩度只留七成半;光暈配杏粉。
  static const amber = AppAccent(
    id: 'amber',
    seed: Color(0xFF8D6636),
    pressed: Color(0xFF7A5528),
    container: Color(0xFFF2E6D9),
    onContainer: Color(0xFF483011),
    bubble: Color(0xFFEEE2D3),
    glow: Color(0xFFDCBE9D),
    seedDark: Color(0xFFCCAC87),
    pressedDark: Color(0xFFB99975),
    onSeedDark: Color(0xFF271A0C),
    containerDark: Color(0xFF4C3A25),
    onContainerDark: Color(0xFFEADFD3),
    bubbleDark: Color(0xFF392F24),
    glowDark: Color(0xFF7F6343),
    tintHue: 75,
    tintChroma: 0.75,
    haze: Color(0xFFEAC8C1),
    hazeDark: Color(0xFF64443D),
  );

  /// 石墨:中性灰。主色在淺色裡近黑(L 0.30)、深色裡近白(L 0.93),
  /// 中性色只留一絲冷調。像系統設定那樣的黑白。
  static const graphite = AppAccent(
    id: 'graphite',
    seed: Color(0xFF2C2E32),
    pressed: Color(0xFF1D1F23),
    container: Color(0xFFE3E6EC),
    onContainer: Color(0xFF2C2E32),
    bubble: Color(0xFFE0E3E8),
    glow: Color(0xFFBBBEC3),
    seedDark: Color(0xFFE5E8ED),
    pressedDark: Color(0xFFCED1D6),
    onSeedDark: Color(0xFF191B1E),
    containerDark: Color(0xFF3B3D41),
    onContainerDark: Color(0xFFDEE1E7),
    bubbleDark: Color(0xFF2E3034),
    glowDark: Color(0xFF616368),
    tintHue: 262,
    tintChroma: 0.25,
    haze: Color(0xFFCED1D6),
    hazeDark: Color(0xFF4A4D52),
  );

  /// 設定頁裡的順序。
  static const presets = [mist, daiqing, dusk, turquoise, amber, graphite];

  static const customId = 'custom';
  static const wallpaperId = 'wallpaper';

  /// 按 [id] 取預設;未知 / 缺失回退霧藍(向前相容舊值)。
  static AppAccent preset(String? id) {
    for (final p in presets) {
      if (p.id == id) return p;
    }
    return mist;
  }

  // ══ 現推:自定義、跟隨桌布 ═══════════════════════════════════════════

  /// 強調彩度上限:再高就不"靜"了(霧藍 0.125)。
  static const maxChroma = 0.13;

  /// 色相條、推薦色的明度(與霧藍相同)。
  static const lightSeedL = 0.53;

  /// 深色主色比淺色主色亮多少(霧藍 0.53 → 0.764)。
  static const darkLift = 0.234;

  /// 由任意一個顏色推出整套配色:取它的色相、彩度(封頂 [maxChroma])和
  /// 明度(限在 0.30–0.60,深色再提 [darkLift]),按上面那張表推出各個
  /// 角色;淺色、深色主色各過一次 [guard],離原色最近地調到達標。
  ///
  /// 中性色轉到同一色相,彩度按強調彩度折算(近灰的顏色得到近灰的頁面)。
  factory AppAccent.derive(Color pick, {String id = customId}) {
    final key = (pick.toARGB32(), id);
    final hit = _derived[key];
    if (hit != null) return hit;
    if (_derived.length > 64) _derived.clear();
    return _derived[key] = AppAccent._derive(pick, id: id);
  }

  static final _derived = <(int, String), AppAccent>{};

  factory AppAccent._derive(Color pick, {required String id}) {
    final o = Oklch.fromColor(pick);
    final c = math.min(o.c, maxChroma);
    final h = o.h;
    final k = math.min(1.0, c / 0.1255);
    final tintChroma = 0.8 * k;
    final neutrals = NeutralTones.of(tintHue: h, tintChroma: tintChroma);
    Color tone(double l, double ratio) => Oklch(l, c * ratio, h).toColor();

    final onSeedDark = tone(0.231, 0.39);
    final lightL = o.l.clamp(0.30, 0.60);
    final seed = guard(
      Oklch(lightL, c, h),
      brightness: Brightness.light,
      surface: neutrals.mistHighest,
      onAccent: const Color(0xFFFFFFFF),
    );
    final seedDark = guard(
      Oklch(math.min(0.93, lightL + darkLift), c * 0.76, h),
      brightness: Brightness.dark,
      surface: neutrals.nightHighest,
      onAccent: onSeedDark,
    );
    final sl = Oklch.fromColor(seed).l;
    final sdl = Oklch.fromColor(seedDark).l;
    return AppAccent(
      id: id,
      seed: seed,
      pressed: tone(sl - 0.06, 0.95),
      container: tone(0.93, 0.26),
      onContainer: tone(0.33, 0.70),
      bubble: tone(0.918, 0.29),
      glow: tone(0.819, 0.68),
      seedDark: seedDark,
      pressedDark: tone(sdl - 0.06, 0.76),
      onSeedDark: onSeedDark,
      containerDark: tone(0.361, 0.51),
      onContainerDark: tone(0.909, 0.24),
      bubbleDark: tone(0.314, 0.29),
      glowDark: tone(0.52, 0.72),
      tintHue: h,
      tintChroma: tintChroma,
      haze: Oklch(0.86, 0.045 * k, h + 33).toColor(),
      hazeDark: Oklch(0.42, 0.05 * k, h + 33).toColor(),
    );
  }

  /// 強調色在底面上的最低對比度(WCAG 1.4.11 非文字)。
  static const minOnSurface = 3.0;

  /// 強調色上文字的最低對比度(WCAG 1.4.3 正文)。
  static const minText = 4.5;

  /// 對比度守衛:色相、彩度不動,只沿明度移動 [start],直到
  ///
  /// - 強調色對 [surface] ≥ [minOnSurface](3:1),且
  /// - [onAccent] 對強調色 ≥ [minText](4.5:1)。
  ///
  /// 淺色往暗處走(白字在上),深色往亮處走(深墨字在上);已經達標就原樣
  /// 返回。二分 24 步,停在離起點最近的達標明度上。
  static Color guard(Oklch start, {required Brightness brightness, required Color surface, required Color onAccent}) {
    bool ok(Color c) => contrastRatio(c, surface) >= minOnSurface && contrastRatio(onAccent, c) >= minText;
    final first = start.toColor();
    if (ok(first)) return first;
    final dark = brightness == Brightness.dark;
    // 淺色:在 [0, start.l] 裡找最大的達標明度;深色:在 [start.l, 1] 裡找最小的。
    var pass = dark ? 1.0 : 0.0;
    var fail = start.l;
    for (var i = 0; i < 24; i++) {
      final mid = (pass + fail) / 2;
      if (ok(start.copyWith(l: mid).toColor())) {
        pass = mid;
      } else {
        fail = mid;
      }
    }
    return start.copyWith(l: pass).toColor();
  }

  /// [pick] 在 [brightness] 下守衛後的主色:設定頁的色塊和色相條直接畫它。
  static Color guardedSeed(Color pick, Brightness brightness) => AppAccent.derive(pick).seedFor(brightness);

  /// 色相條 / 推薦色用的顏色:[hue] 度、霧藍的彩度和明度。
  static Color hueColor(double hue, {double chroma = 0.11}) => Oklch(lightSeedL, chroma, hue).toColor();

  @override
  bool operator ==(Object other) =>
      other is AppAccent &&
      other.id == id &&
      other.seed == seed &&
      other.seedDark == seedDark &&
      other.tintHue == tintHue &&
      other.tintChroma == tintChroma;

  @override
  int get hashCode => Object.hash(id, seed, seedDark, tintHue, tintChroma);

  @override
  String toString() => 'AppAccent($id)';
}
