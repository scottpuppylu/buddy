import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/chat/bubbles.dart';
import 'package:buddy_app/common/fluid_bits.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/pages/bond_page.dart';
import 'package:buddy_app/pages/calendar_page.dart';
import 'package:buddy_app/pages/diary_page.dart';
import 'package:buddy_app/pages/history_page.dart';
import 'package:buddy_app/pages/panel_page.dart';
import 'package:buddy_app/pages/search_page.dart';
import 'package:buddy_app/pages/view_page.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

const all = {
  'action', 'react', 'view_get', 'quote', 'history', 'search', 'panel', 'bond', 'calendar', 'again', 'facts_guard', //
};
const on = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(caps: all, views: {'menu': '全部功能', 'remind': '提醒'}),
);

/// 電腦上的舊對話，每一則隔一小時；`past:0` 最舊。
Map<String, Object?> Function(Map<String, Object?>) history(int count, {DateTime? last, String Function(int)? turn}) {
  final end = last ?? DateTime.now().subtract(const Duration(days: 1));
  final items = [
    for (var i = 0; i < count; i++)
      {
        'key': i.isEven ? 'self:old$i' : 'past:$i',
        'role': i.isEven ? 'me' : 'her',
        'kind': i.isEven ? 'self' : 'reply',
        'text': '舊的第 $i 則',
        'at': end.subtract(Duration(hours: count - 1 - i)).millisecondsSinceEpoch ~/ 1000,
        'past': true,
        'seq': null,
        'from': '',
        'request_id': turn?.call(i) ?? '',
      },
  ];
  return (body) {
    final limit = body['limit']! as int;
    var from = count - limit, to = count;
    if (body['before'] case final int at) (from, to) = (at - limit, at);
    if (body['after'] case final int at) (from, to) = (at, at + limit);
    if (body['around'] case final String key) {
      final at = items.indexWhere((item) => item['key'] == key);
      if (at < 0) return {'ok': false, 'why': 'not_found', 'say': '找不到那一則了。'};
      (from, to) = (at - limit ~/ 2, at + limit ~/ 2);
    }
    from = from.clamp(0, count);
    to = to.clamp(0, count);
    return {
      'ok': true,
      'items': items.sublist(from, to),
      'next': from,
      'more': from > 0,
      'newer': to,
      'more_newer': to < count,
    };
  };
}

Iterable<Map<String, Object?>> askedFor(FakeLink link, String path) =>
    link.asked.where((ask) => ask.$1 == path).map((ask) => ask.$2);

Map<String, Object?> button(String type, String label, Map<String, Object?> more) => {
  'type': type,
  'label': label,
  'token': 'a-$label',
  'state': 'ready',
  ...more,
};

Future<void> back(WidgetTester tester) async {
  await tester.tap(find.byType(BackButton).last);
  await settle(tester);
}

void main() {
  test('按鈕的 view：App 自己的畫面才認，不認得的不畫', () {
    expect(AppPlace.of('page:panel/mem'), (place: AppPlace.panel, tab: 'mem'));
    expect(AppPlace.of('page:diary'), (place: AppPlace.diary, tab: ''));
    expect(AppPlace.of('remind'), isNull);
    final shown = CardAction.listOf([
      for (final view in ['page:calendar', 'page:games', 'page:diary/x', 'remind'])
        {'type': 'open', 'label': view, 'view': view},
    ]);
    expect(shown.map((action) => action.view), ['page:calendar', 'remind']);
  });

  test('可以一直按的，不能是會動到東西的那幾種', () {
    CardAction of(Map<String, Object?> more) => CardAction.listOf([button('command', '加一個', more)]).single;
    expect(of({'again': true}).again, isTrue);
    expect(of({'again': true, 'style': 'danger'}).again, isFalse);
    expect(of({'again': true, 'unlock': true}).again, isFalse);
    expect(
      CardAction.listOf([
        button('choice', '好', {'again': true}),
      ]).single.again,
      isFalse,
    );
  });

  testWidgets('可以一直按的：每次一個新編號、不變灰；沒送到的那次用同一個編號', (tester) async {
    final link = FakeLink(state: on);
    link.views['remind'] = ViewCard(
      key: 'view:remind',
      card: MessageCard.of({
        'title': '提醒',
        'sections': [
          {
            'title': '提醒',
            'actions': [
              button('command', '加一個', {'again': true}),
            ],
          },
        ],
      }),
    );
    await open(tester, link);
    _push(tester, ViewPage(backend: link, name: 'remind', title: '提醒'));
    await settle(tester);
    for (var i = 0; i < 2; i++) {
      await tester.tap(find.text('加一個'));
      await settle(tester);
      await tester.tap(find.text('加一個'), warnIfMissed: false);
      expect(link.acted, hasLength(i + 1), reason: '等結果的時候不能連按');
      link.emit(
        ViewChanged(
          ViewUpdate(
            key: 'view:remind',
            actId: link.acted.last.$3,
            result: const ActionResult(text: '加好了'),
          ),
        ),
      );
      await settle(tester);
    }
    expect({for (final act in link.acted) act.$3}, hasLength(2));
    link.onAct = (action, id) => ActReply(id: id, state: ActState.failed, say: '沒送到');
    for (var i = 0; i < 2; i++) {
      await tester.tap(find.text('加一個'));
      await settle(tester);
    }
    expect(link.acted, hasLength(4));
    expect(link.acted[3].$3, link.acted[2].$3);
    await tester.pump(const Duration(seconds: 10));
  });

  testWidgets('改提醒：時間用選的，送出同一種寫法；內容先填好原本的', (tester) async {
    final soon = '${DateTime.now().year + 1}-03';
    final link = FakeLink(
      state: on,
      messages: [
        her(
          1,
          '改提醒',
          extra: {
            'actions': [
              button('input', '改時間', {'value': '$soon-26 08:05', 'max': 20}),
              button('input', '改內容', {'value': '倒垃圾', 'max': 100}),
            ],
          },
        ),
      ],
    );
    await open(tester, link);
    await tester.tap(find.text('改時間'));
    await settle(tester);
    expect(find.byType(DatePickerDialog), findsOneWidget);
    await tester.tap(find.text('27'));
    await tester.tap(find.text('確定'));
    await settle(tester);
    expect(find.byType(TimePickerDialog), findsOneWidget);
    await tester.tap(find.text('確定'));
    await settle(tester);
    expect(link.acted.single.$4, '$soon-27 08:05');
    await tester.tap(find.text('改內容'));
    await settle(tester);
    expect(find.widgetWithText(TextField, '倒垃圾'), findsOneWidget);
  });

  group('解鎖沒過', () {
    for (final (say, why) in [('', 'cancel'), ('試太多次了，先用螢幕鎖解開手機，等一下再按', 'lockout'), ('手機現在叫不出解鎖畫面，等一下再按', 'error')]) {
      testWidgets('$why 讓電腦記一筆，不說按了什麼', (tester) async {
        final link = FakeLink(
          state: on,
          messages: [
            her(
              1,
              '工作',
              extra: {
                'actions': [
                  button('command', '開啟工作模式', {'unlock': true}),
                ],
              },
            ),
          ],
        )..unlockSay = say;
        await open(tester, link);
        await tester.tap(find.text('開啟工作模式'));
        await settle(tester);
        final item = (askedFor(link, 'facts').single['items']! as List).single as Map;
        expect({...item}..remove('at'), {'kind': 'guard', 'what': 'unlock', 'why': why});
        expect(link.acted, isEmpty);
        await tester.pump(const Duration(seconds: 10));
      });
    }
  });

  group('設定頁和 App 之間', () {
    late List<Map<String, Object?>> sent;
    late List<(String, Map<String, Object?>)> asked;
    late List<String> opened;
    late Map<String, Object?> Function(String path, Map<String, Object?> body) pc;
    PanelBridge bridge({String tab = ''}) {
      sent = [];
      asked = [];
      opened = [];
      return PanelBridge(
        ask: (path, body) async {
          asked.add((path, body));
          return pc(path, body);
        },
        send: (message) async => sent.add((message as Map).cast()),
        open: (page) {
          if (page != 'diary') return false;
          opened.add(page);
          return true;
        },
        tab: tab,
      );
    }

    Future<void> say(PanelBridge bridge, String op, [Map<String, Object?> body = const {}]) =>
        bridge.onMessage(jsonEncode({'id': 7, 'op': op, 'body': body}));

    test('看設定、改設定都照常；編號由 App 給', () async {
      pc = (_, _) => {'ok': true, 'data': 1};
      final page = bridge(tab: 'mem');
      await say(page, 'panel_state');
      await say(page, 'panel_status');
      await say(page, 'panel_act', {'op': 'settings', 'id': 'mine'});
      expect(sent, [
        {
          'id': 7,
          'answer': {'ok': true, 'data': 1},
        },
        {'tab': 'mem'},
        {
          'id': 7,
          'answer': {'ok': true, 'data': 1},
        },
        {
          'id': 7,
          'answer': {'ok': true, 'data': 1},
        },
      ]);
      final act = asked.last.$2;
      expect(act['id'], allOf(isNot('mine'), hasLength(36)));
    });

    test('連不上照實說；開日記走 App 的畫面；別的不理', () async {
      pc = (_, _) => {'ok': false, 'why': 'network'};
      final page = bridge();
      await say(page, 'panel_state');
      expect((sent.single['answer']! as Map)['why'], 'offline');
      await say(page, 'open', {'page': 'diary'});
      expect(opened, ['diary']);
      expect(sent.last['answer'], {'ok': true});
      await say(page, 'open', {'page': 'elsewhere'});
      expect((sent.last['answer']! as Map)['ok'], isFalse);
      final before = sent.length;
      for (final op in ['send', 'approve', 'panel_page', 'facts']) {
        await say(page, op);
      }
      await page.onMessage('不是 JSON');
      expect(sent, hasLength(before));
      expect(asked, hasLength(1));
    });
  });

  testWidgets('控制台有 App 自己的畫面；舊電腦沒有這幾格，也沒有放大鏡', (tester) async {
    final link = FakeLink(state: on);
    await open(tester, link);
    expect(find.byTooltip('找以前說過的'), findsOneWidget);
    await tester.tap(find.byTooltip('控制台'));
    await settle(tester);
    for (final label in ['日記', '月曆', '我們的事', '設定頁']) {
      expect(find.text(label), findsOneWidget);
    }
    await tester.tap(find.text('設定頁'));
    await settle(tester);
    expect(find.text('連不上電腦。'), findsOneWidget);
    expect(askedFor(link, 'panel_page').single, {'name': 'panel'});
    await back(tester);
    link.put(
      const LinkInfo(
        status: LinkStatus.connected,
        name: '夥伴',
        pc: PcInfo(caps: {'view_get'}, views: {'menu': '全部功能'}),
      ),
    );
    await settle(tester);
    expect(find.byTooltip('找以前說過的'), findsNothing);
    await tester.tap(find.byTooltip('控制台'));
    await settle(tester);
    expect(find.text('日記'), findsNothing);
    expect(find.text('設定頁'), findsNothing);
  });

  testWidgets('日記：前後只走有寫的日子；改過的可以看以前寫的', (tester) async {
    final link = FakeLink(state: on);
    const texts = {'2026-12-20': '二十日的事', '2026-12-24': '後來改的'};
    link.answers['panel_diary'] = (body) {
      final day = body['day'] == '' ? '2026-12-24' : body['day']! as String;
      return {
        'ok': true,
        'data': {
          'day': day,
          'days': [
            for (final day in texts.keys.toList().reversed) {'day': day, 'versions': 1, 'at': 0},
          ],
          'entry': {
            'id': body['version'] ?? 9,
            'day': day,
            'at': 1782260000,
            'text': body['version'] == 8 ? '一開始寫的' : texts[day],
          },
          'versions': [
            if (day == '2026-12-24') ...[
              {'id': 9, 'at': 1782260000.5},
              {'id': 8, 'at': 1782250000},
            ],
          ],
        },
      };
    };
    await open(tester, link);
    _push(tester, DiaryPage(backend: link));
    await settle(tester);
    expect(find.text('後來改的'), findsOneWidget);
    expect(tester.widget<IconButton>(_button('後一篇')).onPressed, isNull);
    await tester.tap(find.text('這天TA寫了 2 次'));
    await settle(tester);
    await tester.tap(find.text('最早寫的'));
    await settle(tester);
    expect(find.text('一開始寫的'), findsOneWidget);
    await tester.tap(_button('前一篇'));
    await settle(tester);
    expect(find.text('二十日的事'), findsOneWidget);
    expect(find.textContaining('次'), findsNothing);
    await tester.flingFrom(tester.getCenter(find.text('二十日的事')), const Offset(-60, 0), 1500);
    await settle(tester);
    expect(find.text('後來改的'), findsOneWidget);
  });

  testWidgets('月曆：有東西的日子才能點，看那天的日記和我們的事；不翻到開始之前和以後', (tester) async {
    final link = FakeLink(state: on);
    final now = DateTime.now();
    final month = dayKey(now).substring(0, 7);
    final day = '$month-01';
    link.answers['calendar'] = (body) => body['day'] == day
        ? {
            'ok': true,
            'day': day,
            'diary': {'at': 1782260000, 'text': '這天寫的'},
            'photos': [
              {'id': 'p1', 'kind': 'image', 'sha256': 'a' * 64, 'thumb': null, 'at': 1782260000},
            ],
            'things': [
              {'id': 't1', 'at': 1782260000, 'text': '一起看了海'},
            ],
          }
        : {
            'ok': true,
            'days': [
              {'day': day, 'diary': true, 'photos': 1, 'things': 1},
            ],
            'first': month,
          };
    link.files['p1'] = 'assets/characters/whale-girl/avatar.png';
    await open(tester, link);
    _push(tester, CalendarPage(backend: link));
    await settle(tester);
    expect(tester.widget<IconButton>(_button('上個月')).onPressed, isNull);
    expect(tester.widget<IconButton>(_button('下個月')).onPressed, isNull);
    await tester.tap(find.bySemanticsLabel('${now.month} 月 2 日'), warnIfMissed: false);
    await settle(tester);
    expect(askedFor(link, 'calendar'), hasLength(1), reason: '沒東西的日子點了沒事');
    await tester.tap(find.bySemanticsLabel('${now.month} 月 1 日，有東西'));
    await settle(tester);
    expect(find.text('這天寫的'), findsOneWidget);
    expect(find.text('一起看了海'), findsOneWidget);
    expect(find.byType(Image), findsWidgets);
    expect(find.textContaining('連續'), findsNothing);
  });

  testWidgets('我們的事：捲到底拿更早的，不寫有幾件', (tester) async {
    final link = FakeLink(state: on);
    link.answers['bond'] = (body) {
      final from = body['before'] as int? ?? 60;
      final to = from - 50 < 0 ? 0 : from - 50;
      return {
        'ok': true,
        'items': [
          for (var i = from; i > to; i--) {'id': 'b$i', 'at': 1782260000 - (60 - i) * 86400, 'text': '第 $i 件事'},
        ],
        'next': to,
        'more': to > 0,
      };
    };
    await open(tester, link);
    _push(tester, BondPage(backend: link));
    await settle(tester);
    expect(find.text('第 60 件事'), findsOneWidget);
    await tester.scrollUntilVisible(find.text('第 1 件事'), 600, maxScrolls: 60, scrollable: find.byType(Scrollable).last);
    expect(askedFor(link, 'bond').map((body) => body['before']), [null, 10]);
    expect(find.textContaining('60 件'), findsNothing);
  });

  testWidgets('搜尋：停下來才找、只留最後一次的結果、點一筆看那天前後', (tester) async {
    final link = FakeLink(state: on);
    link.answers['history'] = history(200);
    link.answers['search'] = (body) => {
      'ok': true,
      'items': [
        if (body['q'] == '第 60')
          {
            'key': 'self:old60',
            'role': 'me',
            'text': '舊的第 60 則',
            'at': DateTime.now().millisecondsSinceEpoch ~/ 1000,
            'context': {
              'before': [
                {'role': 'her', 'text': '前一句'},
              ],
              'after': [],
            },
          },
      ],
      'next': null,
      'more': false,
    };
    await open(tester, link);
    await settle(tester);
    await tester.tap(find.byTooltip('找以前說過的'));
    await settle(tester);
    final field = find.descendant(of: find.byType(SearchPage), matching: find.byType(TextField));
    await tester.enterText(field, '   ');
    await tester.pump(const Duration(seconds: 1));
    expect(askedFor(link, 'search'), isEmpty);
    await tester.enterText(field, '第');
    await tester.pump(const Duration(milliseconds: 100));
    await tester.enterText(field, ' 第 60 ');
    await tester.pump(const Duration(seconds: 1));
    await settle(tester);
    expect(askedFor(link, 'search').map((body) => body['q']), ['第 60']);
    expect(find.text('TA：前一句'), findsOneWidget);
    await tester.tap(find.text('舊的第 60 則', findRichText: true).last);
    await settle(tester);
    final there = find.descendant(of: find.byType(HistoryPage), matching: find.text('舊的第 60 則', findRichText: true));
    expect(there, findsOneWidget);
    expect(tester.getCenter(there).dy, inInclusiveRange(100, 700), reason: '一打開就看得到那一則');
    await tester.drag(find.byType(CustomScrollView).last, const Offset(0, 6000));
    await settle(tester);
    await tester.drag(find.byType(CustomScrollView).last, const Offset(0, 6000));
    await settle(tester);
    expect(
      find.descendant(of: find.byType(HistoryPage), matching: find.text('舊的第 0 則', findRichText: true)),
      findsOneWidget,
    );
    await back(tester);
    await tester.enterText(field, '沒有的字');
    await tester.pump(const Duration(seconds: 1));
    await settle(tester);
    expect(find.text('沒有找到「沒有的字」。'), findsOneWidget);
  });

  test('找到的字太後面：從它前面一點開始', () {
    final long = '前面${'很長' * 40}恐龍在這裡';
    final cut = excerptAround(long, '恐龍');
    expect(cut, startsWith('…'));
    expect(cut, contains('恐龍在這裡'));
    expect(cut.indexOf('恐龍'), lessThan(40));
    expect(excerptAround('一二三 恐龍', '恐龍'), '一二三 恐龍');
  });

  group('聊天往上接電腦的舊對話', () {
    testWidgets('剛配對、手機是空的：自己先拿一頁；沒有按鈕、不能引用', (tester) async {
      final link = FakeLink(state: on);
      link.answers['history'] = history(120);
      final model = await open(tester, link);
      await settle(tester);
      expect(model.messages, hasLength(50));
      expect(find.text('舊的第 119 則', findRichText: true), findsOneWidget);
      await tester.longPress(find.text('舊的第 119 則', findRichText: true));
      await settle(tester);
      expect(find.text('複製'), findsOneWidget);
      expect(find.text('引用'), findsNothing);
      expect(link.calls.where((call) => call.startsWith('seen:')), isEmpty);
    });

    testWidgets('往上捲接到舊的不算新訊息，TA真的說了新的才算', (tester) async {
      final start = DateTime.now().subtract(const Duration(hours: 40));
      final link = FakeLink(
        state: on,
        messages: [for (var i = 0; i < 30; i++) her(i + 1, '手機第 $i 則', at: start.add(Duration(hours: i)))],
      );
      link.answers['history'] = history(100, last: start.subtract(const Duration(hours: 1)));
      final model = await open(tester, link);
      await settle(tester);
      for (var i = 0; i < 6; i++) {
        await tester.fling(find.byType(CustomScrollView), const Offset(0, 500), 3000);
        await settle(tester);
      }
      expect(model.messages.length, greaterThan(30));
      final news = find.byKey(const ValueKey('news'));
      expect(tester.widget<AnimatedScale>(news).scale, 0);
      expect(find.byType(RollingCount), findsNothing);
      link.push(her(99, '剛剛說的'));
      await settle(tester);
      expect(find.byType(RollingCount), findsOneWidget);
    });

    testWidgets('手機已經有的那幾輪不重複，順序對；捲到最上面還有', (tester) async {
      final start = DateTime.now().subtract(const Duration(hours: 40));
      final link = FakeLink(
        state: on,
        messages: [
          for (var i = 0; i < 30; i++)
            her(
              i + 1,
              '手機第 $i 則',
              at: start.add(Duration(hours: i)),
              extra: {'request_id': 'r$i'},
            ),
        ],
      );
      // 電腦的最後 21 則是手機最前面那幾輪。
      link.answers['history'] = history(
        100,
        last: start.add(const Duration(hours: 20)),
        turn: (i) => i >= 79 ? 'r${i - 79}' : '',
      );
      final model = await open(tester, link);
      await settle(tester);
      expect(model.messages, hasLength(30), reason: '手機的還夠看，不急著問');
      model.loadOlder();
      await settle(tester);
      expect(askedFor(link, 'history').map((body) => body['around']), ['k1', null], reason: '電腦不認得就從最新的找');
      for (var i = 0; i < 5; i++) {
        model.loadOlder();
        await settle(tester);
      }
      final keys = [for (final message in model.messages) message.key];
      expect(keys.toSet(), hasLength(keys.length));
      expect(model.messages.first.text, '舊的第 0 則');
      for (var i = 1; i < model.messages.length; i++) {
        expect(model.messages[i].at.isBefore(model.messages[i - 1].at), isFalse);
      }
      expect(model.messages.where((m) => m.past && !m.mine && m.extra.requestId.isNotEmpty), isEmpty);
    });

    testWidgets('拿不到就先算了，隔一下捲到再試；解除配對就清掉', (tester) async {
      final link = FakeLink(state: on);
      final model = await open(tester, link);
      await settle(tester);
      expect(askedFor(link, 'history'), hasLength(1));
      model.loadOlder();
      await settle(tester);
      expect(askedFor(link, 'history'), hasLength(1));
      final other = FakeLink(state: on);
      other.answers['history'] = history(10);
      final paired = await open(tester, other);
      await settle(tester);
      expect(paired.messages, hasLength(10));
      await other.unpair(clear: true);
      await settle(tester);
      expect(paired.messages, isEmpty);
    });

    testWidgets('引用的那則手機沒有：開以前的對話', (tester) async {
      final link = FakeLink(
        state: on,
        messages: [
          for (var i = 0; i < 25; i++) her(i + 1, '第 $i 句'),
          her(
            40,
            '對啊',
            extra: {
              'quote': {'key': 'past:51', 'text': '舊的第 51 則', 'role': 'her'},
            },
          ),
        ],
      );
      link.answers['history'] = history(120);
      await open(tester, link);
      await tester.tap(find.text('舊的第 51 則', findRichText: true));
      await settle(tester);
      expect(find.byType(HistoryPage), findsOneWidget);
      expect(find.descendant(of: find.byType(HistoryPage), matching: find.byType(HerBubble)), findsWidgets);
    });
  });
}

Finder _button(String tooltip) => find.ancestor(of: find.byTooltip(tooltip), matching: find.byType(IconButton)).first;

void _push(WidgetTester tester, Widget page) => unawaited(
  tester.state<NavigatorState>(find.byType(Navigator).first).push(MaterialPageRoute<void>(builder: (_) => page)),
);
