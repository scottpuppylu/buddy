// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/theme/squircle.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: imports and Traditional Chinese comments only.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT

import 'package:flutter/widgets.dart';

/// 連續曲率圓角(超橢圓)。
///
/// 普通圓角在直線與圓弧的接縫處曲率突變,放大能看到"折角";連續曲率圓角讓
/// 曲率平滑過渡,這就是 iOS 圓角看著更柔的原因。
///
/// 用引擎原生的 `RoundedSuperellipseBorder`:
/// - 曲線與 iOS 連續圓角同款,而不是近似的 n=5 超橢圓;
/// - Impeller 有專門的快路徑,描邊與抗鋸齒由引擎處理;
/// - 支援 `lerp`:`AnimatedContainer` / `ShapeBorderTween` 的形狀動畫不跳變;
/// - 描邊按 `strokeAlign` 正確內縮。
typedef SquircleBorder = RoundedSuperellipseBorder;

/// 常用連續圓角的快捷構造。
abstract final class Squircle {
  /// 四角同半徑的連續圓角邊框。
  static RoundedSuperellipseBorder border(double radius, {BorderSide side = BorderSide.none}) =>
      RoundedSuperellipseBorder(borderRadius: BorderRadius.all(Radius.circular(radius)), side: side);

  /// 按連續圓角裁剪子樹(圖片、程式碼井、玻璃內容)。
  static Widget clip({required double radius, required Widget child, Clip clipBehavior = Clip.antiAlias}) =>
      ClipRSuperellipse(
        borderRadius: BorderRadius.all(Radius.circular(radius)),
        clipBehavior: clipBehavior,
        child: child,
      );
}
