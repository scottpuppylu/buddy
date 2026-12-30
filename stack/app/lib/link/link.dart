import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'item.dart';
import 'past.dart';
import 'unlock.dart';

export 'item.dart';

/// 訊息在手機上的狀態。`waiting` 是還沒送到電腦，`failed` 是電腦說收不下（例如太長）。
enum SendState { stored, waiting, failed }

/// 「照這樣做」按鈕的狀態。
enum ApprovalState { open, approved, expired }

@immutable
class ApprovalAction {
  const ApprovalAction({required this.label, required this.token});

  final String label;
  final String token;
}

@immutable
class ChatMessage {
  const ChatMessage({
    required this.key,
    required this.mine,
    required this.kind,
    required this.text,
    required this.at,
    this.seq,
    this.send = SendState.stored,
    this.why,
    this.approval,
    this.approvalState = ApprovalState.open,
    this.extra = const MessageExtra(),
    this.past = false,
    this.have = const {},
  });

  factory ChatMessage.fromMap(Map<Object?, Object?> map) {
    final token = map['token'] as String?;
    return ChatMessage(
      key: map['key']! as String,
      seq: map['seq'] as int?,
      mine: map['role'] == 'me',
      kind: map['kind'] as String? ?? 'reply',
      text: map['text'] as String? ?? '',
      at: DateTime.fromMillisecondsSinceEpoch((map['at'] as int? ?? 0) * 1000),
      send: SendState.values[(map['send'] as int? ?? 0).clamp(0, 2)],
      why: map['why'] as String?,
      approval: token == null ? null : ApprovalAction(label: map['label'] as String? ?? '', token: token),
      approvalState: ApprovalState.values[(map['approval'] as int? ?? 0).clamp(0, 2)],
      extra: MessageExtra.of(map['extra']),
      have: {
        for (final MapEntry(:key, :value) in ((map['have'] as Map<Object?, Object?>?) ?? const {}).entries)
          '$key': '$value',
      },
    );
  }

  /// 從電腦翻出來的舊對話，手機沒有存。沒有按鈕，也不能引用或按表情。
  static ChatMessage? fromPast(Map<String, Object?> map) => switch (map) {
    {'key': final String key, 'text': final String text, 'at': final num at} => ChatMessage(
      key: key,
      mine: map['role'] == 'me',
      kind: 'reply',
      text: text,
      at: DateTime.fromMillisecondsSinceEpoch((at * 1000).round()),
      extra: MessageExtra.of(map),
      past: true,
    ),
    _ => null,
  };

  /// 這一則寄來的明信片，整張。
  Postcard? get postcard => switch (extra.postcard) {
    final card? when !mine => Postcard(
      id: card.id,
      text: text,
      at: at,
      about: card.about,
      image: extra.files.where((file) => file.kind == FileKind.image).firstOrNull,
      sure: false,
    ),
    _ => null,
  };

  final String key;
  final int? seq;
  final bool mine;
  final String kind;
  final String text;
  final DateTime at;
  final SendState send;
  final String? why;
  final ApprovalAction? approval;
  final ApprovalState approvalState;
  final MessageExtra extra;
  final bool past;

  /// 這一則的檔案裡，手機上已經有的（雜湊 → 路徑）。
  final Map<String, String> have;

  /// 這一則是什麼，用在引用和選單：有字用字，只有檔案就講是什麼檔。
  String get gist => text.isNotEmpty ? text : ChatFile.gist(extra.files);
}

enum LinkStatus { unpaired, connecting, connected, offline, rejected }

/// 手機上的一個外觀（工坊拿來的，見 pet/looks.dart）。
typedef PetLook = ({String id, String name, String author, String sha, String dir});

/// TA在這支手機上看得到的一樣東西。
enum PhoneSight { notices, usage, photos, calendar }

/// 手機上的一個 App；[skip] 是他不要給TA看。
typedef PhoneApp = ({String pkg, String name, bool skip});

/// 手機上的事給不給TA知道：各自的權限開了沒、有沒有先停。
@immutable
class PhoneInfo {
  const PhoneInfo({this.paused = false, this.open = const {}, this.skipped = 0});

  factory PhoneInfo.of(Object? raw) => switch (raw) {
    final Map<Object?, Object?> map => PhoneInfo(
      paused: map['paused'] == true,
      open: {
        for (final what in PhoneSight.values)
          if (map[what.name] == true) what,
      },
      skipped: map['skip'] as int? ?? 0,
    ),
    _ => const PhoneInfo(),
  };

  final bool paused;
  final Set<PhoneSight> open;

  /// 有幾個 App 不給TA看。
  final int skipped;

  bool sees(PhoneSight what) => open.contains(what);
  bool get notices => sees(PhoneSight.notices);
  bool get usage => sees(PhoneSight.usage);
}

@immutable
class LinkInfo {
  const LinkInfo({
    this.status = LinkStatus.unpaired,
    this.name = '',
    this.label = '',
    this.address = '',
    this.typing = false,
    this.alwaysOn = false,
    this.askUnlock = true,
    this.notifications = false,
    this.batteryExempt = false,
    this.lastContact,
    this.quietUntil,
    this.floating = false,
    this.canFloat = false,
    this.floatAt,
    this.canAssist = false,
    this.assistant = false,
    this.sharePage = false,
    this.phone = const PhoneInfo(),
    this.look = (id: '', dir: ''),
    this.pc = const PcInfo(),
    this.seen = const {},
    this.version = '',
    this.code = 0,
    this.update = const UpdateState(),
  });

  factory LinkInfo.fromMap(Map<Object?, Object?> map) {
    final seen = map['lastContact'] as int? ?? 0;
    return LinkInfo(
      status: LinkStatus.values.asNameMap()[map['status']] ?? LinkStatus.offline,
      name: map['name'] as String? ?? '',
      label: map['label'] as String? ?? '',
      address: map['address'] as String? ?? '',
      typing: map['typing'] == true,
      alwaysOn: map['alwaysOn'] == true,
      askUnlock: map['askUnlock'] != false,
      notifications: map['notifications'] == true,
      batteryExempt: map['batteryExempt'] == true,
      lastContact: seen == 0 ? null : DateTime.fromMillisecondsSinceEpoch(seen),
      quietUntil: switch (map['quietUntil']) {
        final int at when at > 0 => DateTime.fromMillisecondsSinceEpoch(at * 1000),
        _ => null,
      },
      floating: map['floating'] == true,
      canFloat: map['canFloat'] == true,
      canAssist: map['canAssist'] == true,
      assistant: map['assistant'] == true,
      sharePage: map['sharePage'] == true,
      phone: PhoneInfo.of(map['phone']),
      look: switch (map['look']) {
        {'id': final String id, 'dir': final String dir} => (id: id, dir: dir),
        _ => (id: '', dir: ''),
      },
      floatAt: switch (map['floatAt']) {
        final int at when at > 0 => DateTime.fromMillisecondsSinceEpoch(at),
        _ => null,
      },
      pc: PcInfo.of(map['about']),
      seen: {
        for (final MapEntry(:key, :value) in ((map['seen'] as Map<Object?, Object?>?) ?? const {}).entries)
          if (value is String) '$key': value,
      },
      version: map['version'] as String? ?? '',
      code: map['code'] as int? ?? 0,
      update: UpdateState.fromMap(map['update'] as Map<Object?, Object?>? ?? const {}),
    );
  }

  final LinkStatus status;

  /// 配對連結裡帶的名稱（預設角色名）。
  final String name;

  /// 這個安裝檔叫什麼：桌面圖示下面、手機設定的清單裡看到的字。
  final String label;
  final String address;
  final bool typing;
  final bool alwaysOn;

  /// 按「照這樣做」前先解鎖手機。
  final bool askUnlock;

  final bool notifications;
  final bool batteryExempt;
  final DateTime? lastContact;

  /// 「現在別吵我」到什麼時候。過了的不算，見 [quiet]。
  final DateTime? quietUntil;

  /// 現在還在「別吵我」裡：到幾點。
  DateTime? get quiet => switch (quietUntil) {
    final until? when until.isAfter(DateTime.now()) => until,
    _ => null,
  };

  /// TA浮在別的 App 上（權限也還在）。
  final bool floating;

  /// 手機讓不讓TA顯示在別的 App 上面。
  final bool canFloat;

  final PhoneInfo phone;

  /// 聊天頁和浮著的TA現在的外觀；[id] 空的是原本那隻，[dir] 是圖放的地方。
  final ({String id, String dir}) look;

  /// 這支手機能把TA設成助理。
  final bool canAssist;

  /// TA是手機現在的助理。
  final bool assistant;

  /// 叫TA出來時帶上那一頁的文字。
  final bool sharePage;

  /// 「今天先藏起來」到什麼時候。過了的不算，見 [hidden]。
  final DateTime? floatAt;

  /// 他今天把TA藏起來了，還沒到再出來的時候。
  bool get hidden => floating && (floatAt?.isAfter(DateTime.now()) ?? false);
  final PcInfo pc;

  /// 系統通知、TA的日常：看到哪一則了（房間 → key）。
  final Map<String, String> seen;

  /// 手機上裝的這一版。
  final String version;
  final int code;
  final UpdateState update;

  /// 電腦上有比手機新的安裝檔。沒有就是 null。
  AppUpdate? get newer => switch (pc.app) {
    final app? when code > 0 && app.code > code => app,
    _ => null,
  };

  /// 電腦有沒有這個功能。舊電腦什麼都沒有，聊天照常。
  bool can(String cap) => pc.caps.contains(cap);

  bool get paired => status != LinkStatus.unpaired;
}

/// 更新做到哪裡。名稱和 XlUpdater.Phase 一樣。
enum UpdatePhase { idle, loading, checking, permission, installing, ready, failed }

@immutable
class UpdateState {
  const UpdateState({this.phase = UpdatePhase.idle, this.got = 0, this.say = ''});

  factory UpdateState.fromMap(Map<Object?, Object?> map) => UpdateState(
    phase: UpdatePhase.values.asNameMap()[map['phase']] ?? UpdatePhase.idle,
    got: map['got'] as int? ?? 0,
    say: map['say'] as String? ?? '',
  );

  final UpdatePhase phase;
  final int got;
  final String say;

  bool get busy => switch (phase) {
    UpdatePhase.loading || UpdatePhase.checking || UpdatePhase.installing => true,
    _ => false,
  };
}

/// 原生端推過來的事。
sealed class LinkEvent {}

class MessagesChanged extends LinkEvent {}

class LinkChanged extends LinkEvent {
  LinkChanged(this.info);
  final LinkInfo info;
}

/// 開著的那張卡有變化。
class ViewChanged extends LinkEvent {
  ViewChanged(this.update);
  final ViewUpdate update;
}

/// 點了通知：到這一則。
class OpenMessage extends LinkEvent {
  OpenMessage(this.key);
  final String key;
}

/// 從相機 App 或瀏覽器打開的 `buddy://pair` 連結。
class OpenPairLink extends LinkEvent {
  OpenPairLink(this.link);
  final String link;
}

/// 一個檔案又拿到（或送出）一塊。
class FileMoved extends LinkEvent {
  FileMoved(this.sha256, this.got, this.size);
  final String sha256;
  final int got;
  final int size;
}

/// [key] 那一則的檔案送了多少。
class Sending extends LinkEvent {
  Sending(this.key, this.sent, this.size);
  final String key;
  final int sent;
  final int size;
}

/// 從別的 App 分享過來的東西：先放在輸入框，他按送出才走。
class Shared extends LinkEvent {
  Shared(this.text, this.files);
  final String text;
  final List<Picked> files;
}

/// 選到、分享進來、貼進來的一個檔案：暫存檔的路徑或 `content:` 網址。
typedef Picked = ({String source, String name, String? mime});

/// 手機上的檔案要做的事：用別的 App 打開、分享給別的 App、存到相簿或 Download。
enum FileDeed { open, share, save }

/// 畫面要用到的原生功能。測試換成假的。
abstract class LinkBackend {
  Stream<LinkEvent> get events;
  Future<LinkInfo> info();

  /// 最新的 [limit] 則，舊到新排。
  Future<List<ChatMessage>> messages(int limit, {String room = 'chat'});

  /// [quote] 是引用的那一則的 key。[files] 要先經過 [attach]。
  Future<void> send(String text, {String? quote, List<ChatFile> files = const []});

  /// 把選到的一個檔案收進手機裡的檔案區：照片重新存過（拿掉位置資訊）、太大的縮小。收不了就只有 `say`。
  /// [source] 是暫存檔的路徑或 `content:` 網址。
  Future<({ChatFile? file, String path, String say})> attach(String source, String name, {String? mime});

  /// 還在傳檔案的那則不送了。
  Future<void> cancel(String key);
  Future<void> retry(String key);
  Future<void> discard(String key);

  /// 還沒送出去的那則：超過 [at] 就別做。null 是拿掉期限。
  Future<void> expire(String key, DateTime? at);

  /// 按 [key]（一則訊息或 `view:` 卡）上的一顆按鈕。[id] 是上次沒結果的那次的，沒有就用新的。
  Future<ActReply> act(String key, CardAction action, {required String id, String? value});

  /// 按上或收回一個表情。成功回 null，失敗回給人看的一句。
  Future<String?> react(String key, String emoji, {required bool on});

  /// 打開一張卡。
  Future<ViewCard> view(String name);

  /// 問電腦一件事（歷史、搜尋、設定頁……），回電腦給的整包。連不上時 `why` 是 `network`。
  Future<Map<String, Object?>> call(String path, Map<String, Object?> body);

  /// 他對TA做了 [what]（`his_acts.py` 的 `ACTS`）。畫面上的走 `HisActs`，連著做的會合成一筆再到這裡。
  Future<void> did(String what, {String name = '', int n = 1, required DateTime at});

  /// 整個檔案拿到手機上，雜湊對過才給路徑。斷線會接著拿。
  Future<FileReply> file(ChatFile file);

  /// 拿手機上的檔案去做 [deed]。做到了是 `ok`；[say] 是要給人看的一句，沒有就是 null。
  Future<({bool ok, String? say})> handle(FileDeed deed, ChatFile file, String path);

  /// 叫出系統的「分享」。
  Future<void> share(String text);

  /// 這段語音每 40 毫秒多大聲（0 到 1），給TA對嘴；算不出來是 null。
  Future<List<double>?> levels(String path);

  /// 成功回 null，失敗回原因代碼。
  Future<String?> approve(ChatMessage message);
  Future<String?> pair(String link);

  /// 掃到或貼上的不是配對連結：只記一次，不帶內容。
  Future<void> notPairLink();
  Future<void> unpair({required bool clear});
  Future<String?> setAlwaysOn(bool on);

  /// 打開系統選助理的那一頁。
  Future<void> openAssistantSettings();
  Future<void> setSharePage(bool on);

  /// 「先不要給TA看手機」。
  Future<void> pausePhone(bool on);

  /// 去開 [what] 的權限：系統的詢問，或手機設定的那一頁。
  Future<void> allowPhone(PhoneSight what);
  Future<List<PhoneApp>> phoneApps();
  Future<void> skipApp(String pkg, {required bool skip});

  /// 已經拿到手機的外觀。
  Future<List<PetLook>> looks();

  /// 把電腦給的那一包放進來。有問題就不放，回 false。
  Future<bool> putLook(String path, {required String id, required String name, required String author, required String sha});
  Future<void> wearLook(String id);
  Future<void> dropLook(String id);

  /// 叫TA浮在別的 App 上，或收起來。還沒有權限時會打開系統那一頁，他給了、回來就開；這時回 true。
  Future<bool> setFloating(bool on);

  /// 叫出手機的解鎖畫面。過了（或手機沒設鎖）回 null，自己取消回空字，其他回給人看的一句。
  Future<String?> unlock(String reason);
  Future<void> setAskUnlock(bool on);
  Future<void> requestNotifications();
  Future<void> openNotificationSettings();
  Future<void> requestBatteryExemption();
  Future<void> setChatVisible(bool visible);

  /// 現在別吵我，到 [until]；null 是可以吵了。手機靜音，也告訴TA。
  Future<void> setQuiet(DateTime? until);

  /// 系統通知或TA的日常看到 [key] 這一則了。
  Future<void> seen(String room, String key);
  Future<void> retryNow();

  /// 下載（接著上次的）、檢查、叫出系統安裝。進度從 [LinkInfo.update] 看。
  Future<void> update();
  Future<void> cancelUpdate();
}

class ChannelBackend implements LinkBackend {
  static const _method = MethodChannel('app.buddy.phone/link');
  static const _files = MethodChannel('app.buddy.phone/files');
  static const _events = EventChannel('app.buddy.phone/link/events');

  @override
  late final Stream<LinkEvent> events = _events.receiveBroadcastStream().expand((raw) {
    final map = raw as Map<Object?, Object?>;
    return switch (map['type']) {
      'messages' => [MessagesChanged()],
      'state' => [LinkChanged(LinkInfo.fromMap(map))],
      'view' => [ViewChanged(ViewUpdate.of(map['value']))],
      'open' => [OpenMessage(map['key']! as String)],
      'pair' => [OpenPairLink(map['link']! as String)],
      'sending' => [Sending(map['key']! as String, map['sent']! as int, map['size']! as int)],
      'shared' => [
        Shared(map['text'] as String? ?? '', [
          for (final file in map['files'] as List? ?? const [])
            if (file case {'source': final String source, 'name': final String name})
              (source: source, name: name, mime: file['mime'] as String?),
        ]),
      ],
      'file' => [FileMoved(map['sha256']! as String, map['got']! as int, map['size']! as int)],
      _ => const <LinkEvent>[],
    };
  });

  @override
  Future<LinkInfo> info() async =>
      LinkInfo.fromMap(await _method.invokeMapMethod<Object?, Object?>('state') ?? const {});

  @override
  Future<List<ChatMessage>> messages(int limit, {String room = 'chat'}) async {
    final rows = await _method.invokeListMethod<Map<Object?, Object?>>('messages', {'limit': limit, 'room': room});
    return [for (final row in rows ?? const <Map<Object?, Object?>>[]) ChatMessage.fromMap(row)];
  }

  @override
  Future<void> send(String text, {String? quote, List<ChatFile> files = const []}) =>
      _method.invokeMethod('send', {'text': text, 'quote': quote, 'files': jsonEncode(files)});

  @override
  Future<({ChatFile? file, String path, String say})> attach(String source, String name, {String? mime}) async {
    final reply = jsonMap(await _method.invokeMethod<String>('attach', {'path': source, 'name': name, 'mime': mime}));
    return switch (reply) {
      {'ok': true, 'path': final String path} => (file: ChatFile.of(reply['file']), path: path, say: ''),
      {'say': final String say} => (file: null, path: '', say: say),
      _ => (file: null, path: '', say: '這個檔案收不進來'),
    };
  }

  @override
  Future<void> cancel(String key) => _method.invokeMethod('cancel', {'key': key});

  @override
  Future<void> retry(String key) => _method.invokeMethod('retry', {'key': key});

  @override
  Future<void> discard(String key) => _method.invokeMethod('discard', {'key': key});

  @override
  Future<void> expire(String key, DateTime? at) =>
      _method.invokeMethod('expire', {'key': key, 'at': at == null ? null : at.millisecondsSinceEpoch ~/ 1000});

  @override
  Future<ActReply> act(String key, CardAction action, {required String id, String? value}) async {
    final reply = await _method.invokeMapMethod<Object?, Object?>('act', {
      'key': key,
      'token': action.token,
      'id': id,
      'value': value,
      'once': action.once,
      'unlocked': action.unlock,
    });
    return ActReply(
      id: reply?['id'] as String? ?? id,
      state: ActState.values.asNameMap()[reply?['state']] ?? ActState.failed,
      say: reply?['say'] as String?,
    );
  }

  @override
  Future<String?> react(String key, String emoji, {required bool on}) =>
      _method.invokeMethod<String>('react', {'key': key, 'emoji': emoji, 'on': on});

  @override
  Future<ViewCard> view(String name) async => ViewCard.of(await _method.invokeMethod<String>('view', {'name': name}));

  @override
  Future<Map<String, Object?>> call(String path, Map<String, Object?> body) async =>
      jsonMap(await _method.invokeMethod<String>('call', {'path': path, 'body': jsonEncode(body)}));

  @override
  Future<void> did(String what, {String name = '', int n = 1, required DateTime at}) =>
      _method.invokeMethod('did', {'what': what, 'name': name, 'n': n, 'at': at.millisecondsSinceEpoch ~/ 1000});

  @override
  Future<FileReply> file(ChatFile file) async {
    final reply = jsonMap(
      await _method.invokeMethod<String>('file', {'id': file.id, 'sha256': file.sha256, 'size': file.size}),
    );
    String text(String name) => reply[name] is String ? reply[name]! as String : '';
    return FileReply(path: reply['path'] as String?, why: text('why'), say: text('say'));
  }

  @override
  Future<({bool ok, String? say})> handle(FileDeed deed, ChatFile file, String path) async {
    try {
      final at = await _files.invokeMethod<String>(deed.name, {'path': path, 'name': file.name, 'mime': file.mime});
      return (ok: true, say: at == null ? null : '存到 $at 了');
    } on PlatformException catch (error) {
      return (
        ok: false,
        say: switch (error.code) {
          'no_app' => '這支手機沒有能打開它的 App',
          'missing' => '檔案不在手機上了，再點一次重新拿',
          'permission' => '手機沒讓 App 存檔，到系統設定允許後再試',
          _ => deed == FileDeed.save ? '沒存成，清一點空間再試' : '沒打開，再試一次',
        },
      );
    }
  }

  @override
  Future<List<double>?> levels(String path) => _files.invokeMethod<List<double>>('levels', {'path': path});

  @override
  Future<void> share(String text) => _method.invokeMethod('share', {'text': text});

  @override
  Future<String?> approve(ChatMessage message) => _method.invokeMethod<String>('approve', {'key': message.key});

  @override
  Future<String?> pair(String link) => _method.invokeMethod<String>('pair', {'link': link});

  @override
  Future<void> notPairLink() => _method.invokeMethod('notPairLink');

  @override
  Future<void> unpair({required bool clear}) => _method.invokeMethod('unpair', {'clear': clear});

  @override
  Future<String?> setAlwaysOn(bool on) => _method.invokeMethod<String>('setAlwaysOn', {'on': on});

  @override
  Future<void> openAssistantSettings() => _method.invokeMethod('assistantSettings');

  @override
  Future<void> setSharePage(bool on) => _method.invokeMethod('setSharePage', {'on': on});

  @override
  Future<void> pausePhone(bool on) => _method.invokeMethod('pausePhone', {'on': on});

  @override
  Future<void> allowPhone(PhoneSight what) => _method.invokeMethod('allowPhone', {'what': what.name});

  @override
  Future<List<PhoneApp>> phoneApps() async => [
    for (final app in await _method.invokeListMethod<Map<Object?, Object?>>('phoneApps') ?? const <Map<Object?, Object?>>[])
      (pkg: app['pkg']! as String, name: app['name']! as String, skip: app['skip'] == true),
  ];

  @override
  Future<void> skipApp(String pkg, {required bool skip}) => _method.invokeMethod('skipApp', {'pkg': pkg, 'skip': skip});

  @override
  Future<List<PetLook>> looks() async => [
    for (final look in await _method.invokeListMethod<Map<Object?, Object?>>('looks') ?? const <Map<Object?, Object?>>[])
      if (look case {'id': final String id, 'name': final String name, 'sha': final String sha, 'dir': final String dir})
        (id: id, name: name, author: look['author'] as String? ?? '', sha: sha, dir: dir),
  ];

  @override
  Future<bool> putLook(String path, {required String id, required String name, required String author, required String sha}) async =>
      await _method.invokeMethod<bool>('putLook', {'path': path, 'id': id, 'name': name, 'author': author, 'sha': sha}) ?? false;

  @override
  Future<void> wearLook(String id) => _method.invokeMethod('wearLook', {'id': id});

  @override
  Future<void> dropLook(String id) => _method.invokeMethod('dropLook', {'id': id});

  @override
  Future<bool> setFloating(bool on) async => await _method.invokeMethod<bool>('setFloat', {'on': on}) ?? false;

  @override
  Future<String?> unlock(String reason) => openUnlock(reason);

  @override
  Future<void> setAskUnlock(bool on) => _method.invokeMethod('setAskUnlock', {'on': on});

  @override
  Future<void> requestNotifications() => _method.invokeMethod('requestNotifications');

  @override
  Future<void> openNotificationSettings() => _method.invokeMethod('openNotificationSettings');

  @override
  Future<void> requestBatteryExemption() => _method.invokeMethod('requestBattery');

  @override
  Future<void> setChatVisible(bool visible) => _method.invokeMethod('setVisible', {'visible': visible});

  @override
  Future<void> setQuiet(DateTime? until) =>
      _method.invokeMethod('quiet', {'until': until == null ? 0 : until.millisecondsSinceEpoch ~/ 1000});

  @override
  Future<void> seen(String room, String key) => _method.invokeMethod('seen', {'room': room, 'key': key});

  @override
  Future<void> retryNow() => _method.invokeMethod('retryNow');

  @override
  Future<void> update() => _method.invokeMethod('update');

  @override
  Future<void> cancelUpdate() => _method.invokeMethod('updateCancel');

  /// 通知上的名字和圖跟著畫面用的角色。
  Future<void> setCharacter(String id) => _method.invokeMethod('setCharacter', {'id': id});
}

/// 畫面共用的狀態：訊息、連線、要跳去的那一則。
class LinkModel extends ChangeNotifier {
  LinkModel(this.backend) {
    _sub = backend.events.listen(_on);
    unawaited(_load());
  }

  static const _page = 60;

  final LinkBackend backend;
  late final files = FileStore(backend.file);
  late final StreamSubscription<LinkEvent> _sub;

  LinkInfo info = const LinkInfo();
  List<ChatMessage> messages = const [];
  bool ready = false;

  /// 系統通知、TA的日常各自最新的一則。
  Map<String, String> _latest = const {};

  /// 那一串有還沒看過的。
  bool unseen(String room) => _latest[room] != null && _latest[room] != info.seen[room];

  /// 點通知要跳去的訊息；畫面跳完後清掉。
  final openKey = ValueNotifier<String?>(null);
  final pairLink = ValueNotifier<String?>(null);

  /// 分享進來、還沒放進輸入框的。
  final shared = ValueNotifier<Shared?>(null);

  /// 正在傳檔案的那一則和進度；一次只傳一則。
  final sending = ValueNotifier<Sending?>(null);

  int _limit = _page;
  bool _more = true;
  bool _loading = false;
  bool _again = false;
  bool _disposed = false;

  Future<void> _load() async {
    info = await backend.info();
    await reload();
    ready = true;
    _notify();
    _fill();
  }

  void _on(LinkEvent event) {
    switch (event) {
      case MessagesChanged():
        unawaited(reload());
      case LinkChanged(info: final next):
        final back = next.status == LinkStatus.connected && info.status != LinkStatus.connected;
        info = next;
        if (back) files.again();
        if (!next.paired && _past.isNotEmpty) _merge();
        _notify();
        _fill();
      case ViewChanged():
        // 開著那張卡的畫面自己聽。
        break;
      case OpenMessage(:final key):
        openKey.value = key;
        _notify();
      case OpenPairLink(:final link):
        pairLink.value = link;
      case FileMoved(:final sha256, :final got, :final size):
        files.moved(sha256, got, size);
      case Shared(:final text, :final files):
        final before = shared.value;
        shared.value = Shared([?before?.text, text].where((part) => part.isNotEmpty).join('\n'), [...?before?.files, ...files]);
      case Sending():
        sending.value = event;
    }
  }

  Future<void> reload() async {
    if (_loading) {
      _again = true;
      return;
    }
    _loading = true;
    try {
      do {
        _again = false;
        final rows = await backend.messages(_limit);
        final latest = <String, String>{};
        for (final room in const ['system', 'daily']) {
          final last = await backend.messages(1, room: room);
          if (last.isNotEmpty) latest[room] = last.last.key;
        }
        _latest = latest;
        _more = rows.length >= _limit;
        for (final row in rows) {
          files.have(row.have);
        }
        _kept = rows;
        _merge();
        _notify();
      } while (_again && !_disposed);
    } finally {
      _loading = false;
    }
    _fill();
  }

  /// 手機存的，和它前面從電腦翻出來的。
  List<ChatMessage> _kept = const [];
  List<ChatMessage> _past = const [];
  late PastPager _pager = PastPager(backend);
  bool _pastStarted = false;
  bool _pastBusy = false;

  /// 上次沒拿到：隔一下再試，不跟著捲動一直問。
  DateTime? _pastWait;

  void _merge() {
    if (!info.paired && _past.isNotEmpty) {
      _past = const [];
      _pager = PastPager(backend);
      _pastStarted = false;
    }
    _past = withoutKept(_past, _kept);
    messages = _past.isEmpty ? _kept : [..._past, ..._kept];
  }

  /// 手機上沒幾則（剛配對），不用等他捲就先拿一頁。
  void _fill() {
    if (ready && !_more && messages.length < _few && !_pastStarted) unawaited(_loadPast());
  }

  static const _few = 20;

  Future<void> _loadPast() async {
    if (_pastBusy || _disposed || !info.can('history') || info.status != LinkStatus.connected) return;
    if (_pastStarted && !_pager.more) return;
    if (_pastWait case final wait? when DateTime.now().isBefore(wait)) return;
    _pastBusy = true;
    final pager = _pager;
    try {
      // 剛開始幾頁可能整頁都是手機已經有的，再往前翻；一次最多翻這麼多。
      for (var turn = 0; turn < 10; turn++) {
        final page = _pastStarted ? await pager.older() : await _firstPast(pager);
        if (_disposed || pager != _pager) return;
        if (page == null) {
          _pastWait = DateTime.now().add(const Duration(seconds: 10));
          return;
        }
        _pastStarted = true;
        final top = _kept.isEmpty ? null : _kept.first.at;
        final before = [
          for (final message in page)
            if (top == null || !message.at.isAfter(top)) message,
        ];
        final count = _past.length;
        _past = withoutKept([...before, ..._past], _kept);
        if (_past.length > count) {
          _merge();
          _notify();
          return;
        }
        if (!pager.more) return;
      }
    } finally {
      _pastBusy = false;
    }
  }

  /// 從手機最舊的那則往前；電腦不認得那一則，就從最新的開始找。
  Future<List<ChatMessage>?> _firstPast(PastPager pager) async {
    final oldest = _kept.where((message) => message.send == SendState.stored).firstOrNull;
    if (oldest == null) return pager.start();
    final page = await pager.start(oldest.key);
    return page ?? (pager.failed?['why'] == 'not_found' ? await pager.start() : null);
  }

  /// 往上捲到頂端附近：先多讀一頁手機裡存的，讀完了再跟電腦拿更早的。
  void loadOlder() {
    if (_loading) return;
    if (!_more) return unawaited(_loadPast());
    _limit += _page;
    unawaited(reload());
  }

  /// 要跳去的那一則不在已讀出的範圍時，整批讀出來再找。
  Future<bool> ensureLoaded(String key) async {
    while (!messages.any((m) => m.key == key) && _more && !_disposed) {
      _limit *= 4;
      await reload();
    }
    return messages.any((m) => m.key == key);
  }

  void _notify() {
    if (!_disposed) notifyListeners();
  }

  @override
  void dispose() {
    _disposed = true;
    unawaited(_sub.cancel());
    openKey.dispose();
    pairLink.dispose();
    sending.dispose();
    shared.dispose();
    files.dispose();
    super.dispose();
  }
}
