import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/character/character.dart';
import 'package:buddy_app/chat/chat_page.dart';
import 'package:buddy_app/chat/voice_player.dart';
import 'package:buddy_app/common/seen.dart';
import 'package:buddy_app/link/acts.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/main.dart';
import 'package:buddy_app/pet/chat_pet.dart';
import 'package:buddy_app/pet/pet_sprite.dart';
import 'package:buddy_app/room/appearance.dart';
import 'package:buddy_app/room/log.dart';
import 'package:buddy_app/room/moves.dart';
import 'package:buddy_app/room/room.dart';
import 'package:buddy_app/room/room_prefs.dart';
import 'package:buddy_app/room/speech.dart';
import 'package:buddy_app/room/stage.dart';
import 'package:buddy_app/room/stay.dart';
import 'package:buddy_app/room/touch.dart';
import 'package:buddy_app/room/voice_mouth.dart';
import 'package:buddy_app/settings/settings_page.dart';
import 'package:buddy_app/theme/app_icons.dart';

import 'app_test.dart' show settle;
import 'fake_link.dart';
import 'fake_room.dart';

const caps = {'touch', 'feed', 'face', 'stay', 'act', 'steps', 'moves', 'openers', 'widget', 'typing'};

LinkInfo info({String state = 'home', String face = '', bool typing = false}) => LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  typing: typing,
  pc: PcInfo(
    caps: caps,
    her: HerNow(state: state, face: face),
  ),
);

/// 假的播放器：放到哪由測試說。
class FakeVoice extends VoicePlayer {
  String? _file;
  Duration _now = Duration.zero;
  void go(String? file, Duration at) {
    _file = file;
    _now = at;
    notifyListeners();
  }

  @override
  String? get playing => _file;
  @override
  Duration get at => _now;
}

/// 假舞台：記下收到的指令，事件由測試自己丟。
class Stage {
  final told = <(String, Map<String, Object?>)>[];
  late CompanionStageEvents events;

  Widget build(CompanionStageController controller, CompanionStageEvents events) {
    controller.sink = (type, args) => told.add((type, args));
    this.events = events;
    return const ColoredBox(color: Color(0xFF123456), child: SizedBox.expand());
  }

  Iterable<Map<String, Object?>> of(String type) => told.where((one) => one.$1 == type).map((one) => one.$2);
}

const model = (expressions: ['生氣', '愛心'], motions: ['轉圈'], actions: ['hop', 'nod', 'nodSmall']);

typedef Home = ({FakeLink link, FakeRoom device, Stage stage, RoomPrefs room});

Future<Home> home(
  WidgetTester t, {
  LinkInfo? state,
  List<ChatMessage>? messages,
  Map<String, Object?> loaded = const {},
  Map<String, Map<String, Object?> Function(Map<String, Object?>)> answers = const {},
  double textScale = 1,
  Size size = const Size(1080, 2340),
}) async {
  t.view.physicalSize = size;
  t.view.devicePixelRatio = 3;
  t.view.padding = const FakeViewPadding(top: 90, bottom: 60);
  t.view.viewPadding = const FakeViewPadding(top: 90, bottom: 60);
  t.platformDispatcher.textScaleFactorTestValue = textScale;
  addTearDown(t.view.reset);
  addTearDown(t.platformDispatcher.clearAllTestValues);
  final link = FakeLink(state: state ?? info(), messages: messages)..answers.addAll(answers);
  final device = FakeRoom();
  final stage = Stage();
  final room = RoomPrefs(device, loaded, stage.build);
  addTearDown(room.dispose);
  await t.pumpWidget(
    BuddyApp(
      model: LinkModel(link),
      character: const Character(id: 'test', name: '夥伴'),
      room: room,
    ),
  );
  await settle(t);
  return (link: link, device: device, stage: stage, room: room);
}

/// 拆掉畫面，讓計時器都收乾淨。
Future<void> close(WidgetTester t) async {
  await t.pumpWidget(const SizedBox());
  await t.pump(const Duration(minutes: 2));
}

ChatMessage mine(String text) =>
    ChatMessage(key: 'self:$text', mine: true, kind: 'self', text: text, at: DateTime.now());

void main() {
  test('舞台的部位換成電腦認得的；不認得的不送', () {
    expect(roomTouched('head', 'pat'), (part: 'head', kind: 'pat'));
    expect(roomTouched('legs', 'tap'), (part: 'leg', kind: 'tap'));
    expect(roomTouched('body', 'hug'), (part: 'hug', kind: 'hug'));
    expect(roomTouched('', 'shake'), (part: 'body', kind: 'shake'));
    expect(roomTouched('雲', 'tap'), isNull);
  });

  testWidgets('連戳合成一筆；電腦回的話太晚就不說', (t) async {
    final link = FakeLink();
    final said = <String>[];
    var now = DateTime(2026, 12, 25, 12);
    final touch = RoomTouch(link: link, onSay: said.add, now: () => now);
    for (var i = 0; i < 5; i++) {
      touch.add((part: 'head', kind: 'pat'));
    }
    link.answers['touch'] = (_) => {'ok': true, 'say': '唔。'};
    await t.pump(RoomTouch.settle);
    final first = link.asked.single.$2;
    expect((first['part'], first['kind'], first['n']), ('head', 'pat', 5));
    expect(said, ['唔。']);
    touch.add((part: 'tail', kind: 'tap'));
    now = now.add(const Duration(seconds: 11));
    await t.pump(RoomTouch.settle);
    expect(link.asked.last.$2['part'], 'tail');
    expect(said, ['唔。'], reason: '超過 10 秒');
    touch.add((part: 'face', kind: 'feed'), what: '點心');
    await t.pump();
    expect((link.asked.last.$2['kind'], link.asked.last.$2['what']), ('feed', '點心'));
    touch.close();
  });

  testWidgets('待著：滿 15 分鐘說一次；切走一下下算同一次，關螢幕重新算', (t) async {
    final link = FakeLink();
    var now = DateTime(2026, 12, 25, 12);
    final stay = RoomStay(link: link, now: () => now)
      ..wanted = true
      ..enter();
    addTearDown(stay.close);
    now = now.add(const Duration(minutes: 14));
    stay.check();
    expect(link.asked, isEmpty);
    stay.leave(screenOff: false);
    now = now.add(const Duration(minutes: 1));
    stay
      ..enter()
      ..check()
      ..check();
    expect(link.asked, hasLength(1));
    final item = (link.asked.single.$2['items']! as List).single as Map;
    expect((item['kind'], (item['until'] as int) - (item['at'] as int)), ('app_stay', 15 * 60));
    stay.leave(screenOff: true);
    now = now.add(const Duration(seconds: 20));
    stay.enter();
    now = now.add(const Duration(minutes: 14));
    stay.check();
    expect(link.asked, hasLength(1));
    stay.close();
  });

  testWidgets('TA旁邊的話：舊的不說、新的說、改了字重說、動作只做一次', (t) async {
    final said = <String>[], acts = <String>[];
    final speech = RoomSpeech(onSaid: said.add, onAct: (message) => acts.add(message.extra.act));
    addTearDown(speech.dispose);
    ChatMessage reply(String text, {String? act}) => her(
      2,
      text,
      extra: {
        if (act != null) 'act': {'id': act},
      },
    );
    speech.take([her(1, '早上說的', at: DateTime.now().subtract(const Duration(hours: 3)))], typing: false);
    expect(speech.text, isNull);
    expect(said, isEmpty);
    speech.take([mine('嗨')], typing: true);
    expect((speech.mine, speech.thinking, speech.busy), ('嗨', true, true));
    speech.aside('不插嘴');
    expect(speech.text, isNull);
    speech.take([mine('嗨'), reply('嗨**嗨**', act: 'm:轉圈')], typing: false);
    expect((speech.text, speech.mine), ('嗨嗨', null));
    speech.take([mine('嗨'), reply('嗨嗨嗨', act: 'm:轉圈')], typing: false);
    speech.take([mine('嗨'), reply('嗨嗨嗨', act: 'm:轉圈')], typing: false);
    expect(speech.text, '嗨嗨嗨');
    expect(said, ['嗨嗨', '嗨嗨嗨']);
    expect(acts, ['m:轉圈']);
    await t.pump(const Duration(seconds: 10));
    expect(speech.text, isNull);
    speech.aside('癢');
    expect(speech.text, '癢');
    await t.pump(const Duration(seconds: 10));
  });

  test('TA旁邊放不下的（檔案、地圖）提示點開看；只有字和👍👎的不提示', () {
    final speech = RoomSpeech(onSaid: (_) {}, onAct: (_) {});
    addTearDown(speech.dispose);
    String? look(Map<String, Object?> extra) {
      speech.take([mine('嗨'), her(2, '給你', extra: extra)], typing: false);
      return speech.look;
    }

    final file = {'id': 'f1', 'kind': 'image', 'name': 'a.png', 'sha256': 'a' * 64};
    expect(look({'files': [file]}), isNotNull);
    expect(look({'map': {'q': '台北車站'}}), isNotNull);
    expect(look({}), isNull);
    expect(look({'actions': [{'type': 'feedback', 'id': 'up', 'label': '👍'}]}), isNull);
  });

  testWidgets('房間裡照樣可以加圖片和檔案', (t) async {
    await home(
      t,
      state: LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: PcInfo(caps: {...caps, 'upload'})),
    );
    await t.tap(find.bySemanticsLabel('加圖片或檔案'));
    await settle(t);
    expect(find.text('檔案'), findsOneWidget);
    await close(t);
  });

  test('報給電腦的清單：檔名換成看得懂的名字，做了也看不出來的不報', () {
    final list = roomMovesList((expressions: ['01 口型切换', '04 脸红', '自訂'], motions: [], actions: ['nodSmall', 'wave']))['list'];
    expect(list, [
      {'id': 'a:wave', 'name': '揮手', 'kind': 'move'},
      {'id': 'e:04 脸红', 'name': '臉紅', 'kind': 'face'},
      {'id': 'e:自訂', 'name': '自訂', 'kind': 'face'},
    ]);
  });

  test('動作代號：表情、動作、不認得的', () {
    final told = <(String, Object?)>[];
    final stage = CompanionStageController(sink: (type, args) => told.add((type, args['name'])));
    expect(roomPlay(stage, 'e:生氣'), isTrue);
    expect(roomPlay(stage, 'm:轉圈'), isTrue);
    expect(roomPlay(stage, 'a:nod'), isTrue);
    expect(roomPlay(stage, 'x:別的'), isFalse);
    expect(roomPlay(stage, 'm:'), isFalse);
    expect(told, [('emotion', '生氣'), ('action', '轉圈'), ('action', 'nod')]);
  });

  testWidgets('房間的樣子：選深色淺色，面板自己也跟著變', (t) async {
    await home(t);
    await t.tap(find.byTooltip('房間的樣子'));
    await settle(t);
    Brightness sheet() => Theme.of(t.element(find.text('明暗'))).brightness;
    for (final (name, want) in [('深色', Brightness.dark), ('淺色', Brightness.light), ('深色', Brightness.dark)]) {
      await t.ensureVisible(find.text(name));
      await t.tap(find.text(name));
      await settle(t);
      expect(sheet(), want, reason: name);
    }
    expect(t.takeException(), isNull);
    await close(t);
  });

  testWidgets('首頁是房間：TA在，可以直接打字；對話拉開有舊的，返回鍵回房間', (t) async {
    final at = await home(t, messages: [her(1, '早安')]);
    at.stage.events.onReady(model);
    await settle(t);
    expect(find.byType(RoomBody), findsOneWidget);
    expect(find.text('傳訊息'), findsOneWidget);
    expect(find.byType(RoomLog), findsNothing);
    await t.tap(find.text('對話'));
    await settle(t);
    expect(find.byType(RoomLog), findsOneWidget);
    expect(at.stage.of('place').last['mode'], 'top');
    expect(at.room.talk, RoomTalk.half);
    expect(find.text('早安'), findsWidgets);
    await t.binding.handlePopRoute();
    await settle(t);
    expect(find.byType(RoomLog), findsNothing);
    expect(at.stage.of('place').last['mode'], 'room');
    expect(at.room.talk, RoomTalk.away, reason: '返回鍵收起的，下次打開也是房間');
    expect(at.stage.of('floor').last['low'], greaterThan(0));
    expect(at.stage.of('floor').last['stand'], at.stage.of('floor').last['low'], reason: '沒有人在說話');
    await t.enterText(find.byType(TextField), '在幹嘛');
    await t.pump();
    await t.tap(find.bySemanticsLabel('送出'));
    await settle(t);
    expect(at.link.calls, contains('send:在幹嘛'));
    expect(t.takeException(), isNull);
    await close(t);
  });

  testWidgets('對話開到整頁：TA縮成球；點球回來', (t) async {
    final at = await home(t, messages: [for (var i = 0; i < 20; i++) her(i, '第 $i 句')]);
    at.stage.events.onReady(model);
    await t.tap(find.text('對話'));
    await settle(t);
    await t.fling(find.bySemanticsLabel('對話開到整頁'), const Offset(0, -200), 1500);
    await settle(t);
    expect(at.stage.of('place').last['mode'], 'portrait');
    expect(at.room.talk, RoomTalk.full);
    // 整頁時手指在對話上滑是在看對話，不是把整頁收起來。
    final list = t.state<ScrollableState>(find.byType(Scrollable).hitTestable().first).position;
    final bottom = list.pixels;
    await t.drag(find.textContaining('第 19 句'), const Offset(0, 260));
    await settle(t);
    expect(at.room.talk, RoomTalk.full);
    expect(list.pixels, lessThan(bottom - 100));
    await t.dragFrom(t.getCenter(find.byType(RoomLog)), const Offset(0, -260));
    await settle(t);
    expect(list.pixels, greaterThan(bottom - 100));
    await t.tap(find.byTooltip('收起對話'));
    await settle(t);
    expect(at.stage.of('place').last['mode'], 'room');
    expect(t.takeException(), isNull);
    await close(t);
  });

  testWidgets('點一下最後一則看時間，TA接著說的話還是看得到', (t) async {
    final at = await home(t, messages: [for (var i = 0; i < 40; i++) her(i, '第 $i 句')]);
    at.stage.events.onReady(model);
    await t.tap(find.text('對話'));
    await settle(t);
    await t.tap(find.textContaining('第 39 句'));
    await settle(t);
    for (var i = 40; i < 46; i++) {
      at.link.push(her(i, '第 $i 句'));
      await settle(t);
    }
    expect(find.textContaining('第 45 句').hitTestable(), findsOneWidget);
    await t.drag(find.textContaining('第 45 句'), const Offset(0, 60));
    await settle(t);
    for (var i = 46; i < 52; i++) {
      at.link.push(her(i, '第 $i 句'));
      await settle(t);
    }
    expect(find.byIcon(AppIcons.scrollToBottom).hitTestable(), findsOneWidget, reason: '沒在跟就要有箭頭');
    await close(t);
  });

  for (final stored in [false, true]) {
    testWidgets('往回看時送一句：對話回到最下面${stored ? '（電腦馬上就收下）' : ''}', (t) async {
      final at = await home(t, messages: [for (var i = 0; i < 40; i++) her(i, '第 $i 句')]);
      at.stage.events.onReady(model);
      at.link.storedAtOnce = stored;
      await t.tap(find.text('對話'));
      await settle(t);
      await t.drag(find.textContaining('第 39 句'), const Offset(0, 200));
      await settle(t);
      await t.drag(find.byType(RoomLog), const Offset(0, 150));
      await settle(t);
      expect(find.textContaining('第 39 句').hitTestable(), findsNothing);
      await t.enterText(find.byType(TextField), '在幹嘛');
      await t.pump();
      await t.tap(find.bySemanticsLabel('送出'));
      await settle(t);
      expect(find.text('在幹嘛').hitTestable(), findsOneWidget);
      await close(t);
    });
  }

  testWidgets('摸TA：電腦回的話出現在TA旁邊；餵點心', (t) async {
    final at = await home(
      t,
      answers: {
        'touch': (body) => {'ok': true, 'say': body['kind'] == 'feed' ? '好吃。' : '摸頭幹嘛。'},
      },
    );
    at.stage.events
      ..onReady(model)
      ..onTouch('head', 'pat')
      ..onTouch('head', 'pat');
    await t.pump(const Duration(seconds: 1));
    await settle(t);
    expect(at.link.asked.where((one) => one.$1 == 'touch').single.$2['n'], 2);
    expect(find.text('摸頭幹嘛。'), findsOneWidget);
    expect(at.stage.of('say'), isNotEmpty);
    at.stage.events.onObject('snack');
    await settle(t);
    expect(find.text('好吃。'), findsOneWidget);
    expect(at.stage.of('activity').last['name'], 'snack');
    await close(t);
  });

  testWidgets('陪TA玩、拖TA、縮成玻璃球、換房間、從小工具進來，都送', (t) async {
    final at = await home(
      t,
      state: LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: PcInfo(caps: {...caps, 'play', 'acts'})),
      loaded: {'room': true},
      messages: [for (var i = 0; i < 20; i++) her(i, '第 $i 句')],
    );
    List<Object?> kinds() => [for (final (path, body) in at.link.asked) if (path == 'touch') (body['kind'], body['part'], body['n'])];
    at.stage.events.onReady(model);
    for (final id in ['play', 'play', 'rest']) {
      at.stage.events.onObject(id);
    }
    await settle(t);
    at.room
      ..view = (zoom: 1.3, x: 0, y: 0)
      ..view = (zoom: 1.4, x: 0, y: 0);
    await settle(t);
    await t.tap(find.text('對話'));
    await settle(t);
    await t.fling(find.bySemanticsLabel('對話開到整頁'), const Offset(0, -200), 1500);
    await settle(t);
    expect(kinds(), [('play', 'body', 2), ('rest', 'body', 1), ('drag', 'body', 2), ('orb', 'body', 1)]);
    at.room
      ..appearance = at.room.appearance.copyWith(backdrop: CompanionBackdropKind.water)
      ..appearance = at.room.appearance.copyWith(backdrop: CompanionBackdropKind.theme, accent: CompanionAccentChoice.dusk);
    await t.pump(HisActs.settle);
    at.device.tell('room', null);
    await t.pump(HisActs.settle);
    expect(at.link.did_, ['widget', 'room:暮紫漸層', 'widget'], reason: '試了兩種只說最後的');
    await close(t);
  });

  testWidgets('電腦沒報 play：玩泡泡球照玩，不送（舊電腦會當成點一下）', (t) async {
    final at = await home(t);
    at.stage.events.onReady(model);
    at.stage.events.onObject('play');
    await settle(t);
    expect(at.stage.of('activity').last['name'], 'play');
    expect(at.link.asked.where((one) => one.$1 == 'touch'), isEmpty);
    await close(t);
  });

  testWidgets('TA的心情換表情；睡著是睡著的樣子', (t) async {
    final at = await home(t, state: info(face: 'happy'));
    at.stage.events.onReady(model);
    await settle(t);
    expect(at.stage.of('feel').last['name'], 'happy');
    at.link.put(info(face: 'sad'));
    await settle(t);
    expect(at.stage.of('feel').last['name'], 'sad');
    at.link.put(info(state: 'asleep'));
    await settle(t);
    expect(at.stage.of('mood').last['mood'], 'sleeping');
    at.link.put(info(typing: true));
    await settle(t);
    expect(at.stage.of('mood').last['mood'], 'thinking');
    await close(t);
  });

  testWidgets('睡著被弄醒：TA回一句以後還醒著，過一下才睡回去', (t) async {
    final at = await home(
      t,
      state: info(state: 'asleep'),
      answers: {'touch': (_) => {'ok': true, 'say': '唔，怎麼了'}},
    );
    at.stage.events.onReady(model);
    await settle(t);
    expect(at.stage.of('mood').last['mood'], 'sleeping');
    at.stage.events.onTouch('head', 'tap');
    at.stage.events.onMood('idle');
    await settle(t);
    await t.pump(const Duration(seconds: 5));
    expect(find.text('唔，怎麼了'), findsWidgets);
    expect(at.stage.of('mood').last['mood'], isNot('sleeping'));
    await t.pump(const Duration(seconds: 21));
    expect(at.stage.of('mood').last['mood'], 'sleeping');
    await close(t);
  });

  testWidgets('TA回話帶動作：剛到的做一次；舊的、清單沒有的不做；沒帶的照常', (t) async {
    final at = await home(t, messages: [mine('轉一圈')]);
    at.stage.events.onReady(model);
    await settle(t);
    final now = DateTime.now().millisecondsSinceEpoch ~/ 1000;
    Map<String, Object?> act(String id, int at) => {
      'act': {'id': id, 'at': at},
    };
    at.link.push(her(5, '好', extra: act('m:轉圈', now)));
    await settle(t);
    expect(at.stage.of('action').map((one) => one['name']), ['轉圈']);
    at.link
      ..push(her(6, '剛剛的', extra: act('e:愛心', now - 300)))
      ..push(her(7, '沒這個', extra: act('e:沒有', now)))
      ..push(her(8, '一般的話'));
    await settle(t);
    expect(at.stage.of('action'), hasLength(1));
    expect(at.stage.of('emotion'), isEmpty);
    await close(t);
  });

  testWidgets('分割畫面、拉下通知列時還看得到TA：照樣動；真的離開才停', (t) async {
    final at = await home(t, messages: [mine('轉一圈')]);
    at.stage.events.onReady(model);
    await settle(t);
    final now = DateTime.now().millisecondsSinceEpoch ~/ 1000;
    ChatMessage turn(int seq) => her(seq, '好', extra: {'act': {'id': 'm:轉圈', 'at': now}});
    void to(AppLifecycleState state) => t.binding.handleAppLifecycleStateChanged(state);
    to(AppLifecycleState.inactive);
    at.link.push(turn(5));
    await settle(t);
    expect(at.stage.of('action'), hasLength(1));
    expect(appSeen(AppLifecycleState.inactive), isTrue);
    for (final gone in [AppLifecycleState.hidden, AppLifecycleState.paused, AppLifecycleState.detached]) {
      expect(appSeen(gone), isFalse, reason: gone.name);
    }
    to(AppLifecycleState.resumed);
    await close(t);
  });

  testWidgets('告訴電腦TA會哪些動作，一次就好', (t) async {
    final at = await home(t, answers: {'moves': (_) => {'ok': true, 'moves': <Object?>[]}});
    at.stage.events.onReady(model);
    at.stage.events.onReady(model);
    await settle(t);
    final list = at.link.asked.where((one) => one.$1 == 'moves').single.$2['list']! as List;
    expect(list, [
      {'id': 'a:nod', 'name': '點頭', 'kind': 'move'},
      {'id': 'a:hop', 'name': '跳一下', 'kind': 'move'},
      {'id': 'e:生氣', 'name': '生氣', 'kind': 'face'},
      {'id': 'e:愛心', 'name': '愛心', 'kind': 'face'},
      {'id': 'm:轉圈', 'name': '轉圈', 'kind': 'move'},
    ]);
    await close(t);
  });

  testWidgets('還沒聊過：開場的三句，點了直接送', (t) async {
    final at = await home(
      t,
      answers: {'openers': (_) => {'ok': true, 'items': ['在幹嘛', '今天好累', '陪我一下']}},
    );
    expect(find.text('今天好累'), findsOneWidget);
    await t.tap(find.text('今天好累'));
    await settle(t);
    expect(at.link.calls, contains('send:今天好累'));
    expect(find.text('陪我一下'), findsNothing);
    await close(t);
  });

  testWidgets('安裝檔沒有會動的角色：放頭像、寫原因，不給再試；別的原因可以再試', (t) async {
    final at = await home(t);
    at.stage.events.onFailed(companionStageMissing);
    await settle(t);
    expect(find.text('$companionStageMissing，先用頭像陪你'), findsOneWidget);
    expect(find.text('再試一次'), findsNothing);
    expect(find.text('傳訊息'), findsOneWidget);
    await close(t);
    final other = await home(t);
    other.stage.events.onFailed('TA的畫面打不開');
    await settle(t);
    await t.tap(find.text('再試一次'));
    await settle(t);
    expect(find.text('TA正走過來'), findsOneWidget);
    await close(t);
  });

  testWidgets('打過字、鍵盤收起來：TA站的高度跟原本一樣，鞋子不入水', (t) async {
    final at = await home(t, messages: [mine('早')]);
    at.stage.events.onReady(model);
    await settle(t);
    final stood = at.stage.of('floor').last['stand'];
    t.view.viewInsets = const FakeViewPadding(bottom: 900);
    t.view.padding = const FakeViewPadding(top: 90);
    await settle(t);
    await t.enterText(find.byType(TextField), '一行\n兩行\n三行');
    await settle(t);
    await t.enterText(find.byType(TextField), '');
    await settle(t);
    expect(at.stage.of('floor').last['stand'], stood);
    await close(t);
  });

  testWidgets('TA說話、水漲上來：TA往上退，不踩進水裡；一句話裡不忽上忽下，說完回原位', (t) async {
    final at = await home(t, messages: [her(1, '早', at: DateTime.now().subtract(const Duration(hours: 3)))]);
    at.stage.events.onReady(model);
    await settle(t);
    double floor(String key) => at.stage.of('floor').last[key]! as double;
    final still = floor('stand');
    at.link.put(info(typing: true));
    await settle(t);
    at.link.push(her(9, '今天路上看到一隻很像你的貓，牠蹲在便利商店門口曬太陽，我站在旁邊看了好久好久，差點遲到。' * 2));
    at.link.put(info());
    await settle(t);
    expect(floor('low'), greaterThan(still));
    expect(floor('stand'), greaterThanOrEqualTo(floor('low')), reason: '鞋子在水面上');
    await t.pump(const Duration(minutes: 2));
    await settle(t);
    expect(floor('stand'), still);
    await close(t);
  });

  testWidgets('放TA的語音：舞台照音量對嘴；拉到別的地方跟著，停了就閉嘴', (t) async {
    final player = FakeVoice();
    final said = <(String, Map<String, Object?>)>[];
    var asked = 0;
    final mouth = VoiceMouth(
      player: player,
      stage: CompanionStageController(sink: (type, args) => said.add((type, args))),
      levels: (path) async {
        asked++;
        return [for (var i = 0; i < 100; i++) i / 100];
      },
    );
    player.go('a.ogg', Duration.zero);
    await t.pump();
    expect(said.last.$1, 'loudness');
    expect(said.last.$2['levels'], hasLength(100));
    expect(mouth.speaking, isTrue);
    player.go('a.ogg', const Duration(milliseconds: 40));
    expect(said, hasLength(1), reason: '照常往下放不用重講');
    player.go('a.ogg', const Duration(seconds: 2));
    expect(said.last.$2['levels'], hasLength(50));
    player.go(null, const Duration(seconds: 2));
    expect(said.last.$1, 'quiet');
    expect(mouth.speaking, isFalse);
    expect(asked, 1);
    mouth.dispose();
  });

  testWidgets('打開先看到聊天：沒有舞台，按一下到房間，返回鍵回聊天；從小工具進來直接到房間', (t) async {
    final loaded = {'prefs': jsonEncode({'home': 'chat'})};
    final at = await home(t, messages: [mine('早')], loaded: loaded);
    await settle(t);
    expect(find.byType(RoomBody), findsNothing);
    expect(find.text('早'), findsOneWidget);
    expect(find.byType(ChatPet), findsOneWidget);
    await t.tap(find.byTooltip('到TA的房間'));
    await settle(t);
    expect(find.byType(RoomBody), findsOneWidget);
    expect(find.byType(ChatPet), findsNothing, reason: '同一個畫面不會有兩個夥伴');
    await t.binding.handlePopRoute();
    await settle(t);
    expect(find.byType(RoomBody), findsNothing);
    at.device.tell('room', null);
    await settle(t);
    expect(find.byType(RoomBody), findsOneWidget);
    expect(at.room.home, HomeView.chat);
    at.room.home = HomeView.room;
    await t.pump(const Duration(seconds: 1));
    expect(at.device.saved, contains('"home":"room"'));
    await close(t);
    await home(t, messages: [mine('早')], loaded: {...loaded, 'room': true});
    expect(find.byType(RoomBody), findsOneWidget);
    await close(t);
  });

  testWidgets('從浮著的TA點「到TA的房間」：聊天頁也過去，對話收起來；點「到聊天」：對話打開', (t) async {
    final at = await home(t, messages: [mine('早')], loaded: {'prefs': jsonEncode({'home': 'chat'})});
    await settle(t);
    at.link.emit(OpenMessage('home'));
    await settle(t);
    expect(find.byType(RoomBody), findsOneWidget);
    expect(at.room.talk, RoomTalk.away);
    at.link.emit(OpenMessage('chat'));
    await settle(t);
    expect(at.room.talk, isNot(RoomTalk.away));
    expect(at.link.asked.where((call) => call.$1 == 'facts'), isEmpty, reason: '不是從小工具來的，不要記成小工具');
    await close(t);
  });

  testWidgets('小鯨魚站在聊天頁的輸入框上：跟著TA睡、在想、高興；摸TA會告訴電腦；翻舊的和打字時讓開；可以關掉', (t) async {
    final loaded = {'prefs': jsonEncode({'home': 'chat'})};
    final messages = [for (var i = 0; i < 40; i++) her(i + 1, '第 $i 句', at: DateTime.now().subtract(const Duration(hours: 2)))];
    final at = await t.runAsync(() => home(t, messages: messages, loaded: loaded, answers: {
      'touch': (_) => {'ok': true, 'say': '嘿嘿'},
    }));
    for (var i = 0; i < 5; i++) {
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 100)));
      await t.pump(const Duration(milliseconds: 100));
    }
    // 上面在真的時鐘裡建起來，連線的通知也走真的時鐘。
    Future<void> heard() async {
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await t.pump();
    }

    String? doing() => t.widget<PetSprite>(find.byType(PetSprite)).anim.name;
    double opacity() => t.widget<AnimatedOpacity>(
      find.ancestor(of: find.byType(PetSprite), matching: find.byType(AnimatedOpacity)).first).opacity;
    expect(doing(), 'idle');
    // 腳貼著輸入框上緣，最後一句沒有被TA蓋住。
    final pet = t.getRect(find.byType(PetSprite));
    expect(t.getRect(find.text('第 39 句')).bottom, lessThan(pet.top + 40));
    at!.link.put(info(typing: true));
    await heard();
    expect(doing(), 'thinking');
    at.link.put(info());
    at.link.push(her(99, '好啊'));
    await heard();
    expect(doing(), isIn(['happy', 'smile-hearts', 'thumbs-up']));
    await t.pump(const Duration(seconds: 6));
    await t.tapAt(t.getCenter(find.byType(PetSprite)) - const Offset(8, 0));
    await t.pump();
    expect(doing(), 'poke-left');
    await t.pump(RoomTouch.settle);
    await heard();
    final touched = at.link.asked.where((call) => call.$1 == 'touch').map((call) => call.$2).toList();
    expect(touched.single, containsPair('kind', 'tap'));
    expect(touched.single, containsPair('part', 'body'));
    expect(find.text('嘿嘿'), findsOneWidget);
    expect(opacity(), 1);
    await t.drag(find.byType(ChatPet), const Offset(0, 400));
    await t.pump();
    await t.pump();
    expect(opacity(), 0);
    at.link.put(info(state: 'asleep'));
    await t.pump(const Duration(seconds: 6));
    await heard();
    expect(doing(), 'sleeping');
    at.room.pet = false;
    await t.pump();
    expect(find.byType(ChatPet), findsNothing);
    await close(t);
  }, skip: !File('assets/pets/whale-girl/pack.json').existsSync());

  testWidgets('手機慢，等太久先放頭像；舞台留著，晚一點載好TA照樣走進來', (t) async {
    final onStage = find.byWidgetPredicate((one) => one is ColoredBox && one.color == const Color(0xFF123456));
    final at = await home(t);
    final stage = t.element(onStage);
    at.stage.events.onFailed(companionStageSlow);
    await settle(t);
    expect(find.text('$companionStageSlow，先用頭像陪你'), findsOneWidget);
    expect(find.text('再試一次'), findsOneWidget);
    expect(t.element(onStage), same(stage));
    at.stage.events.onReady(model);
    await settle(t);
    expect(find.text('$companionStageSlow，先用頭像陪你'), findsNothing);
    expect(t.element(onStage), same(stage));
    await close(t);
    final broken = await home(t);
    broken.stage.events.onFailed('TA沒有走進來');
    await settle(t);
    expect(onStage, findsNothing);
    await close(t);
  });

  testWidgets('蓋著別頁時告訴舞台慢下來；離開 App 時小工具重畫', (t) async {
    final at = await home(t);
    at.stage.events.onReady(model);
    await settle(t);
    await t.tap(find.byTooltip('房間的樣子'));
    await settle(t);
    expect(at.stage.of('covered').last['on'], isTrue);
    expect(find.text('霧藍'), findsOneWidget);
    await t.binding.handlePopRoute();
    await settle(t);
    expect(at.stage.of('covered').last['on'], isFalse);
    for (final state in ['inactive', 'hidden', 'paused']) {
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.values.byName(state));
    }
    await t.pump();
    expect(at.device.redraws, 1);
    for (final state in ['hidden', 'inactive', 'resumed']) {
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.values.byName(state));
    }
    await close(t);
  });

  testWidgets('從小工具進來：別頁收掉、對話收起來', (t) async {
    final at = await home(t, messages: [her(1, '早安')], loaded: {'prefs': jsonEncode({'talk': 'half'})});
    expect(find.byType(RoomLog), findsOneWidget);
    await t.tap(find.byTooltip('設定'));
    await settle(t);
    expect(find.byType(SettingsPage), findsOneWidget);
    at.device.tell('room', null);
    await settle(t);
    expect(find.byType(SettingsPage), findsNothing);
    expect(find.byType(RoomLog), findsNothing);
    expect(find.byType(ChatPage), findsOneWidget);
    await close(t);
  });

  testWidgets('做事步驟：收成一行，點開才看', (t) async {
    await home(
      t,
      messages: [
        her(1, '做好了', extra: {
          'extra': {'steps': ['開了資料夾', '改了檔名']},
        }),
      ],
      loaded: {'prefs': jsonEncode({'talk': 'half'})},
    );
    expect(find.text('這次做了什麼'), findsOneWidget);
    await t.tap(find.text('這次做了什麼'));
    await settle(t);
    await settle(t);
    expect(find.text('2. 改了檔名').hitTestable(), findsOneWidget, reason: '展開的最後一行不能被輸入框蓋住');
    await close(t);
  });

  testWidgets('字放大兩倍、小螢幕：不溢出', (t) async {
    for (final (size, scale) in [(const Size(1080, 2340), 2.0), (const Size(960, 1704), 1.3)]) {
      final at = await home(
        t,
        size: size,
        textScale: scale,
        answers: {'openers': (_) => {'ok': true, 'items': ['在幹嘛', '今天好累', '陪我一下']}},
      );
      at.stage.events.onFailed(companionStageMissing);
      await settle(t);
      expect(t.takeException(), isNull);
      at.link.push(her(1, '很長的一句。' * 40));
      await settle(t);
      await t.tap(find.text('對話'));
      await settle(t);
      expect(t.takeException(), isNull);
      await close(t);
    }
  });

  testWidgets('TA的動作頁：開關、改名、試一下', (t) async {
    var name = '轉圈', on = true;
    final at = await home(
      t,
      answers: {
        'moves': (body) {
          if (body['set'] case [final Map one]) {
            on = one['on'] as bool? ?? on;
            name = one['name'] as String? ?? name;
          }
          return {
            'ok': true,
            'most': 24,
            'moves': [
              {'id': 'm:轉圈', 'name': name, 'kind': 'move', 'on': on},
              {'id': 'e:生氣', 'name': '生氣', 'kind': 'face', 'on': false},
            ],
          };
        },
      },
    );
    await t.tap(find.byTooltip('設定'));
    await settle(t);
    await t.scrollUntilVisible(find.text('TA的動作'), 200, scrollable: find.byType(Scrollable).last);
    await t.tap(find.text('TA的動作'));
    await settle(t);
    at.stage.events.onReady(model);
    await settle(t);
    await t.tap(find.text('轉圈'));
    expect(at.stage.of('action').single, {'name': '轉圈', 'native': true});
    await t.tap(find.byType(Switch).first);
    await settle(t);
    expect((at.link.asked.last.$2['set']! as List).single, {'id': 'm:轉圈', 'on': false});
    await t.tap(find.byTooltip('改名').first);
    await settle(t);
    await t.enterText(find.byType(TextField).last, '轉一圈');
    await t.tap(find.text('好'));
    await settle(t);
    expect(find.text('轉一圈'), findsOneWidget);
    expect(t.takeException(), isNull);
    await close(t);
  });
}
