import 'dart:io';
import 'dart:typed_data';

import 'package:buddy_app/room/room_prefs.dart';

/// 假的手機。
class FakeRoom implements RoomDevice {
  String? saved;
  String? picks;
  final dropped = <String>[];
  int redraws = 0;
  void Function(String event, Object? value) tell = (_, _) {};

  @override
  Future<Map<String, Object?>> load() async => {'prefs': saved};

  @override
  Future<void> save(String prefs) async => saved = prefs;

  @override
  Future<String?> pickImage() async => picks;

  @override
  Future<void> dropImage(String path) async => dropped.add(path);

  final kept = <int>[];

  /// 收圖的資料夾；沒給就只回一個假的位置。
  String folder = '/nowhere';

  @override
  Future<String> keepImage(Uint8List bytes) async {
    kept.add(bytes.length);
    final path = '$folder/island${kept.length}.webp';
    if (folder != '/nowhere') File(path).writeAsBytesSync(bytes);
    return path;
  }

  bool on = true;

  @override
  Future<bool> screenOn() async => on;

  @override
  Future<void> redrawWidget() async => redraws++;

  @override
  void listen(void Function(String event, Object? value) onEvent) => tell = onEvent;
}
