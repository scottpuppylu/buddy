import 'dart:async';

import '../link/link.dart';

/// 他在 App 裡待了多久，滿 15 分鐘說一次，之後每 15 分鐘一次。只告訴電腦，手機不提醒。
class RoomStay {
  RoomStay({required this.link, this.now = DateTime.now});

  final LinkBackend link;
  final DateTime Function() now;

  static const every = Duration(minutes: 15);

  /// 切走不到這麼久，還算同一次。
  static const away = Duration(minutes: 2);

  DateTime? _since;
  DateTime? _left;
  Duration _told = Duration.zero;
  Timer? _tick;

  /// 電腦收不收。
  bool wanted = false;

  void enter() {
    final left = _left;
    _left = null;
    if (_since == null || (left != null && now().difference(left) > away)) {
      _since = now();
      _told = Duration.zero;
    }
    _tick ??= Timer.periodic(const Duration(minutes: 1), (_) => check());
  }

  void leave({required bool screenOff}) {
    _tick?.cancel();
    _tick = null;
    _left ??= now();
    if (screenOff) _since = null;
  }

  void check() {
    final since = _since;
    if (since == null) return;
    final stayed = now().difference(since);
    if (stayed - _told < every) return;
    _told = every * (stayed.inMinutes ~/ every.inMinutes);
    if (!wanted) return;
    unawaited(
      link.call('facts', {
        'id': newId(),
        'items': [
          {
            'kind': 'app_stay',
            'at': since.millisecondsSinceEpoch ~/ 1000,
            'until': now().millisecondsSinceEpoch ~/ 1000,
          },
        ],
      }),
    );
  }

  void close() => _tick?.cancel();
}
