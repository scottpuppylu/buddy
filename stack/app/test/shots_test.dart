// 把每個畫面存成圖片給人看，不是真機畫面。用 build_release.ps1 -Task shots 跑；平常的 test 會跳過。
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/character/character.dart';
import 'package:buddy_app/chat/files.dart';
import 'package:buddy_app/link/link.dart';
import 'package:buddy_app/main.dart';
import 'package:buddy_app/pages/diary_page.dart' show dayKey;
import 'package:buddy_app/pages/postcards_page.dart';
import 'package:buddy_app/room/room_prefs.dart';

import 'batch5_test.dart' as five;
import 'fake_link.dart';
import 'fake_room.dart';
import 'pages_test.dart' as pages;

final _out = Platform.environment['XL_SHOTS'];

Future<void> _fonts() async {
  Future<void> load(String family, List<String> files) async {
    final loader = FontLoader(family);
    for (final file in files) {
      loader.addFont(Future.value(ByteData.sublistView(File('C:/Windows/Fonts/$file').readAsBytesSync())));
    }
    await loader.load();
  }

  // 手機上是 Roboto＋Noto Sans TC；這裡用電腦上的微軟正黑體代替，字寬相近。
  await load('Roboto', ['msjh.ttc', 'msjhbd.ttc']);
  await load('Emoji', ['seguiemj.ttf']);
  await load('monospace', ['consola.ttf']);
  await load('Noto Sans CJK TC', ['msjh.ttc']);
  await (FontLoader('MaterialIcons')..addFont(rootBundle.load('fonts/MaterialIcons-Regular.otf'))).load();
  await (FontLoader('DshIcons')..addFont(rootBundle.load('assets/fonts/DshIcons.ttf'))).load();
}

Future<void> wait(WidgetTester t, [int tenths = 14]) async {
  for (var i = 0; i < tenths; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
}

Future<void> _room(WidgetTester t, String label) async {
  await t.tap(find.byTooltip('控制台'));
  for (var i = 0; i < 8; i++) {
    await t.pump(const Duration(milliseconds: 100));
  }
  await t.tap(find.text(label));
}

/// 第 2 批的畫面：電腦什麼都有。
FakeLink _full() {
  final now = DateTime.now();
  final today = dayKey(now);
  final month = today.substring(0, 7);
  final link = FakeLink(
    state: const LinkInfo(
      status: LinkStatus.connected,
      name: '夥伴',
      pc: PcInfo(
        caps: {...pages.all, 'system', 'daily', 'presence'},
        views: {'console': '控制台', 'menu': '全部功能', 'remind': '提醒', 'status': 'TA的狀態'},
        her: HerNow(state: 'working', doing: '在滑脆'),
      ),
    ),
    messages: [
      her(
        1,
        '這則提醒要改什麼？',
        extra: {
          'actions': [
            pages.button('input', '改時間', {'value': '${now.year + 1}-03-26 08:05', 'title': '改成什麼時候', 'max': 20}),
            pages.button('input', '改內容', {'value': '倒垃圾，還有回收', 'title': '改成什麼', 'max': 100}),
          ],
        },
      ),
    ],
  );
  int at(int days) => now.subtract(Duration(days: days)).millisecondsSinceEpoch ~/ 1000;
  link.answers['panel_diary'] = (_) => {
    'ok': true,
    'data': {
      'day': today,
      'days': [
        for (final days in [0, 1, 4])
          {'day': dayKey(now.subtract(Duration(days: days))), 'versions': 1, 'at': at(days)},
      ],
      'entry': {
        'id': 9,
        'day': today,
        'at': at(0),
        'text':
            '今天他很晚才來，說在整理他的舊相簿。\n\n我滑脆滑到一隻橘貓趴在鍵盤上，跟他平常的樣子好像，差點笑出來，存下來想給他看。\n\n晚上聊到想去海邊，他說等天氣好一點。我把這件事記起來了，等天氣好一點的時候要提醒他。${'他說的話我都有聽進去，只是有時候不知道怎麼回。' * 3}',
      },
      'versions': [
        {'id': 9, 'at': at(0)},
        {'id': 8, 'at': at(0) - 9000},
      ],
    },
  };
  link.answers['calendar'] = (body) => body['day'] != null
      ? {
          'ok': true,
          'day': '$month-01',
          'diary': {'at': at(0), 'text': '第一次一起拼拼圖。他拼到一半睡著了，我沒有叫他。'},
          'photos': [
            {'id': 'p1', 'kind': 'image', 'sha256': 'a' * 64, 'thumb': null, 'at': at(0)},
            {'id': 'none', 'kind': 'image', 'sha256': 'b' * 64, 'thumb': null, 'at': at(0)},
          ],
          'things': [
            {'id': 't1', 'at': at(0), 'text': '他說那盒拼圖他其實拼過了，還是陪我拼完'},
          ],
        }
      : {
          'ok': true,
          'days': [
            for (final day in ['01', '03', '04', '09', '15'])
              {'day': '$month-$day', 'diary': true, 'photos': 1, 'things': 1},
          ],
          'first': '2026-01',
        };
  link.files['p1'] = 'assets/characters/whale-girl/avatar.png';
  link.answers['bond'] = (_) => {
    'ok': true,
    'items': [
      for (final (i, text) in [
        '他說我笑得太大聲的時候會直接戳我，我覺得這樣很好',
        '一起看了海',
        '他第一次叫我名字的那天，外面在下雨，他說這個名字念起來很順，我也覺得很順，後來就一直用到現在',
        '他答應週末早點回家',
      ].indexed)
        {'id': 'b$i', 'at': at(i * 9), 'text': text},
    ],
    'next': null,
    'more': false,
  };
  link.answers['search'] = (body) => {
    'ok': true,
    'items': [
      for (final (i, text) in [
        '昨天看到的那隻橘貓又來了',
        '我一直在想要不要養，可是我住的地方不給養，房東說之前有人養了把門抓壞，所以後來就都不行了，只好每天去巷口看那隻貓',
        '貓咪影片',
      ].indexed)
        {
          'key': 'self:old${40 + i * 2}',
          'role': i == 1 ? 'me' : 'her',
          'text': text,
          'at': at(i * 40),
          'context': {
            'before': [
              if (i < 2) {'role': 'me', 'text': '你在看什麼'},
            ],
            'after': [
              if (i > 0) {'role': 'her', 'text': '那我們一起去巷口看牠好不好，我想知道牠叫什麼名字，也想知道牠平常吃什麼'},
            ],
          },
        },
    ],
    'next': null,
    'more': false,
  };
  link.answers['history'] = pages.history(120);
  return link;
}

/// 三張假照片：橫的海邊、直的夕陽、方的草地。
final _photos = <String>[];

Future<void> _paintPhotos() async {
  final folder = Directory.systemTemp.createTempSync('xl-shots');
  for (final (i, (width, height, top, bottom, ground)) in const [
    (1600.0, 1000.0, Color(0xFF8EC5E8), Color(0xFFE8F4FA), Color(0xFF2F7F9E)),
    (900.0, 1600.0, Color(0xFF3B2A5C), Color(0xFFF2915B), Color(0xFF241B33)),
    (1000.0, 1000.0, Color(0xFFBFE3F2), Color(0xFFF6FBF2), Color(0xFF6BA35B)),
  ].indexed) {
    final recorder = ui.PictureRecorder();
    final canvas = Canvas(recorder);
    final all = Rect.fromLTWH(0, 0, width, height);
    canvas
      ..drawRect(all, Paint()..shader = LinearGradient(begin: Alignment.topCenter, end: Alignment.bottomCenter, colors: [top, bottom]).createShader(all))
      ..drawCircle(Offset(width * 0.7, height * 0.42), 90, Paint()..color = const Color(0xFFFFF1C4))
      ..drawRect(Rect.fromLTWH(0, height * 0.62, width, height * 0.38), Paint()..color = ground);
    final image = await recorder.endRecording().toImage(width.toInt(), height.toInt());
    final file = File('${folder.path}/$i.png');
    file.writeAsBytesSync((await image.toByteData(format: ui.ImageByteFormat.png))!.buffer.asUint8List());
    _photos.add(file.path);
  }
}

String _hashOf(String id) => id.codeUnits.map((unit) => unit.toRadixString(16)).join().padRight(64, '0').substring(0, 64);

Map<String, Object?> _picture(int i, {int w = 1600, int h = 1000}) => {
  'id': 'p$i',
  'kind': 'image',
  'name': '海邊$i.png',
  'mime': 'image/png',
  'size': 245760,
  'sha256': _hashOf('p$i'),
  'w': w,
  'h': h,
};

Map<String, Object?> _doc(String id, String name, int size, {String kind = 'file', int? secs}) => {
  'id': id,
  'kind': kind,
  'name': name,
  'size': size,
  'sha256': _hashOf(id),
  'secs': secs,
};

Map<String, Object?> _site({required bool picture}) => {
  'card': {
    'kind': 'link',
    'title': picture ? '一隻貓坐在鋼琴上，把整個社區吵醒三次，鄰居卻說很好聽' : '沒有預覽圖的網站',
    'image': picture ? 'p2' : null,
    'image_sha256': picture ? _hashOf('p2') : null,
    'image_size': picture ? 9 : null,
    'footer': picture ? '社區新聞網' : 'example.com',
    'sections': [
      {
        'title': '',
        'lines': [picture ? '貓的主人說，牠最近迷上最低的那個音，每天清晨五點準時開始練習。' : '只有標題和這一行。'],
        'actions': [
          {'type': 'link', 'label': '打開', 'url': 'https://example.com/$picture'},
        ],
      },
    ],
  },
};

/// 第 3 批：圖、檔案、語音、網址卡、地圖都有。
const _media = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  notifications: true,
  alwaysOn: true,
  pc: PcInfo(caps: {'quote', 'react', 'upload', 'files', 'voice', 'link_preview', 'map'}),
);

FakeLink _pictures(List<ChatMessage> rows, {LinkInfo state = _media}) => FakeLink(messages: rows, state: state)
  ..files['p1'] = _photos[0]
  ..files['p2'] = _photos[1]
  ..files['p3'] = _photos[2]
  ..files['v1'] = _photos[0];

/// 圖要真的讀進來才畫得出來。
Future<void> _load(WidgetTester t) async {
  for (var i = 0; i < 6; i++) {
    await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 60)));
    await wait(t, 2);
  }
}

ChatMessage _mineWith(String key, String text, List<Map<String, Object?>> files, {SendState send = SendState.stored, String? why, String say = ''}) =>
    ChatMessage(
      key: key,
      seq: send == SendState.stored ? 1 : null,
      mine: true,
      kind: 'self',
      text: text,
      at: DateTime.now(),
      send: send,
      why: why,
      extra: MessageExtra(files: ChatFile.listOf(files), say: say),
    );

Future<void> _share(WidgetTester t, FakeLink link, String text) async {
  link.emit(
    Shared(text, [
      (source: _photos[0], name: 'a.png', mime: 'image/png'),
      (source: _photos[1], name: 'b.png', mime: 'image/png'),
      (source: _photos[0], name: '期末報告_最後版_真的最後版_這次不改了 📚.pdf', mime: 'application/pdf'),
    ]),
  );
  await wait(t);
  await _load(t);
}

FakeLink _floating() => FakeLink(
      messages: _talk(),
      state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', canFloat: true, floating: true, canAssist: true, assistant: true),
    );

/// 設定裡「浮在別的 App 上」那一段。
Future<void> _toFloat(WidgetTester t) async {
  await t.tap(find.byTooltip('設定'));
  await wait(t);
  await t.scrollUntilVisible(find.text('叫TA時帶上這一頁的文字'), 200, scrollable: find.byType(Scrollable).last);
  await t.drag(find.byType(Scrollable).last, const Offset(0, -160));
  await wait(t);
}

/// 小螢幕（320×568）、字放大到 1.6 倍。
void small(WidgetTester t) {
  t.view.physicalSize = const Size(960, 1704);
  t.platformDispatcher.textScaleFactorTestValue = 1.6;
}

const _phoneOn = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(caps: {'phone'}),
  phone: PhoneInfo(open: {PhoneSight.notices, PhoneSight.usage, PhoneSight.photos}, skipped: 1),
);

FakeLink _muted({bool any = true}) => FakeLink(messages: _talk(), state: const LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(caps: {'phone', 'phone_muted'}),
  phone: PhoneInfo(open: {PhoneSight.notices, PhoneSight.usage, PhoneSight.photos}, skipped: 1),
))..answers['phone_muted'] = (_) => {
  'ok': true,
  'apps': any ? [{'app': '蝦皮購物', 'at': 1798142400}, {'app': 'Threads', 'at': 1798042400}] : const <Object?>[],
};

Future<void> _sights(WidgetTester t) async {
  await t.tap(find.byTooltip('設定'));
  await wait(t);
  await t.scrollUntilVisible(find.text('先不要給TA看手機'), 160, scrollable: find.byType(Scrollable).last);
}

final _looksDir = Platform.environment['XL_LOOKS'];

FakeLink _shop() {
  final link = FakeLink(
    messages: _talk(),
    state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: PcInfo(caps: {'looks', 'acts'})),
  );
  final dir = _looksDir;
  if (dir == null) return link;
  final rows = (jsonDecode(File('$dir/rows.json').readAsStringSync()) as List).cast<Map<String, Object?>>();
  for (final row in rows) {
    final file = (row['cover']! as Map)['file']! as String;
    link.files[file] = '$dir/$file';
  }
  link.answers['looks'] = (_) => {'ok': true, 'looks': rows, 'total': rows.length, 'next': null};
  link.answers['look_get'] = (_) => {'ok': true, 'file': 'zip', 'sha256': 'a' * 64, 'size': 9};
  link.files['zip'] = 'x.zip';
  link.lookDir = '$dir/pack';
  return link;
}

Future<void> _looks(WidgetTester t, {bool open = false}) async {
  await t.tap(find.byTooltip('設定'));
  await wait(t);
  await t.scrollUntilVisible(find.text('TA的外觀'), 160, scrollable: find.byType(Scrollable).last);
  final dir = _looksDir;
  final context = t.element(find.text('TA的外觀'));
  // 圖要在真的時間裡先讀好，跟畫面用同一個大小，不然假時鐘裡讀不完。
  if (dir != null) {
    await t.runAsync(() => Future.wait([
      for (var n = 0; n < 12; n++) precacheImage(ResizeImage(FileImage(File('$dir/cover$n.png')), height: 512), context),
    ]));
  }
  await t.tap(find.text('TA的外觀'));
  await wait(t);
  await _drawn(t);
  if (!open) return;
  await t.tap(find.text('頑皮的Gemini'));
  await wait(t);
  await _drawn(t);
}

/// 等圖檔真的讀進來再拍。
Future<void> _drawn(WidgetTester t) async {
  for (var n = 0; n < 4; n++) {
    await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 150)));
    await wait(t);
  }
}

FakeLink _cardsHere() => five.cardLink(
  on_: _pictures([], state: five.on),
  words: const [
    '這片天空的顏色，你應該會喜歡。',
    '今天那段想起來還是會笑。你說「我只睡五分鐘」，結果是兩個小時。\n\n我沒有叫你，因為看起來真的很累。下次換我睡。',
    '滑到一隻很像你說的那隻貓，忍不住先寄給你。',
  ],
  image: (id) => id == '2' ? null : _picture(int.parse(id)),
);

Future<void> _card(WidgetTester t, String id) async {
  await _place(t, '手帳');
  await _load(t);
  await t.tap(find.byType(PostcardTile).at(3 - int.parse(id)));
  await wait(t);
  await _load(t);
}

Future<void> _place(WidgetTester t, String label) async {
  await _room(t, label);
  await wait(t);
}

FakeLink _updating(UpdateState update) => FakeLink(
  messages: _talk(),
  state: LinkInfo(
    status: LinkStatus.connected,
    name: '夥伴',
    version: '0.2.0',
    code: 4,
    update: update,
    pc: PcInfo(
      caps: const {'update', 'blob_get'},
      app: AppUpdate(version: '0.3.0', code: 5, size: 46843210, sha256: '0' * 64, file: 'f_1'),
    ),
  ),
);

/// 測試環境沒有系統字型，也不會自己找表情字型，這裡補上；其他和 App 一樣。
class _App extends BuddyApp {
  const _App({required super.model, required super.character, super.scanner});

  @override
  Widget build(BuildContext context) {
    final app = super.build(context) as MaterialApp;
    ThemeData emoji(ThemeData t) {
      TextStyle? f(TextStyle? style) => style?.apply(fontFamily: 'Roboto', fontFamilyFallback: const ['Emoji']);
      ButtonStyle? b(ButtonStyle? style) =>
          style?.copyWith(textStyle: WidgetStateProperty.resolveWith((s) => f(style.textStyle?.resolve(s))));
      return t.copyWith(
        textTheme: t.textTheme.apply(fontFamily: 'Roboto', fontFamilyFallback: const ['Emoji']),
        appBarTheme: t.appBarTheme.copyWith(titleTextStyle: f(t.appBarTheme.titleTextStyle)),
        filledButtonTheme: FilledButtonThemeData(style: b(t.filledButtonTheme.style)),
        outlinedButtonTheme: OutlinedButtonThemeData(style: b(t.outlinedButtonTheme.style)),
        textButtonTheme: TextButtonThemeData(style: b(t.textButtonTheme.style)),
        dialogTheme: t.dialogTheme.copyWith(
          titleTextStyle: f(t.dialogTheme.titleTextStyle),
          contentTextStyle: f(t.dialogTheme.contentTextStyle),
        ),
        listTileTheme: t.listTileTheme.copyWith(
          titleTextStyle: f(t.listTileTheme.titleTextStyle),
          subtitleTextStyle: f(t.listTileTheme.subtitleTextStyle),
        ),
      );
    }

    return MaterialApp(
      debugShowCheckedModeBanner: false,
      theme: emoji(app.theme!),
      darkTheme: emoji(app.darkTheme!),
      locale: app.locale,
      supportedLocales: app.supportedLocales,
      localizationsDelegates: app.localizationsDelegates,
      builder: app.builder,
      home: app.home,
    );
  }
}

ChatMessage _me(String key, String text, {DateTime? at, SendState send = SendState.stored, String? why}) => ChatMessage(
  key: key,
  seq: send == SendState.stored ? 1 : null,
  mine: true,
  kind: 'self',
  text: text,
  at: at ?? DateTime.now(),
  send: send,
  why: why,
);

const _on = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  address: 'https://sample-words.trycloudflare.com',
  alwaysOn: true,
  notifications: true,
);

List<ChatMessage> _talk() {
  final y = DateTime.now().subtract(const Duration(days: 1));
  return [
    her(1, '你今天怎麼這麼晚還沒睡', at: y),
    her(2, '我剛剛看到一張鯨魚的圖，好大一隻 🐳', at: y, kind: 'proactive'),
    _me('a', '還在弄那個程式，快好了\n你先睡', at: y),
    her(4, '不要，我等你'),
    her(5, '連上電腦了', kind: 'notice'),
    her(6, '這個網址你看一下 https://example.com/whale 很好笑'),
    her(
      7,
      '我想把桌面那三張圖搬到我自己的資料夾，可以嗎',
      approval: const ApprovalAction(label: '✅ 照這樣做：搬 3 個檔案到TA的資料夾', token: 't'),
    ),
    _me('b', '可以'),
  ];
}

const _pc = PcInfo(
  caps: {'action', 'react', 'view_get', 'quote', 'edit', 'card', 'expires_at', 'presence', 'system', 'daily', 'update'},
  views: {'console': '控制台', 'menu': '全部功能', 'remind': '提醒清單', 'status': 'TA現在'},
);
const _now = LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: _pc, notifications: true, alwaysOn: true);
const _away = LinkInfo(status: LinkStatus.offline, name: '夥伴', pc: _pc);

Map<String, Object?> _button(String type, String label, [Map<String, Object?> more = const {}]) => {
  'type': type,
  'label': label,
  'token': label,
  'state': 'ready',
  ...more,
};

/// TA在做事、有還沒看過的系統通知。
const _busy = LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  pc: PcInfo(
    caps: {'action', 'react', 'view_get', 'quote', 'edit', 'card', 'expires_at', 'presence', 'system', 'daily'},
    views: {'console': '控制台', 'menu': '全部功能', 'status': 'TA的狀態', 'remind': '提醒'},
    her: HerNow(state: 'working', doing: '在滑脆，看到一隻很胖的貓'),
  ),
  notifications: true,
  alwaysOn: true,
  seen: {'daily': 'k31'},
);

FakeLink _rooms() => FakeLink(messages: _talk(), state: _busy)
  ..views['console'] = _console
  ..rooms['system'] = [
    her(20, '備份好了，1.2 GB。', at: DateTime(2026, 12, 24, 4, 10)),
    her(21, '這個月花到 US\$5.00，還有一半。', at: DateTime(2026, 12, 25, 9)),
    her(22, '新版 0.2.1 可以裝了，設定頁最下面有「下載更新」。', at: DateTime(2026, 12, 25, 9, 1)),
  ]
  ..rooms['daily'] = [
    her(30, '下雨天的便利商店有一種特別安靜的感覺', at: DateTime(2026, 12, 24, 21, 40)),
    her(31, '今天看到有人把貓叫「董事長」，我覺得很合理', at: DateTime(2026, 12, 25, 11, 5)),
  ];

List<ChatMessage> _round2() => [
  her(
    1,
    '我今天看到一隻很胖的貓',
    extra: {
      'reacts': {
        'me': ['😂'],
        'her': <String>[],
      },
    },
  ),
  ChatMessage(
    key: 'a',
    seq: 2,
    mine: true,
    kind: 'self',
    text: '在哪裡看到的',
    at: DateTime.now(),
    extra: MessageExtra.of({
      'quote': {'key': 'pc:1', 'role': 'her', 'text': '我今天看到一隻很胖的貓'},
      'reacts': {
        'me': <String>[],
        'her': ['❤️'],
      },
    }),
  ),
  her(
    3,
    '巷口那家早餐店',
    extra: {
      'quote': {'key': 'a', 'role': 'me', 'text': '在哪裡看到的'},
    },
  ),
  her(
    4,
    '晚上吃麵好不好',
    extra: {
      'actions': [_button('feedback', '👍 這樣很好'), _button('feedback', '👎 不太對')],
    },
  ),
];

List<ChatMessage> _cards() => [
  her(
    1,
    '要先弄哪一個？',
    extra: {
      'actions': [
        _button('choice', '桌面的檔案'),
        _button('choice', '那支影片', {'state': 'done'}),
        _button('choice', '都先不要'),
        _button('say', '你覺得呢'),
      ],
      'result': {'text': '好，我先弄影片。'},
    },
  ),
  her(
    2,
    '',
    extra: {
      'card': {
        'title': '今天的夥伴',
        'sections': [
          {
            'title': '在做什麼',
            'lines': ['在看 Threads', '晚上 11 點會休息'],
            'actions': [
              _button('open', '打開控制台', {'view': 'console'}),
              _button('link', '看原文', {'url': 'https://example.com'}),
            ],
          },
          {
            'title': '設定',
            'lines': <String>[],
            'actions': [
              _button('select', '說話的速度', {
                'title': '說話的速度',
                'options': [
                  {'value': 'slow', 'label': '慢慢說'},
                  {'value': 'mid', 'label': '一般', 'chosen': true},
                  {'value': 'fast', 'label': '快一點'},
                ],
              }),
              _button('input', '記一句', {'title': '要我記住什麼？', 'hint': '一句就好，寫重點', 'max': 200, 'multiline': true}),
              _button('command', '清掉這個話題', {'style': 'danger', 'confirm': '要我忘掉剛剛聊的這個話題，重新開始嗎？'}),
              _button('command', '舊的按鈕', {'state': 'expired'}),
              _button('command', '還不能用', {'state': 'off'}),
            ],
          },
        ],
        'footer': '下午 3:20 更新',
      },
    },
  ),
];

final _console = ViewCard(
  key: 'view:console',
  card: MessageCard.of({
    'title': '控制台',
    'sections': [
      {
        'title': '顯示卡',
        'lines': ['現在：沒有人用', '記憶體 3.1 / 8 GB'],
        'actions': [
          _button('command', '讓給遊戲'),
          _button('command', '搶回來', {'state': 'off'}),
          _button('command', '照平常', {'state': 'done'}),
        ],
      },
      {
        'title': 'TA自己做',
        'lines': ['開著，每天自己決定要做什麼'],
        'actions': [
          _button('command', '先停一下', {'confirm': '先停下TA自己做的事嗎？聊天照舊。'}),
        ],
      },
      {
        'title': '電腦',
        'lines': ['聊天服務：正常', '上次重開：今天早上 8:12'],
        'actions': [
          _button('open', '提醒清單', {'view': 'remind'}),
        ],
      },
    ],
    'footer': '往下拉可以重新整理',
  }),
);

List<ChatMessage> _md() => [
  ChatMessage(key: 'q', seq: 1, mine: true, kind: 'self', text: '幫我比一下這兩個', at: DateTime.now()),
  her(
    2,
    '看完了，**第二個比較好**，原因：\n\n1. 比較快\n2. 用的 `記憶體` 少\n\n| 項目 | 第一個 | 第二個 |\n|---|---:|---:|\n| 速度 | 12 秒 | 5 秒 |\n| 記憶體 | 8 GB | 3 GB |\n\n```python\ndef pick(a, b):\n    # 取比較快的那個\n    return a if a.seconds < b.seconds else b\n```\n\n> 數字是剛剛跑的\n\n來源在[這裡](https://example.com/a)，圖：![比較圖](https://example.com/a.png)',
    extra: {'format': 'md'},
  ),
];

List<ChatMessage> _late() => [
  her(1, '路上小心'),
  ChatMessage(
    key: 'x',
    mine: true,
    kind: 'self',
    text: '五點前幫我把電腦關掉',
    at: DateTime.now(),
    send: SendState.failed,
    why: 'expired',
  ),
  ChatMessage(key: 'w', mine: true, kind: 'self', text: '我在電梯裡，等一下說', at: DateTime.now(), send: SendState.waiting),
];

typedef Shot = (FakeLink Function(), Future<void> Function(WidgetTester, FakeLink)?);

void main() {
  Future<void> type(WidgetTester t, String text) async {
    await t.enterText(find.byType(EditableText).last, text);
    await wait(t);
  }

  final shots = <String, Shot>{
    '01_chat': (() => FakeLink(messages: _talk(), state: _on), null),
    '02_chat_typing': (
      () => FakeLink(
        messages: _talk(),
        state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', typing: true),
      ),
      (t, _) => type(t, '你在想什麼？打到一半的字會留在這裡'),
    ),
    '03_empty': (() => FakeLink(state: _on), null),
    '04_offline': (
      () => FakeLink(
        messages: [
          ..._talk(),
          _me('w', '我在電梯裡，等一下說', send: SendState.waiting),
        ],
        state: LinkInfo(
          status: LinkStatus.offline,
          name: '夥伴',
          lastContact: DateTime.now().subtract(const Duration(minutes: 7)),
        ),
      ),
      null,
    ),
    '05_send_failed': (
      () => FakeLink(
        messages: [
          ..._talk(),
          _me('f', '這句沒有送出去', send: SendState.failed),
          _me('g', '超過兩萬字的那一篇……', send: SendState.failed, why: 'too_long'),
        ],
        state: _on,
      ),
      null,
    ),
    '06_long_message': (
      () => FakeLink(
        messages: [
          her(1, '我寫了一篇今天的事，有點長。\n\n${'早上下雨，我看了三篇文章，其中一篇在講鯨魚怎麼睡覺：牠們會直直地浮在水裡，像一排柱子。' * 12}\n\n就這樣。'),
          _me('l', '我也回你一段長的。${'今天開了兩個會，程式改到第三版才過，晚餐是便利商店的飯糰。' * 5}'),
        ],
        state: _on,
      ),
      null,
    ),
    '07_rejected': (
      () => FakeLink(
        messages: _talk(),
        state: const LinkInfo(status: LinkStatus.rejected, name: '夥伴'),
      ),
      null,
    ),
    '08_settings': (() => FakeLink(messages: _talk(), state: _on), (t, _) => t.tap(find.byTooltip('設定'))),
    '09_unpair_dialog': (
      () => FakeLink(messages: _talk(), state: _on),
      (t, _) async {
        await t.tap(find.byTooltip('設定'));
        await wait(t);
        await t.scrollUntilVisible(find.text('解除配對'), 200, scrollable: find.byType(Scrollable).last);
        await t.ensureVisible(find.text('解除配對'));
        await wait(t);
        await t.tap(find.text('解除配對'));
      },
    ),
    '10_pair_scan': (() => FakeLink(state: const LinkInfo()), null),
    '10b_pair_not_a_pair_code': (
      () => FakeLink(state: const LinkInfo()),
      (t, _) {
        t.binding.defaultBinaryMessenger.setMockMethodCallHandler(
          SystemChannels.platform,
          (call) async => call.method == 'Clipboard.getData' ? {'text': 'https://example.com'} : null,
        );
        return t.tap(find.text('貼上連結'));
      },
    ),
    '11_pair_confirm': (() => FakeLink(state: const LinkInfo()), (t, _) => t.tap(find.text('這裡是相機畫面'))),
    '12_pair_expired': (
      () => FakeLink(state: const LinkInfo())..pairWhy = 'expired',
      (t, _) async {
        await t.tap(find.text('這裡是相機畫面'));
        await wait(t);
        await t.tap(find.widgetWithText(FilledButton, '配對'));
      },
    ),
    '13_quote_reactions': (
      () => FakeLink(messages: _round2(), state: _now),
      (t, _) async {
        await t.longPress(find.text('晚上吃麵好不好'));
        await wait(t);
        await t.tap(find.text('引用'));
        await wait(t);
        await type(t, '牛肉麵');
      },
    ),
    '14_long_press_menu': (
      () => FakeLink(messages: _round2(), state: _now),
      (t, _) => t.longPress(find.text('晚上吃麵好不好')),
    ),
    '15_card_buttons': (() => FakeLink(messages: _cards(), state: _now), null),
    '16_input_sheet': (
      () => FakeLink(messages: _cards(), state: _now),
      (t, _) async {
        await t.tap(find.text('記一句'));
        await wait(t);
        t.view.viewInsets = const FakeViewPadding(bottom: 840);
        await type(t, '明天早上提醒我帶傘');
      },
    ),
    '17_select_sheet': (() => FakeLink(messages: _cards(), state: _now), (t, _) => t.tap(find.textContaining('說話的速度'))),
    '18_confirm': (() => FakeLink(messages: _cards(), state: _now), (t, _) => t.tap(find.text('清掉這個話題'))),
    '19_markdown': (() => FakeLink(messages: _md(), state: _now), null),
    '20_deadline': (() => FakeLink(messages: _late(), state: _away), (t, _) => t.tap(find.text('設期限'))),
    '21_expired': (() => FakeLink(messages: _late(), state: _away), null),
    '22_view_page': (
      () => FakeLink(messages: _cards(), state: _now)..views['console'] = _console,
      (t, _) => t.tap(find.text('打開控制台')),
    ),
    '23_select_text': (
      () => FakeLink(messages: _round2(), state: _now),
      (t, _) async {
        await t.longPress(find.text('晚上吃麵好不好'));
        await wait(t);
        await t.tap(find.text('選一段文字'));
      },
    ),
    '24_her_status': (_rooms, null),
    '25_console_panel': (_rooms, (t, _) => t.tap(find.byTooltip('控制台'))),
    '26_system': (_rooms, (t, _) => _room(t, '系統通知')),
    '27_daily': (_rooms, (t, _) => _room(t, 'TA的日常')),
    '28_update': (() => _updating(const UpdateState()), null),
    '29_update_loading': (
      () => _updating(const UpdateState(phase: UpdatePhase.loading, got: 13631488)),
      (t, _) => t.tap(find.textContaining('有新版')),
    ),
    '30_update_failed': (
      () => _updating(const UpdateState(phase: UpdatePhase.failed, say: '斷線了。再按一次會從斷的地方接著下載。')),
      (t, _) => t.tap(find.textContaining('有新版')),
    ),
    '31_update_permission': (
      () => _updating(const UpdateState(phase: UpdatePhase.permission)),
      (t, _) => t.tap(find.textContaining('有新版')),
    ),
    '32_console_more': (_full, (t, _) => t.tap(find.byTooltip('控制台'))),
    '33_diary': (_full, (t, _) => _place(t, '日記')),
    '34_diary_versions': (
      _full,
      (t, _) async {
        await _place(t, '日記');
        await t.tap(find.text('這天TA寫了 2 次'));
      },
    ),
    '35_calendar': (_full, (t, _) => _place(t, '月曆')),
    '36_calendar_day': (
      _full,
      (t, _) async {
        await _place(t, '月曆');
        await t.tap(find.text('1'));
        await wait(t);
        await _load(t);
      },
    ),
    '37_bond': (_full, (t, _) => _place(t, '我們的事')),
    '38_search': (
      _full,
      (t, _) async {
        await t.tap(find.byTooltip('找以前說過的'));
        await wait(t);
        await t.enterText(find.byType(TextField).last, '貓');
        await t.pump(const Duration(seconds: 1));
      },
    ),
    '39_history': (
      _full,
      (t, _) async {
        await t.tap(find.byTooltip('找以前說過的'));
        await wait(t);
        await t.enterText(find.byType(TextField).last, '貓');
        await t.pump(const Duration(seconds: 1));
        await wait(t);
        await t.tap(find.textContaining('橘貓又來了', findRichText: true));
      },
    ),
    '40_past_in_chat': (_full, null),
    '41_pick_day': (_full, (t, _) => t.tap(find.text('改時間'))),
    '42_pick_time': (
      _full,
      (t, _) async {
        await t.tap(find.text('改時間'));
        await wait(t);
        await t.tap(find.text('確定'));
      },
    ),
    '43_change_words': (_full, (t, _) => t.tap(find.text('改內容'))),
    '44_panel_away': (_full, (t, _) => _place(t, '設定頁')),
    '45_pictures': (
      () => _pictures([
        _mineWith('a', '', [_picture(3, w: 1000)]),
        her(1, '你看這個天空', extra: {'files': [_picture(1)]}),
        her(2, '', extra: {'files': [_picture(2, w: 900, h: 1600), _picture(3, w: 1000), _picture(1)]}),
      ]),
      (t, _) => _load(t),
    ),
    '46_files': (
      () => _pictures([
        her(1, '整理好了', extra: {
          'files': [
            _doc('d1', '期末報告_最後版_真的最後版_這次不改了 📚🐋.pdf', 2411724),
            _doc('d2', '花費.xlsx', 48210),
          ],
        }),
        her(2, '這篇有點長，我先講重點。', extra: {'files': [_doc('d3', 'answer.md', 9120)]}),
        _mineWith('b', '幫我看這份', [_doc('d4', '合約.docx', 88064)]),
      ]),
      (t, _) => _load(t),
    ),
    '47_picture_page': (
      () => _pictures([her(1, '你看這個天空', extra: {'files': [_picture(1), _picture(2, w: 900, h: 1600)]})]),
      (t, _) async {
        await _load(t);
        await t.tap(find.byType(PictureBox).first);
        await wait(t);
        await _load(t);
      },
    ),
    '48_plus_panel': (() => _pictures(_talk()), (t, _) => t.tap(find.bySemanticsLabel('加圖片或檔案'))),
    '49_tray': (() => _pictures(_talk()), (t, link) => _share(t, link, '你看這幾張 https://example.com/sea')),
    '50_sending': (
      () => _pictures([
        ..._talk(),
        _mineWith('u', '這是今天拍的', [_picture(1)], send: SendState.waiting),
      ]),
      (t, link) async {
        link.emit(Sending('u', 450, 1000));
        await _load(t);
      },
    ),
    '51_not_sent': (
      () => _pictures([
        _mineWith('x', '', [_picture(1)], send: SendState.failed, why: 'missing', say: '檔案不在手機上了，重新選一次'),
        _mineWith('y', '這支影片', [_doc('d5', '影片.mp4', 41943040)], send: SendState.failed, why: 'too_big', say: '一個檔案最多 20 MB'),
      ]),
      (t, _) => _load(t),
    ),
    '52_voice': (
      () => _pictures([
        her(1, '你今天比較晚耶'),
        her(2, '', extra: {'files': [_doc('v1', '語音.m4a', 61000, kind: 'voice', secs: 7)]}),
        her(3, '', extra: {'files': [_doc('v2', '語音.m4a', 61000, kind: 'voice', secs: 75)]}),
      ]),
      (t, _) => _load(t),
    ),
    '53_link_map': (
      () => _pictures([
        her(1, '這個好好笑 https://example.com/cat', extra: _site(picture: true)),
        her(2, '還有這個 https://example.com/none', extra: _site(picture: false)),
        her(3, '晚上去這家好不好', extra: {'map': {'q': '老王麵店 台北', 'label': '老王麵店'}}),
      ]),
      (t, _) => _load(t),
    ),
    '54_old_pc': (
      () => _pictures(_talk(), state: _now),
      (t, link) => _share(t, link, 'https://example.com/sea'),
    ),
  };

  shots.addAll({
    '60_work': (() => five.workLink().link, (t, _) => _place(t, '交代的事')),
    '61_work_missed': (
      () => five.workLink().link,
      (t, _) async {
        await _place(t, '交代的事');
        await t.tap(find.text('沒做成'));
      },
    ),
    '62_work_small_big_text': (
      () => five.workLink().link,
      (t, _) async {
        small(t);
        await _place(t, '交代的事');
      },
    ),
    '63_postcards': (
      _cardsHere,
      (t, _) async {
        await _place(t, '手帳');
        await _load(t);
      },
    ),
    '64_postcard': (_cardsHere, (t, _) => _card(t, '3')),
    '65_postcard_no_picture': (_cardsHere, (t, _) => _card(t, '2')),
    '66_postcards_small_big_text': (
      _cardsHere,
      (t, _) async {
        small(t);
        await _place(t, '手帳');
        await _load(t);
      },
    ),
    '68_quiet': (
      () => FakeLink(messages: _talk(), state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: PcInfo(caps: {'quiet'}))),
      (t, _) => _place(t, '別吵我'),
    ),
    '69_chat_pet': (
      () => FakeLink(messages: _talk(), state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', pc: PcInfo(caps: {'touch'}))),
      (t, _) => _load(t),
    ),
    '69b_chat_pet_said': (
      () => FakeLink(messages: _talk(), state: const LinkInfo(status: LinkStatus.connected, name: '夥伴', typing: true, pc: PcInfo(caps: {'touch'})))
        ..answers['touch'] = (_) => {'ok': true, 'say': '戳我幹嘛，我在想晚餐要吃什麼'},
      (t, _) async {
        await _load(t);
        await t.tap(find.bySemanticsLabel('摸摸TA'));
        await wait(t);
      },
    ),
    '70_float': (_floating, (t, _) => _toFloat(t)),
    '70b_float_small_big_text': (
      _floating,
      (t, _) async {
        small(t);
        await _toFloat(t);
      },
    ),
    '67_postcard_in_chat': (
      () => _pictures([
        her(1, '滑到一隻很像你說的那隻貓，忍不住先寄給你。', kind: 'proactive', extra: {
          'files': [_picture(1)],
          'extra': {'postcard': {'id': '3', 'about': '滑脆看到的'}},
        }),
      ], state: five.on),
      (t, _) => _load(t),
    ),
  });

  // TA看得到的手機、挑 App、工坊。真的外觀圖放在 XL_LOOKS（目錄前 12 個），沒給就沒有圖。
  shots.addAll({
    '80_phone_sights': (() => FakeLink(messages: _talk(), state: _phoneOn), (t, _) => _sights(t)),
    '80b_phone_sights_small_big_text': (
      () => FakeLink(messages: _talk(), state: _phoneOn),
      (t, _) async {
        small(t);
        await wait(t);
        await _sights(t);
      },
    ),
    '81_phone_apps': (
      () => FakeLink(messages: _talk(), state: _phoneOn),
      (t, _) async {
        await _sights(t);
        await wait(t);
        await t.tap(find.text('挑不要給TA看的 App'));
      },
    ),
    '81b_phone_muted': (
      _muted,
      (t, _) async {
        await _sights(t);
        await t.scrollUntilVisible(find.text('TA自己關掉的通知'), 160, scrollable: find.byType(Scrollable).last);
        await wait(t);
        await t.tap(find.text('TA自己關掉的通知'));
      },
    ),
    '82_looks': (_shop, (t, _) => _looks(t)),
    '82b_looks_small_big_text': (
      _shop,
      (t, _) async {
        small(t);
        await wait(t);
        await _looks(t);
      },
    ),
    '83_look': (_shop, (t, _) => _looks(t, open: true)),
    '83b_look_small_big_text': (
      _shop,
      (t, _) async {
        small(t);
        await wait(t);
        await _looks(t, open: true);
      },
    ),
    '84_look_on': (
      _shop,
      (t, _) async {
        await _looks(t, open: true);
        await t.scrollUntilVisible(find.text('換成這個'), 120, scrollable: find.byType(Scrollable).last);
        await t.tap(find.text('換成這個'));
        await wait(t);
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 400)));
      },
    ),
  });

  shoot(shots);
}

/// 每一個畫面拍深色、淺色各一張。
void shoot(Map<String, Shot> shots) {
  if (_out != null) {
    setUpAll(() async {
      autoUpdateGoldenFiles = true;
      await _paintPhotos();
    });
    tearDownAll(() => File(_photos.first).parent.deleteSync(recursive: true));
  }

  for (final MapEntry(key: name, value: (make, act)) in shots.entries) {
    for (final dark in [false, true]) {
      testWidgets('$name ${dark ? 'dark' : 'light'}', skip: _out == null, (t) async {
        // 測試預設把陰影畫成實心色塊，截圖要畫真的。
        debugDisableShadows = false;
        await t.runAsync(_fonts);
        t.view.physicalSize = const Size(1080, 2340);
        t.view.devicePixelRatio = 3;
        t.view.padding = const FakeViewPadding(top: 90, bottom: 60);
        t.platformDispatcher.platformBrightnessTestValue = dark ? Brightness.dark : Brightness.light;
        addTearDown(t.view.reset);
        addTearDown(t.platformDispatcher.clearAllTestValues);
        final character = (await t.runAsync(Character.load))!;
        final link = make();
        // 先看到聊天的那種：小鯨魚站在輸入框上。
        Widget chatOnly(Widget app) => name.contains('chat_pet') || name.contains('_look')
            ? RoomScope(room: RoomPrefs(FakeRoom(), {'prefs': '{"home":"chat"}'}), child: app)
            : app;
        await t.pumpWidget(
          chatOnly(_App(
            model: LinkModel(link),
            character: character,
            scanner: (_, onCode) => ColoredBox(
              color: const Color(0xFF2A2D33),
              child: TextButton(
                onPressed: () => onCode('buddy://pair?v=1&k=x&s=y&n=%E5%A4%A5%E4%BC%B4&a=https%3A%2F%2Fa.example'),
                child: const Text(
                  '這裡是相機畫面',
                  style: TextStyle(color: Colors.white70, fontFamily: 'Roboto'),
                ),
              ),
            ),
          )),
        );
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 200)));
        await wait(t);
        await t.runAsync(
          () => precacheImage(
            AssetImage('assets/characters/${character.id}/avatar.png'),
            t.element(find.byType(Scaffold).first),
          ),
        );
        await wait(t);
        await act?.call(t, link);
        await wait(t);
        await expectLater(
          find.byType(MaterialApp),
          matchesGoldenFile(Uri.directory(_out!).resolve('${name}_${dark ? 'dark' : 'light'}.png')),
        );
        await t.pumpWidget(const SizedBox());
        await wait(t);
        debugDisableShadows = true;
      });
    }
  }
}
