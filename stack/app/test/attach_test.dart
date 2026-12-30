import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/chat/attach.dart';
import 'package:buddy_app/chat/composer.dart';
import 'package:buddy_app/link/link.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

const _on = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(caps: {'quote', 'react', 'upload'}),
);

Picked _pick(String name) => (source: '/cache/$name', name: name, mime: null);

final _field = find.descendant(of: find.byType(Composer), matching: find.byType(EditableText));

AttachDraft _draft(WidgetTester tester) => tester.widget<AttachTray>(find.byType(AttachTray).first).draft;

/// 鍵盤貼一張圖進來，等它放進輸入框。
Future<void> _paste(WidgetTester tester) async {
  final field = tester.widget<EditableText>(_field);
  await tester.runAsync(() async {
    field.contentInsertionConfiguration!.onContentInserted(
      KeyboardInsertedContent(mimeType: 'image/png', uri: 'content://kb/1', data: Uint8List.fromList([1, 2, 3])),
    );
  });
  // 等它真的放進去；電腦忙的時候固定等 0.2 秒不夠。
  final tray = find.byType(AttachTray);
  for (var i = 0; i < 100 && (tray.evaluate().isEmpty || !_draft(tester).ready); i++) {
    await tester.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 100)));
    await tester.pump();
  }
  await settle(tester);
}

void main() {
  group('還沒送出的檔案', () {
    late FakeLink link;
    late LinkModel model;
    late AttachDraft draft;
    final told = <String>[];

    setUp(() {
      link = FakeLink(state: _on);
      model = LinkModel(link);
      told.clear();
      draft = AttachDraft(model, tell: told.add);
    });

    test('一次最多 8 個，多的講一聲；同一張選兩次算兩個', () async {
      await draft.add([_pick('a.jpg'), _pick('a.jpg')]);
      expect(draft.items, hasLength(2));
      await draft.add([for (var i = 0; i < 7; i++) _pick('$i.pdf')]);
      expect(draft.items, hasLength(8));
      expect(draft.full, isTrue);
      expect(told.single, contains('最多 8 個'));
    });

    test('全部收好才算好；收的時候按 ✕，那個就不放進來、也不多講', () async {
      link.holdAttach = Completer();
      final adding = draft.add([_pick('a.jpg'), _pick('b.pdf')]);
      expect(draft.ready, isFalse);
      draft.remove(draft.items.first);
      link.holdAttach!.complete();
      await adding;
      expect(draft.ready, isTrue);
      expect([for (final item in draft.items) item.name], ['b.pdf']);
      expect(told, isEmpty);
    });

    test('太大的講清楚是哪一個，其他照收', () async {
      link.onAttach = (source, name) => name == '影片.mp4'
          ? (file: null, path: '', say: '超過 20 MB，收不下')
          : (
              file: ChatFile.of({'id': 'x', 'kind': 'file', 'name': name, 'size': 1, 'sha256': 'a' * 64}),
              path: source,
              say: '',
            );
      await draft.add([_pick('影片.mp4'), _pick('小.pdf')]);
      expect(told, ['影片.mp4：超過 20 MB，收不下']);
      expect(draft.take().single.name, '小.pdf');
      expect(draft.items, isEmpty);
    });
  });

  testWidgets('相簿：剩幾個位置就挑幾張，只剩 1 個也打得開', (tester) async {
    const channel = MethodChannel('plugins.flutter.io/image_picker');
    final asked = <String>[];
    tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(channel, (call) async {
      asked.add(call.method);
      return call.method == 'pickMultiImage' ? ['/cache/a.jpg', '/cache/b.jpg'] : '/cache/c.jpg';
    });
    addTearDown(() => tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(channel, null));

    expect([for (final pick in await fromGallery(2)) pick.source], ['/cache/a.jpg', '/cache/b.jpg']);
    expect([for (final pick in await fromGallery(1)) pick.source], ['/cache/c.jpg']);
    expect(asked, ['pickMultiImage', 'pickImage']);
  });

  testWidgets('舊的電腦：沒有「＋」，鍵盤也不收圖', (tester) async {
    await open(tester, FakeLink(state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: PcInfo(caps: {'quote'}))));
    expect(find.byType(PlusKey), findsNothing);
    expect(tester.widget<EditableText>(_field).contentInsertionConfiguration, isNull);
  });

  testWidgets('「＋」打開相簿、拍照、檔案三個', (tester) async {
    await open(tester, FakeLink(state: _on));
    await tester.tap(find.byType(PlusKey));
    await settle(tester);
    for (final label in ['相簿', '拍照', '檔案']) {
      expect(find.text(label), findsOneWidget);
    }
  });

  testWidgets('只有圖沒有字也送得出去；送出後輸入框是空的', (tester) async {
    final link = FakeLink(state: _on);
    await open(tester, link);
    await _paste(tester);
    expect(find.byType(AttachTray), findsWidgets);
    expect(link.calls.where((call) => call.startsWith('send')), isEmpty);
    await tester.tap(find.bySemanticsLabel('送出'));
    await settle(tester);
    expect(link.calls, contains('send:+貼上的圖.png'));
    expect(find.byType(AttachTray), findsNothing);
  });

  testWidgets('放進去又拿掉：什麼都不送', (tester) async {
    final link = FakeLink(state: _on);
    await open(tester, link);
    await _paste(tester);
    final draft = _draft(tester);
    await tester.tap(find.bySemanticsLabel('拿掉 貼上的圖.png'));
    await settle(tester);
    expect(draft.items, isEmpty);
    expect(link.calls.where((call) => call.startsWith('send')), isEmpty);
  });

  testWidgets('傳的時候看得到幾 %，可以不送；失敗講原因，太大的不給重送', (tester) async {
    final link = FakeLink(state: _on);
    await open(tester, link);
    await _paste(tester);
    await tester.tap(find.bySemanticsLabel('送出'));
    await settle(tester);
    final key = link.rows.last.key;
    link.emit(Sending(key, 42, 100));
    await settle(tester);
    expect(find.text('傳送中 42%'), findsOneWidget);
    await tester.tap(find.text('不送了'));
    await settle(tester);
    expect(link.calls, contains('cancel:$key'));
    final row = link.rows.last;
    link.rows = [
      ChatMessage(
        key: row.key,
        mine: true,
        kind: 'self',
        text: '',
        at: row.at,
        send: SendState.failed,
        why: 'too_big',
        extra: MessageExtra(files: row.extra.files, say: '超過 20 MB，收不下'),
      ),
    ];
    link.emit(MessagesChanged());
    await settle(tester);
    expect(find.text('沒有送出：超過 20 MB，收不下'), findsOneWidget);
    expect(find.text('重新送出'), findsNothing);
    expect(find.text('刪掉這則'), findsOneWidget);
  });
}
