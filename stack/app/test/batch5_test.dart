import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/link/acts.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/pages/postcards_page.dart';
import 'package:buddy_app/pages/work_page.dart';
import 'package:buddy_app/settings/quiet_sheet.dart';
import 'package:buddy_app/theme/theme.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';
import 'files_test.dart' show file;

const on = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(caps: {'work', 'helpers', 'postcards', 'acts'}),
);

int ago(Duration time) => DateTime.now().subtract(time).millisecondsSinceEpoch ~/ 1000;

Map<String, Object?> work(String id, String state, String text, {Map<String, Object?> more = const {}}) => {
  'id': id,
  'state': state,
  'text': text,
  'at': ago(const Duration(minutes: 5)),
  'from': 'app',
  'why': '',
  'due': 0,
  'can': <String>[],
  'steps': <String>[],
  'helpers': <Object>[],
  ...more,
};

/// 假電腦的「交代的事」：一件正在做（兩個幫手）、一件等著、一件沒做成、25 件做完，做完的分兩頁。
({FakeLink link, List<Map<String, Object?>> acts, Map<String, String> states}) workLink() {
  final acts = <Map<String, Object?>>[];
  final states = {'w1': 'doing', 'h1': 'doing', 'h2': 'doing'};
  final link = FakeLink(state: on);
  link.answers['work'] = (body) => {
    'ok': true,
    'more': body['before'] == '',
    'next': body['before'] == '' ? 'p2' : '',
    'items': body['before'] == ''
        ? [
            work('w1', states['w1']!, '比較三台除濕機', more: {
              if (states['w1'] == 'doing') 'can': ['cancel', 'due'],
              'steps': ['上網查'],
              'helpers': [
                for (final (id, name) in [('h1', '查價錢'), ('h2', '找評價')])
                  {
                    'id': id,
                    'name': name,
                    'doing': '看了 3 家',
                    'state': states[id],
                    'can': [if (states[id] == 'doing') 'stop'],
                  },
              ],
            }),
            work('w2', 'waiting', '照片分資料夾', more: {'can': ['cancel', 'due'], 'due': ago(const Duration(hours: 1))}),
            work('w3', 'failed', '查高鐵', more: {'why': '模型那邊等太久沒回', 'can': ['retry', 'due']}),
            for (var i = 0; i < 17; i++) work('d$i', 'done', '做完的第 $i 件'),
          ]
        : [for (var i = 17; i < 25; i++) work('d$i', 'done', '做完的第 $i 件')],
  };
  link.answers['work_act'] = (body) {
    acts.add(body);
    if (body['op'] == 'stop') states[body['helper']! as String] = 'stopped';
    if (body['op'] == 'cancel') states['w1'] = 'cancelled';
    return {'ok': true, 'say': '收到了。'};
  };
  return (link: link, acts: acts, states: states);
}

/// 三張明信片；第 2 張收藏過、看過。
FakeLink cardLink({List<ChatMessage>? messages, FakeLink? on_, List<String>? words, Map<String, Object?>? Function(String id)? image}) {
  final link = on_ ?? FakeLink(state: on, messages: messages);
  final cards = {
    for (final id in ['3', '2', '1'])
      id: {
        'id': id,
        'at': ago(Duration(days: 4 - int.parse(id))),
        'text': words == null ? '第 $id 張明信片的字' : words[int.parse(id) - 1],
        'about': '滑脆看到的',
        'image': image == null ? (id == '3' ? file('c3', kind: 'image') : null) : image(id),
        'kept': id == '2',
        'read': id == '2',
      },
  };
  link.answers['postcards'] = (body) => {
    'ok': true,
    'more': false,
    'next': '',
    'unread': cards.values.where((card) => card['read'] == false).length,
    'items': [
      for (final card in cards.values)
        if (body['kept'] != true || card['kept'] == true) {...card},
    ],
  };
  link.answers['postcard_act'] = (body) {
    cards[body['card']]!.addAll(switch (body['op']) {
      'keep' => {'kept': true, 'read': true},
      'unkeep' => {'kept': false},
      _ => {'read': true},
    });
    return {'ok': true, 'say': body['op'] == 'keep' ? '收進手帳了。' : ''};
  };
  return link;
}

Future<void> openPlace(WidgetTester tester, String label) async {
  await tester.tap(find.byTooltip('控制台'));
  await settle(tester);
  await tester.tap(find.text(label));
  await settle(tester);
}

List<Map<String, Object?>> asked(FakeLink link, String path) => [
  for (final (where, body) in link.asked)
    if (where == path) body,
];

void main() {
  testWidgets('交代的事：分格、原因、按鈕只照 can、只停一個幫手', (tester) async {
    final at = workLink();
    await open(tester, at.link);
    await openPlace(tester, '交代的事');
    expect(find.text('正在做'), findsOneWidget);
    expect(find.text('等著做'), findsOneWidget);
    expect(find.textContaining('期限過了'), findsOneWidget, reason: '等著做的那件過期了');
    expect(find.text('做到目前為止'), findsOneWidget);
    expect(find.text('停下來'), findsNWidgets(2));
    await tester.tap(find.text('停下來').first);
    await settle(tester);
    expect((at.acts.single['op'], at.acts.single['work'], at.acts.single['helper']), ('stop', 'w1', 'h1'));
    expect(find.text('停下來'), findsOneWidget, reason: '另一個幫手照做');
    expect(find.textContaining('停下來了'), findsOneWidget);

    await tester.tap(find.text('沒做成'));
    await settle(tester);
    expect(find.textContaining('模型那邊等太久沒回'), findsOneWidget);
    expect(find.text('不用做了'), findsNothing, reason: 'can 裡沒有 cancel');
    await tester.tap(find.text('再請TA做一次'));
    await settle(tester);
    expect(at.acts.last['op'], 'retry');

    await tester.tap(find.text('做完'));
    await settle(tester);
    expect(find.text('設期限'), findsNothing);
    await tester.scrollUntilVisible(find.text('做完的第 24 件'), 400, scrollable: find.byType(Scrollable).last);
    expect(asked(at.link, 'work').map((body) => body['before']), contains('p2'));
  });

  testWidgets('TA停下來問他的在「還沒做完」，不是紅色驚嘆號；做完又順口問的在「做完」', (tester) async {
    final link = FakeLink(state: on);
    link.answers['work'] = (_) => {
      'ok': true,
      'more': false,
      'next': '',
      'items': [
        work('a', 'asking', '比較三家咖啡館', more: {'why': '在等你回', 'can': ['cancel', 'due']}),
        work('b', 'done', '看收據', more: {'why': 'TA回你了，最後問了一句'}),
      ],
    };
    await open(tester, link);
    await openPlace(tester, '交代的事');
    expect(find.text('還沒做完 1'), findsOneWidget);
    expect(find.text('TA停下來問你'), findsOneWidget);
    expect(find.text('在等你回'), findsOneWidget);
    expect(find.byIcon(AppIcons.error), findsNothing);
    expect(find.text('再請TA做一次'), findsNothing);
    final before = asked(link, 'work').length;
    await tester.pump(WorkPage.every * 3);
    expect(asked(link, 'work'), hasLength(before), reason: '在等他，不用一直問');
    await tester.tap(find.text('沒做成'));
    await settle(tester);
    expect(find.text('沒有沒做成的事。'), findsOneWidget);
    await tester.tap(find.text('做完'));
    await settle(tester);
    expect(find.text('TA回你了，最後問了一句'), findsOneWidget);
    expect(find.byIcon(AppIcons.error), findsNothing);
  });

  testWidgets('取消先問一次；設期限送秒數，拿掉送 0', (tester) async {
    final at = workLink();
    await open(tester, at.link);
    await openPlace(tester, '交代的事');
    await tester.tap(find.text('不用做了').first);
    await settle(tester);
    await tester.tap(find.text('繼續做'));
    await settle(tester);
    expect(at.acts, isEmpty);
    await tester.tap(find.text('設期限'));
    await settle(tester);
    await tester.tap(find.text('3 小時內'));
    await settle(tester);
    expect(at.acts.single['due'], closeTo(DateTime.now().millisecondsSinceEpoch ~/ 1000 + 3 * 3600, 60));
    await tester.tap(find.text('改期限'));
    await settle(tester);
    await tester.tap(find.text('拿掉期限'));
    await settle(tester);
    expect(at.acts.last['due'], 0);
    await tester.tap(find.text('不用做了').first);
    await settle(tester);
    await tester.tap(find.text('取消這件'));
    await settle(tester);
    expect((at.acts.last['op'], at.acts.last['work']), ('cancel', 'w1'));
  });

  testWidgets('有還沒做完的才每 5 秒問；沒送到的同一顆再按用同一個 id', (tester) async {
    final at = workLink();
    await open(tester, at.link);
    await openPlace(tester, '交代的事');
    final before = asked(at.link, 'work').length;
    await tester.pump(WorkPage.every);
    await tester.pump();
    expect(asked(at.link, 'work'), hasLength(before + 1));
    final yes = at.link.answers['work_act']!;
    at.link.answers.remove('work_act');
    await tester.tap(find.text('停下來').first);
    await settle(tester);
    at.link.answers['work_act'] = yes;
    await tester.tap(find.text('停下來').first);
    await settle(tester);
    final ids = asked(at.link, 'work_act').map((body) => body['id']);
    expect((ids.length, ids.toSet().length), (2, 1));

    at.link.answers['work'] = (_) => {'ok': true, 'more': false, 'next': '', 'items': [work('d', 'done', '做完了')]};
    await tester.pump(WorkPage.every);
    await settle(tester);
    final done = asked(at.link, 'work').length;
    await tester.pump(WorkPage.every * 3);
    expect(asked(at.link, 'work'), hasLength(done), reason: '沒有在做的就不用一直問');
    expect(find.textContaining('現在沒有等著TA做的事'), findsOneWidget);
  });

  testWidgets('電腦沒有 work、postcards 就沒有入口', (tester) async {
    await open(tester, FakeLink(state: const LinkInfo(status: LinkStatus.connected, pc: PcInfo(caps: {'daily'}))));
    await tester.tap(find.byTooltip('控制台'));
    await settle(tester);
    expect(find.text('交代的事'), findsNothing);
    expect(find.text('手帳'), findsNothing);
  });

  testWidgets('手帳：新的在前、幾張沒看過、打開算看過、收藏和只看收藏', (tester) async {
    final link = cardLink();
    final model = await open(tester, link);
    await openPlace(tester, '手帳');
    expect(find.byType(PostcardTile), findsNWidgets(3));
    expect(find.text('2 張沒看過'), findsOneWidget);
    await tester.tap(find.text('第 1 張明信片的字'));
    await settle(tester);
    expect(find.text('滑脆看到的'), findsOneWidget);
    await tester.tap(find.byTooltip('收藏'));
    await settle(tester);
    expect(asked(link, 'postcard_act').map((body) => (body['op'], body['card'])), [('read', '1'), ('keep', '1')]);
    await tester.tap(find.byType(BackButton));
    await settle(tester);
    expect(find.text('1 張沒看過'), findsOneWidget);
    await tester.tap(find.text('收藏'));
    await settle(tester);
    expect(find.byType(PostcardTile), findsNWidgets(2));
    HisActs.of(model.backend).flush();
    expect(link.did_, ['album']);
  });

  testWidgets('聊天裡的明信片點得進去，收藏狀態問電腦；舊電腦沒有入口', (tester) async {
    final said = [
      her(1, '第 2 張明信片的字', kind: 'proactive', extra: {'extra': {'postcard': {'id': '2', 'about': '滑脆看到的'}}}),
    ];
    final link = cardLink(messages: said);
    await open(tester, link);
    await tester.tap(find.text('明信片 · 滑脆看到的'));
    await settle(tester);
    expect(find.byType(PostcardPage), findsOneWidget);
    expect(find.byTooltip('從收藏拿掉'), findsOneWidget);
    expect(asked(link, 'postcard_act'), isEmpty, reason: '電腦說看過了，不用再說一次');
    await open(tester, FakeLink(state: const LinkInfo(status: LinkStatus.connected), messages: said));
    await settle(tester);
    expect(find.textContaining('明信片 ·'), findsNothing);
  });

  testWidgets('交代的事、手帳：字放大兩倍、小螢幕不溢出', (tester) async {
    for (final label in ['交代的事', '手帳']) {
      final link = label == '手帳' ? cardLink() : workLink().link;
      await open(tester, link, textScale: 2);
      tester.view.physicalSize = const Size(960, 1600);
      await settle(tester);
      await openPlace(tester, label);
      expect(tester.takeException(), isNull);
      if (label == '手帳') {
        await tester.tap(find.byType(PostcardTile).first);
        await settle(tester);
        expect(tester.takeException(), isNull);
      }
      await tester.pumpWidget(const SizedBox());
      await tester.pump(const Duration(seconds: 1));
    }
  });

  testWidgets('現在別吵我：選多久、看得到到幾點、提早結束；舊電腦沒有', (tester) async {
    const pc = PcInfo(caps: {'quiet'});
    final link = FakeLink(state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: pc));
    await open(tester, link);
    await openPlace(tester, '別吵我');
    await tester.tap(find.text('1 小時'));
    await settle(tester);
    expect(link.quiets.single!.difference(DateTime.now()).inMinutes, closeTo(60, 1));
    link.put(LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: pc, quietUntil: link.quiets.single));
    await settle(tester);
    final label = quietLabel(link.quiets.single!);
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    expect(find.textContaining('安靜到 $label'), findsOneWidget);
    await tester.tap(find.text('現在別吵我'));
    await settle(tester);
    await tester.tap(find.text('可以吵我了'));
    await settle(tester);
    expect(link.quiets.last, isNull);
    link.put(LinkInfo(status: LinkStatus.connected, quietUntil: DateTime.now().subtract(const Duration(minutes: 1)), pc: pc));
    expect(link.state.quiet, isNull, reason: '時間過了自己結束');
    link.put(const LinkInfo(status: LinkStatus.connected, pc: PcInfo(caps: {'daily'})));
    await settle(tester);
    expect(find.text('現在別吵我'), findsNothing);
  });

  testWidgets('浮在別的 App 上：先講為什麼才要權限；給了直接開；今天藏起來的可以馬上叫出來', (tester) async {
    final link = FakeLink(state: const LinkInfo(status: LinkStatus.connected, name: '夥伴'));
    await open(tester, link);
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    final row = find.text('浮在別的 App 上');
    await tester.scrollUntilVisible(row, 200, scrollable: find.byType(Scrollable).last);
    await tester.tap(row);
    await settle(tester);
    expect(link.calls, isNot(contains('float:true')), reason: '還沒說好，不去要權限');
    await tester.tap(find.text('先不要'));
    await settle(tester);
    expect(link.calls.where((call) => call.startsWith('float')), isEmpty);
    await tester.tap(row);
    await settle(tester);
    await tester.tap(find.text('去打開'));
    await settle(tester);
    expect(link.calls.last, 'float:true');
    link.put(const LinkInfo(status: LinkStatus.connected, name: '夥伴', canFloat: true, floating: true));
    await settle(tester);
    await tester.tap(row);
    await settle(tester);
    expect(link.calls.last, 'float:false', reason: '收起來不用問');
    expect(find.text('現在就叫TA出來'), findsNothing);
    link.put(LinkInfo(status: LinkStatus.connected, name: '夥伴', canFloat: true, floating: true, floatAt: DateTime.now().add(const Duration(hours: 3))));
    await settle(tester);
    await tester.tap(find.text('現在就叫TA出來'));
    await settle(tester);
    expect(link.calls.last, 'float:true');
  });

  testWidgets('設成手機助理：這支手機可以才有；帶這一頁文字要先是TA、預設關', (tester) async {
    LinkInfo info({bool can = true, bool her = false, bool page = false}) =>
        LinkInfo(status: LinkStatus.connected, name: '夥伴', canAssist: can, assistant: her, sharePage: page);
    final link = FakeLink(state: info(can: false));
    await open(tester, link);
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    await tester.scrollUntilVisible(find.text('浮在別的 App 上'), 200, scrollable: find.byType(Scrollable).last);
    expect(find.text('設成手機助理'), findsNothing);
    link.put(info());
    await settle(tester);
    await tester.tap(find.text('設成手機助理'));
    await settle(tester);
    expect(link.calls.last, 'assistantSettings', reason: '在手機自己的設定裡選，App 不替他改');
    final page = find.widgetWithText(SwitchListTile, '叫TA時帶上這一頁的文字');
    expect(page, findsNothing);
    link.put(info(her: true));
    await settle(tester);
    expect(tester.widget<SwitchListTile>(page).value, isFalse);
    await tester.tap(page);
    await settle(tester);
    expect(link.calls.last, 'sharePage:true');
  });

  testWidgets('點系統通知：到系統通知那一頁，不是聊天', (tester) async {
    final link = FakeLink(state: on)..rooms['system'] = [her(9, '備份好了')];
    await open(tester, link);
    link.emit(OpenMessage('system'));
    await settle(tester);
    expect(find.text('備份好了'), findsOneWidget);
    expect(find.widgetWithText(AppBar, '系統通知'), findsOneWidget);
  });
}
