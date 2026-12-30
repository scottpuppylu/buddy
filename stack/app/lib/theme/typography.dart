// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/theme/typography.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: removed the desktop, iOS, monospace and wordmark styles.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT

import 'package:flutter/material.dart';

/// 字型規範:**系統無襯線負責一切文字,等寬只給程式碼**。
///
/// ## 為什麼不打包中文字型、也不用襯線標題
///
/// - 思源黑體 / 宋體單字重 10–20 MB,安裝檔會大很多;
/// - 國產 ROM(MIUI/HyperOS、ColorOS、OriginOS、HarmonyOS)把系統字型換成了
///   MiSans、OPPO Sans、vivo Sans、HarmonyOS Sans,質量都很好,而且自帶配套的
///   拉丁字形 —— 跟著系統走就是最協調的;
/// - 這些 ROM 普遍**沒有** Noto Serif CJK,襯線標題在它們上面會變成
///   "拉丁是襯線、中文是黑體"的拼盤。所以標題用無襯線 + 字號 / 顏色分層。
///
/// ## 字重只用兩檔
///
/// AOSP / Pixel 只帶 Noto Sans CJK **Regular** 一個字重,w500 會被就近對映回
/// Regular,w600+ 走合成加粗。所以層級只靠 400 / 600 兩檔 + 字號 + 顏色,
/// 不要指望 500 和 400 在中文上看得出區別。大號展示字用 300(在有多字重的
/// 系統上更輕盈,沒有時退回 400,不影響閱讀)。
///
/// ## 等寬
///
/// 用系統的 `monospace`,不另外帶字型檔。
///
/// ## 漢字字形
///
/// 中日韓統一碼同一個碼位在不同地區字形不同(如「直」「寫」)。務必在
/// `MaterialApp` 裡宣告 `supportedLocales: [Locale('zh', 'CN'), ...]` 並接入
/// `GlobalMaterialLocalizations`,否則在非中文系統語言下會取到日文字形。
abstract final class AppType {
  /// 無襯線族。`null` = 系統預設(Android:Roboto + 系統中文字型)。
  /// 將來若打包拉丁 UI 字型,只改這一處。
  static const String? sansFamily = null;

  /// [t] with every style's glyph locale set to [locale] (null: unchanged).
  /// The English UI passes zh_CN so Chinese content keeps Chinese shapes.
  static TextTheme withGlyphLocale(TextTheme t, Locale? locale) {
    if (locale == null) return t;
    final s = TextStyle(locale: locale);
    return t.merge(
      TextTheme(
        displayLarge: s,
        displayMedium: s,
        displaySmall: s,
        headlineLarge: s,
        headlineMedium: s,
        headlineSmall: s,
        titleLarge: s,
        titleMedium: s,
        titleSmall: s,
        bodyLarge: s,
        bodyMedium: s,
        bodySmall: s,
        labelLarge: s,
        labelMedium: s,
        labelSmall: s,
      ),
    );
  }

  /// 聊天正文(使用者氣泡與助手正文同源,流式 → 渲染完成不跳字號)。
  ///
  /// [scale] / [height] 來自使用者設定(建議 scale 0.85–1.3,height 1.5–1.9);
  /// 主題本身不依賴任何狀態。
  static TextStyle chatBody(BuildContext context, {double scale = 1, double? height, Color? color}) {
    final base = Theme.of(context).textTheme.bodyLarge ?? textTheme.bodyLarge!;
    return base.copyWith(fontSize: (base.fontSize ?? 16) * scale, height: height ?? base.height, color: color);
  }

  /// 歡迎語 / 空狀態大字:大而輕,不靠粗。
  static TextStyle display({double size = 28, Color? color}) => TextStyle(
    fontFamily: sansFamily,
    fontSize: size,
    fontWeight: FontWeight.w300,
    height: 1.25,
    color: color,
    leadingDistribution: TextLeadingDistribution.even,
  );

  /// 分割槽小標題(「最近會話」「引擎」):小字號 + 字距,替代粗分割線。
  static TextStyle eyebrow({Color? color}) => TextStyle(
    fontFamily: sansFamily,
    fontSize: 12,
    fontWeight: FontWeight.w600,
    letterSpacing: 0.8,
    height: 1.35,
    color: color,
    leadingDistribution: TextLeadingDistribution.even,
  );

  /// 等寬數字(計時器、token 計數、百分比),防止數字跳動導致寬度抖。
  static TextStyle tabular(TextStyle style) => style.copyWith(fontFeatures: const [FontFeature.tabularFigures()]);

  /// 程式碼用系統的等寬字（不另外帶字型檔），中文落到系統黑體。
  static const monoFamily = 'monospace';
  static const monoFallback = <String>['Noto Sans Mono CJK TC', 'Noto Sans CJK TC', 'sans-serif'];

  static TextStyle mono({double size = 13, double height = 1.55, Color? color}) => TextStyle(
    fontFamily: monoFamily,
    fontFamilyFallback: monoFallback,
    // `<=`、`->` 照字面畫，不連成一個符號。
    fontFeatures: const [FontFeature.disable('calt'), FontFeature.disable('liga')],
    fontSize: size,
    height: height,
    color: color,
    leadingDistribution: TextLeadingDistribution.even,
  );

  static TextStyle monoLabel({Color? color}) => mono(size: 12, height: 1.35, color: color);

  static const _even = TextLeadingDistribution.even;

  /// Material 3 字階(顏色在 app_theme 裡按方案統一 apply)。
  ///
  /// | 角色 | 字號 / 行高 | 用途 |
  /// |---|---|---|
  /// | displaySmall | 28 / 1.25 w300 | 歡迎語、安裝完成大字 |
  /// | headlineMedium | 22 / 1.3 w600 | 頁面標題(設定、引擎) |
  /// | headlineSmall | 20 / 1.35 w600 | 對話方塊標題 |
  /// | titleLarge | 18 / 1.4 w600 | 彈層標題、頂欄會話名(展開態) |
  /// | titleMedium | 16 / 1.45 w600 | 卡片 / 列表標題、正文小標題 |
  /// | titleSmall | 14 / 1.45 w600 | 工具行名、分組名 |
  /// | bodyLarge | 16 / 1.65 | 聊天正文 |
  /// | bodyMedium | 14 / 1.55 | 介面正文 |
  /// | bodySmall | 12 / 1.5 | 說明、元資訊 |
  /// | labelLarge | 14 / 1.4 w600 | 按鈕 |
  /// | labelMedium | 12 / 1.35 w600 | Chip、膠囊 |
  /// | labelSmall | 11 / 1.35 | 時間戳、角標 |
  static const textTheme = TextTheme(
    displayLarge: TextStyle(fontSize: 36, fontWeight: FontWeight.w300, height: 1.2, leadingDistribution: _even),
    displayMedium: TextStyle(fontSize: 32, fontWeight: FontWeight.w300, height: 1.2, leadingDistribution: _even),
    displaySmall: TextStyle(fontSize: 28, fontWeight: FontWeight.w300, height: 1.25, leadingDistribution: _even),
    headlineLarge: TextStyle(fontSize: 26, fontWeight: FontWeight.w600, height: 1.3, leadingDistribution: _even),
    headlineMedium: TextStyle(fontSize: 22, fontWeight: FontWeight.w600, height: 1.3, leadingDistribution: _even),
    headlineSmall: TextStyle(fontSize: 20, fontWeight: FontWeight.w600, height: 1.35, leadingDistribution: _even),
    titleLarge: TextStyle(fontSize: 18, fontWeight: FontWeight.w600, height: 1.4, leadingDistribution: _even),
    titleMedium: TextStyle(fontSize: 16, fontWeight: FontWeight.w600, height: 1.45, leadingDistribution: _even),
    titleSmall: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, height: 1.45, leadingDistribution: _even),
    bodyLarge: TextStyle(fontSize: 16, fontWeight: FontWeight.w400, height: 1.65, leadingDistribution: _even),
    bodyMedium: TextStyle(fontSize: 14, fontWeight: FontWeight.w400, height: 1.55, leadingDistribution: _even),
    bodySmall: TextStyle(fontSize: 12, fontWeight: FontWeight.w400, height: 1.5, leadingDistribution: _even),
    labelLarge: TextStyle(
      fontSize: 14,
      fontWeight: FontWeight.w600,
      height: 1.4,
      letterSpacing: 0.1,
      leadingDistribution: _even,
    ),
    labelMedium: TextStyle(
      fontSize: 12,
      fontWeight: FontWeight.w600,
      height: 1.35,
      letterSpacing: 0.2,
      leadingDistribution: _even,
    ),
    labelSmall: TextStyle(
      fontSize: 11,
      fontWeight: FontWeight.w400,
      height: 1.35,
      letterSpacing: 0.2,
      leadingDistribution: _even,
    ),
  );
}
