import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/character/character.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/pages/open_page.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

void main() {
  testWidgets('名字：配對前寫安裝檔的名字，配對後寫電腦給的', (tester) async {
    final link = FakeLink(state: const LinkInfo(label: '測試安裝檔'));
    await open(tester, link);
    expect(find.textContaining('「測試安裝檔 App 配對」頁', findRichText: true), findsWidgets);
    expect(find.textContaining('電腦的測試安裝檔設定頁'), findsOneWidget);
    link.put(const LinkInfo(status: LinkStatus.connected, name: '測試夥伴', label: '測試安裝檔', pc: PcInfo(caps: {'phone'})));
    await settle(tester);
    expect(find.text('測試夥伴'), findsWidgets);
    expect(CharacterScope.of(tester.element(find.byTooltip('設定'))).name, '測試夥伴');
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    // 手機設定的清單裡寫的是安裝檔的名字，不是TA的。
    final row = find.textContaining('打開測試安裝檔的通知存取權');
    await tester.scrollUntilVisible(row, 200, scrollable: find.byType(Scrollable).last);
    expect(row, findsOneWidget);
  });

  test('同一個名字就是同一個角色，圖也留著', () {
    const one = Character(id: 'a', name: '測試', pixelArt: true);
    expect(identical(one.called(''), one), isTrue);
    expect(identical(one.called('測試'), one), isTrue);
    expect(one.called('別的').pixelArt, isTrue);
  });
}
