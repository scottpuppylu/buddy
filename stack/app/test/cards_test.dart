import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/chat/card.dart';
import 'package:buddy_app/chat/markdown.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/theme/app_icons.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

const _pc = PcInfo(
  caps: {'action', 'react', 'view_get', 'quote', 'edit', 'card', 'expires_at'},
  views: {'console': '控制台', 'remind': '提醒清單'},
);
const _on = LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: _pc);

Map<String, Object?> _button(String type, String label, {Map<String, Object?> more = const {}}) => {
  'type': type,
  'label': label,
  'token': 't-$label',
  'state': 'ready',
  ...more,
};

Future<void> _menu(WidgetTester tester, String text) async {
  await tester.longPress(find.text(text));
  await settle(tester);
}

void main() {
  testWidgets('按鈕：不認得的略過，其他照畫；連點兩下只送一次；confirm 先問', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '要我怎麼做',
          extra: {
            'actions': [
              _button('say', '說說看'),
              _button('hologram', '看不懂的'),
              _button('command', '清掉', more: {'confirm': '真的要清掉嗎？', 'style': 'danger'}),
            ],
          },
        ),
      ],
    );
    await open(tester, link);
    expect(find.text('看不懂的'), findsNothing);
    link.hold = Completer();
    await tester.tap(find.text('說說看'));
    await tester.tap(find.text('說說看'), warnIfMissed: false);
    await tester.pump(const Duration(milliseconds: 100));
    await tester.tap(find.text('說說看'), warnIfMissed: false);
    link.hold!.complete();
    link.hold = null;
    await settle(tester);
    expect(link.acted.map((a) => a.$2), ['t-說說看']);

    await tester.tap(find.text('清掉'));
    await settle(tester);
    expect(find.text('真的要清掉嗎？'), findsOneWidget);
    await tester.tap(find.text('先不要'));
    await settle(tester);
    expect(link.acted, hasLength(1), reason: '取消就不送');
    await tester.tap(find.text('清掉'));
    await settle(tester);
    await tester.tap(find.widgetWithText(TextButton, '清掉'));
    await settle(tester);
    expect(link.acted, hasLength(2));
  });

  test('選了一顆 choice，其他鎖住；同一則的別種按鈕不受影響；過期、30 秒沒結果', () {
    final now = DateTime(2026, 12, 25, 12);
    final actions = CardAction.listOf([
      _button('choice', '甲'),
      _button('choice', '乙'),
      _button('command', '丙'),
      _button('command', '丁', more: {'expires_at': now.millisecondsSinceEpoch ~/ 1000 - 1}),
    ]);
    ActLook look(int i, Map<String, Act> acts) => lookOf(actions[i], acts, actions, now);
    expect([for (var i = 0; i < 4; i++) look(i, {})], [ActLook.ready, ActLook.ready, ActLook.ready, ActLook.expired]);
    final chosen = {'t-甲': Act(id: '1', state: ActState.done, at: now)};
    expect([for (var i = 0; i < 3; i++) look(i, chosen)], [ActLook.done, ActLook.off, ActLook.ready]);
    Map<String, Act> sent(int seconds) => {
      't-丙': Act(
        id: '1',
        state: ActState.sent,
        at: now.subtract(Duration(seconds: seconds)),
      ),
    };
    expect(look(2, sent(5)), ActLook.waiting);
    expect(look(2, sent(31)), ActLook.ready, reason: '等不到就能再按');
  });

  testWidgets('等不到結果再按，用同一個編號', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '好了跟你說',
          extra: {
            'actions': [_button('command', '重開')],
            'acts': {
              't-重開': {'id': 'first', 'state': 'sent', 'at': DateTime.now().millisecondsSinceEpoch ~/ 1000 - 60},
            },
          },
        ),
      ],
    );
    await open(tester, link);
    await tester.tap(find.text('重開'));
    await settle(tester);
    expect(link.acted.single.$3, 'first');
  });

  testWidgets('卡片：有卡就不重複畫文字；填字有上限、空白不送；下拉選了送 value', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '這是給舊版看的字',
          extra: {
            'card': {
              'title': '今天的狀態',
              'sections': [
                {
                  'title': '顯示卡',
                  'lines': ['在用本機模型', '晚上 11 點會休息'],
                  'actions': [
                    _button('input', '記一句', more: {'title': '要記什麼', 'hint': '一句就好', 'max': 5}),
                    _button(
                      'select',
                      '模型',
                      more: {
                        'options': [
                          {'value': 'a', 'label': '小的', 'chosen': true},
                          {'value': 'b', 'label': '大的'},
                        ],
                      },
                    ),
                  ],
                },
              ],
              'footer': '剛剛更新',
            },
          },
        ),
      ],
    );
    await open(tester, link);
    expect(find.text('這是給舊版看的字'), findsNothing);
    expect(find.text('在用本機模型'), findsOneWidget);
    expect(find.text('模型：小的'), findsOneWidget);

    await tester.tap(find.text('記一句'));
    await settle(tester);
    expect(find.text('要記什麼'), findsOneWidget);
    await tester.tap(find.text('好了'));
    await settle(tester);
    expect(link.acted, isEmpty, reason: '空的不送');
    await tester.enterText(find.byType(EditableText).last, '一二三四五六七');
    await tester.pump();
    await tester.tap(find.text('好了'));
    await settle(tester);
    expect(link.acted.single.$4, '一二三四五');

    await tester.tap(find.text('模型：小的'));
    await settle(tester);
    await tester.tap(find.text('大的'));
    await settle(tester);
    expect(link.acted.last.$4, 'b');
  });

  testWidgets('下拉選過之後寫的是剛選的那個', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '用哪個',
          extra: {
            'actions': [
              _button(
                'select',
                '模型',
                more: {
                  'options': [
                    {'value': 'a', 'label': '小的', 'chosen': true},
                    {'value': 'b', 'label': '大的'},
                  ],
                },
              ),
            ],
            'acts': {
              't-模型': {'id': '1', 'state': 'done', 'at': 1, 'value': 'b'},
            },
          },
        ),
      ],
    );
    await open(tester, link);
    expect(find.text('模型：大的'), findsOneWidget);
  });

  testWidgets('按下去電腦說不行：把原因講出來', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '開嗎',
          extra: {
            'actions': [_button('command', '開')],
          },
        ),
      ],
    )..onAct = (_, id) => ActReply(id: id, state: ActState.expired, say: '這顆按鈕過期了，再叫一次。');
    await open(tester, link);
    await tester.tap(find.text('開'));
    await settle(tester);
    expect(find.text('這顆按鈕過期了，再叫一次。'), findsOneWidget);
    await tester.pump(const Duration(seconds: 5));
  });

  testWidgets('長按：表情、引用、複製、分享；自己的可以再送一次', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '晚上吃麵好不好',
          extra: {
            'actions': [_button('feedback', '👎 不太對')],
            'mine': null,
          },
        ),
        ChatMessage(key: 'me', seq: 2, mine: true, kind: 'self', text: '好啊', at: DateTime.now()),
      ],
    );
    await open(tester, link);
    expect(find.text('👎 不太對'), findsNothing, reason: '評分只放在長按選單');
    await _menu(tester, '晚上吃麵好不好');
    expect(find.text('👎 不太對'), findsOneWidget);
    expect(find.text('再送一次'), findsNothing);
    await tester.tap(find.text('❤️'));
    await settle(tester);
    expect(link.calls.last, 'react:k1:❤️:true');

    await _menu(tester, '晚上吃麵好不好');
    await tester.tap(find.text('引用'));
    await settle(tester);
    expect(find.byIcon(AppIcons.quote), findsOneWidget);
    await tester.enterText(find.byType(EditableText).last, '牛肉麵');
    await tester.pump();
    await tester.tap(find.byIcon(AppIcons.send));
    await settle(tester);
    expect(link.calls.last, 'send:牛肉麵>k1');
    expect(find.byIcon(AppIcons.quote), findsNothing, reason: '送出就收起引用');

    await _menu(tester, '好啊');
    expect(find.text('❤️'), findsNothing);
    await tester.tap(find.text('分享'));
    await settle(tester);
    expect(link.calls.last, 'share:好啊');
    await _menu(tester, '好啊');
    await tester.tap(find.text('再送一次'));
    await settle(tester);
    expect(link.calls.last, 'send:好啊');
  });

  testWidgets('往右滑就是引用；舊電腦不能引用，滑了沒反應、選單也沒有', (tester) async {
    await open(tester, FakeLink(state: _on, messages: [her(1, '滑我')]));
    await tester.drag(find.text('滑我'), const Offset(140, 0));
    await settle(tester);
    expect(find.byIcon(AppIcons.quote), findsOneWidget);

    await tester.pumpWidget(const SizedBox());
    await open(
      tester,
      FakeLink(
        state: const LinkInfo(status: LinkStatus.connected, name: '夥伴'),
        messages: [her(1, '滑我')],
      ),
    );
    await settle(tester);
    expect(find.byIcon(AppIcons.quote), findsNothing);
    await tester.drag(find.text('滑我'), const Offset(140, 0));
    await settle(tester);
    await _menu(tester, '滑我');
    expect(find.text('引用'), findsNothing);
    expect(find.text('❤️'), findsNothing);
    expect(find.text('複製'), findsOneWidget);
  });

  testWidgets('Markdown 只在電腦標明時排版；外面的圖不抓', (tester) async {
    const md = '| 項目 | 結果 |\n|---|---|\n| 測試 | 過 |\n\n![圖](https://example.com/a.png)\n\n```dart\nfinal a = 1;\n```';
    await open(
      tester,
      FakeLink(
        state: _on,
        messages: [
          her(1, '**原樣**'),
          her(2, md, extra: {'format': 'md'}),
        ],
      ),
    );
    expect(find.text('**原樣**'), findsOneWidget);
    expect(find.byType(MarkdownBody), findsOneWidget);
    expect(find.byType(Table), findsOneWidget);
    expect(find.byType(Image).evaluate().map((e) => (e.widget as Image).image).whereType<NetworkImage>(), isEmpty);
    expect(tester.takeException(), isNull);
  });

  testWidgets('連著但電腦一直在忙：等久了也能設期限，剛送出時不出現', (tester) async {
    ChatMessage waiting(String key, Duration ago) => ChatMessage(
      key: key,
      mine: true,
      kind: 'self',
      text: key,
      at: DateTime.now().subtract(ago),
      send: SendState.waiting,
    );
    final link = FakeLink(state: _on, messages: [waiting('new', Duration.zero)]);
    await open(tester, link);
    expect(find.text('等待送出'), findsOneWidget);
    expect(find.text('設期限'), findsNothing);
    await tester.pumpWidget(const SizedBox());
    await open(tester, FakeLink(state: _on, messages: [waiting('old', const Duration(seconds: 11))]));
    expect(find.text('設期限'), findsOneWidget);
  });

  testWidgets('沒連上時可以設期限；過時的照樣送出會當新的一句', (tester) async {
    final link = FakeLink(
      state: const LinkInfo(status: LinkStatus.offline, name: '夥伴', pc: _pc),
      messages: [
        ChatMessage(
          key: 'late',
          mine: true,
          kind: 'self',
          text: '五點前幫我關電腦',
          at: DateTime.now(),
          send: SendState.failed,
          why: 'expired',
        ),
        ChatMessage(key: 'w', mine: true, kind: 'self', text: '等一下說', at: DateTime.now(), send: SendState.waiting),
      ],
    );
    await open(tester, link);
    expect(find.text('過時，沒送'), findsOneWidget);
    await tester.tap(find.text('設期限'));
    await settle(tester);
    await tester.tap(find.text('1 小時'));
    await settle(tester);
    expect(link.calls.last, 'expire:w:set');
    await tester.tap(find.text('照樣送出'));
    await settle(tester);
    expect(link.calls.sublist(link.calls.length - 2), ['send:五點前幫我關電腦', 'discard:late']);
  });

  testWidgets('打開一張卡：連不上能再試；做完的結果寫在下面', (tester) async {
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '看這裡',
          extra: {
            'actions': [
              {'type': 'open', 'label': '打開控制台', 'view': 'console'},
            ],
          },
        ),
      ],
    );
    await open(tester, link);
    await tester.tap(find.text('打開控制台'));
    await settle(tester);
    expect(find.text('控制台'), findsOneWidget);
    expect(find.text('電腦現在連不上。'), findsOneWidget);
    link.views['console'] = ViewCard(
      key: 'view:console',
      card: MessageCard.of({
        'title': '狀態',
        'sections': [
          {
            'lines': ['都正常'],
            'actions': [_button('command', '重新檢查')],
          },
        ],
      }),
    );
    link.onAct = (_, id) => ActReply(id: id, state: ActState.sent);
    await tester.tap(find.text('再試一次'));
    await settle(tester);
    expect(find.text('都正常'), findsOneWidget);
    link.hold = Completer();
    await tester.tap(find.text('重新檢查'));
    await tester.pump(const Duration(milliseconds: 300));
    link.emit(
      ViewChanged(
        ViewUpdate(
          key: 'view:console',
          actId: link.acted.single.$3,
          result: const ActionResult(text: '檢查好了'),
        ),
      ),
    );
    await settle(tester);
    expect(find.text('檢查好了'), findsOneWidget);
    link.hold!.complete();
    await settle(tester);
    expect(find.byType(CircularProgressIndicator), findsNothing, reason: '結果比回覆先到，不再轉圈');
    // 拉過頭放手，要回到原來的樣子（留著拉長的樣子，標題會被切掉）。
    await tester.timedDrag(find.text('都正常'), const Offset(0, -500), const Duration(milliseconds: 300));
    await settle(tester);
    expect(find.byType(StretchingOverscrollIndicator), findsNothing);
    expect(find.byType(GlowingOverscrollIndicator), findsNothing);
  });

  testWidgets('一張長卡：結果看得到；換了卡從頭看、舊的結果不留；重新整理不疊一頁', (tester) async {
    Map<String, Object?> long(String title, String button) => {
      'title': title,
      'sections': [
        {
          'lines': [for (var i = 0; i < 60; i++) '$title 第 $i 行'],
        },
        {
          'actions': [
            _button('command', button),
            {'type': 'open', 'label': '重新整理', 'view': 'memory'},
          ],
        },
      ],
    };
    final link = FakeLink(
      state: _on,
      messages: [
        her(
          1,
          '看這裡',
          extra: {
            'actions': [
              {'type': 'open', 'label': '記憶', 'view': 'memory'},
            ],
          },
        ),
      ],
    )..views['memory'] = ViewCard(key: 'view:memory', card: MessageCard.of(long('🧠 記憶', '找一找')));
    link.onAct = (_, id) => ActReply(id: id, state: ActState.sent);
    void update(ViewUpdate update) => link.emit(ViewChanged(update));
    await open(tester, link);
    await tester.tap(find.text('記憶'));
    await settle(tester);
    expect(find.text('🧠 記憶'), findsNothing, reason: '上面已經寫了「記憶」');

    await tester.scrollUntilVisible(find.text('找一找'), 400, scrollable: find.byType(Scrollable).last);
    await settle(tester);
    await tester.tap(find.text('找一找'));
    await tester.pump(const Duration(milliseconds: 300));
    update(
      ViewUpdate(
        key: 'view:memory',
        actId: link.acted.single.$3,
        result: const ActionResult(text: '認不出這個'),
      ),
    );
    await settle(tester);
    expect(find.text('認不出這個').hitTestable(), findsOneWidget, reason: '卡片再長，按完也看得到');

    // 同一張重畫：留在原來的地方，結果也還在。
    update(ViewUpdate(key: 'view:memory', card: MessageCard.of(long('🧠 記憶', '再找一次'))));
    await settle(tester);
    expect(find.text('再找一次').hitTestable(), findsOneWidget);
    expect(find.text('認不出這個'), findsOneWidget);

    // 再按一顆，這次換成另一張卡。
    await tester.tap(find.text('再找一次'));
    await tester.pump(const Duration(milliseconds: 300));
    update(ViewUpdate(key: 'view:memory', card: MessageCard.of(long('找到 60 條', '回去'))));
    await settle(tester);
    expect(find.text('找到 60 條').hitTestable(), findsOneWidget, reason: '從頭看起');
    expect(find.text('認不出這個'), findsNothing, reason: '那是上一次的');

    await tester.scrollUntilVisible(find.text('重新整理'), 400, scrollable: find.byType(Scrollable).last);
    await settle(tester);
    await tester.tap(find.text('重新整理'));
    await settle(tester);
    expect(find.text('找到 60 條'), findsNothing);
    await tester.tap(find.byType(BackButton));
    await settle(tester);
    expect(find.text('看這裡'), findsOneWidget, reason: '回一次就到聊天');
  });
}
