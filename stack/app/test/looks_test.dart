import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/link/acts.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/pet/looks.dart';
import 'package:buddy_app/settings/looks_page.dart';
import 'package:buddy_app/theme/theme.dart';

import 'fake_link.dart';

final _sha = 'a' * 64;

Map<String, Object?> _row(int n) => {
  'id': 'look-$n',
  'name': '外觀$n',
  'sha': _sha,
  'author': '作者$n',
  'license': n == 0 ? 'LicenseRef-Author-Permission' : 'MIT',
  'source': 'https://example.com/$n',
  'about': '介紹$n',
  'size': 4716,
  'at': '2026-12-08',
  'cover': {'file': 'f_w_$_sha', 'sha256': _sha, 'size': 10},
};

FakeLink _link() {
  final link = FakeLink(
    state: const LinkInfo(status: LinkStatus.connected, pc: PcInfo(caps: {'looks', 'acts'})),
  );
  link.answers['looks'] = (body) {
    final after = body['after']! as int;
    if (body['words'] == '沒有') return {'ok': true, 'looks': <Object?>[], 'total': 0, 'next': null};
    return {'ok': true, 'looks': [for (var n = after; n < after + 12 && n < 20; n++) _row(n)], 'total': 20, 'next': after == 0 ? 12 : null};
  };
  link.answers['look_get'] = (_) => {'ok': true, 'file': 'f_w_zip', 'sha256': _sha, 'size': 99};
  link.files['f_w_zip'] = 'x.zip';
  return link;
}

Future<void> _show(WidgetTester tester, FakeLink link, {Size size = const Size(400, 900)}) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.reset);
  final model = LinkModel(link);
  addTearDown(model.dispose);
  await tester.pumpWidget(MaterialApp(theme: buildAppTheme(Brightness.light), home: LooksPage(model: model)));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('逛：一頁一頁拿、找得到字、找不到會說', (tester) async {
    final link = _link();
    await _show(tester, link);
    expect(find.text('工坊（20 個）'), findsOneWidget);
    expect(link.asked.where((a) => a.$1 == 'looks').first.$2, {'words': '', 'after': 0});
    await tester.drag(find.byType(CustomScrollView), const Offset(0, -900));
    await tester.pumpAndSettle();
    expect(link.asked.last.$2['after'], 12, reason: '快到底才拿下一頁');
    await tester.drag(find.byType(CustomScrollView), const Offset(0, 3000));
    await tester.pumpAndSettle();
    await tester.enterText(find.byType(TextField), '沒有');
    await tester.pump(const Duration(milliseconds: 500));
    await tester.pumpAndSettle();
    expect(find.text('找不到，換個字試試。'), findsOneWidget);
  });

  testWidgets('換上：電腦拿、檢查、手機放好才換，也告訴TA；壞的不換', (tester) async {
    final link = _link()..putOk = false;
    await _show(tester, link);
    await tester.tap(find.text('外觀0'));
    await tester.pumpAndSettle();
    expect(find.textContaining('作者同意放在工坊給人用'), findsOneWidget);
    await tester.tap(find.text('換成這個'));
    await tester.pumpAndSettle();
    expect(find.text('這個檔案有問題，沒有裝。'), findsOneWidget);
    expect(link.calls, isNot(contains('wearLook:look-0')));
    link.putOk = true;
    await tester.tap(find.text('換成這個'));
    await tester.pumpAndSettle();
    expect(link.calls.sublist(link.calls.length - 3), ['file:f_w_zip', 'putLook:look-0', 'wearLook:look-0']);
    expect(find.text('換回原本的樣子'), findsOneWidget);
    await tester.pump(HisActs.settle);
    expect(link.did_, ['look:外觀0']);
    await tester.pageBack();
    await tester.pumpAndSettle();
    await tester.tap(find.text('原本的樣子'));
    await tester.pumpAndSettle();
    expect(link.state.look.id, '');
    await tester.pump(HisActs.settle);
    await tester.pumpAndSettle();
  });

  testWidgets('連不上電腦會說，按再試一次就好', (tester) async {
    final link = _link();
    final good = link.answers.remove('looks')!;
    await _show(tester, link, size: const Size(320, 568));
    expect(find.text('連不上電腦。'), findsOneWidget);
    link.answers['looks'] = good;
    await tester.tap(find.text('再試一次'));
    await tester.pumpAndSettle();
    expect(find.text('連不上電腦。'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('換過的外觀讀得到就用它，壞了就用原本那隻', (tester) async {
    await tester.runAsync(() async {
      final dir = await Directory.systemTemp.createTemp('look');
      await File('${dir.path}/pack.json').writeAsString(
        '{"schema":1,"id":"whale-girl","canvas":{"w":48,"h":36},"scale":1,"anchor":{"x":24,"baseline":33},"contentBox":{"x":1,"y":1,"w":9,"h":9},'
        '"animations":{"idle":{"sheet":"a.png","frameW":48,"frameH":36,"cols":1,"box":{"x":0,"y":0,"w":48,"h":36},"frames":[{"i":0,"ms":500}]}},"states":{"idle":["idle"]}}',
      );
      final pack = await loadPet((id: 'airui', dir: dir.path));
      expect((pack.id, pack.dir), ('look-airui', dir.path), reason: '和內建的同名也不會拿錯圖');
      expect((await loadPet((id: 'gone', dir: '${dir.path}/nope'))).id, 'whale-girl');
      await dir.delete(recursive: true);
    });
  });
}
