import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:local_auth/local_auth.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/link/unlock.dart';
import 'package:buddy_app/theme/app_icons.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

const _pc = PcInfo(caps: {'action', 'react', 'view_get'}, views: {'work': '工作模式'});
const _on = LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: _pc);
const _free = LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: _pc, askUnlock: false);

Map<String, Object?> _button(String label, {bool unlock = false, String confirm = ''}) => {
  'type': 'command',
  'label': label,
  'token': 't-$label',
  'state': 'ready',
  if (unlock) 'unlock': true,
  if (confirm.isNotEmpty) 'confirm': confirm,
};

FakeLink _link({LinkInfo state = _on, String confirm = ''}) => FakeLink(
  state: state,
  messages: [
    her(
      1,
      '要打開工作模式嗎',
      extra: {
        'actions': [_button('開啟工作模式', unlock: true, confirm: confirm), _button('先不要')],
      },
    ),
    her(
      2,
      '我想改這個',
      approval: const ApprovalAction(label: '照這樣做', token: 'good'),
    ),
  ],
);

List<String> _unlocks(FakeLink link) => [...link.calls.where((c) => c.startsWith('unlock:'))];
List<String> _sent(FakeLink link) => [
  ...link.calls.where((c) => c.startsWith('act:') || c.startsWith('approve:')).map((c) => c.split(':').last),
];

void main() {
  testWidgets('帶 unlock 的按鈕：先問、先解鎖，成功才送', (tester) async {
    final link = _link(confirm: '真的要打開嗎？');
    await open(tester, link);
    await tester.tap(find.text('開啟工作模式'));
    await settle(tester);
    expect(_unlocks(link), isEmpty, reason: '還沒答應就不用解鎖');
    await tester.tap(find.widgetWithText(TextButton, '開啟工作模式').last);
    await settle(tester);
    expect(_unlocks(link), ['unlock:「開啟工作模式」之前，先確認是你']);
    expect(_sent(link), ['開啟工作模式']);
  });

  testWidgets('解鎖取消：不送、不算按過，還能再按', (tester) async {
    final link = _link()..unlockSay = '';
    await open(tester, link);
    await tester.tap(find.text('開啟工作模式'));
    await settle(tester);
    await tester.tap(find.text('照這樣做'));
    await settle(tester);
    expect(_unlocks(link), hasLength(2));
    expect(_sent(link), isEmpty);
    link.unlockSay = '試太多次了';
    await tester.tap(find.text('開啟工作模式'));
    await settle(tester);
    expect(find.text('試太多次了'), findsOneWidget);
    expect(_sent(link), isEmpty);
    link.unlockSay = null;
    await tester.tap(find.text('開啟工作模式'));
    await settle(tester);
    await tester.tap(find.text('照這樣做'));
    await settle(tester);
    expect(_sent(link), ['開啟工作模式', 'good']);
  });

  testWidgets('不該擋的不擋：一般按鈕、說話、按表情', (tester) async {
    final link = _link()..unlockSay = '';
    await open(tester, link);
    await tester.tap(find.text('先不要'));
    await settle(tester);
    await tester.enterText(find.byType(TextField), '早安');
    await settle(tester);
    await tester.tap(find.byIcon(AppIcons.send));
    await settle(tester);
    await tester.longPress(find.text('要打開工作模式嗎'));
    await settle(tester);
    await tester.tap(find.text('❤️').first);
    await settle(tester);
    expect(_unlocks(link), isEmpty);
    expect(_sent(link), ['先不要']);
    expect(link.calls, contains('send:早安'));
    expect(link.calls.where((c) => c.startsWith('react:')), hasLength(1));
  });

  testWidgets('設定裡關掉後照舊直接送', (tester) async {
    final link = _link(state: _free)..unlockSay = '';
    await open(tester, link);
    await tester.tap(find.text('照這樣做'));
    await settle(tester);
    await tester.tap(find.text('開啟工作模式'));
    await settle(tester);
    expect(_unlocks(link), isEmpty);
    expect(_sent(link), ['good', '開啟工作模式']);
  });

  testWidgets('設定：預設開；關掉要先解鎖，打開不用', (tester) async {
    final link = _link()..unlockSay = '';
    await open(tester, link);
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    final toggle = find.widgetWithText(SwitchListTile, '先解鎖再同意');
    await tester.scrollUntilVisible(toggle, 200, scrollable: find.byType(Scrollable).last);
    expect(tester.widget<SwitchListTile>(toggle).value, isTrue);
    await tester.tap(toggle);
    await settle(tester);
    expect(link.calls, isNot(contains('askUnlock:false')));
    link.unlockSay = null;
    await tester.tap(toggle);
    await settle(tester);
    expect(link.calls, contains('askUnlock:false'));
    link.put(_free);
    await settle(tester);
    final before = _unlocks(link).length;
    await tester.tap(toggle);
    await settle(tester);
    expect(link.calls, contains('askUnlock:true'));
    expect(_unlocks(link), hasLength(before));
  });

  test('手機沒設鎖就放行；取消不說話；鎖住了說清楚', () {
    for (final code in LocalAuthExceptionCode.values) {
      final say = unlockAnswer(code);
      if (code.name.startsWith('no')) {
        expect(say, isNull, reason: code.name);
      } else {
        expect(say, isNotNull, reason: '${code.name} 不能當成解鎖成功');
      }
    }
    expect(unlockAnswer(LocalAuthExceptionCode.userCanceled), '');
    expect(unlockAnswer(LocalAuthExceptionCode.temporaryLockout), contains('試太多次'));
  });
}
