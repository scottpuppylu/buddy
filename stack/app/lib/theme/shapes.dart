// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/theme/shapes.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: imports and Traditional Chinese comments only.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT

import 'package:flutter/material.dart';

import 'squircle.dart';

/// 圓角詞彙:**五檔 + 膠囊**,全部連續曲率。
///
/// 相鄰兩檔之間約 1.4 倍,肉眼分得開,且每檔用途固定:
///
/// | 檔 | 半徑 | 用途 |
/// |---|---|---|
/// | xs | 6 | 行內程式碼、角標、進度條端頭 |
/// | sm | 10 | Chip、工具圖示塊、小按鈕、選單項高亮 |
/// | md | 14 | 卡片、程式碼井、輸入框、選單、主按鈕 |
/// | lg | 20 | 使用者氣泡、審批卡、設定分組卡 |
/// | xl | 28 | 輸入條(composer)、底部彈層、對話方塊 |
/// | pill | — | 頂欄膠囊、模型膠囊、傳送鍵、思考膠囊(StadiumBorder) |
///
/// DSH 官方 Web 的階梯是 4/8/12/16/20/28(panel = 28),這裡在觸屏上整體
/// 放大一點,但保留 28 作為最外層容器半徑,與官方 composer 一致。
abstract final class AppShape {
  static const xs = 6.0;
  static const sm = 10.0;
  static const md = 14.0;
  static const lg = 20.0;
  static const xl = 28.0;

  static const radiusXs = BorderRadius.all(Radius.circular(xs));
  static const radiusSm = BorderRadius.all(Radius.circular(sm));
  static const radiusMd = BorderRadius.all(Radius.circular(md));
  static const radiusLg = BorderRadius.all(Radius.circular(lg));
  static const radiusXl = BorderRadius.all(Radius.circular(xl));

  /// 卡片 / 程式碼井 / 選單。
  static const card = SquircleBorder(borderRadius: radiusMd);

  /// 使用者氣泡 / 審批卡。
  static const bubble = SquircleBorder(borderRadius: radiusLg);

  /// 對話方塊 / 輸入條。
  static const dialog = SquircleBorder(borderRadius: radiusXl);

  /// 底部彈層:只有頂部兩個角。
  static const sheet = SquircleBorder(borderRadius: BorderRadius.vertical(top: Radius.circular(xl)));

  /// 膠囊(半徑隨高度,永遠是半圓端頭)。
  static const pill = StadiumBorder();

  /// 帶細線的連續圓角。
  static SquircleBorder outlined(Color color, {double radius = md, double width = 1}) => SquircleBorder(
    borderRadius: BorderRadius.all(Radius.circular(radius)),
    side: BorderSide(color: color, width: width),
  );
}

// 間距階梯。
// 頁面左右留白 16(手機),訊息之間同一輪 8、換輪 24;卡片內邊距 14–16。
abstract final class AppSpace {
  static const xxs = 2.0;
  static const xs = 4.0;
  static const sm = 8.0;
  static const md = 12.0;
  static const lg = 16.0;
  static const xl = 20.0;
  static const xxl = 24.0;
  static const xxxl = 32.0;

  /// 頁面水平留白。
  static const gutter = 16.0;

  /// 同一輪內部(工具行 ↔ 正文)的豎向間距。
  static const inTurn = 8.0;

  /// 換輪(上一輪迴答 → 下一條使用者訊息)的豎向間距。
  static const betweenTurns = 24.0;

  /// 正文最大閱讀寬度(平板 / 橫屏 / 摺疊屏展開時居中)。與 DSH 官方
  /// `--dsh-chat-content-width: 748px` 同檔。
  static const readingWidth = 720.0;

  /// 浮在閱讀列上的控制元件(輸入條、待辦 / 目標條、斜槓面板、空狀態的建議)
  /// 離閱讀列兩邊的距離:和手機上離螢幕兩邊一樣 12,所以比正文兩邊各寬 4。
  static const floatInset = 12.0;

  /// 那些控制元件的最大寬度:閱讀列減兩邊 [floatInset]。
  static const floatingWidth = readingWidth - 2 * floatInset;
}
