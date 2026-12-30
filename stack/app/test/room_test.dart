import 'package:flutter/material.dart' show BackButtonIcon;
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/room/speech.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

const _pc = PcInfo(
  caps: {'action', 'view_get', 'card', 'presence', 'system', 'daily'},
  views: {'console': '控制台', 'menu': '全部功能', 'remind': '提醒', 'status': 'TA的狀態'},
  her: HerNow(state: 'working', doing: '在滑脆'),
);
const _on = LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: _pc);

ViewCard _console() => ViewCard(
  key: 'view:console',
  card: MessageCard.of({
    'title': '控制台',
    'sections': [
      {
        'title': '顯示卡',
        'lines': ['現在：TA自己決定'],
        'actions': [
          {'type': 'command', 'label': '讓TA用顯卡', 'token': 'g1', 'state': 'ready'},
          {'type': 'command', 'label': '我要用顯卡', 'token': 'g2', 'state': 'ready'},
        ],
      },
    ],
  }),
);

void main() {
  test('泡泡裡的表格變成一行一行的字，不露出直線和橫線', () {
    expect(roomPlain('做法：\n\n| 做法 | 時間 |\n|---|:-:|\n| **先切** | 10 分 |\n\n你選'), '做法：\n\n做法　時間\n先切　10 分\n\n你選');
    expect(roomPlain('貓|狗 你選哪個 --- 我選貓'), '貓|狗 你選哪個 --- 我選貓');
  });

  testWidgets('名字下面是TA在做的事；連線有問題先講連線；點頭像看TA的狀態', (tester) async {
    final link = FakeLink(state: _on);
    await open(tester, link);
    expect(find.text('在滑脆'), findsOneWidget);
    await tester.tap(find.text('在滑脆'));
    await settle(tester);
    expect(link.calls, contains('view:status'));
    await tester.tap(find.byType(BackButtonIcon));
    await settle(tester);
    link.put(const LinkInfo(status: LinkStatus.offline, name: '夥伴', pc: _pc));
    await settle(tester);
    expect(find.text('在滑脆'), findsNothing);
  });

  testWidgets('控制台一直在頂列，顯示卡的按鈕按得到；舊電腦沒有這顆', (tester) async {
    final link = FakeLink(state: _on)..views['console'] = _console();
    await open(tester, link);
    await tester.tap(find.byTooltip('控制台'));
    await settle(tester);
    expect(link.visible, isFalse, reason: '聊天被蓋住');
    await tester.tap(find.text('我要用顯卡'));
    await settle(tester);
    expect(link.calls, contains('act:view:console:我要用顯卡'));
    await tester.tap(find.text('提醒'));
    await settle(tester);
    expect(link.calls, contains('view:remind'));
    await tester.tap(find.byType(BackButtonIcon));
    await settle(tester);
    expect(link.visible, isTrue, reason: '回到聊天');
    link.put(const LinkInfo(status: LinkStatus.connected, name: '夥伴'));
    await settle(tester);
    expect(find.byTooltip('控制台'), findsNothing);
  });

  testWidgets('系統通知另外放，沒看過有小點，看過就沒有，新的來了馬上出現', (tester) async {
    final link = FakeLink(state: _on, messages: [her(1, '早安')])
      ..views['console'] = _console()
      ..rooms['system'] = [her(2, '備份好了')];
    await open(tester, link);
    expect(find.text('備份好了'), findsNothing, reason: '不混進聊天');
    await tester.tap(find.byTooltip('控制台'));
    await settle(tester);
    expect(find.bySemanticsLabel('系統通知，有新的'), findsOneWidget);
    expect(find.bySemanticsLabel('TA的日常'), findsOneWidget);
    await tester.tap(find.text('系統通知'));
    await settle(tester);
    expect(find.text('備份好了'), findsOneWidget);
    link.rooms['system'] = [...link.rooms['system']!, her(3, '更新好了')];
    link.emit(MessagesChanged());
    await settle(tester);
    expect(find.text('更新好了'), findsOneWidget);
    expect(link.state.seen, {'system': 'k3'});
    await tester.tap(find.byType(BackButtonIcon));
    await settle(tester);
    await tester.tap(find.byTooltip('控制台'));
    await settle(tester);
    expect(find.bySemanticsLabel('系統通知'), findsOneWidget);
    await tester.tap(find.text('TA的日常'));
    await settle(tester);
    expect(find.textContaining('還沒有東西'), findsOneWidget);
  });
}
