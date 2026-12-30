// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/theme/app_theme.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: one build function; no theme packs, desktop, iOS or page transitions; unused component themes removed.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'accent.dart';
import 'app_icons.dart';
import 'ink_glow.dart';
import 'palette.dart';
import 'semantic_colors.dart';
import 'shapes.dart';
import 'squircle.dart';
import 'surfaces.dart';
import 'typography.dart';

export 'app_icons.dart';
export 'glass.dart';
export 'motion.dart';
export 'semantic_colors.dart';
export 'shapes.dart';
export 'surfaces.dart';
export 'typography.dart';

/// 整套主題。[accent] 是配色（強調色＋中性色的色調），見 `accent.dart`。
ThemeData buildAppTheme(Brightness brightness, {AppAccent accent = AppAccent.mist}) {
  final dark = brightness == Brightness.dark;
  return _build(
    dark ? DshPalette.darkScheme(accent) : DshPalette.lightScheme(accent),
    DshColors.forAccent(brightness, accent),
    dark ? DshSurfaces.dark(accent) : DshSurfaces.light(accent),
  );
}

/// 邊到邊(edge-to-edge)的系統欄樣式:狀態列、導航欄全透明,圖示隨明暗。
///
/// 自繪頂欄的頁面(聊天頁沒有 AppBar)要自己包一層
/// `AnnotatedRegion<SystemUiOverlayStyle>(value: dshSystemOverlay(...))`,
/// 並在 `main()` 裡 `SystemChrome.setEnabledSystemUIMode(SystemUiMode.edgeToEdge)`。
SystemUiOverlayStyle dshSystemOverlay(Brightness brightness) {
  final dark = brightness == Brightness.dark;
  return SystemUiOverlayStyle(
    statusBarColor: Colors.transparent,
    statusBarIconBrightness: dark ? Brightness.light : Brightness.dark,
    statusBarBrightness: dark ? Brightness.dark : Brightness.light,
    systemNavigationBarColor: Colors.transparent,
    systemNavigationBarDividerColor: Colors.transparent,
    systemNavigationBarIconBrightness: dark ? Brightness.light : Brightness.dark,
    systemNavigationBarContrastEnforced: false,
    systemStatusBarContrastEnforced: false,
  );
}

/// 霧藍玻璃主題。三條鐵律:
///
/// 1. **層次靠材質,不靠陰影。** 頁面是漸變,浮在內容上的(頂欄、輸入條、
///    彈層)是真模糊玻璃,躺在頁面上的(卡片、膠囊)是半透明白;M3 的
///    elevation 一律 0,`surfaceTint` 透明。唯一的投影在玻璃外沿,且很淡。
/// 2. **細線是骨架。** 卡片、Chip、輸入框、對話方塊都有 0.5–1px 的線;
///    它比陰影安靜,在淺色霧藍底上又比純色塊清楚。
/// 3. **連續圓角。** 全部走 `AppShape` 的五檔 + 膠囊,不手寫半徑。
ThemeData _build(ColorScheme scheme, DshColors colors, DshSurfaces surfaces) {
  final isDark = scheme.brightness == Brightness.dark;
  final hairline = scheme.outlineVariant;
  // 開關的圓鈕:平時是一顆淺色鈕。主色本身就近白(石墨的深色)時,開態軌道
  // 和淺色鈕糊成一片,開態換成主色上的深墨鈕,勾換回主色。
  final lightKnob = isDark ? scheme.onSurface : Colors.white;
  final knobBlends = contrastRatio(lightKnob, scheme.primary) < 1.6;
  final onKnob = knobBlends ? scheme.onPrimary : lightKnob;
  final checkOn = knobBlends ? scheme.primary : (isDark ? scheme.inversePrimary : scheme.primary);
  final textTheme = AppType.withGlyphLocale(
    AppType.textTheme,
    const Locale('zh', 'TW'),
  ).apply(bodyColor: scheme.onSurface, displayColor: scheme.onSurface);
  const rSm = AppShape.sm;
  const rMd = AppShape.md;
  const rXl = AppShape.xl;
  const radiusMd = AppShape.radiusMd;
  const borderW = 0.5;
  const cardBorder = AppShape.card;
  const sheetBorder = AppShape.sheet;
  // 輸入框 / Chip 的填充:與卡片玻璃同值,保證"表單是長在頁面上的"。
  final fieldFill = surfaces.card.fallbackFill;
  // 彈出層(對話方塊、選單)用不透明面:它們壓在遮罩上,不需要也不應該透。
  final popupFill = isDark ? scheme.surfaceContainerHigh : scheme.surfaceContainerLowest;

  return ThemeData(
    useMaterial3: true,
    colorScheme: scheme,
    scaffoldBackgroundColor: scheme.surface,
    canvasColor: scheme.surface,
    textTheme: textTheme,
    extensions: [colors, surfaces],
    visualDensity: VisualDensity.standard,
    // 水波保留但更含蓄。
    splashFactory: AppInkGlow.splashFactory,
    splashColor: scheme.primary.withValues(alpha: 0.08),
    highlightColor: scheme.primary.withValues(alpha: 0.04),
    hoverColor: scheme.onSurface.withValues(alpha: 0.04),
    focusColor: scheme.primary.withValues(alpha: 0.12),
    iconTheme: IconThemeData(color: scheme.onSurfaceVariant, size: 22),

    // 頂欄透明:頁面背景就是頂欄背景,需要分隔時由玻璃或細線承擔。
    appBarTheme: AppBarThemeData(
      backgroundColor: Colors.transparent,
      foregroundColor: scheme.onSurface,
      elevation: 0,
      scrolledUnderElevation: 0,
      surfaceTintColor: Colors.transparent,
      centerTitle: true,
      titleTextStyle: textTheme.titleMedium?.copyWith(fontSize: 17),
      systemOverlayStyle: dshSystemOverlay(scheme.brightness),
    ),

    // 卡片 = 半透明白玻璃(不模糊)+ 0.5px 細線 + 零陰影。
    cardTheme: CardThemeData(
      color: surfaces.card.fill,
      elevation: 0,
      margin: EdgeInsets.zero,
      clipBehavior: Clip.antiAlias,
      shape: AppShape.outlined(hairline, radius: rMd, width: borderW),
    ),

    // 輸入框:長在頁面上的玻璃片。描邊用 outline(≥ 3:1,WCAG 1.4.11),
    // 聚焦時換主色。
    inputDecorationTheme: InputDecorationThemeData(
      filled: true,
      fillColor: fieldFill,
      contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
      border: OutlineInputBorder(
        borderRadius: radiusMd,
        borderSide: BorderSide(color: scheme.outline),
      ),
      enabledBorder: OutlineInputBorder(
        borderRadius: radiusMd,
        borderSide: BorderSide(color: scheme.outline),
      ),
      focusedBorder: OutlineInputBorder(
        borderRadius: radiusMd,
        borderSide: BorderSide(color: scheme.primary, width: 1.6),
      ),
      disabledBorder: OutlineInputBorder(
        borderRadius: radiusMd,
        borderSide: BorderSide(color: hairline),
      ),
      errorBorder: OutlineInputBorder(
        borderRadius: radiusMd,
        borderSide: BorderSide(color: scheme.error),
      ),
      focusedErrorBorder: OutlineInputBorder(
        borderRadius: radiusMd,
        borderSide: BorderSide(color: scheme.error, width: 1.6),
      ),
      hintStyle: TextStyle(color: colors.textTertiary),
      labelStyle: TextStyle(color: scheme.onSurfaceVariant),
      floatingLabelStyle: TextStyle(color: scheme.primary),
      helperStyle: TextStyle(color: colors.textTertiary),
      prefixIconColor: scheme.onSurfaceVariant,
      suffixIconColor: scheme.onSurfaceVariant,
    ),

    // 主按鈕:主色實心 + 連續圓角(不是膠囊)。按下換更深一檔,不只靠水波。
    filledButtonTheme: FilledButtonThemeData(
      style:
          // No background here: a theme colour would override every
          // FilledButton.tonal too (they would render as solid primary). The
          // variants' own defaults give primary / secondaryContainer.
          FilledButton.styleFrom(
            minimumSize: const Size(64, 50),
            padding: const EdgeInsets.symmetric(horizontal: 24),
            elevation: 0,
            shape: cardBorder,
            textStyle: textTheme.labelLarge?.copyWith(fontSize: 15),
          ),
    ),

    // 次按鈕:描邊是 outline 的 40%,卡片上、彈層上都看得見,又比主按鈕安靜
    // (髮絲色在淺色彈層上和底色幾乎一樣)。禁用時描邊減半。
    outlinedButtonTheme: OutlinedButtonThemeData(
      style:
          OutlinedButton.styleFrom(
            minimumSize: const Size(64, 50),
            padding: const EdgeInsets.symmetric(horizontal: 22),
            foregroundColor: scheme.onSurface,
            shape: cardBorder,
            textStyle: textTheme.labelLarge?.copyWith(fontSize: 15),
          ).copyWith(
            side: WidgetStateProperty.resolveWith(
              (states) => BorderSide(
                color: scheme.outline.withValues(alpha: states.contains(WidgetState.disabled) ? 0.2 : 0.4),
              ),
            ),
          ),
    ),

    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(
        minimumSize: const Size(48, 40),
        foregroundColor: scheme.primary,
        shape: Squircle.border(rSm),
        textStyle: textTheme.labelLarge,
      ),
    ),

    iconButtonTheme: IconButtonThemeData(
      style: IconButton.styleFrom(minimumSize: const Size(44, 44), foregroundColor: scheme.onSurfaceVariant),
    ),

    dialogTheme: DialogThemeData(
      // Material's 560 cap: a confirm keeps its shape on a tablet.
      constraints: const BoxConstraints(minWidth: 280, maxWidth: 560),
      elevation: 0,
      backgroundColor: popupFill,
      surfaceTintColor: Colors.transparent,
      barrierColor: surfaces.scrim,
      shape: AppShape.outlined(hairline, radius: rXl, width: borderW),
      titleTextStyle: textTheme.headlineSmall,
      contentTextStyle: textTheme.bodyMedium?.copyWith(color: scheme.onSurfaceVariant),
    ),

    // 預設彈層是不透明的;要玻璃彈層用 common/app_sheet.dart 的
    // `showAppSheet(glass: true)`(背景透明 + GlassSurface)。
    bottomSheetTheme: BottomSheetThemeData(
      backgroundColor: surfaces.sheet.fallbackFill,
      modalBackgroundColor: surfaces.sheet.fallbackFill,
      surfaceTintColor: Colors.transparent,
      elevation: 0,
      modalElevation: 0,
      modalBarrierColor: surfaces.scrim,
      dragHandleColor: scheme.onSurfaceVariant.withValues(alpha: 0.35),
      dragHandleSize: const Size(36, 4),
      clipBehavior: Clip.antiAlias,
      shape: sheetBorder,
      showDragHandle: true,
    ),

    snackBarTheme: SnackBarThemeData(
      elevation: 0,
      behavior: SnackBarBehavior.floating,
      backgroundColor: scheme.inverseSurface,
      contentTextStyle: textTheme.bodyMedium?.copyWith(color: scheme.onInverseSurface),
      actionTextColor: scheme.inversePrimary,
      insetPadding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
      shape: cardBorder,
    ),

    dividerTheme: DividerThemeData(color: hairline, thickness: 0.5, space: 1),

    // 2024 版進度條(軌道留縫 + 端點),主色細條。
    progressIndicatorTheme: ProgressIndicatorThemeData(
      color: scheme.primary,
      linearTrackColor: scheme.primary.withValues(alpha: 0.16),
      circularTrackColor: scheme.primary.withValues(alpha: 0.16),
      stopIndicatorColor: scheme.primary,
      linearMinHeight: 4,
      borderRadius: AppShape.radiusXs,
      // ignore: deprecated_member_use
      year2023: false,
    ),

    listTileTheme: ListTileThemeData(
      iconColor: scheme.onSurfaceVariant,
      titleTextStyle: textTheme.bodyLarge,
      subtitleTextStyle: textTheme.bodySmall?.copyWith(color: scheme.onSurfaceVariant),
      selectedColor: scheme.onPrimaryContainer,
      selectedTileColor: scheme.primaryContainer,
      minVerticalPadding: 10,
      contentPadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 2),
      shape: cardBorder,
    ),

    // iOS 式開關:兩態都是同一顆淺色圓鈕;開 = 主色軌道,關 = 看得見的
    // 中性軌道。禁用不另起配色,整顆淡下去,和"關"一眼分開。
    switchTheme: SwitchThemeData(
      // 關態也給一顆透明圖示:M3 只有帶圖示時才把關態圓鈕畫得和開態一樣大。
      // 勾用主色的深一檔(深色主題的 primary 太淺,在淺色圓鈕上看不清)。
      thumbIcon: WidgetStateProperty.resolveWith(
        (states) => Icon(
          AppIcons.selected,
          size: 14,
          color: states.contains(WidgetState.selected)
              ? checkOn.withValues(alpha: states.contains(WidgetState.disabled) ? 0.5 : 1)
              : Colors.transparent,
        ),
      ),
      trackOutlineColor: const WidgetStatePropertyAll(Colors.transparent),
      trackColor: WidgetStateProperty.resolveWith((states) {
        final disabled = states.contains(WidgetState.disabled);
        if (states.contains(WidgetState.selected)) {
          return scheme.primary.withValues(alpha: disabled ? 0.38 : 1);
        }
        // 關態軌道在卡片上約 1.5:1:看得出是個開關,不像禁用。
        return scheme.onSurface.withValues(alpha: disabled ? 0.09 : 0.22);
      }),
      thumbColor: WidgetStateProperty.resolveWith((states) {
        final knob = states.contains(WidgetState.selected) ? onKnob : lightKnob;
        if (!states.contains(WidgetState.disabled)) return knob;
        return knob.withValues(alpha: isDark ? 0.5 : 0.8);
      }),
    ),

    tooltipTheme: TooltipThemeData(
      decoration: BoxDecoration(color: scheme.inverseSurface, borderRadius: AppShape.radiusSm),
      textStyle: textTheme.bodySmall?.copyWith(color: scheme.onInverseSurface),
      waitDuration: const Duration(milliseconds: 400),
    ),

    textSelectionTheme: TextSelectionThemeData(
      cursorColor: scheme.primary,
      // 選中底色只能是一個顏色，做不了模糊；把主色往白裡提一點，深色下更亮，
      // 和玻璃手柄一起讀作一塊被光透過的玻璃。
      selectionColor: Color.lerp(
        scheme.primary,
        Colors.white,
        isDark ? 0.16 : 0.08,
      )!.withValues(alpha: isDark ? 0.34 : 0.26),
      selectionHandleColor: scheme.primary,
    ),

  );
}
