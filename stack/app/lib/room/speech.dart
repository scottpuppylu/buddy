import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';

import '../link/link.dart';

/// 房間裡TA旁邊那幾句：他剛說的、TA在想、TA說的。只決定現在該顯示什麼，畫在 room.dart。
class RoomSpeech extends ChangeNotifier {
  RoomSpeech({required this.onSaid, required this.onAct, this.now = DateTime.now});

  /// TA剛開口說這些字。
  final void Function(String words) onSaid;

  /// TA說這句時做的動作，同一個只叫一次。
  final void Function(ChatMessage message) onAct;
  final DateTime Function() now;

  /// 比這更早的是補收的舊訊息，不當成剛說的。
  static const _fresh = Duration(minutes: 10);

  String? _text;
  String? _mine;
  String? _look;
  bool _typing = false;
  bool _reply = false;
  int _count = 0;

  /// TA說的；沒在說就是 null。
  String? get text => _text;

  /// 他剛說、TA還沒回的那一句。
  String? get mine => _mine;

  /// 泡泡裡放不下的東西（按鈕、卡片、檔案、沒送出去），點開對話看。
  String? get look => _look;
  bool get thinking => _typing;

  /// 每開口一次加一。
  int get count => _count;

  /// 旁邊有字。
  bool get saying => _typing || _mine != null || _text != null || _look != null;

  /// 正在回話，這時不插摸TA的話。
  bool get busy => _typing || _mine != null || (_text != null && _reply);

  /// 看過的每一則和當時的字：改了字也算TA又開口。
  Map<String, String>? _known;
  final _acted = <String>{};
  final _shown = <String>{};
  Timer? _hold;
  bool _over = false;

  void take(List<ChatMessage> messages, {required bool typing}) {
    final first = _known == null;
    final known = _known ??= {};
    final since = now().subtract(_fresh);
    final turn = <ChatMessage>[];
    ChatMessage? mine;
    for (final message in messages.reversed) {
      if (message.past || message.at.isBefore(since)) break;
      if (message.mine) {
        mine = message;
        break;
      }
      if (message.kind != 'notice' || _more(message)) turn.insert(0, message);
    }
    final news = [
      for (final message in turn)
        if (known[message.key] != message.text) message,
    ];
    if (mine != null && !known.containsKey(mine.key) && !first) {
      // 他開口了：上一輪收掉。
      _shown.clear();
      _text = _look = null;
      _hold?.cancel();
    }
    for (final message in messages) {
      known[message.key] = message.text;
    }
    _typing = typing;
    _mine = mine != null && turn.isEmpty ? mine.gist : null;
    if (news.isNotEmpty) {
      if (_over || !_reply) _shown.clear();
      _shown.addAll([for (final message in news) message.key]);
      _reply = true;
      _over = false;
      _count++;
    }
    if (_reply && !_over) {
      final now = [
        for (final message in turn)
          if (_shown.contains(message.key)) roomPlain(message.text),
      ].where((text) => text.isNotEmpty).join('\n');
      _text = now.isEmpty ? null : now;
    }
    _look = mine != null && turn.isEmpty && mine.send == SendState.failed
        ? '這句沒有送出，點開看'
        : turn.any(_more)
        ? '還有東西要給你看'
        : null;
    if (news.isNotEmpty) {
      _linger();
      if (!first) onSaid(news.map((message) => roomPlain(message.text)).join());
    }
    for (final message in turn) {
      if (message.extra.act.isNotEmpty && _acted.add('${message.key} ${message.extra.act}') && !first) onAct(message);
    }
    notifyListeners();
  }

  /// 摸TA、餵TA時回的一句。TA正在回話就不插嘴。
  void aside(String words) {
    if (busy) return;
    _shown.clear();
    _reply = false;
    _over = false;
    _text = words;
    _count++;
    _linger();
    onSaid(words);
    notifyListeners();
  }

  void _linger() {
    _hold?.cancel();
    _hold = Timer(Duration(milliseconds: min(60000, 2400 + (_text?.length ?? 0) * 90)), () {
      if (_typing) return _linger();
      _over = true;
      _text = null;
      notifyListeners();
    });
  }

  static bool _more(ChatMessage message) =>
      message.text.isEmpty ||
      message.extra.card != null ||
      message.extra.linkCard != null ||
      message.extra.place != null ||
      message.extra.files.isNotEmpty ||
      message.extra.buttons.isNotEmpty ||
      message.extra.result != null ||
      message.approvalState == ApprovalState.open && message.approval != null;

  @override
  void dispose() {
    _hold?.cancel();
    super.dispose();
  }
}

/// 泡泡只有字：把 Markdown 的記號拿掉，內容照原樣。
String roomPlain(String text) => text
    .replaceAll(RegExp(r'^\s*```.*$', multiLine: true), '')
    .replaceAll(RegExp(r'^[ \t]*\|?[ \t]*:?-{3,}[-:| \t]*(?:\n|$)', multiLine: true), '')
    .replaceAllMapped(RegExp(r'^[ \t]*\|(.+)\|[ \t]*$', multiLine: true), (row) => row[1]!.split('|').map((cell) => cell.trim()).join('　'))
    .replaceAllMapped(RegExp(r'\[([^\]\n]+)\]\((?:https?:)[^)\s]+\)'), (found) => found[1]!)
    .replaceAll(RegExp(r'^#{1,6}\s+', multiLine: true), '')
    .replaceAllMapped(RegExp(r'\*\*([^*\n]+)\*\*'), (found) => found[1]!)
    .replaceAllMapped(RegExp(r'`([^`\n]+)`'), (found) => found[1]!)
    .trim();
