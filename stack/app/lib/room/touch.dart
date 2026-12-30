import 'dart:async';

import '../link/link.dart';

/// 摸到哪、怎麼摸。
typedef RoomTouched = ({String part, String kind});

/// 舞台的部位換成電腦認得的；不用說的回 null。
RoomTouched? roomTouched(String zone, String kind) => switch ((zone, kind)) {
  (_, 'shake') => (part: 'body', kind: 'shake'),
  (_, 'hug') => (part: 'hug', kind: 'hug'),
  (final zone, 'tap' || 'pat' || 'tease') => switch (zone) {
    'head' || 'face' || 'body' || 'tail' => (part: zone, kind: kind),
    'legs' => (part: 'leg', kind: kind),
    _ => null,
  },
  _ => null,
};

/// 把他摸TA、陪TA玩告訴電腦：同一處停手以後合成一筆。連不上時由 `XlLink.touch` 存在手機裡，之後用同一個 id 再送。
class RoomTouch {
  RoomTouch({required this.link, required this.onSay, this.now = DateTime.now});

  final LinkBackend link;

  /// TA回的那一句。
  final void Function(String say) onSay;
  final DateTime Function() now;

  static const settle = Duration(milliseconds: 700);

  /// 回得比這晚的話不說了，TA早就在做別的。
  static const _late = Duration(seconds: 10);
  RoomTouched? _at;
  int _count = 0;
  DateTime? _since;
  Timer? _still;
  bool _closed = false;

  void add(RoomTouched at, {String? what}) {
    if (_at != at || what != null) _take();
    _at = at;
    _count++;
    _since ??= now();
    _still?.cancel();
    if (what != null) return _take(what: what);
    _still = Timer(settle, _take);
  }

  void _take({String? what}) {
    _still?.cancel();
    final at = _at;
    if (at == null) return;
    final body = {
      'id': newId(),
      'part': at.part,
      'kind': at.kind,
      'n': _count.clamp(1, 99),
      'what': ?what,
      'at': _since!.millisecondsSinceEpoch ~/ 1000,
    };
    _at = _since = null;
    _count = 0;
    unawaited(_send(body));
  }

  Future<void> _send(Map<String, Object?> body) async {
    final reply = await link.call('touch', body);
    final say = reply['say'];
    final age = now().millisecondsSinceEpoch ~/ 1000 - (body['at']! as int);
    if (!_closed && reply['ok'] == true && say is String && say.isNotEmpty && age <= _late.inSeconds) onSay(say);
  }

  void close() {
    _take();
    _closed = true;
  }
}
