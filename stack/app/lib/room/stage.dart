// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/companion/companion_stage.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: Android only; the page is served and guarded by this App's own web shell (web/); no cover shots, workshop or adapters; opens itself again when Android closed the page; draws half the frames in battery saver; keeps drawing in split screen.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';

import '../common/seen.dart';
import '../web/page_server.dart';
import '../web/web_shell.dart';
import 'room_prefs.dart';
import 'stage_files.dart';

/// Phones with less memory than this get a smaller texture (4096² is about
/// 64 MB of GPU memory, more with mipmaps).
const _bigTextureFromBytes = 5 * 1024 * 1024 * 1024;

/// The page's start-up options for this phone (stage.js and scene.js read them).
///
/// Memory sets what the page can't take back once the GPU has run out (the page
/// is killed): how big her textures are and, on phones Android calls low on
/// memory, how dense the canvases are. How fast the phone draws isn't guessed
/// from it: the stage measures that and sheds resolution itself, starting where
/// it settled last time.
Map<String, String> companionStageQuery(
  RoomPrefs room, {
  bool reduceMotion = false,
  bool customBackdrop = false,
}) {
  final small = room.totalMem > 0 && room.totalMem < _bigTextureFromBytes;
  final quality = room.quality;
  final view = room.view;
  return {
    if (small || room.lowRam) 'maxTexture': '2048',
    if (room.lowRam) ...{'antialias': '0', 'dpr': '1.5', 'gpuBudget': 'low'},
    if (quality != null && quality >= 0.5 && quality < 1) 'quality': quality.toStringAsFixed(2),
    if (reduceMotion) 'reduceMotion': '1',
    if (customBackdrop) 'backdrop': 'custom',
    if (view != null) ...{'viewZoom': '${view.zoom}', 'viewX': '${view.x}', 'viewY': '${view.y}'},
  };
}

/// Sends commands to the stage; does nothing until it is ready.
class CompanionStageController {
  CompanionStageController({this.sink});

  /// Tests watch commands here instead of a WebView.
  void Function(String type, Map<String, Object?> args)? sink;

  final _shell = WebShellController();
  bool _ready = false;

  void command(String type, [Map<String, Object?> args = const {}]) {
    sink?.call(type, args);
    if (!_ready) return;
    // Structured and JSON-encoded: nothing from a reply becomes script.
    unawaited(_shell.run('stage.command(${jsonEncode({'type': type, ...args})})'));
  }
}

/// TA做得出來的：模型自己帶的表情和動作（檔案原名），和舞台幫TA做的動作。
typedef CompanionModel = ({List<String> expressions, List<String> motions, List<String> actions});

/// What the stage tells the page.
class CompanionStageEvents {
  const CompanionStageEvents({
    required this.onReady,
    required this.onFailed,
    required this.onTouch,
    required this.onMood,
    required this.onObject,
    required this.onActivity,
  });

  final ValueChanged<CompanionModel> onReady;

  /// 開不起來的原因，給人看的一句話。
  final ValueChanged<String> onFailed;
  final void Function(String zone, String kind) onTouch;

  /// What she looks like now; `sleeping` when she fell asleep by herself.
  final ValueChanged<String> onMood;

  /// One of her things was tapped: `snack`, `play` or `rest`.
  final ValueChanged<String> onObject;

  /// What she's doing changed (also when it ran out): `idle` / `snack` / `play` / `rest`.
  final ValueChanged<String> onActivity;
}

/// 測試用：不開 WebView，直接拿到舞台的事件。
typedef StageBuilder = Widget Function(CompanionStageController controller, CompanionStageEvents events);

const companionStageMissing = '這個安裝檔沒有放會動的角色';

/// 只是慢：舞台留著繼續載，載好了照樣走進來。
const companionStageSlow = '等了 40 秒TA還沒走進來';

class CompanionStage extends StatefulWidget {
  const CompanionStage({
    super.key,
    required this.room,
    required this.controller,
    required this.events,
    this.customBackdrop = false,
    this.active = true,
    this.bundle,
  });

  final RoomPrefs room;
  final CompanionStageController controller;
  final CompanionStageEvents events;

  /// True when Flutter draws the user's chosen backdrop behind the WebView,
  /// keeping her props and floating marks while hiding the built-in ocean scene.
  final bool customBackdrop;

  /// 整個舞台被蓋住時給 false，停下來不畫。
  final bool active;
  final AssetBundle? bundle;

  @override
  State<CompanionStage> createState() => _CompanionStageState();
}

class _CompanionStageState extends State<CompanionStage> with WidgetsBindingObserver {
  static const _readyTimeout = Duration(seconds: 40);

  PageServer? _server;
  WebSource? _page;
  Timer? _timeout;
  AppLifecycleState? _lifecycle;
  bool _routeVisible = true;
  bool? _appliedPause;
  bool? _appliedSaver;
  bool? _loadedCustomBackdrop;
  bool _openedCustomBackdrop = false;
  bool _reduceMotion = false;
  int _run = 0;
  DateTime? _lostAt;

  @override
  void initState() {
    super.initState();
    _lifecycle = WidgetsBinding.instance.lifecycleState;
    WidgetsBinding.instance.addObserver(this);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) unawaited(_start());
    });
    widget.room.addListener(_syncSaver);
  }

  @override
  void didUpdateWidget(CompanionStage oldWidget) {
    super.didUpdateWidget(oldWidget);
    _syncBackdrop();
    _syncVisibility();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // Off only when a page covers the room whole: a sheet or a dialog over her
    // leaves her moving under it, not frozen.
    _routeVisible = TickerMode.valuesOf(context).enabled;
    _syncVisibility();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _lifecycle = state;
    _syncVisibility();
  }

  void _syncVisibility() {
    if (!widget.controller._ready) return;
    final pause = !_routeVisible || !widget.active || !appSeen(_lifecycle);
    if (_appliedPause == pause) return;
    _appliedPause = pause;
    widget.controller.command(pause ? 'pause' : 'resume');
  }

  void _syncSaver() {
    if (!widget.controller._ready || _appliedSaver == widget.room.saver) return;
    _appliedSaver = widget.room.saver;
    widget.controller.command('saver', {'on': widget.room.saver});
  }

  void _syncBackdrop() {
    if (!widget.controller._ready || _loadedCustomBackdrop == widget.customBackdrop) return;
    _loadedCustomBackdrop = widget.customBackdrop;
    widget.controller.command('backdrop', {'mode': widget.customBackdrop ? 'custom' : 'water'});
  }

  Future<void> _start() async {
    final reduceMotion = MediaQuery.maybeDisableAnimationsOf(context) ?? false;
    final files = await companionStageFiles(widget.bundle);
    if (!mounted) return;
    if (files == null) return _fail(companionStageMissing);
    try {
      final server = await PageServer.start(files);
      if (!mounted) return unawaited(server.close());
      _server = server;
      _reduceMotion = reduceMotion;
      _open();
    } on Object catch (error) {
      if (kDebugMode) debugPrint('[companion] $error');
      _fail('TA沒有走進來');
    }
  }

  void _open() {
    _openedCustomBackdrop = widget.customBackdrop;
    final query = companionStageQuery(widget.room, reduceMotion: _reduceMotion, customBackdrop: widget.customBackdrop);
    // 網址不同，外殼才會重開。
    setState(() => _page = ServedPage(_server!.url('app/index.html', query: {...query, 'run': '${++_run}'})));
    _timeout?.cancel();
    _timeout = Timer(_readyTimeout, () => _fail(companionStageSlow));
  }

  void _fail(String why) {
    _timeout?.cancel();
    if (mounted) widget.events.onFailed(why);
  }

  void _onMessage(String raw) {
    final Object? message;
    try {
      message = jsonDecode(raw);
    } on FormatException {
      return;
    }
    if (message is! Map) return;
    final events = widget.events;
    switch (message['type']) {
      case 'ready':
        _timeout?.cancel();
        widget.controller._ready = true;
        _appliedPause = _appliedSaver = null;
        _loadedCustomBackdrop = _openedCustomBackdrop;
        _syncVisibility();
        _syncSaver();
        _syncBackdrop();
        List<String> names(Object? list) => [
          if (list is List)
            for (final name in list)
              if (name is String) name,
        ];
        events.onReady((
          expressions: names(message['expressions']),
          motions: names(message['motions']),
          actions: names(message['actions']),
        ));
      case 'error':
        if (kDebugMode) debugPrint('[companion] ${message['message']}');
        _fail('TA沒有走進來');
      case 'touch':
        final zone = message['zone'];
        final kind = message['kind'];
        if (zone is String && kind is String) events.onTouch(zone, kind);
      case 'mood':
        final mood = message['mood'];
        if (mood is String) events.onMood(mood);
      case 'object':
        final id = message['id'];
        if (id is String && const {'snack', 'play', 'rest'}.contains(id)) events.onObject(id);
      case 'activity':
        final name = message['name'];
        if (name is String) events.onActivity(name);
      case 'quality':
        final value = message['value'];
        if (value is num && value >= 0.5 && value <= 1) widget.room.quality = value.toDouble();
      case 'view':
        final (zoom, x, y) = (message['zoom'], message['x'], message['y']);
        if (zoom is num && x is num && y is num && zoom > 0) {
          widget.room.view = (zoom: zoom.toDouble(), x: x.toDouble(), y: y.toDouble());
        }
    }
  }

  /// 系統把網頁收掉：自己重開。一分鐘內又被收掉就停下來，免得一直重開。
  void _onLost() {
    widget.controller._ready = false;
    final now = DateTime.now();
    final again = _lostAt == null || now.difference(_lostAt!) > const Duration(minutes: 1);
    _lostAt = now;
    again ? _open() : _fail('手機一直把TA收走，可能是記憶體不夠');
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    widget.room.removeListener(_syncSaver);
    _timeout?.cancel();
    widget.controller._ready = false;
    unawaited(_server?.close());
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final page = _page;
    if (page == null) return const SizedBox.expand();
    return WebShell(
      source: page,
      controller: widget.controller._shell,
      onMessage: _onMessage,
      onLost: _onLost,
      transparent: true,
      active: widget.active,
      // Her touch handling lives in the page: strokes must not become scrolls
      // or the back gesture's competitors.
      gestureRecognizers: {Factory<OneSequenceGestureRecognizer>(EagerGestureRecognizer.new)},
    );
  }
}
