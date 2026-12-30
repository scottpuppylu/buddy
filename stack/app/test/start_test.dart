import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/character/character.dart';
import 'package:buddy_app/chat/chat_page.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/main.dart';
import 'package:buddy_app/pair/start_page.dart';
import 'package:buddy_app/room/room_prefs.dart';

import 'fake_link.dart';
import 'fake_room.dart';

const _pc = PcInfo(caps: {'phone', 'phone_muted', 'quiet'});

Future<void> _settle(WidgetTester tester) async {
  for (var i = 0; i < 12; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

/// 打開整個 App，存過的東西照帶（像關掉再開）。
Future<void> _open(WidgetTester tester, FakeLink link, FakeRoom device, {double scale = 1}) async {
  tester.view.physicalSize = const Size(1080, 2340);
  tester.view.devicePixelRatio = 3;
  tester.platformDispatcher.textScaleFactorTestValue = scale;
  addTearDown(tester.view.reset);
  addTearDown(tester.platformDispatcher.clearAllTestValues);
  await tester.pumpWidget(const SizedBox());
  await tester.pumpWidget(
    BuddyApp(
      model: LinkModel(link),
      character: const Character(id: 'test', name: '夥伴'),
      room: RoomPrefs(device, {'prefs': device.saved}, (_, _) => const SizedBox.expand()),
      scanner: (context, onCode) => TextButton(
        onPressed: () => onCode('buddy://pair?v=1&k=x&s=y&n=%E5%A4%A5%E4%BC%B4&a=https%3A%2F%2Fa.example'),
        child: const Text('假相機'),
      ),
    ),
  );
  await _settle(tester);
}

void main() {
  testWidgets('第一次配對好：先看要不要開哪些；App 被關掉再開還在那一頁；按好了就不再出現', (tester) async {
    final device = FakeRoom();
    final link = FakeLink(state: const LinkInfo());
    await _open(tester, link, device);
    await tester.tap(find.text('假相機'));
    await _settle(tester);
    await tester.tap(find.widgetWithText(FilledButton, '配對'));
    await _settle(tester);
    expect(find.byType(StartPage), findsOneWidget);

    const paired = LinkInfo(status: LinkStatus.connected, pc: _pc, name: '夥伴');
    await _open(tester, FakeLink(state: paired), device);
    expect(find.byType(StartPage), findsOneWidget, reason: '去手機設定開權限時 App 可能被關掉');
    for (final words in ['一直連著', 'TA傳訊息時響不響', '不受省電限制', '別的 App 的通知給TA看', '相簿']) {
      expect(find.text(words, skipOffstage: false), findsOneWidget, reason: words);
    }
    expect(find.text('現在別吵我', skipOffstage: false), findsNothing, reason: '那不是權限');
    await tester.scrollUntilVisible(find.textContaining('送到TA用的模型'), 200, scrollable: find.byType(Scrollable).first);
    await tester.tap(find.text('好了，去找TA'));
    await _settle(tester);
    expect(find.byType(ChatPage), findsOneWidget);

    await _open(tester, FakeLink(state: paired), device);
    expect(find.byType(StartPage), findsNothing);
  });

  testWidgets('以前就配對過、更新上來的，不會冒出那一頁', (tester) async {
    await _open(tester, FakeLink(state: const LinkInfo(status: LinkStatus.connected, pc: _pc)), FakeRoom());
    expect(find.byType(StartPage), findsNothing);
    expect(find.byType(ChatPage), findsOneWidget);
  });

  testWidgets('字放大兩倍也不溢出', (tester) async {
    final device = FakeRoom()..saved = '{"start":"now"}';
    await _open(tester, FakeLink(state: const LinkInfo(status: LinkStatus.connected, pc: _pc)), device, scale: 2);
    expect(find.byType(StartPage), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('連不上好幾分鐘才說怎麼辦；剛斷線不說，接回來就收掉', (tester) async {
    LinkInfo at(LinkStatus status, Duration ago) =>
        LinkInfo(status: status, pc: _pc, lastContact: DateTime.now().subtract(ago));
    final link = FakeLink(state: at(LinkStatus.offline, const Duration(seconds: 20)));
    await _open(tester, link, FakeRoom());
    expect(find.textContaining('連線換了網址'), findsNothing);
    await tester.pump(OfflineHint.after);
    await tester.pump();
    expect(find.textContaining('連線換了網址'), findsOneWidget);
    await tester.tap(find.text('現在再試'));
    expect(link.calls, contains('retryNow'));
    link.put(at(LinkStatus.connected, Duration.zero));
    await _settle(tester);
    expect(find.textContaining('連線換了網址'), findsNothing);
  });
}
