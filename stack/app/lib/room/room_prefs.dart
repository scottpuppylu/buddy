// The view, the resolution and the backdrop file kept between visits follow DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/companion/companion_appearance.dart and app/lib/ui/companion/companion_stage.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: one JSON kept by the App's own Kotlin (XlRoomPlugin.kt) instead of shared_preferences and path_provider.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:ui' as ui;

import 'package:flutter/services.dart';
import 'package:flutter/widgets.dart';

import 'appearance.dart';
import 'stage.dart';

/// 房間要向手機問的和存的。測試換成假的。
abstract class RoomDevice {
  /// `prefs`（上次存的 JSON）、`totalMem`、`lowRam`、`saver`、`room`（從小工具點開的）。
  Future<Map<String, Object?>> load();
  Future<void> save(String prefs);

  /// 請他選一張照片，複製進 App 自己的資料夾，回那個檔的位置；沒選就是 null。
  Future<String?> pickImage();
  Future<void> dropImage(String path);

  /// 把 App 自己畫的一張圖收進同一個資料夾，回那個檔的位置。
  Future<String> keepImage(Uint8List bytes);

  /// 螢幕亮著嗎：離開 App 時分得出是切走還是關螢幕。
  Future<bool> screenOn();

  /// 桌面小工具重畫。
  Future<void> redrawWidget();

  /// `saver`（省電模式開關，bool）、`room`（從小工具點進來）。
  void listen(void Function(String event, Object? value) onEvent);
}

class ChannelRoomDevice implements RoomDevice {
  static const _channel = MethodChannel('app.buddy.phone/room');

  @override
  Future<Map<String, Object?>> load() async => await _channel.invokeMapMethod<String, Object?>('load') ?? const {};

  @override
  Future<void> save(String prefs) => _channel.invokeMethod('save', prefs);

  @override
  Future<String?> pickImage() => _channel.invokeMethod<String>('pickImage');

  @override
  Future<void> dropImage(String path) => _channel.invokeMethod('dropImage', path);

  @override
  Future<String> keepImage(Uint8List bytes) async => (await _channel.invokeMethod<String>('keepImage', bytes))!;

  @override
  Future<bool> screenOn() async => await _channel.invokeMethod<bool>('screenOn') ?? true;

  @override
  Future<void> redrawWidget() => _channel.invokeMethod('widget');

  @override
  void listen(void Function(String event, Object? value) onEvent) => _channel.setMethodCallHandler((call) async {
    onEvent(call.method, call.arguments);
  });
}

/// 房間裡的對話：收起來、開一半、整頁。
enum RoomTalk { away, half, full }

/// 打開 App 先看到哪裡。
enum HomeView { room, chat }

/// 第一次配對好之後的「要不要開這些」：還沒配對過、正要看、看過了。
enum StartPart { none, now, done }

/// 他用兩指把TA放在哪、多大。
typedef RoomView = ({double zoom, double x, double y});

/// 房間記得的事：外觀、TA的大小位置、畫質、對話開到哪。
class RoomPrefs extends ChangeNotifier {
  RoomPrefs(this.device, [Map<String, Object?> loaded = const {}, this.stage]) {
    totalMem = (loaded['totalMem'] as num?)?.toInt() ?? 0;
    lowRam = loaded['lowRam'] == true;
    _saver = loaded['saver'] == true;
    fromWidget = loaded['room'] == true;
    try {
      final saved = jsonDecode(loaded['prefs'] as String? ?? '{}') as Map<String, Object?>;
      if (saved['appearance'] case final Map<String, Object?> json) _appearance = CompanionAppearance.fromJson(json);
      if (saved['quality'] case final num value when value >= 0.5 && value <= 1) _quality = value.toDouble();
      if (saved['view'] case {'zoom': final num zoom, 'x': final num x, 'y': final num y} when zoom > 0) {
        _view = (zoom: zoom.toDouble(), x: x.toDouble(), y: y.toDouble());
      }
      _home = HomeView.values.asNameMap()[saved['home']] ?? HomeView.room;
      _pet = saved['pet'] != false;
      _start = StartPart.values.asNameMap()[saved['start']] ?? StartPart.none;
      if (loaded['room'] != true) _talk = RoomTalk.values.asNameMap()[saved['talk']] ?? RoomTalk.away;
    } on Object {
      // 讀不懂就從頭來。
    }
    if (_appearance.imagePath case final path? when !File(path).existsSync()) {
      _appearance = _withoutImage;
    }
    device.listen((event, value) {
      if (event == 'saver') {
        _saver = value == true;
        notifyListeners();
      } else if (event == 'room') {
        _calls.add(null);
      }
    });
  }

  static Future<RoomPrefs> load([RoomDevice? device]) async {
    final from = device ?? ChannelRoomDevice();
    try {
      return RoomPrefs(from, await from.load());
    } on Object {
      return RoomPrefs(from);
    }
  }

  final RoomDevice device;

  /// 測試用的假舞台；平常是 null，用網頁那個。
  final StageBuilder? stage;
  late final int totalMem;
  late final bool lowRam;

  /// 這次是從小工具點開 App 的；算過一次就清掉。
  bool fromWidget = false;

  final _calls = StreamController<void>.broadcast();

  /// 從桌面小工具點進來。
  Stream<void> get calls => _calls.stream;

  bool _saver = false;

  /// 手機正開著省電模式。
  bool get saver => _saver;

  CompanionAppearance _appearance = const CompanionAppearance();
  CompanionAppearance get appearance => _appearance;
  CompanionAppearance get _withoutImage => _appearance.copyWith(
    clearImage: true,
    backdrop: _appearance.backdrop == CompanionBackdropKind.image ? CompanionBackdropKind.theme : null,
  );

  set appearance(CompanionAppearance next) {
    if (next == _appearance) return;
    _appearance = next;
    notifyListeners();
    _save();
  }

  double? _quality;
  double? get quality => _quality;
  set quality(double? value) {
    _quality = value;
    _save();
  }

  RoomView? _view;
  RoomView? get view => _view;
  set view(RoomView? value) {
    _view = value;
    if (value != null) _dragged.add(null);
    _save();
  }

  final _dragged = StreamController<void>.broadcast();

  /// 他用兩指把TA挪了位置或放大縮小。
  Stream<void> get dragged => _dragged.stream;

  StartPart _start = StartPart.none;

  /// 看到一半去手機設定、App 被關掉，回來還在那一頁；看過就不再出現。
  bool get starting => _start == StartPart.now;

  /// 配對好了。第一次才會變成要看。
  void paired() => _started(StartPart.none, StartPart.now);
  void startDone() => _started(StartPart.now, StartPart.done);

  void _started(StartPart from, StartPart to) {
    if (_start != from) return;
    _start = to;
    notifyListeners();
    _save();
  }

  HomeView _home = HomeView.room;

  /// 打開 App 先看到房間還是聊天。
  HomeView get home => _home;
  set home(HomeView value) {
    if (value == _home) return;
    _home = value;
    notifyListeners();
    _save();
  }

  bool _pet = true;

  /// 沒有房間的聊天頁放一隻小鯨魚。
  bool get pet => _pet;
  set pet(bool value) {
    if (value == _pet) return;
    _pet = value;
    notifyListeners();
    _save();
  }

  RoomTalk _talk = RoomTalk.away;

  /// 上次對話開到哪。
  RoomTalk get talk => _talk;
  set talk(RoomTalk value) {
    if (value == _talk) return;
    _talk = value;
    _save();
  }

  Timer? _saving;

  void _save() {
    _saving?.cancel();
    _saving = Timer(const Duration(milliseconds: 200), () {
      final view = _view;
      unawaited(
        device
            .save(
              jsonEncode({
                'appearance': _appearance.toJson(),
                'quality': ?_quality,
                if (view != null) 'view': {'zoom': view.zoom, 'x': view.x, 'y': view.y},
                'talk': _talk.name,
                'home': _home.name,
                'start': _start.name,
                'pet': _pet,
              }),
            )
            .catchError((Object _) {}),
      );
    });
  }

  /// 選一張照片當背景。打不開的照片不換，回 false；沒選回 null。
  Future<bool?> pickImage() async {
    final path = await device.pickImage();
    if (path == null) return null;
    if (!await _canDecode(File(path))) {
      unawaited(device.dropImage(path));
      return false;
    }
    final old = _appearance.imagePath;
    appearance = _appearance.copyWith(backdrop: CompanionBackdropKind.image, imagePath: path);
    if (old != null && old != path) unawaited(device.dropImage(old));
    return true;
  }

  /// 鯨嶼換成他轉到的那一面。有一張讀不出來就整組不換，回 false。
  Future<bool> keepIsland(Map<IslandMood, Uint8List> shots) async {
    final next = <IslandMood, String>{};
    for (final MapEntry(key: mood, value: bytes) in shots.entries) {
      final path = await device.keepImage(bytes);
      next[mood] = path;
      if (!await _canDecode(File(path))) {
        for (final path in next.values) {
          unawaited(device.dropImage(path));
        }
        return false;
      }
    }
    final old = _appearance.islandShots.values.toList();
    appearance = _appearance.copyWith(islandShots: next);
    for (final path in old) {
      unawaited(device.dropImage(path));
    }
    return true;
  }

  void dropIsland() {
    for (final path in _appearance.islandShots.values) {
      unawaited(device.dropImage(path));
    }
    appearance = _appearance.copyWith(islandShots: const {});
  }

  void dropImage() {
    final old = _appearance.imagePath;
    if (old == null) return;
    appearance = _withoutImage;
    unawaited(device.dropImage(old));
  }

  static Future<bool> _canDecode(File file) async {
    ui.Codec? codec;
    ui.FrameInfo? frame;
    try {
      codec = await ui.instantiateImageCodec(await file.readAsBytes(), targetWidth: 64);
      frame = await codec.getNextFrame();
      return frame.image.width > 0 && frame.image.height > 0;
    } on Object {
      return false;
    } finally {
      frame?.image.dispose();
      codec?.dispose();
    }
  }

  @override
  void dispose() {
    _saving?.cancel();
    unawaited(_calls.close());
    unawaited(_dragged.close());
    super.dispose();
  }
}

/// 底下的畫面有沒有房間。沒有就照原本的聊天畫面。
class RoomScope extends InheritedNotifier<RoomPrefs> {
  const RoomScope({super.key, required RoomPrefs room, required super.child}) : super(notifier: room);

  static RoomPrefs? maybeOf(BuildContext context) =>
      context.dependOnInheritedWidgetOfExactType<RoomScope>()?.notifier;
}
