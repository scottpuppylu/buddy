import 'dart:async';

import 'package:buddy_app/link/link.dart';

/// 假的原生端：訊息放在記憶體，送出的先變「待送」。
class FakeLink implements LinkBackend {
  FakeLink({this.state = const LinkInfo(status: LinkStatus.connected, name: '夥伴'), List<ChatMessage>? messages})
    : rows = messages ?? [];

  final _events = StreamController<LinkEvent>.broadcast();
  LinkInfo state;
  List<ChatMessage> rows;
  final Map<String, List<ChatMessage>> rooms = {};
  final calls = <String>[];

  /// 按鈕的回答；預設電腦收下了。
  ActReply Function(CardAction action, String id)? onAct;
  final Map<String, ViewCard> views = {};
  final acted = <(String key, String token, String id, String? value)>[];
  String? reactWhy;

  /// 電腦還沒回答。
  Completer<void>? hold;
  String? approveWhy;
  String? pairWhy;
  bool visible = false;
  int _next = 0;

  /// 電腦回得很快：畫面第一次看到這句時已經有編號。
  bool storedAtOnce = false;

  void emit(LinkEvent event) => _events.add(event);

  void push(ChatMessage message) {
    rows = [...rows, message];
    emit(MessagesChanged());
  }

  void put(LinkInfo next) {
    state = next;
    emit(LinkChanged(next));
  }

  @override
  Stream<LinkEvent> get events => _events.stream;

  @override
  Future<List<double>?> levels(String path) async => loud;
  List<double>? loud;

  @override
  Future<void> setQuiet(DateTime? until) async => quiets.add(until);
  final quiets = <DateTime?>[];

  @override
  Future<void> update() async => calls.add('update');

  @override
  Future<void> cancelUpdate() async => calls.add('cancelUpdate');

  @override
  Future<LinkInfo> info() async => state;

  @override
  Future<List<ChatMessage>> messages(int limit, {String room = 'chat'}) async {
    final here = room == 'chat' ? rows : rooms[room] ?? const <ChatMessage>[];
    return here.length <= limit ? here : here.sublist(here.length - limit);
  }

  @override
  Future<void> send(String text, {String? quote, List<ChatFile> files = const []}) async {
    calls.add('send:$text${quote == null ? '' : '>$quote'}${files.isEmpty ? '' : '+${files.map((f) => f.name).join(',')}'}');
    push(
      ChatMessage(
        key: 'self:${_next++}',
        mine: true,
        kind: 'self',
        text: text,
        at: DateTime.now(),
        send: storedAtOnce ? SendState.stored : SendState.waiting,
        seq: storedAtOnce ? 9000 + _next : null,
        extra: MessageExtra(files: files),
      ),
    );
  }

  /// 收檔案時的回答；預設收得下，雜湊用檔名湊。
  ({ChatFile? file, String path, String say}) Function(String source, String name)? onAttach;
  Completer<void>? holdAttach;

  @override
  Future<({ChatFile? file, String path, String say})> attach(String source, String name, {String? mime}) async {
    calls.add('attach:$name');
    await holdAttach?.future;
    if (onAttach case final answer?) return answer(source, name);
    final image = const {'jpg', 'png', 'webp', 'gif'}.contains(name.split('.').last);
    final hash = name.codeUnits.map((unit) => unit.toRadixString(16)).join().padRight(64, '0').substring(0, 64);
    return (
      file: ChatFile(id: name, kind: image ? FileKind.image : FileKind.file, name: name, sha256: hash, size: 2048),
      path: source,
      say: '',
    );
  }

  @override
  Future<void> cancel(String key) async => calls.add('cancel:$key');

  @override
  Future<void> retry(String key) async => calls.add('retry:$key');

  @override
  Future<void> discard(String key) async {
    calls.add('discard:$key');
    rows = [...rows.where((m) => m.key != key)];
    emit(MessagesChanged());
  }

  @override
  Future<void> expire(String key, DateTime? at) async => calls.add('expire:$key:${at == null ? 'none' : 'set'}');

  @override
  Future<ActReply> act(String key, CardAction action, {required String id, String? value}) async {
    calls.add('act:$key:${action.label}${value == null ? '' : '=$value'}');
    acted.add((key, action.token, id, value));
    await hold?.future;
    return onAct?.call(action, id) ?? ActReply(id: id, state: action.once ? ActState.done : ActState.sent);
  }

  @override
  Future<String?> react(String key, String emoji, {required bool on}) async {
    calls.add('react:$key:$emoji:$on');
    return reactWhy;
  }

  @override
  Future<ViewCard> view(String name) async {
    calls.add('view:$name');
    return views[name] ?? const ViewCard(say: '電腦現在連不上。');
  }

  /// 問電腦的回答，用路徑找。沒有的就當連不上。
  final Map<String, Map<String, Object?> Function(Map<String, Object?> body)> answers = {};
  final asked = <(String path, Map<String, Object?> body)>[];

  /// 檔案編號 → 手機上的路徑；沒有的回 [fileWhy]。
  final Map<String, String> files = {};
  FileReply fileWhy = const FileReply(why: 'network', say: '連不上電腦。');
  final handled = <(FileDeed deed, String name)>[];

  /// 檔案還沒傳完。
  Completer<void>? holdFile;

  @override
  Future<Map<String, Object?>> call(String path, Map<String, Object?> body) async {
    asked.add((path, body));
    await hold?.future;
    return answers[path]?.call(body) ?? {'ok': false, 'why': 'network', 'say': '連不上電腦。'};
  }

  /// 他做了什麼：`what`、`what:name`，連著幾次的後面加 `×n`。
  final did_ = <String>[];

  @override
  Future<void> did(String what, {String name = '', int n = 1, required DateTime at}) async =>
      did_.add('$what${name.isEmpty ? '' : ':$name'}${n == 1 ? '' : '×$n'}');

  @override
  Future<FileReply> file(ChatFile file) async {
    calls.add('file:${file.id}');
    await holdFile?.future;
    return files[file.id] == null ? fileWhy : FileReply(path: files[file.id]);
  }

  @override
  Future<({bool ok, String? say})> handle(FileDeed deed, ChatFile file, String path) async {
    handled.add((deed, file.name));
    return (ok: true, say: deed == FileDeed.save ? '存到 Pictures/${state.name} 了' : null);
  }

  @override
  Future<void> share(String text) async => calls.add('share:$text');

  @override
  Future<String?> approve(ChatMessage message) async {
    calls.add('approve:${message.seq}:${message.approval?.token}');
    return approveWhy;
  }

  @override
  Future<String?> pair(String link) async {
    calls.add('pair:$link');
    if (pairWhy == null) put(const LinkInfo(status: LinkStatus.connecting, name: '夥伴'));
    return pairWhy;
  }

  @override
  Future<void> notPairLink() async => calls.add('notPairLink');

  @override
  Future<void> unpair({required bool clear}) async {
    calls.add('unpair:$clear');
    if (clear) rows = [];
    put(const LinkInfo());
  }

  @override
  Future<String?> setAlwaysOn(bool on) async {
    calls.add('alwaysOn:$on');
    return null;
  }

  @override
  Future<void> openAssistantSettings() async => calls.add('assistantSettings');

  @override
  Future<void> setSharePage(bool on) async => calls.add('sharePage:$on');

  @override
  Future<void> pausePhone(bool on) async => calls.add('pausePhone:$on');

  @override
  Future<void> allowPhone(PhoneSight what) async => calls.add('allowPhone:${what.name}');

  List<PhoneApp> apps = [
    (pkg: 'fake.line', name: 'LINE', skip: false),
    (pkg: 'fake.bank', name: '假銀行', skip: true),
    (pkg: 'fake.mail', name: 'Gmail', skip: false),
  ];

  @override
  Future<List<PhoneApp>> phoneApps() async => [...apps];

  @override
  Future<void> skipApp(String pkg, {required bool skip}) async => calls.add('skipApp:$pkg:$skip');

  List<PetLook> kept = [];
  bool putOk = true;

  @override
  Future<List<PetLook>> looks() async => [...kept];

  @override
  Future<bool> putLook(String path, {required String id, required String name, required String author, required String sha}) async {
    calls.add('putLook:$id');
    if (putOk) kept = [(id: id, name: name, author: author, sha: sha, dir: lookDir), ...kept];
    return putOk;
  }

  /// 換上之後，圖從哪裡拿（截圖用真的一包）。
  String lookDir = '';

  @override
  Future<void> wearLook(String id) async {
    calls.add('wearLook:$id');
    put(
      LinkInfo(status: state.status, name: state.name, pc: state.pc, phone: state.phone, look: (id: id, dir: id.isEmpty ? '' : lookDir)),
    );
  }

  @override
  Future<void> dropLook(String id) async {
    calls.add('dropLook:$id');
    kept = [for (final look in kept) if (look.id != id) look];
  }

  @override
  Future<bool> setFloating(bool on) async {
    calls.add('float:$on');
    return !state.canFloat;
  }

  /// 解鎖畫面的回答：null 過了，空字是取消。
  String? unlockSay;

  @override
  Future<String?> unlock(String reason) async {
    calls.add('unlock:$reason');
    return unlockSay;
  }

  @override
  Future<void> setAskUnlock(bool on) async => calls.add('askUnlock:$on');

  @override
  Future<void> requestNotifications() async => calls.add('requestNotifications');

  @override
  Future<void> openNotificationSettings() async => calls.add('openNotificationSettings');

  @override
  Future<void> requestBatteryExemption() async => calls.add('requestBattery');

  @override
  Future<void> setChatVisible(bool visible) async => this.visible = visible;

  @override
  Future<void> seen(String room, String key) async {
    calls.add('seen:$room:$key');
    put(LinkInfo(status: state.status, name: state.name, pc: state.pc, seen: {...state.seen, room: key}));
  }

  @override
  Future<void> retryNow() async => calls.add('retryNow');
}

ChatMessage her(
  int seq,
  String text, {
  String kind = 'reply',
  DateTime? at,
  ApprovalAction? approval,
  Map<String, Object?>? extra,
}) => ChatMessage(
  key: 'k$seq',
  seq: seq,
  mine: false,
  kind: kind,
  text: text,
  at: at ?? DateTime.now(),
  approval: approval,
  extra: MessageExtra.of(extra),
);
