// Follows DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/whale_island/whale_island_stage_sheet.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: a backdrop of her room (a cut-out picture behind her) and one page to turn it on; no numbers, plaque, star, card or random rooms; served and guarded by this App's own web shell (web/).
import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../common/brief_notice.dart';
import '../common/feel.dart';
import '../link/acts.dart';
import '../theme/theme.dart';
import '../web/page_server.dart';
import '../web/web_shell.dart';
import 'appearance.dart';
import 'backdrop.dart';
import 'room_prefs.dart';
import 'segmented_pill.dart';

const _folder = 'assets/island';

/// 去背那張圖的長寬。
const _shot = Size(1080, 900);

/// TA後面的鯨嶼：浮在天上的小屋。他轉過就是那一面，沒有就用 App 帶的。
class IslandPicture extends StatelessWidget {
  const IslandPicture({super.key, required this.appearance});

  final CompanionAppearance appearance;

  @override
  Widget build(BuildContext context) {
    final mood = appearance.islandMood;
    final path = appearance.islandShots[mood];
    final own = Image.asset('$_folder/${mood.name}.webp', fit: BoxFit.contain, gaplessPlayback: true);
    return LayoutBuilder(
      builder: (context, room) {
        // TA站在前面，所以往上擺；橫的或很寬的畫面不要大到蓋滿。
        final width = [room.maxWidth * 1.06, room.maxHeight * 0.66 * _shot.aspectRatio].reduce((a, b) => a < b ? a : b);
        return OverflowBox(
          alignment: const Alignment(0, -0.64),
          minWidth: 0,
          minHeight: 0,
          maxWidth: width,
          maxHeight: width / _shot.aspectRatio,
          child: AnimatedSwitcher(
            duration: AppMotion.of(context, AppMotion.emphasized),
            child: SizedBox.expand(
              key: ValueKey((mood, path)),
              child: path == null
                  ? own
                  : Image.file(File(path), fit: BoxFit.contain, gaplessPlayback: true, errorBuilder: (_, _, _) => own),
            ),
          ),
        );
      },
    );
  }
}

/// 測試用：不開 WebView，直接拿到頁面會收到的話、送出它會說的話。
typedef IslandStage = Widget Function(void Function(String message) say, void Function(Future<void> Function(String) run) attach);

/// 鯨嶼整頁：可以轉、可以摸屋裡的東西、切清晨／落日／深夜。離開時留下轉到的那一面當TA的房間。
class IslandPage extends StatefulWidget {
  const IslandPage({super.key, required this.room, required this.acts, this.stage});

  final RoomPrefs room;
  final HisActs acts;
  final IslandStage? stage;

  @override
  State<IslandPage> createState() => _IslandPageState();
}

Future<void> openIsland(BuildContext context, RoomPrefs room, HisActs acts) =>
    Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => IslandPage(room: room, acts: acts)));

/// 屋裡碰得到的東西，記給TA時怎麼說。沒列的不記。
const _things = {
  'whale_pet': '摸了小鯨魚布偶',
  'vinyl_toggle': '唱片機',
  'lamp_toggle': '落地燈',
  'fireplace_stoke': '壁爐',
};

class _IslandPageState extends State<IslandPage> {
  static const _readyTimeout = Duration(seconds: 30);
  static const _shotTimeout = Duration(seconds: 5);

  final _shell = WebShellController();
  Future<void> Function(String)? _run;
  PageServer? _server;
  WebSource? _page;
  Timer? _slow;
  Completer<Map<Object?, Object?>?>? _shots;
  bool _ready = false;
  bool _failed = false;
  bool _touched = false;
  bool _leaving = false;
  int _times = 0;

  IslandMood get _mood => widget.room.appearance.islandMood;

  @override
  void initState() {
    super.initState();
    unawaited(_start());
  }

  Future<void> _start() async {
    _slow = Timer(_readyTimeout, _fail);
    if (widget.stage != null) return;
    try {
      _server ??= await PageServer.start({
        'index.html': () async {
          final data = await rootBundle.load('$_folder/index.html');
          return data.buffer.asUint8List(data.offsetInBytes, data.lengthInBytes);
        },
      });
      if (!mounted) return unawaited(_server!.close());
      setState(
        () => _page = ServedPage(
          _server!.url('index.html', query: {'embed': '1', 'days': '1', 'mood': _mood.name, 'run': '${++_times}'}),
        ),
      );
    } on Object {
      _fail();
    }
  }

  void _fail() {
    _slow?.cancel();
    if (mounted && !_ready) setState(() => _failed = true);
  }

  void _retry() {
    setState(() => _failed = _ready = false);
    unawaited(_start());
  }

  void _onLost() {
    setState(() => _ready = false);
    _fail();
  }

  Future<void> _tell(String script) => _run?.call(script) ?? _shell.run(script);

  void _onMessage(String raw) {
    final Object? message;
    try {
      message = jsonDecode(raw);
    } on FormatException {
      return;
    }
    if (message is! Map) return;
    switch (message['type']) {
      case 'ready':
        _slow?.cancel();
        widget.acts.did('island', name: _mood.label);
        setState(() {
          _ready = true;
          _failed = false;
        });
      case 'event':
        if (_things[message['name']] case final thing?) {
          Feel.tap();
          widget.acts.did('island', name: thing);
        }
      case 'shots':
        final shots = message['shots'];
        _shots?.complete(shots is Map ? shots : null);
        _shots = null;
    }
  }

  void _pick(IslandMood mood) {
    if (mood == _mood) return;
    widget.room.appearance = widget.room.appearance.copyWith(islandMood: mood);
    widget.acts.did('island', name: mood.label);
    unawaited(_tell("window.__WHALE_API__.setMood('${mood.name}')"));
    setState(() {});
  }

  /// 轉到哪一面就拍哪一面，三個時候各一張，之後換時間不用再打開。
  Future<void> _leave() async {
    if (_leaving) return;
    if (!_ready || !_touched) return Navigator.of(context).pop();
    setState(() => _leaving = true);
    final shots = _shots = Completer();
    unawaited(
      _tell('''
(()=>{const w=window.__WHALE_API__,now=w.getState().mood,shots={};
for(const m of ${jsonEncode([for (final mood in IslandMood.values) mood.name])}){w.setMood(m);shots[m]=w.captureWebP(${_shot.width.toInt()},${_shot.height.toInt()},'cutout').split(',')[1]}
w.setMood(now);XlApp.postMessage(JSON.stringify({type:'shots',shots}))})()'''),
    );
    final got = await shots.future.timeout(_shotTimeout, onTimeout: () => null);
    _shots = null;
    final kept = await _keep(got);
    if (!mounted) return;
    if (!kept) showBriefNotice(context, '這一面沒留下來，房間還是原來那一面');
    Navigator.of(context).pop();
  }

  Future<bool> _keep(Map<Object?, Object?>? shots) async {
    if (shots == null) return false;
    try {
      return await widget.room.keepIsland({
        for (final mood in IslandMood.values) mood: base64Decode(shots[mood.name]! as String),
      });
    } on Object {
      return false;
    }
  }

  @override
  void dispose() {
    _slow?.cancel();
    unawaited(_server?.close());
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final appearance = widget.room.appearance;
    final page = _page;
    return PopScope(
      canPop: false,
      onPopInvokedWithResult: (popped, _) {
        if (!popped) unawaited(_leave());
      },
      child: Theme(
        data: companionRoomTheme(
          appearance.copyWith(backdrop: CompanionBackdropKind.island),
          MediaQuery.platformBrightnessOf(context),
        ),
        child: Builder(
          builder: (context) {
            final scheme = Theme.of(context).colorScheme;
            return Scaffold(
              backgroundColor: const Color(0xFF0D152A),
              body: Stack(
                fit: StackFit.expand,
                children: [
                  if (!_ready)
                    CompanionRoomBackdrop(appearance: appearance.copyWith(backdrop: CompanionBackdropKind.island)),
                  if (!_failed)
                    Semantics(
                      label: '鯨嶼，拖著可以轉',
                      child: Opacity(
                        // 還沒畫好前是一片底色，先讓後面那張圖撐著。
                        opacity: _ready ? 1 : 0.01,
                        child: Listener(
                          onPointerMove: (_) => _touched = true,
                          child:
                              widget.stage?.call(_onMessage, (run) => _run = run) ??
                              (page == null
                                  ? const SizedBox.expand()
                                  : WebShell(
                                      source: page,
                                      controller: _shell,
                                      onMessage: _onMessage,
                                      onLost: _onLost,
                                      gestureRecognizers: {
                                        Factory<OneSequenceGestureRecognizer>(EagerGestureRecognizer.new),
                                      },
                                    )),
                        ),
                      ),
                    ),
                  SafeArea(
                    child: Column(
                      children: [
                        Row(
                          children: [
                            BackButton(color: scheme.onSurface),
                            Expanded(
                              child: Text(
                                '鯨嶼',
                                style: Theme.of(context).textTheme.titleMedium?.copyWith(color: scheme.onSurface),
                              ),
                            ),
                          ],
                        ),
                        const Spacer(),
                        if (_failed)
                          Padding(
                            padding: const EdgeInsets.all(24),
                            child: FilledButton.tonal(onPressed: _retry, child: const Text('鯨嶼沒有打開，再試一次')),
                          )
                        else if (!_ready || _leaving)
                          Padding(
                            padding: const EdgeInsets.all(24),
                            child: Text(
                              _leaving ? '留下這一面…' : '鯨嶼打開中…',
                              style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: scheme.onSurface),
                            ),
                          ),
                        Padding(
                          padding: const EdgeInsets.fromLTRB(24, 0, 24, 16),
                          child: ConstrainedBox(
                            constraints: const BoxConstraints(maxWidth: 360),
                            child: SegmentedPill<IslandMood>(
                              segments: [for (final mood in IslandMood.values) PillSegment(mood, mood.label)],
                              selected: _mood,
                              onChanged: _leaving ? null : _pick,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }
}
