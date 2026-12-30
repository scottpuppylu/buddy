import 'dart:async';

import 'package:flutter/services.dart';

/// 這個 App 用到的幾種觸感。名稱照 DSH Go 的 `feel.dart`，實際震動交給 Flutter 內建的 [HapticFeedback]。
enum Haptic { tap, press, send }

abstract final class Feel {
  static bool _felt = false;

  static void moment(Haptic kind) {
    _felt = true;
    unawaited(switch (kind) {
      Haptic.tap => HapticFeedback.selectionClick(),
      Haptic.press => HapticFeedback.mediumImpact(),
      Haptic.send => HapticFeedback.lightImpact(),
    });
  }

  static void tap() => moment(Haptic.tap);

  static void press() => moment(Haptic.press);

  /// 跑 [action]；它自己沒有震動時才補一下 [kind]，同一次點擊不會震兩下。
  static void unlessFelt(void Function() action, [Haptic kind = Haptic.tap]) {
    _felt = false;
    action();
    if (!_felt) moment(kind);
  }
}

/// 點擊的處理函式加上輕震。
VoidCallback? feelTap(VoidCallback? onTap, [Haptic kind = Haptic.tap]) =>
    onTap == null ? null : () => Feel.unlessFelt(onTap, kind);

/// 長按的處理函式加上重一點的震動。
VoidCallback? feelPress(VoidCallback? onLongPress) => feelTap(onLongPress, Haptic.press);
