// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/themes/semantic_colors.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: removed the diff, code, ANSI, identity and tool colours.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT

import 'package:flutter/material.dart';

import 'accent.dart';
import 'palette.dart';

/// DSH 工具呼叫的視覺類別。名字 → 類別的對映在 `common/tool_glyph.dart`。

/// 語義色擴充套件:與強調色**無關**的固定色。
///
/// 只有中性的幾格(文字層級、程式碼井)隨配色換色調,見 [forAccent]。
///
/// - 一張 `bash` 行在任何配色下都必須長得一樣:色相本身就是語義。
/// - 所有 mono / 程式碼 / diff / ANSI 必須鋪在 [codeWellBg] 上,**不能**直接
///   放在玻璃或頁面漸變上 —— 只有固定的井底才能保證這些固定前景色的對比度。
/// - 文字類前景對其底色 ≥ 4.5(容器上的 on-色 ≥ 7)。
class DshColors extends ThemeExtension<DshColors> {
  const DshColors({
    required this.textTertiary,
    required this.textDisabled,
    required this.success,
    required this.onSuccess,
    required this.successContainer,
    required this.onSuccessContainer,
    required this.warning,
    required this.onWarning,
    required this.warningContainer,
    required this.onWarningContainer,
    required this.danger,
    required this.onDanger,
    required this.dangerContainer,
    required this.onDangerContainer,
    required this.info,
    required this.infoContainer,
    required this.onInfoContainer,
  });

  /// 三級文字(時間戳、摘要、佔位符)。仍 ≥ 4.5,可承載資訊。
  final Color textTertiary;

  /// 禁用 / 裝飾。不得承載必要資訊。
  final Color textDisabled;

  final Color success;
  final Color onSuccess;
  final Color successContainer;
  final Color onSuccessContainer;

  final Color warning;
  final Color onWarning;
  final Color warningContainer;
  final Color onWarningContainer;

  /// 與 `colorScheme.error` 同值;放在這裡是為了狀態對映寫起來對稱。
  final Color danger;
  final Color onDanger;
  final Color dangerContainer;
  final Color onDangerContainer;

  final Color info;
  final Color infoContainer;
  final Color onInfoContainer;

  static DshColors of(BuildContext context) => Theme.of(context).extension<DshColors>()!;

  /// [accent] 配色下的一套:語義色、ANSI、身份色、工具色原樣不動(色相本身
  /// 就是語義);中性的那幾格 —— 三級 / 禁用文字、程式碼井、行號、diff 標題 ——
  /// 換成這套配色的中性色。霧藍直接返回 [light] / [dark]。
  static DshColors forAccent(Brightness brightness, AppAccent accent) {
    final dark = brightness == Brightness.dark;
    final base = dark ? DshColors.dark : DshColors.light;
    final n = NeutralTones.forAccent(accent);
    if (identical(n, NeutralTones.defaults)) return base;
    return dark
        ? base.copyWith(
            textTertiary: n.paperFaint,
            textDisabled: n.paperGhost,
          )
        : base.copyWith(
            textTertiary: n.inkFaint,
            textDisabled: n.inkGhost,
          );
  }

  static const light = DshColors(
    textTertiary: Color(0xFF646974),
    textDisabled: Color(0xFFA1A5AC),
    // 狀態色一律低飽和:鮮綠 / 鮮紅一出現,介面立刻變成"運維面板"。
    success: Color(0xFF337250),
    onSuccess: Color(0xFFF7FBF9),
    successContainer: Color(0xFFD9F0E1),
    onSuccessContainer: Color(0xFF153F29),
    warning: Color(0xFF936123),
    onWarning: Color(0xFFFCFAF6),
    warningContainer: Color(0xFFF9E9CE),
    onWarningContainer: Color(0xFF55350D),
    danger: Color(0xFFA54743),
    onDanger: Color(0xFFFDF9F8),
    dangerContainer: Color(0xFFFFE2E0),
    onDangerContainer: Color(0xFF642724),
    info: Color(0xFF2971A7),
    infoContainer: Color(0xFFDBECFC),
    onInfoContainer: Color(0xFF123B5A),
    // 淺色井底上的 ANSI:"白"必須對映成深灰,否則在淺底上看不見。
  );

  static const dark = DshColors(
    textTertiary: Color(0xFF9A9EA9),
    textDisabled: Color(0xFF656971),
    success: Color(0xFF8BCCA6),
    onSuccess: Color(0xFF0C2518),
    successContainer: Color(0xFF233F2F),
    onSuccessContainer: Color(0xFFC9E7D4),
    warning: Color(0xFFE6BD7C),
    onWarning: Color(0xFF2F1E06),
    warningContainer: Color(0xFF4C371D),
    onWarningContainer: Color(0xFFF4E2C3),
    danger: Color(0xFFE69089),
    onDanger: Color(0xFF331513),
    dangerContainer: Color(0xFF542C29),
    onDangerContainer: Color(0xFFF8D9D7),
    info: Color(0xFF8CBDE8),
    infoContainer: Color(0xFF253C4F),
    onInfoContainer: Color(0xFFD1E4F4),
    // 夜裡的井底比頁面更深:程式碼像嵌進紙裡,而不是浮在上面。
  );

  @override
  DshColors copyWith({
    Color? textTertiary,
    Color? textDisabled,
    Color? success,
    Color? onSuccess,
    Color? successContainer,
    Color? onSuccessContainer,
    Color? warning,
    Color? onWarning,
    Color? warningContainer,
    Color? onWarningContainer,
    Color? danger,
    Color? onDanger,
    Color? dangerContainer,
    Color? onDangerContainer,
    Color? info,
    Color? infoContainer,
    Color? onInfoContainer,
  }) {
    return DshColors(
      textTertiary: textTertiary ?? this.textTertiary,
      textDisabled: textDisabled ?? this.textDisabled,
      success: success ?? this.success,
      onSuccess: onSuccess ?? this.onSuccess,
      successContainer: successContainer ?? this.successContainer,
      onSuccessContainer: onSuccessContainer ?? this.onSuccessContainer,
      warning: warning ?? this.warning,
      onWarning: onWarning ?? this.onWarning,
      warningContainer: warningContainer ?? this.warningContainer,
      onWarningContainer: onWarningContainer ?? this.onWarningContainer,
      danger: danger ?? this.danger,
      onDanger: onDanger ?? this.onDanger,
      dangerContainer: dangerContainer ?? this.dangerContainer,
      onDangerContainer: onDangerContainer ?? this.onDangerContainer,
      info: info ?? this.info,
      infoContainer: infoContainer ?? this.infoContainer,
      onInfoContainer: onInfoContainer ?? this.onInfoContainer,
    );
  }

  @override
  DshColors lerp(DshColors? other, double t) {
    if (other is! DshColors) return this;
    Color mix(Color a, Color b) => Color.lerp(a, b, t)!;
    return DshColors(
      textTertiary: mix(textTertiary, other.textTertiary),
      textDisabled: mix(textDisabled, other.textDisabled),
      success: mix(success, other.success),
      onSuccess: mix(onSuccess, other.onSuccess),
      successContainer: mix(successContainer, other.successContainer),
      onSuccessContainer: mix(onSuccessContainer, other.onSuccessContainer),
      warning: mix(warning, other.warning),
      onWarning: mix(onWarning, other.onWarning),
      warningContainer: mix(warningContainer, other.warningContainer),
      onWarningContainer: mix(onWarningContainer, other.onWarningContainer),
      danger: mix(danger, other.danger),
      onDanger: mix(onDanger, other.onDanger),
      dangerContainer: mix(dangerContainer, other.dangerContainer),
      onDangerContainer: mix(onDangerContainer, other.onDangerContainer),
      info: mix(info, other.info),
      infoContainer: mix(infoContainer, other.infoContainer),
      onInfoContainer: mix(onInfoContainer, other.onInfoContainer),
    );
  }
}
