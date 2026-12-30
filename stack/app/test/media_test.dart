import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_linkify/flutter_linkify.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/chat/attach.dart';
import 'package:buddy_app/chat/composer.dart';
import 'package:buddy_app/chat/link_card.dart';
import 'package:buddy_app/chat/voice_bubble.dart';
import 'package:buddy_app/chat/voice_player.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/theme/theme.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

const _on = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(caps: {'quote', 'react', 'upload', 'voice', 'link_preview', 'map'}),
);

final _hash = 'ab' * 32;

/// 不出聲的播放器：記得放了什麼。
class _Voice extends VoicePlayer {
  final asked = <String>[];
  bool works = true;
  bool on = false;

  @override
  bool isOn(String sha256) => on;
  @override
  bool isPlaying(String sha256) => on;
  @override
  Duration get at => const Duration(seconds: 3);
  @override
  Duration get length => const Duration(seconds: 7);

  @override
  Future<bool> toggle(String sha256, String path) async {
    asked.add(path);
    on = works && !on;
    notifyListeners();
    return works;
  }
}

Map<String, Object?> _card({String? image, List<String> lines = const ['貓不小心按出一首歌。']}) => {
  'kind': 'link',
  'title': '一隻貓坐在鋼琴上',
  'image': image,
  'image_sha256': image == null ? null : _hash,
  'image_size': image == null ? null : 10,
  'footer': '新聞網',
  'sections': [
    {
      'title': '',
      'lines': lines,
      'actions': [
        {'type': 'link', 'label': '打開', 'url': 'https://example.com/cat'},
      ],
    },
  ],
};

void main() {
  group('語音', () {
    final file = ChatFile.of({'id': 'v1', 'kind': 'voice', 'name': '語音.m4a', 'size': 9, 'sha256': _hash, 'secs': 7})!;

    Future<void> show(WidgetTester tester, FakeLink link, FileStore store, _Voice voice) => tester.pumpWidget(
      MaterialApp(
        theme: buildAppTheme(Brightness.light),
        home: Scaffold(
          body: Center(child: VoiceBubble(file: file, store: store, voice: voice, onMenu: () {})),
        ),
      ),
    );

    testWidgets('看到就先拿好；按一下放，再按一下停', (tester) async {
      final link = FakeLink(state: _on)..files['v1'] = '/x/v1';
      final store = FileStore(link.file), voice = _Voice();
      await show(tester, link, store, voice);
      await tester.pump();
      expect(link.calls, ['file:v1']);
      expect(find.text('0:07'), findsOneWidget);
      await tester.tap(find.bySemanticsLabel(RegExp('聽這段語音')));
      await tester.pump();
      await tester.pump();
      expect(voice.asked, ['/x/v1']);
      expect(find.text('0:03'), findsOneWidget);
      expect(find.bySemanticsLabel(RegExp('^停')), findsOneWidget);
      await tester.tap(find.byIcon(AppIcons.mediaPause));
      await tester.pump();
      await tester.pump();
      expect(voice.asked, hasLength(2));
      await tester.pumpAndSettle();
    });

    testWidgets('拿不到講原因，點了再試；放不出來也講', (tester) async {
      final link = FakeLink(state: _on);
      final store = FileStore(link.file), voice = _Voice()..works = false;
      await show(tester, link, store, voice);
      await tester.pump();
      expect(find.text('沒拿到，點一下再試'), findsOneWidget);
      link.files['v1'] = '/x/v1';
      await tester.tap(find.byType(VoiceBubble));
      await tester.pump();
      await tester.pump();
      expect(link.calls, ['file:v1', 'file:v1']);
      expect(find.textContaining('放不出來'), findsOneWidget);
      await tester.pumpAndSettle(const Duration(seconds: 1));
    });
  });

  group('網址卡和地圖', () {
    final opened = <String>[];
    setUp(() {
      opened.clear();
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(
        const MethodChannel('plugins.flutter.io/url_launcher'),
        (call) async {
          opened.add((call.arguments as Map)['url'] as String);
          return true;
        },
      );
    });

    testWidgets('卡在字下面，字照樣在；整張按下去就是打開', (tester) async {
      final link = FakeLink(state: _on)..rows = [her(1, '你看 https://example.com/cat', extra: {'card': _card()})];
      await open(tester, link);
      expect(find.textContaining('你看'), findsOneWidget);
      expect(find.text('新聞網'), findsOneWidget);
      final text = tester.getBottomLeft(find.textContaining('你看')).dy;
      expect(tester.getTopLeft(find.byType(LinkCardView)).dy, greaterThan(text));
      await tester.tap(find.text('一隻貓坐在鋼琴上'));
      await settle(tester);
      expect(opened, ['https://example.com/cat']);
    });

    testWidgets('圖拿不到就只剩字，不佔一塊空的', (tester) async {
      final link = FakeLink(state: _on)..rows = [her(1, '你看', extra: {'card': _card(image: 'f_u1')})];
      await open(tester, link);
      expect(link.calls, contains('file:f_u1'));
      expect(tester.getSize(find.byType(LinkCardView)).height, lessThan(130));
    });

    testWidgets('地圖按了才開，店名有空格和符號也對', (tester) async {
      final link = FakeLink(state: _on)
        ..rows = [
          her(1, '去這家', extra: {
            'map': {'q': '老王 麵店&二店', 'label': '老王麵店'},
          }),
        ];
      await open(tester, link);
      expect(opened, isEmpty);
      await tester.tap(find.text('在地圖打開 老王麵店'));
      await settle(tester);
      expect(opened, ['geo:0,0?q=${Uri.encodeComponent('老王 麵店&二店')}']);
    });
  });

  testWidgets('網址後面的中文標點不算網址，網址裡的中文字照留', (tester) async {
    final opened = <String>[];
    final texts = {
      '你說「https://example.com/」': ['https://example.com/'],
      '看 https://example.com/貓。還有（https://example.com/b?x=1）喔': ['https://example.com/貓', 'https://example.com/b?x=1'],
      'https://example.com/a, 好': ['https://example.com/a,'],
      '沒有網址，只有標點。': <String>[],
    };
    final link = FakeLink(messages: [for (final (i, text) in texts.keys.indexed) her(i + 1, text)]);
    await open(tester, link);
    for (final text in tester.widgetList<Linkify>(find.byType(Linkify))) {
      final parts = text.linkifiers.single.parse([TextElement(text.text)], text.options);
      opened.addAll([for (final part in parts) if (part is UrlElement) part.url]);
      expect(parts.map((part) => part.text).join(), text.text, reason: '一個字都不少');
      expect(opened, texts[text.text]);
      opened.clear();
    }
    expect(find.byType(Linkify), findsNWidgets(texts.length));
  });

  group('從別的 App 分享進來', () {
    String draft(WidgetTester tester) => tester.widget<Composer>(find.byType(Composer)).controller.text;

    testWidgets('停在輸入框，按了送出才走；打到一半的字還在', (tester) async {
      final link = FakeLink(state: _on);
      await open(tester, link);
      await tester.enterText(find.descendant(of: find.byType(Composer), matching: find.byType(EditableText)), '你看');
      link.emit(Shared('https://example.com/a', [(source: 'content://m/1', name: 'a.jpg', mime: 'image/jpeg')]));
      await settle(tester);
      expect(draft(tester), '你看\nhttps://example.com/a');
      expect(link.calls, contains('attach:a.jpg'));
      expect(link.calls.where((call) => call.startsWith('send')), isEmpty);
      await tester.tap(find.bySemanticsLabel('送出'));
      await settle(tester);
      expect(link.calls, contains('send:你看\nhttps://example.com/a+a.jpg'));
    });

    testWidgets('小選單開著時分享進來：選單收掉，看得到輸入框', (tester) async {
      final link = FakeLink(state: _on, messages: [her(1, '哈囉')]);
      await open(tester, link);
      await tester.longPress(find.text('哈囉'));
      await settle(tester);
      expect(find.text('複製'), findsOneWidget);
      link.emit(Shared('看這個', const []));
      await settle(tester);
      expect(find.text('複製'), findsNothing);
      expect(draft(tester), '看這個');
    });

    testWidgets('改變主意：拿掉檔案、清掉字，什麼都沒送', (tester) async {
      final link = FakeLink(state: _on);
      await open(tester, link);
      link.emit(Shared('', [(source: 'content://m/1', name: 'a.jpg', mime: null)]));
      await settle(tester);
      await tester.tap(find.bySemanticsLabel('拿掉 a.jpg'));
      await settle(tester);
      expect(find.byType(AttachTray), findsNothing);
      expect(link.calls.where((call) => call.startsWith('send')), isEmpty);
    });

    testWidgets('電腦還不能收檔案：字放進去，檔案講一聲', (tester) async {
      final link = FakeLink(
        state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: PcInfo(caps: {'quote'})),
      );
      await open(tester, link);
      link.emit(Shared('看這個', [(source: 'content://m/1', name: 'a.jpg', mime: null)]));
      await settle(tester);
      expect(draft(tester), '看這個');
      expect(find.textContaining('還不能收檔案'), findsOneWidget);
      expect(link.calls.where((call) => call.startsWith('attach')), isEmpty);
    });
  });
}
