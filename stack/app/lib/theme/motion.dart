// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/theme/motion.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: imports and Traditional Chinese comments only.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT

import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/physics.dart';

/// 動效 token。原則:**安靜、短、跟手**。
///
/// - 反饋類(按壓、圖示切換)≤ 160ms,快到"感覺不到在等";
/// - 結構類(摺疊、膠囊變形、抽屜)240–340ms,慢到"看得出從哪來";
/// - 環境類(安裝進度的呼吸)2.4s 一個週期,慢到"不打擾"。
///
/// 系統開啟"移除動畫"時,用 [of] 取時長會得到 0;迴圈動畫用 [reduced]
/// 判斷後停在靜止幀。
abstract final class AppMotion {
  /// 按壓縮放、水波起始;列表裡按壓顯現前的等待,和顯現後至少停留的時長。
  static const press = Duration(milliseconds: 90);

  /// 淡入淡出、圖示交叉切換、複製成功對勾。
  static const quick = Duration(milliseconds: 160);

  /// 小塊展開收起、列表項進出。
  static const standard = Duration(milliseconds: 240);

  /// 思考塊 / 工具行的摺疊展開(大塊高度變化,慢一拍才不"啪"一下)。
  static const collapse = Duration(milliseconds: 280);

  /// 膠囊變形(頂欄展開、模型選擇)、抽屜落位。
  static const emphasized = Duration(milliseconds: 340);

  /// 底部彈層進 / 出(showModalBottomSheet 只認時長)。
  static const sheetIn = Duration(milliseconds: 380);
  static const sheetOut = Duration(milliseconds: 260);

  /// 彈層停穩後,模糊透出來。
  static const glassIn = Duration(milliseconds: 120);

  /// 頁面級過場、安裝步驟切換。
  static const slow = Duration(milliseconds: 480);

  /// 環境呼吸(安裝進度光暈、連線中的狀態點)。
  static const breath = Duration(milliseconds: 2400);

  /// 標準緩動(M3 standard,DSH Web 的 cubic-bezier(.4,0,.2,1) 同族)。
  static const std = Easing.standard;

  /// 進場:快出慢停。
  static const enter = Easing.emphasizedDecelerate;

  /// 退場:慢起快走。
  static const exit = Easing.emphasizedAccelerate;

  /// 摺疊展開。
  static const collapseCurve = Curves.easeInOutCubic;

  /// 滑行:抽屜、膠囊位移這類"跟手後落位"的運動,長尾減速。
  static const glide = Cubic(0.32, 0.72, 0.0, 1.0);

  /// 彈簧,時長 + 回彈,用系統彈簧的預設值:回彈 0 最通用,0.15 幾乎看不出在彈,
  /// 超過 0.4 就誇張了。按壓落位。
  static final pressSpring = SpringDescription.withDurationAndBounce(duration: const Duration(milliseconds: 150));

  /// 尺寸、位置變化的落位。
  static final layoutSpring = SpringDescription.withDurationAndBounce(duration: const Duration(milliseconds: 350));

  /// 跟手之後的落位:彈層、返回手勢。
  static final sheetSpring = SpringDescription.withDurationAndBounce(duration: const Duration(milliseconds: 500));

  /// 甩出去的抽屜:這裡才有一點"活"氣。
  static final flingSpring = SpringDescription.withDurationAndBounce(
    duration: const Duration(milliseconds: 500),
    bounce: 0.15,
  );

  // ── 靈動檔([fluid])才用的彈簧:都帶一點回彈,只餵給位移和縮放,不喂透明度 ──

  /// 鬆手回彈:按壓回到 1 時越過一點點。
  static final releaseSpring = SpringDescription.withDurationAndBounce(
    duration: const Duration(milliseconds: 320),
    bounce: 0.45,
  );

  /// 對話方塊彈出。
  static final popSpring = SpringDescription.withDurationAndBounce(
    duration: const Duration(milliseconds: 380),
    bounce: 0.2,
  );

  /// 分段控制元件的滑塊落位。
  static final thumbSpring = SpringDescription.withDurationAndBounce(
    duration: const Duration(milliseconds: 320),
    bounce: 0.15,
  );

  /// 剛發出的氣泡從輸入框升起。
  static final riseSpring = SpringDescription.withDurationAndBounce(
    duration: const Duration(milliseconds: 420),
    bounce: 0.18,
  );

  /// 同一批彈簧的曲線版:給只認曲線和時長的介面。
  ///
  /// [popCurve] 只驅動一段 10% 的縮放,差 1% 已經看不出來,路由不用等尾巴。
  static final popCurve = SpringCurve(popSpring, within: 0.01);
  static final thumbCurve = SpringCurve(thumbSpring);
  static final riseCurve = SpringCurve(riseSpring);

  /// 彈簧從 [from] 帶著速度 [velocity] 落到 [to],準確停在 [to] 上。
  ///
  /// [landing]:落點看得見。朝落點衝得太快時,回彈為 0 的彈簧也會越過去再回來,
  /// 所以速度封頂在剛好不越過的那一檔(只對回彈為 0 的彈簧成立)。落點在螢幕外
  /// (頁面離場、彈層落下)或控制器邊界會截住時傳 false,手指多快就多快。
  ///
  /// [extent]:這段運動一共多少單位(比例控制器是 1,按畫素算的傳畫素數)。差 0.1%
  /// 就算到位,不等速度歸零:預設容差下肉眼早停了,路由和手勢還在等。
  static SpringSimulation settle(
    SpringDescription spring,
    double from,
    double to,
    double velocity, {
    bool landing = true,
    double extent = 1,
  }) {
    var start = velocity;
    if (landing) {
      final limit = (to - from) * spring.damping / (2 * spring.mass);
      start = limit > 0 ? math.min(velocity, limit) : math.max(velocity, limit);
    }
    return SpringSimulation(
      spring,
      from,
      to,
      start,
      snapToEnd: true,
      tolerance: Tolerance(distance: 0.001 * extent, velocity: double.infinity),
    );
  }

  /// 拉過頭時的橡皮筋:手指拉出 [x],東西只走這麼多,越拉越沉,不會超過 [limit]。
  static double rubberBand(double x, {double limit = 48}) => (1 - 1 / (x * 0.55 / limit + 1)) * limit;

  /// 頁面級的步驟切換(引導各步、啟動頁 → 主頁)。
  static const page = Duration(milliseconds: 300);

  /// 二級頁推入 / 推出(iOS 式水平推入)。
  static const push = Duration(milliseconds: 300);

  /// 靈動檔的二級頁:卡片展開成頁面要走得更遠。
  static const pushFluid = Duration(milliseconds: 360);

  /// 首次出現的列表逐項錯開(≤ 30ms,只錯開前 [staggerLimit] 項)。
  static const stagger = Duration(milliseconds: 30);
  static const staggerLimit = 8;

  /// 首次出現時上移的距離(邏輯畫素)。
  static const rise = 8.0;

  /// 按壓縮放:按下縮到 [pressScale],鬆手回到 1(不越過),都走 [pressSpring]。
  static const pressScale = 0.97;

  /// 彈層升起:快出、長尾減速,像有一點阻尼;不回彈。
  static const sheetRise = Cubic(0.2, 0.9, 0.25, 1.0);

  /// 彈層收起(作為 reverseCurve 使用:反向播放時先慢後快)。
  static const sheetFall = Curves.easeOutCubic;

  /// 靈動檔:設定 → 效能 → 靈動動效([AppMotionScope]),系統移除動畫時一定是否。
  ///
  /// 這一檔只加位移、縮放和按壓光暈這類便宜的效果,不加模糊和離屏層;關掉時介面
  /// 和沒有這一檔時完全一樣。
  static bool fluid(BuildContext context) =>
      !reduced(context) && (context.dependOnInheritedWidgetOfExactType<AppMotionScope>()?.fluid ?? false);

  /// 漸進邊緣模糊（設定 → 效能 → 動效細節），系統移除動畫時一定是否。
  static bool progressiveBlur(BuildContext context) =>
      !reduced(context) && (context.dependOnInheritedWidgetOfExactType<AppMotionScope>()?.progressiveBlur ?? false);

  /// 思考與執行狀態文字掃光（設定 → 效能 → 動效細節），系統移除動畫時一定是否。
  static bool textShimmer(BuildContext context) =>
      !reduced(context) && (context.dependOnInheritedWidgetOfExactType<AppMotionScope>()?.textShimmer ?? false);

  /// 標題與狀態切換文字亂序出場（設定 → 效能 → 動效細節，預設關閉），系統移除動畫時一定是否。
  static bool textScramble(BuildContext context) =>
      !reduced(context) && (context.dependOnInheritedWidgetOfExactType<AppMotionScope>()?.textScramble ?? false);

  /// 彈出與展開工具欄彈簧動效（設定 → 效能 → 動效細節），系統移除動畫時一定是否。
  static bool dynamicToolbar(BuildContext context) =>
      !reduced(context) && (context.dependOnInheritedWidgetOfExactType<AppMotionScope>()?.dynamicToolbar ?? false);

  /// 靈動檔下列表拉過頭時回彈;否則交給平臺預設(null)。別用在聊天列表和它裡面的
  /// 滾動區:回彈不發 OverscrollNotification,`OverscrollForwarder` 會失效。
  static ScrollPhysics? scrollPhysics(BuildContext context) =>
      fluid(context) ? const BouncingScrollPhysics(parent: AlwaysScrollableScrollPhysics()) : null;

  /// 系統是否要求減少動畫。
  static bool reduced(BuildContext context) => MediaQuery.maybeDisableAnimationsOf(context) ?? false;

  /// 按系統設定取時長:要求減少動畫時返回 0。
  static Duration of(BuildContext context, Duration duration) => reduced(context) ? Duration.zero : duration;
}

/// 告訴子樹當前的動效開關（[AppMotion.fluid] 及 4 項精細動效）。掛在 `MaterialApp.builder` 裡；
/// 樹上沒有它（測試、獨立預覽）就是標準檔且精細動效全關。
class AppMotionScope extends InheritedWidget {
  const AppMotionScope({
    super.key,
    required this.fluid,
    this.progressiveBlur = false,
    this.textShimmer = false,
    this.textScramble = false,
    this.dynamicToolbar = false,
    required super.child,
  });

  final bool fluid;
  final bool progressiveBlur;
  final bool textShimmer;
  final bool textScramble;
  final bool dynamicToolbar;

  @override
  bool updateShouldNotify(AppMotionScope oldWidget) =>
      fluid != oldWidget.fluid ||
      progressiveBlur != oldWidget.progressiveBlur ||
      textShimmer != oldWidget.textShimmer ||
      textScramble != oldWidget.textScramble ||
      dynamicToolbar != oldWidget.dynamicToolbar;
}

/// 把彈簧換算成曲線,給只認「曲線 + 時長」的介面([AnimatedSwitcher]、
/// [AnimationStyle]、隱式動畫)。[duration] 是彈簧肉眼停穩要多久,配套傳給介面。
///
/// 回彈時取值會超過 1:只能用於位移、縮放,不能用於透明度。需要接住手指速度或
/// 中途改目標的,用 [AppMotion.settle],別用這個。
class SpringCurve extends Curve {
  /// [within]:離終點多近算停穩。
  SpringCurve(SpringDescription spring, {double within = 0.002}) : this._(SpringSimulation(spring, 0, 1, 0), within);

  SpringCurve._(this._simulation, double within) : _seconds = _settleSeconds(_simulation, within);

  final SpringSimulation _simulation;
  final double _seconds;

  /// 配套的動畫時長。
  Duration get duration => Duration(microseconds: (_seconds * Duration.microsecondsPerSecond).round());

  /// 進入 [within] 之內且不再離開的時刻。
  static double _settleSeconds(SpringSimulation simulation, double within) {
    const step = 0.004;
    var last = step;
    for (var t = step; t < 4; t += step) {
      if ((simulation.x(t) - 1).abs() > within) last = t + step;
    }
    return last;
  }

  @override
  double transformInternal(double t) => _simulation.x(t * _seconds);
}
