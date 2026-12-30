import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/settings/settings_page.dart';
import 'package:buddy_app/theme/theme.dart';

import 'fake_link.dart';

const _pc = PcInfo(caps: {'phone'});

Future<FakeLink> _open(WidgetTester tester, LinkInfo info) async {
  tester.view.physicalSize = const Size(400, 3600);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  final link = FakeLink(state: info);
  final model = LinkModel(link);
  addTearDown(model.dispose);
  await tester.pumpWidget(MaterialApp(theme: buildAppTheme(Brightness.light), home: SettingsPage(model: model)));
  await tester.pumpAndSettle();
  return link;
}

void main() {
  testWidgets('手機的四樣各自看得出開了沒；去手機設定前先說怎麼開', (tester) async {
    final link = await _open(
      tester,
      const LinkInfo(
        status: LinkStatus.connected,
        label: '測試安裝檔',
        pc: _pc,
        phone: PhoneInfo(open: {PhoneSight.photos}),
      ),
    );
    expect(find.text('TA看得到我的手機'), findsOneWidget);
    expect(find.textContaining('打開測試安裝檔的通知存取權'), findsOneWidget);
    expect(find.textContaining('TA想看的時候會看最近的照片'), findsOneWidget);
    expect(find.text('挑不要給TA看的 App'), findsNothing, reason: '通知和使用情況都沒開，沒有東西可挑');
    await tester.tap(find.text('正在用的 App'));
    await tester.pumpAndSettle();
    expect(find.textContaining('解除受限制的設定'), findsOneWidget);
    expect(link.calls.where((c) => c.startsWith('allowPhone')), isEmpty);
    await tester.tap(find.text('去打開'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('行事曆'));
    await tester.pumpAndSettle();
    expect(link.calls.where((c) => c.startsWith('allowPhone')), ['allowPhone:usage', 'allowPhone:calendar']);
    await tester.tap(find.text('先不要給TA看手機'));
    expect(link.calls.last, 'pausePhone:true');
  });

  testWidgets('挑 App：預設全開，關掉一個就不送那一個', (tester) async {
    final link = await _open(
      tester,
      const LinkInfo(
        status: LinkStatus.connected,
        pc: _pc,
        phone: PhoneInfo(open: {PhoneSight.notices}, skipped: 1),
      ),
    );
    expect(find.textContaining('1 個不給'), findsOneWidget);
    await tester.tap(find.text('挑不要給TA看的 App'));
    await tester.pumpAndSettle();
    final names = tester.widgetList<SwitchListTile>(find.byType(SwitchListTile)).map((t) => (t.title! as Text).data).toList();
    expect(names, ['假銀行', 'Gmail', 'LINE'], reason: '不給的排前面');
    await tester.tap(find.text('LINE'));
    await tester.pumpAndSettle();
    expect(link.calls.last, 'skipApp:fake.line:true');
    await tester.enterText(find.byType(TextField), 'gma');
    await tester.pumpAndSettle();
    expect(find.byType(SwitchListTile), findsOneWidget);
  });

  testWidgets('TA自己關掉的通知：看得到有哪些，一個一個改得回來', (tester) async {
    const on = PhoneInfo(open: {PhoneSight.notices});
    final link = await _open(
      tester,
      const LinkInfo(status: LinkStatus.connected, pc: PcInfo(caps: {'phone', 'phone_muted'}), phone: on),
    );
    var off = ['蝦皮購物', 'LINE'];
    link.answers['phone_muted'] = (body) {
      off = [...off]..remove(body['back']);
      return {
        'ok': true,
        'apps': [for (final app in off) {'app': app, 'at': 1798142400}],
      };
    };
    await tester.tap(find.text('TA自己關掉的通知'));
    await tester.pumpAndSettle();
    expect(find.text('蝦皮購物'), findsOneWidget);
    await tester.tap(find.descendant(of: find.byKey(const ValueKey('LINE')), matching: find.text('改回來')));
    await tester.pumpAndSettle();
    expect(find.text('LINE'), findsNothing);
    expect(off, ['蝦皮購物']);
    await tester.tap(find.text('改回來'));
    await tester.pumpAndSettle();
    expect(find.textContaining('現在沒有'), findsOneWidget);
  });

  testWidgets('只關一個人的，寫得出是哪個 App 裡的誰，改回來送的是電腦認得的那個名字', (tester) async {
    final link = await _open(
      tester,
      const LinkInfo(
        status: LinkStatus.connected,
        pc: PcInfo(caps: {'phone', 'phone_muted'}),
        phone: PhoneInfo(open: {PhoneSight.notices}),
      ),
    );
    Object? back;
    link.answers['phone_muted'] = (body) {
      back = body['back'];
      return {
        'ok': true,
        'apps': [
          {'app': 'LINE｜團購', 'say': 'LINE 裡「團購」的通知', 'at': 1798142400},
        ],
      };
    };
    await tester.tap(find.text('TA自己關掉的通知'));
    await tester.pumpAndSettle();
    expect(find.text('LINE 裡「團購」的通知'), findsOneWidget);
    await tester.tap(find.text('改回來'));
    await tester.pumpAndSettle();
    expect(back, 'LINE｜團購');
  });

  testWidgets('連不上時說得出來，可以再試；舊的電腦不放這一列', (tester) async {
    const on = PhoneInfo(open: {PhoneSight.notices});
    await _open(tester, const LinkInfo(status: LinkStatus.connected, pc: _pc, phone: on));
    expect(find.text('TA自己關掉的通知'), findsNothing);
    final link = await _open(
      tester,
      const LinkInfo(status: LinkStatus.connected, pc: PcInfo(caps: {'phone', 'phone_muted'}), phone: on),
    );
    await tester.tap(find.text('TA自己關掉的通知'));
    await tester.pumpAndSettle();
    expect(find.text('連不上電腦。'), findsOneWidget);
    link.answers['phone_muted'] = (_) => {'ok': true, 'apps': <Object?>[]};
    await tester.tap(find.text('再試一次'));
    await tester.pumpAndSettle();
    expect(find.textContaining('現在沒有'), findsOneWidget);
  });

  testWidgets('整頁沒有兩列同名', (tester) async {
    await _open(
      tester,
      const LinkInfo(
        status: LinkStatus.connected,
        pc: PcInfo(caps: {'phone', 'phone_muted', 'quiet', 'looks', 'acts', 'update', 'moves'}),
        phone: PhoneInfo(open: {PhoneSight.notices, PhoneSight.usage}),
      ),
    );
    final names = [
      for (final one in tester.widgetList<ListTile>(find.byType(ListTile)))
        if (one.title case Text(:final data?)) data,
    ];
    expect(names.length, greaterThan(15));
    expect(names.toSet().length, names.length, reason: names.join('、'));
  });

  testWidgets('舊的電腦不會收，就不放這一段', (tester) async {
    await _open(tester, const LinkInfo(status: LinkStatus.connected));
    expect(find.text('TA看得到我的手機'), findsNothing);
  });

  test('手機回的樣子', () {
    final info = LinkInfo.fromMap(const {
      'status': 'connected',
      'phone': {'paused': true, 'notices': true, 'usage': false, 'photos': false, 'calendar': true, 'skip': 2},
    }).phone;
    expect((info.paused, info.notices, info.usage, info.sees(PhoneSight.calendar), info.skipped), (true, true, false, true, 2));
  });
}
