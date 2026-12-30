import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/character/character.dart';
import 'package:buddy_app/chat/bubbles.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/main.dart';
import 'package:buddy_app/theme/app_icons.dart';

import 'fake_link.dart';

const _character = Character(id: 'test', name: '夥伴');

Future<LinkModel> open(WidgetTester tester, FakeLink link, {double textScale = 1}) async {
  tester.view.physicalSize = const Size(1080, 2340);
  tester.view.devicePixelRatio = 3;
  tester.platformDispatcher.textScaleFactorTestValue = textScale;
  addTearDown(tester.view.reset);
  addTearDown(tester.platformDispatcher.clearAllTestValues);
  final model = LinkModel(link);
  await tester.pumpWidget(
    BuddyApp(
      model: model,
      character: _character,
      scanner: (context, onCode) => TextButton(
        onPressed: () => onCode('buddy://pair?v=1&k=x&s=y&n=%E5%A4%A5%E4%BC%B4&a=https%3A%2F%2Fa.example'),
        child: const Text('假相機'),
      ),
    ),
  );
  await tester.pump();
  await tester.pump(const Duration(milliseconds: 600));
  return model;
}

Future<void> settle(WidgetTester tester) async {
  for (var i = 0; i < 12; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  testWidgets('沒配對：掃碼、確認名稱、配對，然後是聊天畫面', (tester) async {
    final link = FakeLink(state: const LinkInfo());
    await open(tester, link);
    await tester.tap(find.text('假相機'));
    await settle(tester);
    expect(find.text('要和「夥伴」配對嗎？'), findsOneWidget);
    expect(link.calls, isEmpty, reason: '沒按配對之前不能連');
    await tester.tap(find.widgetWithText(FilledButton, '配對'));
    await settle(tester);
    expect(link.calls.single, startsWith('pair:buddy://pair?'));
    expect(find.text('傳訊息'), findsOneWidget);
  });

  testWidgets('掃碼頁說清楚電腦上要開哪一頁、按什麼、掃哪個；字放大兩倍也不溢出', (tester) async {
    for (final scale in [1.0, 2.0]) {
      await open(tester, FakeLink(state: const LinkInfo()), textScale: scale);
      for (final words in ['127.0.0.1:15955', '${_character.name} App 配對', '產生新的 QR', '掃下面那個', '${_character.name}設定頁']) {
        expect(find.textContaining(words, findRichText: true, skipOffstage: false), findsWidgets, reason: words);
      }
      if (scale == 1.0) {
        expect(tester.getRect(find.text('貼上連結')).bottom, lessThan(780), reason: '一般字級不用捲就看得到全部');
      }
      expect(tester.takeException(), isNull);
    }
  });

  testWidgets('配對頁的名稱、網址、按鈕和電腦那邊寫的一樣', (tester) async {
    // 編譯時專案走資料夾連結，要先換回真的位置才找得到隔壁的 bridge。
    final app = Directory.current.resolveSymbolicLinksSync();
    final gateway = File('$app/../bridge/app_gateway.py').readAsStringSync();
    expect(gateway, contains(RegExp('<h1>.+ App 配對</h1>')));
    expect(gateway, contains('<button>產生新的 QR</button>'));
    expect(gateway, contains('LOCAL_PORT = "127.0.0.1", 15954, 15955'));
  });

  testWidgets('配對碼過期：說明原因，可以再掃', (tester) async {
    final link = FakeLink(state: const LinkInfo())..pairWhy = 'expired';
    await open(tester, link);
    await tester.tap(find.text('假相機'));
    await settle(tester);
    await tester.tap(find.widgetWithText(FilledButton, '配對'));
    await settle(tester);
    expect(find.textContaining('過期'), findsOneWidget);
    await tester.tap(find.text('再掃一次'));
    await settle(tester);
    expect(find.text('假相機'), findsOneWidget);
  });

  testWidgets('剪貼簿貼上別的網址：說不是配對碼', (tester) async {
    final link = FakeLink(state: const LinkInfo());
    await open(tester, link);
    tester.binding.defaultBinaryMessenger.setMockMethodCallHandler(
      SystemChannels.platform,
      (call) async => call.method == 'Clipboard.getData' ? {'text': 'https://example.com'} : null,
    );
    await tester.tap(find.text('貼上連結'));
    await settle(tester);
    expect(find.textContaining('不是配對用的 QR 碼'), findsOneWidget);
    expect(link.calls, ['notPairLink'], reason: '記一次，不帶內容');
  });

  testWidgets('送出：原字不動、先顯示待送、送到後狀態收起來', (tester) async {
    final link = FakeLink(messages: [her(1, '你回來啦')]);
    await open(tester, link);
    await tester.enterText(find.byType(EditableText).last, '  縮排也要留著\n第二行 ');
    await tester.pump();
    await tester.tap(find.byIcon(AppIcons.send));
    await settle(tester);
    expect(link.calls, contains('send:  縮排也要留著\n第二行 '));
    expect(find.text('等待送出'), findsOneWidget);
    link.rows = [
      link.rows.first,
      ChatMessage(key: 'self:0', seq: 2, mine: true, kind: 'self', text: link.rows.last.text, at: DateTime.now()),
    ];
    link.emit(MessagesChanged());
    await settle(tester);
    await settle(tester);
    expect(tester.getSize(find.byType(UserBubble)).height, lessThan(80));
    expect(find.byType(UserBubble), findsOneWidget, reason: '同一則不能變兩則');
  });

  testWidgets('鍵盤收起來之後，從別頁回來不會自己又彈出來；還開著就留著', (tester) async {
    final link = FakeLink(messages: [her(1, '嗨')]);
    await open(tester, link);
    bool typing() => tester.widget<EditableText>(find.byType(EditableText).last).focusNode.hasFocus;
    Future<void> keyboard(double height) async {
      tester.view.viewInsets = FakeViewPadding(bottom: height * tester.view.devicePixelRatio);
      await tester.pump();
      await tester.pump();
    }

    addTearDown(tester.view.resetViewInsets);
    await tester.tap(find.byType(EditableText).last);
    await keyboard(300);
    await keyboard(260);
    expect(typing(), isTrue, reason: '鍵盤只是換高度');
    await keyboard(0);
    expect(typing(), isFalse);
  });

  testWidgets('沒送出的可以重送或刪掉；太長的只能刪', (tester) async {
    ChatMessage failed(String key, String why) =>
        ChatMessage(key: key, mine: true, kind: 'self', text: key, at: DateTime.now(), send: SendState.failed, why: why);
    final link = FakeLink(messages: [failed('self:a', 'bad_request'), failed('self:b', 'too_long')]);
    await open(tester, link);
    expect(find.text('重新送出'), findsOneWidget);
    expect(find.text('太長了，收不下'), findsOneWidget);
    await tester.tap(find.text('重新送出'));
    expect(link.calls, contains('retry:self:a'));
    await tester.tap(find.descendant(of: find.widgetWithText(UserBubble, '太長了，收不下'), matching: find.text('刪掉這則')));
    await settle(tester);
    expect(find.text('太長了，收不下'), findsNothing);
  });

  testWidgets('照這樣做：按鈕文字照電腦給的，按一次送一次；過期要說', (tester) async {
    const approval = ApprovalAction(label: '✅ 照這樣做', token: 't1');
    final link = FakeLink(messages: [her(7, '我可以把檔案搬過去嗎', approval: approval)]);
    await open(tester, link);
    await tester.tap(find.text('✅ 照這樣做'));
    await settle(tester);
    expect(link.calls.where((c) => c.startsWith('approve')), ['approve:7:t1']);
    link.rows = [
      ChatMessage(
        key: 'k7',
        seq: 7,
        mine: false,
        kind: 'reply',
        text: '我可以把檔案搬過去嗎',
        at: DateTime.now(),
        approval: approval,
        approvalState: ApprovalState.expired,
      ),
    ];
    link.emit(MessagesChanged());
    await settle(tester);
    expect(find.text('這個按鈕過期了'), findsOneWidget);
    expect(find.text('✅ 照這樣做'), findsNothing);
  });

  testWidgets('不擋不改TA的話：全表情、5,000 字、網址、空白都原樣', (tester) async {
    final long = '很長的一段。' * 834;
    final texts = ['🐳🐳🐳', long, '看這個 https://example.com/a?b=1 好笑', '  前後空白  '];
    final link = FakeLink(messages: [for (var i = 0; i < texts.length; i++) her(i + 1, texts[i])]);
    await open(tester, link);
    final shown = <String>{};
    for (var i = 0; i < 80 && shown.length < texts.length; i++) {
      for (final bubble in tester.widgetList<HerBubble>(find.byType(HerBubble))) {
        shown.add(bubble.message.text);
      }
      final plain = tester
          .widgetList<Text>(find.descendant(of: find.byType(HerBubble), matching: find.byType(Text)))
          .map((t) => t.data ?? t.textSpan?.toPlainText())
          .toSet();
      expect(plain.any(texts.contains), isTrue);
      await tester.drag(find.byType(CustomScrollView), const Offset(0, 900), warnIfMissed: false);
      await tester.pump(const Duration(milliseconds: 100));
    }
    expect(shown, texts.toSet());
    expect(tester.takeException(), isNull);
  });

  testWidgets('一次來 30 則都收得下，停在最新一則', (tester) async {
    final link = FakeLink(messages: [her(0, '開頭')]);
    await open(tester, link);
    for (var i = 1; i <= 30; i++) {
      link.push(her(i, '第 $i 則'));
    }
    await settle(tester);
    await settle(tester);
    expect(find.textContaining('第 30 則'), findsOneWidget);
  });

  testWidgets('輸入中只在連著時顯示；離線時標題下寫明', (tester) async {
    final link = FakeLink(messages: [her(1, '嗨')]);
    await open(tester, link);
    link.put(const LinkInfo(status: LinkStatus.connected, name: '夥伴', typing: true));
    await settle(tester);
    expect(find.byType(TypingBubble), findsOneWidget);
    link.put(const LinkInfo(status: LinkStatus.offline, name: '夥伴', typing: true));
    await settle(tester);
    expect(find.byType(TypingBubble), findsNothing);
    expect(find.text('連不上電腦，訊息會先存著'), findsOneWidget);
  });

  testWidgets('點通知直接到那一則，舊訊息也找得到', (tester) async {
    final link = FakeLink(messages: [for (var i = 0; i < 400; i++) her(i, '第 $i 則')]);
    await open(tester, link);
    expect(find.textContaining('第 20 則'), findsNothing);
    link.emit(OpenMessage('k20'));
    await settle(tester);
    await settle(tester);
    expect(find.textContaining('第 20 則'), findsOneWidget);
  });

  testWidgets('正在看聊天才算看過：打開設定就不算', (tester) async {
    final link = FakeLink(messages: [her(1, '嗨')]);
    await open(tester, link);
    expect(link.visible, isTrue);
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    expect(link.visible, isFalse);
    expect(find.text('一直連著'), findsOneWidget);
    await tester.tap(find.byType(BackButton));
    await settle(tester);
    expect(link.visible, isTrue);
  });

  testWidgets('設定：開常駐、解除配對要先選，預設不刪對話', (tester) async {
    final link = FakeLink(messages: [her(1, '嗨')]);
    await open(tester, link);
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    await tester.tap(find.widgetWithText(SwitchListTile, '一直連著'));
    await settle(tester);
    expect(link.calls, contains('alwaysOn:true'));
    await tester.scrollUntilVisible(find.text('解除配對'), 200, scrollable: find.byType(Scrollable).last);
    await tester.ensureVisible(find.text('解除配對'));
    await settle(tester);
    await tester.tap(find.text('解除配對'));
    await settle(tester);
    expect(link.calls.where((c) => c.startsWith('unpair')), isEmpty);
    await tester.tap(find.text('解除，留著對話'));
    await settle(tester);
    expect(link.calls, contains('unpair:false'));
    expect(find.text('假相機'), findsOneWidget);
  });

  testWidgets('電腦說沒配對：對話留著，給重新掃描', (tester) async {
    final link = FakeLink(
      state: const LinkInfo(status: LinkStatus.rejected, name: '夥伴'),
      messages: [her(1, '之前的話')],
    );
    await open(tester, link);
    expect(find.text('之前的話'), findsOneWidget);
    expect(find.text('重新掃描'), findsOneWidget);
  });

  testWidgets('還沒配對、點配對連結打開：直接問要不要配對，不開相機', (tester) async {
    final link = FakeLink(state: const LinkInfo());
    final model = LinkModel(link);
    var cameras = 0;
    link.emit(OpenPairLink('buddy://pair?v=1&k=x&s=y&n=%E5%A4%A5%E4%BC%B4&a=https%3A%2F%2Fb.example'));
    await tester.pump();
    await tester.pumpWidget(
      BuddyApp(
        model: model,
        character: _character,
        scanner: (_, _) {
          cameras++;
          return const SizedBox.shrink();
        },
      ),
    );
    await settle(tester);
    expect(find.text('要和「夥伴」配對嗎？'), findsOneWidget);
    expect(cameras, 0);
    await tester.tap(find.text('取消'));
    await settle(tester);
    expect(cameras, greaterThan(0), reason: '取消就回去掃描');
  });

  testWidgets('系統字放大：兩個人說的話都跟著放大', (tester) async {
    ChatMessage said(bool mine, String text) =>
        ChatMessage(key: text, mine: mine, kind: 'chat', text: text, at: DateTime(2026, 12, 25, 9));
    await open(tester, FakeLink(messages: [said(true, '早安'), said(false, '你也早')]), textScale: 1.5);
    for (final words in ['早安', '你也早']) {
      final line = tester.widget<RichText>(find.descendant(of: find.text(words), matching: find.byType(RichText)).first);
      expect(line.textScaler.scale(16), 24, reason: words);
    }
  });

  group('配對過又用相機掃到新的配對碼', () {
    const pairLink = 'buddy://pair?v=1&k=x&s=y&n=%E6%96%B0%E9%9B%BB%E8%85%A6&a=https%3A%2F%2Fb.example';
    final page = find.text('配對電腦');

    testWidgets('App 剛被打開、聊天還沒出來：聊天一出來就問', (tester) async {
      final link = FakeLink();
      final model = LinkModel(link);
      link.emit(OpenPairLink(pairLink));
      await tester.pump();
      expect(model.pairLink.value, pairLink);
      await tester.pumpWidget(BuddyApp(model: model, character: _character));
      await settle(tester);
      expect(page, findsOneWidget);
      expect(find.textContaining('新電腦'), findsWidgets);
      expect(link.calls.where((c) => c.startsWith('pair:')), isEmpty);
    });

    testWidgets('開著別的頁面：先收掉再問；連掃兩次只有一頁', (tester) async {
      final link = FakeLink();
      await open(tester, link);
      final navigator = tester.state<NavigatorState>(find.byType(Navigator).first);
      navigator.push(MaterialPageRoute<void>(builder: (_) => const Text('別的頁面')));
      await settle(tester);
      link.emit(OpenPairLink(pairLink));
      await settle(tester);
      link.emit(OpenPairLink(pairLink));
      await settle(tester);
      expect(page, findsOneWidget);
      expect(find.text('別的頁面', skipOffstage: false), findsNothing);
      navigator.pop();
      await settle(tester);
      expect(find.text('配對電腦', skipOffstage: false), findsNothing);
      link.emit(OpenPairLink(pairLink));
      await settle(tester);
      expect(page, findsOneWidget);
    });
  });

  testWidgets('字放大兩倍也不溢出', (tester) async {
    final link = FakeLink(
      messages: [
        her(1, '放大字', approval: const ApprovalAction(label: '✅ 照這樣做', token: 't')),
        ChatMessage(key: 'self:x', mine: true, kind: 'self', text: '我也是', at: DateTime.now(), send: SendState.failed),
      ],
    );
    await open(tester, link, textScale: 2);
    expect(tester.takeException(), isNull);
  });
}
