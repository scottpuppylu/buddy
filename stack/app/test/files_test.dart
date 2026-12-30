import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/chat/files.dart';
import 'package:buddy_app/link/acts.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/pages/image_page.dart';
import 'package:buddy_app/pages/text_page.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

const _on = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(caps: {'quote', 'react', 'upload'}),
);
const _picture = 'assets/characters/whale-girl/avatar.png';

Map<String, Object?> file(
  String id, {
  String kind = 'file',
  String name = '報告.pdf',
  int size = 1258291,
  Map<String, Object?> more = const {},
}) => {'id': id, 'kind': kind, 'name': name, 'size': size, 'sha256': hashOf(id), 'thumb': null, ...more};

String hashOf(String id) => id.codeUnits.fold('', (all, unit) => all + unit.toRadixString(16)).padRight(64, '0');

void main() {
  test('檔案物件：沒有雜湊的不畫；小圖要三個一起才算有', () {
    final files = ChatFile.listOf([
      file('f1', kind: 'chart', more: {'thumb': 'f2', 'thumb_sha256': hashOf('f2'), 'thumb_size': 9}),
      file('f3', more: {'thumb': 'f4'}),
      {'id': 'f5', 'kind': 'image'},
      '亂的',
    ]);
    expect(files, hasLength(2));
    expect(files[0].kind, FileKind.image);
    expect(files[0].thumb!.id, 'f2');
    expect(files[1].thumb, isNull);
    expect(ChatFile.gist(files), '[圖片] [檔案] 報告.pdf');
  });

  test('同一個檔只問一次；斷線停下的，連回來自己接著拿', () async {
    final link = FakeLink(state: _on);
    final store = FileStore(link.file);
    final one = ChatFile.of(file('f1'))!;
    link.holdFile = Completer();
    final asked = store.want(one);
    store.moved(one.sha256, 500, 1000);
    expect(store.of(one.sha256).value.part, 0.5);
    link.holdFile!.complete();
    expect(await asked, isNull);
    expect(store.of(one.sha256).value.why, 'network');
    link.files['f1'] = '/x/f1';
    store.again();
    await pumpEventQueue();
    expect(store.path(one.sha256), '/x/f1');
    await store.want(one);
    expect(link.calls.where((call) => call == 'file:f1'), hasLength(2));
    store.dispose();
  });

  testWidgets('TA傳的圖：先拿小圖；點了看原圖，左右翻得到別張，存了打勾', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(1, '', extra: {
          'files': [file('f1', kind: 'image', name: 'a.png', more: {'thumb': 't1', 'thumb_sha256': hashOf('t1'), 'thumb_size': 9})],
        }),
        her(2, '看', extra: {'files': [file('f2', kind: 'image', name: 'b.png'), file('f3', kind: 'chart', name: 'c.png')]}),
      ],
    );
    for (final id in ['f1', 't1', 'f2', 'f3']) {
      link.files[id] = _picture;
    }
    await open(tester, link);
    await settle(tester);
    expect(find.byType(PictureBox), findsNWidgets(3));
    expect(link.calls, contains('file:t1'));
    expect(link.calls, isNot(contains('file:f1')), reason: '沒打開之前不拿原圖');
    expect(find.textContaining('還不會顯示'), findsNothing);
    await tester.tap(find.byWidgetPredicate((widget) => widget is PictureBox && widget.file.id == 'f1'));
    await settle(tester);
    expect(find.byType(ImagePage), findsOneWidget);
    expect(find.text('1 / 3'), findsOneWidget);
    expect(link.calls, contains('file:f1'));
    expect(link.handled, isEmpty, reason: '沒按不會存出去');
    await tester.tap(find.text('存到相簿'));
    await settle(tester);
    expect(link.handled, [(FileDeed.save, 'a.png')]);
    expect(find.text('存好了'), findsOneWidget);
    await tester.drag(find.byType(PageView), const Offset(-500, 0));
    await settle(tester);
    expect(find.text('2 / 3'), findsOneWidget);
    expect(find.text('存到相簿'), findsOneWidget);
    await tester.tap(find.text('轉傳'));
    await settle(tester);
    expect(link.handled.last, (FileDeed.share, 'b.png'));
    await tester.tap(find.byTooltip('關閉'));
    await settle(tester);
    expect(find.byType(ImagePage), findsNothing);
  });

  testWidgets('看TA給的圖和圖表、打開、分享、複製TA的話，都記；他自己的不記', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        ChatMessage.fromMap({
          'key': 'm1',
          'role': 'me',
          'text': '我的',
          'extra': '{"files":[{"id":"f0","kind":"file","name":"我的.pdf","sha256":"${hashOf('f0')}"}]}',
        }),
        her(1, '看這個', extra: {'files': [file('f1', kind: 'chart')]}),
        her(2, '', extra: {'files': [file('f2')]}),
      ],
    );
    link.files.addAll({'f0': '/x/f0', 'f1': '/x/f1', 'f2': '/x/f2'});
    final model = await open(tester, link);
    expect(ChatFile.of(file('f9', kind: 'chart'))!.chart, isTrue);
    await tester.tap(find.bySemanticsLabel('圖片，點了放大'));
    await settle(tester);
    await tester.tap(find.byTooltip('關閉'));
    await settle(tester);
    await tester.tap(find.text('報告.pdf'));
    await settle(tester);
    await tester.tap(find.text('報告.pdf'));
    await settle(tester);
    await tester.tap(find.text('我的.pdf'));
    await settle(tester);
    await tester.longPress(find.text('看這個'));
    await settle(tester);
    await tester.tap(find.text('複製'));
    await settle(tester);
    await tester.longPress(find.text('我的'));
    await settle(tester);
    await tester.tap(find.text('複製'));
    await settle(tester);
    HisActs.of(model.backend).flush();
    expect(link.did_, unorderedEquals(['chart', 'file:報告.pdf×2', 'copy']));
  });

  testWidgets('檔案卡：點了才下載，有進度，馬上拿到就打開；過期講清楚', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(1, '', extra: {'files': [file('f1')]}),
        her(2, '', extra: {'files': [file('f2', name: '很久以前.zip')]}),
      ],
    );
    link.files['f1'] = '/x/f1';
    final model = await open(tester, link);
    expect(find.text('PDF · 1.2 MB'), findsOneWidget);
    expect(link.calls.where((call) => call.startsWith('file:')), isEmpty, reason: '檔案不自己下載');
    link.holdFile = Completer();
    await tester.tap(find.text('報告.pdf'));
    link.emit(FileMoved(hashOf('f1'), 629145, 1258291));
    await tester.pump(const Duration(milliseconds: 200));
    expect(tester.widget<CircularProgressIndicator>(find.byType(CircularProgressIndicator)).value, closeTo(0.5, 0.01));
    link.holdFile!.complete();
    await settle(tester);
    expect(link.handled, [(FileDeed.open, '報告.pdf')]);
    await tester.tap(find.byTooltip('存檔或分享'));
    await settle(tester);
    await tester.tap(find.text('分享檔案'));
    await settle(tester);
    expect(link.handled.last, (FileDeed.share, '報告.pdf'));
    link.fileWhy = const FileReply(why: 'not_found', say: '檔案過期了');
    await tester.tap(find.text('很久以前.zip'));
    await settle(tester);
    expect(find.text('檔案過期了'), findsOneWidget);
    expect(model.files.path(hashOf('f1')), '/x/f1');
  });

  testWidgets('長答案的全文：看全部，在 App 裡照排版看', (tester) async {
    final dir = Directory.systemTemp.createTempSync('xl-files');
    addTearDown(() => dir.deleteSync(recursive: true));
    final path = (File('${dir.path}/answer')..writeAsStringSync('# 標題\n\n第一段**很重要**')).path;
    final link = FakeLink(state: _on, messages: [
      her(1, '最後一段', extra: {'files': [file('f1', name: 'answer.md', size: 60)]}),
    ]);
    link.files['f1'] = path;
    await open(tester, link);
    expect(find.text('answer.md'), findsNothing);
    await tester.tap(find.text('看全部'));
    await settle(tester);
    // 真的讀檔分好幾步，每一步都要放它回真的時間再畫。
    for (var i = 0; i < 6; i++) {
      await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 30)));
      await tester.pump(const Duration(milliseconds: 50));
    }
    expect(find.byType(TextPage), findsOneWidget);
    expect(find.text('完整的回答'), findsOneWidget);
    expect(find.textContaining('標題', findRichText: true), findsWidgets);
    expect(find.textContaining('**', findRichText: true), findsNothing);
    expect(link.handled, isEmpty);
  });

  testWidgets('只有圖沒有字的一則：選單沒有複製，有存檔；引用寫 [圖片]', (tester) async {
    final link = FakeLink(state: _on, messages: [
      her(1, '', extra: {'files': [file('f1', kind: 'image', name: 'a.png')]}),
    ]);
    link.files['f1'] = _picture;
    await open(tester, link);
    await settle(tester);
    await tester.longPress(find.byType(PictureBox));
    await settle(tester);
    expect(find.text('複製'), findsNothing);
    expect(find.text('存到手機'), findsOneWidget);
    await tester.tap(find.text('引用'));
    await settle(tester);
    expect(find.text('[圖片]'), findsOneWidget);
    await tester.enterText(find.byType(TextField), '這張好看');
    await tester.pump();
    await tester.tap(find.bySemanticsLabel('送出'));
    await settle(tester);
    expect(link.calls, contains('send:這張好看>k1'));
  });

  testWidgets('圖沒拿到：講一句，點了再試', (tester) async {
    final link = FakeLink(state: _on, messages: [
      her(1, '', extra: {'files': [file('f1', kind: 'image', name: 'a.png')]}),
    ]);
    await open(tester, link);
    await settle(tester);
    expect(find.text('沒拿到，點一下再試'), findsOneWidget);
    link.files['f1'] = _picture;
    await tester.tap(find.text('沒拿到，點一下再試'));
    await settle(tester);
    expect(find.text('沒拿到，點一下再試'), findsNothing);
    expect(find.byType(ImagePage), findsNothing);
    expect(find.byType(Image), findsWidgets);
  });
}
