import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'character/character.dart';
import 'chat/chat_page.dart';
import 'common/edge_fade.dart';
import 'link/acts.dart';
import 'link/link.dart';
import 'pages/open_page.dart';
import 'pair/pair_page.dart';
import 'pair/start_page.dart';
import 'room/appearance.dart';
import 'room/room_prefs.dart';
import 'theme/accent.dart';
import 'theme/theme.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  LicenseRegistry.addLicense(() async* {
    yield LicenseEntryWithLineBreaks([
      'buddy_app（含 DSH Go、ntfy-android 的程式）',
    ], await rootBundle.loadString('assets/licenses/third_party.txt'));
  });
  final character = await Character.load();
  final backend = ChannelBackend();
  unawaited(backend.setCharacter(character.id));
  runApp(BuddyApp(model: LinkModel(backend), character: character, room: await RoomPrefs.load()));
}

class BuddyApp extends StatelessWidget {
  const BuddyApp({super.key, required this.model, required this.character, this.scanner, this.room});

  final LinkModel model;
  final Character character;
  final ScannerBuilder? scanner;

  /// TA的房間。沒有就是只有聊天的畫面。
  final RoomPrefs? room;

  @override
  Widget build(BuildContext context) => switch (room) {
    final room? => RoomScope(room: room, child: Builder(builder: _app)),
    null => _app(context),
  };

  Widget _app(BuildContext context) => MaterialApp(
    title: character.name,
    theme: buildAppTheme(Brightness.light, accent: _look(context)?.resolveAccent() ?? AppAccent.mist),
    darkTheme: buildAppTheme(Brightness.dark, accent: _look(context)?.resolveAccent() ?? AppAccent.mist),
    themeMode: _look(context)?.themeMode,
    scrollBehavior: const AppScrollBehavior(),
    locale: const Locale('zh', 'TW'),
    supportedLocales: const [Locale('zh', 'TW')],
    localizationsDelegates: GlobalMaterialLocalizations.delegates,
    builder: (context, child) => AppMotionScope(
      fluid: true,
      child: ListenableBuilder(
        listenable: model,
        builder: (context, child) => CharacterScope(character: character.called(model.info.name), child: child!),
        child: HisActsScope(acts: HisActs.of(model.backend), child: child!),
      ),
    ),
    home: _Home(model: model, character: character, scanner: scanner),
  );

  static CompanionAppearance? _look(BuildContext context) => RoomScope.maybeOf(context)?.appearance;
}

/// 沒配對就是配對畫面，配對後就是聊天畫面。
class _Home extends StatelessWidget {
  const _Home({required this.model, required this.character, this.scanner});

  final LinkModel model;
  final Character character;
  final ScannerBuilder? scanner;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: model,
    builder: (context, _) {
      if (!model.ready) return const Scaffold(body: SizedBox.expand());
      if (!model.info.paired) return PairPage(model: model, scanner: scanner);
      final room = RoomScope.maybeOf(context);
      return room != null && room.starting
          ? StartPage(model: model, onDone: room.startDone)
          : ChatPage(model: model, character: character.called(model.info.name));
    },
  );
}
