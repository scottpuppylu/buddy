import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/link/acts.dart';
import 'package:buddy_app/room/appearance.dart';
import 'package:buddy_app/room/island.dart';
import 'package:buddy_app/room/room_prefs.dart';

import 'app_test.dart' show settle;
import 'fake_link.dart';
import 'fake_room.dart';
import 'home_test.dart' show close, home;

void main() {
  final page = File('assets/island/index.html').readAsStringSync();

  test('鯨嶼那一頁：不連外，沒有編號、銘牌、GitHub 和原作的提示字', () {
    // three.js 只有命名空間那個網址；其他連外的寫法一個都不能有。
    final links = RegExp(r'''https?://[^"'`\s)]+''').allMatches(page).map((m) => m[0]!).toSet()
      ..removeWhere((url) => url.startsWith('http://www.w3.org/') || url.startsWith('https://github.com/ccch1mneyyy/dsh-go/blob/'));
    expect(links, isEmpty);
    for (final gone in ['h.add(D.group)', 'WhaleIslandBridge', 'id="hudLayer"', 'id="letterModal"', 'DSH-Go Studio', 'WHALE CAFE · ']) {
      expect(page, isNot(contains(gone)));
    }
    expect(page, contains('p.name="star_shadowbox",p.visible=!1'));
    for (final mood in IslandMood.values) {
      expect(File('assets/island/${mood.name}.webp').existsSync(), isTrue);
    }
  });

  test('外觀存得回來；明暗跟著時候', () {
    const look = CompanionAppearance(
      backdrop: CompanionBackdropKind.island,
      islandMood: IslandMood.morning,
      islandShots: {IslandMood.morning: '/a.webp'},
    );
    final again = CompanionAppearance.fromJson(jsonDecode(jsonEncode(look.toJson())) as Map<String, Object?>);
    expect(again, look);
    expect(look.label, '鯨嶼的清晨');
    expect(look.resolveBrightness(Brightness.dark), Brightness.light);
    expect(look.copyWith(islandMood: IslandMood.night).resolveBrightness(Brightness.light), Brightness.dark);
  });

  testWidgets('在鯨嶼上玩：摸到什麼、切時候都告訴TA；轉過才留下那一面', (t) async {
    final folder = Directory.systemTemp.createTempSync('island');
    addTearDown(() => folder.deleteSync(recursive: true));
    final link = FakeLink();
    final device = FakeRoom()..folder = folder.path;
    final at = RoomPrefs(device);
    addTearDown(at.dispose);
    final ran = <String>[];
    late void Function(String) say;
    Widget stage(void Function(String) onSay, void Function(Future<void> Function(String)) attach) {
      say = onSay;
      attach((script) async => ran.add(script));
      return const ColoredBox(color: Colors.blue, child: SizedBox.expand());
    }

    await t.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) => TextButton(
            onPressed: () => Navigator.of(context).push(
              MaterialPageRoute<void>(builder: (_) => IslandPage(room: at, acts: HisActs.of(link), stage: stage)),
            ),
            child: const Text('開'),
          ),
        ),
      ),
    );
    Future<void> enter() async {
      await t.tap(find.text('開'));
      await settle(t);
    }

    await enter();
    expect(find.text('鯨嶼打開中…'), findsOneWidget);
    say(jsonEncode({'type': 'ready'}));
    await settle(t);
    say(jsonEncode({'type': 'event', 'name': 'whale_pet'}));
    say(jsonEncode({'type': 'event', 'name': 'whale_pet'}));
    say(jsonEncode({'type': 'event', 'name': 'letter_open'}));
    await t.tap(find.text('深夜'));
    await settle(t);
    expect(ran.single, contains("setMood('night')"));
    expect(at.appearance.islandMood, IslandMood.night);
    await t.tap(find.byType(BackButton));
    await settle(t);
    expect(find.byType(IslandPage), findsNothing);
    expect(device.kept, isEmpty, reason: '沒轉就不重拍');
    HisActs.of(link).flush();
    expect(link.did_, ['island:落日', 'island:摸了小鯨魚布偶×2', 'island:深夜']);

    await enter();
    say(jsonEncode({'type': 'ready'}));
    await settle(t);
    await t.drag(find.bySemanticsLabel('鯨嶼，拖著可以轉'), const Offset(80, 0));
    await t.tap(find.byType(BackButton));
    await t.pump();
    expect(ran.last, contains("'cutout'"));
    expect(find.text('留下這一面…'), findsOneWidget);
    final picture = base64Encode(File('assets/island/night.webp').readAsBytesSync());
    say(jsonEncode({'type': 'shots', 'shots': {for (final mood in IslandMood.values) mood.name: picture}}));
    // 存檔和解圖走真的時鐘，一步一步讓它做完。
    for (var i = 0; i < 100 && at.appearance.islandShots.isEmpty; i++) {
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 20)));
      await t.pump();
    }
    await settle(t);
    expect(find.byType(IslandPage), findsNothing);
    expect(at.appearance.islandShots.keys, IslandMood.values);
    expect(File(at.appearance.islandShots[IslandMood.night]!).existsSync(), isTrue);
    await close(t);
  });

  testWidgets('頁面打不開：講清楚，可以再試，也回得去', (t) async {
    final room = RoomPrefs(FakeRoom());
    addTearDown(room.dispose);
    await t.pumpWidget(
      MaterialApp(
        home: IslandPage(room: room, acts: HisActs.of(FakeLink()), stage: (_, _) => const SizedBox.expand()),
      ),
    );
    await t.pump(const Duration(seconds: 31));
    expect(find.text('鯨嶼沒有打開，再試一次'), findsOneWidget);
    await close(t);
  });

  testWidgets('打開 App 後第一次換房間，TA也知道', (t) async {
    final at = await home(t);
    at.room.appearance = at.room.appearance.copyWith(backdrop: CompanionBackdropKind.island);
    await settle(t);
    await t.pump(const Duration(seconds: 3));
    expect(at.link.did_, hasLength(1));
    expect(at.link.did_.single, startsWith('room:鯨嶼'));
    await close(t);
  });

  testWidgets('房間換成鯨嶼：後面是那張圖，有一顆可以去轉；告訴TA換成什麼', (t) async {
    final at = await home(t);
    expect(find.byTooltip('轉轉鯨嶼'), findsNothing);
    await t.tap(find.byTooltip('房間的樣子'));
    await settle(t);
    await t.tap(find.text('鯨嶼'));
    await settle(t);
    await t.ensureVisible(find.text('清晨'));
    await t.tap(find.text('清晨'));
    await settle(t);
    expect(find.text('打開鯨嶼轉一轉'), findsOneWidget);
    await t.tapAt(const Offset(180, 20));
    await settle(t);
    expect(find.byType(IslandPicture), findsOneWidget);
    expect(find.byTooltip('轉轉鯨嶼'), findsOneWidget);
    await t.pump(const Duration(seconds: 3));
    expect(at.link.did_, ['room:鯨嶼的清晨']);
    // 只是轉到另一面：不算又換一次房間。
    at.room.appearance = at.room.appearance.copyWith(islandShots: {IslandMood.morning: 'turned.webp'});
    await settle(t);
    await t.pump(const Duration(seconds: 3));
    expect(at.link.did_, ['room:鯨嶼的清晨']);
    await close(t);
  });
}
