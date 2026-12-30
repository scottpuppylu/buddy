import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/room/appearance.dart';
import 'package:buddy_app/room/room_prefs.dart';
import 'package:buddy_app/room/stage.dart';
import 'package:buddy_app/room/stage_files.dart';

import 'fake_room.dart';

class _Bundle extends CachingAssetBundle {
  _Bundle(this.files);

  final Map<String, String> files;

  @override
  Future<ByteData> load(String key) async {
    final text = files[key];
    if (text == null) throw FlutterError('沒有 $key');
    return ByteData.sublistView(utf8.encode(text));
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test('安裝檔沒有TA的模型：回 null，不會壞掉', () async {
    expect(await companionStageFiles(_Bundle({})), isNull);
  });

  test('有模型：編號的檔對回原本的路徑，清單自己算出來', () async {
    final files = (await companionStageFiles(
      _Bundle({
        'assets/companion/pack/pack.json': jsonEncode({
          'character/圆滚滚.4096/a b.png': '00.bin',
          'character/character.json': '01.bin',
          'runtime/core.js': '02.bin',
        }),
        'assets/companion/pack/00.bin': '圖',
        'assets/companion/stage.js': '舞台',
      }),
    ))!;
    expect(utf8.decode(await files['pack/character/圆滚滚.4096/a b.png']!()), '圖');
    expect(utf8.decode(await files['app/stage.js']!()), '舞台');
    expect(jsonDecode(utf8.decode(await files['pack/character/index.json']!())), [
      '圆滚滚.4096/a b.png',
      'character.json',
    ]);
    expect(files.keys, isNot(contains('pack/pack.json')));
  });

  test('repo 裡沒有角色包和 Live2D 的程式', () {
    final tracked = Process.runSync('git', ['ls-files', 'assets/companion']).stdout as String;
    expect(tracked, isNot(anyOf(contains('.bin'), contains('pack.json'), contains('cubism'), contains('moc3'))));
  });

  test('舞台從程式設的 css 變數，不能是樣式表已經拿去當顏色的名字', () {
    final css = File('assets/companion/stage.css').readAsStringSync();
    final set = RegExp(r"setProperty\('(--[a-z-]+)'").allMatches(File('assets/companion/stage.js').readAsStringSync()).map((m) => m[1]!).toSet();
    expect(set, contains('--shore'));
    for (final name in set) {
      expect(RegExp('^\\s*$name:\\s*#', multiLine: true).hasMatch(css), isFalse, reason: name);
    }
  });

  test('小記憶體的手機貼圖小一點；一般手機照原樣', () {
    Map<String, String> query(int gb, {bool low = false}) =>
        companionStageQuery(RoomPrefs(FakeRoom(), {'totalMem': gb * 1024 * 1024 * 1024, 'lowRam': low}));
    expect(query(4)['maxTexture'], '2048');
    expect(query(8), isEmpty);
    expect(query(2, low: true), {'maxTexture': '2048', 'antialias': '0', 'dpr': '1.5', 'gpuBudget': 'low'});
  });

  test('外觀、大小位置、對話開著，重開還在；背景照不見了就退回漸層', () async {
    final device = FakeRoom();
    final room = RoomPrefs(device)
      ..appearance = const CompanionAppearance(
        brightness: CompanionBrightness.light,
        accent: CompanionAccentChoice.dusk,
        backdrop: CompanionBackdropKind.image,
        imagePath: 'Z:/沒有這張',
      )
      ..view = (zoom: 1.4, x: 3, y: -20)
      ..quality = 0.8
      ..talk = RoomTalk.half;
    addTearDown(room.dispose);
    await Future<void>.delayed(const Duration(milliseconds: 300));
    final again = RoomPrefs(device, {'prefs': device.saved, 'saver': true});
    addTearDown(again.dispose);
    expect(again.appearance.brightness, CompanionBrightness.light);
    expect(again.appearance.accent, CompanionAccentChoice.dusk);
    expect(again.appearance.backdrop, CompanionBackdropKind.theme);
    expect((again.view!.zoom, again.quality, again.talk, again.saver), (1.4, 0.8, RoomTalk.half, true));
    expect(RoomPrefs(device, {'prefs': '壞掉的'}).appearance, const CompanionAppearance());
  });

  test('選照片：打不開的不換、會丟掉；打得開的換上，舊的丟掉；海底固定深色', () async {
    final folder = Directory.systemTemp.createTempSync('xl_room');
    addTearDown(() => folder.listSync().followedBy([folder]).forEach((f) => f.deleteSync()));
    final bad = File('${folder.path}/bad')..writeAsStringSync('不是圖');
    final good = File('${folder.path}/good')
      ..writeAsBytesSync(
        base64Decode(
          'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==',
        ),
      );
    final device = FakeRoom();
    final room = RoomPrefs(device);
    addTearDown(room.dispose);
    expect(await room.pickImage(), isNull);
    device.picks = bad.path;
    expect(await room.pickImage(), isFalse);
    expect(room.appearance.backdrop, CompanionBackdropKind.theme);
    expect(device.dropped, [bad.path]);
    device.picks = good.path;
    expect(await room.pickImage(), isTrue);
    expect(room.appearance.imagePath, good.path);
    room.dropImage();
    expect(room.appearance.backdrop, CompanionBackdropKind.theme);
    expect(device.dropped, [bad.path, good.path]);
    room.appearance = room.appearance.copyWith(backdrop: CompanionBackdropKind.water);
    expect(room.appearance.resolveBrightness(Brightness.light), Brightness.dark);
  });
}
