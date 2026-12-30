import 'link.dart';

/// 電腦上的舊對話：一頁一頁拿。游標是電腦給的，原樣帶回去。
class PastPager {
  PastPager(this.backend);

  final LinkBackend backend;
  static const page = 50;

  Object? _older;
  Object? _newer;

  /// 還有更舊的、更新的。還沒拿過第一頁時都是 false。
  bool more = false;
  bool moreNewer = false;

  /// 拿不到時電腦（或手機）說的那一包；拿到了是 null。
  Map<String, Object?>? failed;

  /// 從 [around] 那一則的前後開始；空的是最新的一頁。
  Future<List<ChatMessage>?> start([String around = '']) async {
    final reply = await _ask(around.isEmpty ? const {} : {'around': around});
    if (reply == null) return null;
    _readOlder(reply);
    _readNewer(reply);
    return _items(reply);
  }

  Future<List<ChatMessage>?> older() async {
    final reply = await _ask({'before': _older});
    if (reply == null) return null;
    _readOlder(reply);
    return _items(reply);
  }

  Future<List<ChatMessage>?> newer() async {
    final reply = await _ask({'after': _newer});
    if (reply == null) return null;
    _readNewer(reply);
    return _items(reply);
  }

  Future<Map<String, Object?>?> _ask(Map<String, Object?> at) async {
    final reply = await backend.call('history', {...at, 'limit': page});
    failed = reply['ok'] == true ? null : reply;
    return failed == null ? reply : null;
  }

  void _readOlder(Map<String, Object?> reply) {
    _older = reply['next'];
    more = reply['more'] == true;
  }

  void _readNewer(Map<String, Object?> reply) {
    _newer = reply['newer'];
    moreNewer = reply['more_newer'] == true;
  }

  static List<ChatMessage> _items(Map<String, Object?> reply) => [
    for (final item in reply['items'] as List? ?? const []) ?ChatMessage.fromPast(jsonMap(item)),
  ];
}

/// 手機已經有的那幾輪：同一則，或TA同一輪的回話。以手機的為準，那邊才有按鈕和表情。
List<ChatMessage> withoutKept(Iterable<ChatMessage> past, List<ChatMessage> kept) {
  final keys = {for (final message in kept) message.key};
  final turns = {
    for (final message in kept)
      if (!message.mine && message.extra.requestId.isNotEmpty) message.extra.requestId,
  };
  return [
    for (final message in past)
      if (keys.add(message.key) && (message.mine || !turns.contains(message.extra.requestId))) message,
  ];
}
