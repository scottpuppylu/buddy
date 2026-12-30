import 'dart:async';

import 'package:flutter/widgets.dart';

import 'link.dart';

/// 他對TA做的事（換房間、聽語音、叫TA出來……），告訴電腦，TA才記得（APP1_PROTOCOL.md 的 `facts`／`act`）。
///
/// 摸TA、陪TA玩走 [LinkBackend.call] 的 `touch`。[what] 只能是 `his_acts.py` 的 `ACTS` 有的；
/// 送到之前由 `XlLink.did` 存在手機裡，斷線、關掉 App 都不會不見。
class HisActs with WidgetsBindingObserver {
  HisActs._(this._link) {
    WidgetsBinding.instance.addObserver(this);
  }

  static final _all = Expando<HisActs>();

  /// 每條連線一個：不管從哪個畫面做的，連著做的都合得起來。
  static HisActs of(LinkBackend link) => _all[link] ??= HisActs._(link);

  /// 停手這麼久才算一次做完。
  static const settle = Duration(seconds: 3);

  /// 畫面裡拿不到連線的地方（文字裡的網址）用。不在 [HisActsScope] 底下就是 null。
  static HisActs? maybeOf(BuildContext context) =>
      context.getInheritedWidgetOfExactType<HisActsScope>()?.acts;

  final LinkBackend _link;
  final _open = <String, _Act>{};

  /// 做了一次。同一件連著做算次數；[latest] 是只看最後變成什麼的（換房間試了好幾種）。
  void did(String what, {String name = '', bool latest = false}) {
    final old = _open[what];
    if (old != null && old.name != name && !latest) _send(what);
    final act = _open[what] ??= _Act(DateTime.now());
    act
      ..name = name
      ..n = latest ? 1 : act.n + 1
      ..still?.cancel()
      ..still = Timer(settle, () => _send(what));
  }

  void _send(String what) {
    final act = _open.remove(what);
    if (act == null) return;
    act.still?.cancel();
    unawaited(_link.did(what, name: act.name, n: act.n, at: act.at));
  }

  /// 不等停手了，現在就交出去。
  void flush() => _open.keys.toList().forEach(_send);

  /// 離開 App 時計時器會停，先交出去。
  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed && state != AppLifecycleState.inactive) flush();
  }
}

/// 檔案的互動要附的名字。圖和語音的檔名是電腦編的，附了也看不懂。
String actName(String what, ChatFile file) =>
    file.kind == FileKind.image || file.kind == FileKind.voice ? '' : file.name;

class HisActsScope extends InheritedWidget {
  const HisActsScope({super.key, required this.acts, required super.child});

  final HisActs acts;

  @override
  bool updateShouldNotify(HisActsScope old) => old.acts != acts;
}

class _Act {
  _Act(this.at);

  final DateTime at;
  String name = '';
  int n = 0;
  Timer? still;
}
