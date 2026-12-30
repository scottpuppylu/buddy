import 'dart:async';

import 'package:flutter/material.dart';

import '../character/character.dart';
import '../link/acts.dart';
import '../link/link.dart';
import 'bond_page.dart';
import 'calendar_page.dart';
import 'diary_page.dart';
import 'panel_page.dart';
import 'postcards_page.dart';
import 'search_page.dart';
import 'view_page.dart';
import 'work_page.dart';

/// 現在用的角色。從卡片打開的畫面也要畫TA的頭像。
class CharacterScope extends InheritedWidget {
  const CharacterScope({super.key, required this.character, required super.child});

  final Character character;

  static Character of(BuildContext context) =>
      context.getInheritedWidgetOfExactType<CharacterScope>()?.character ??
      const Character(id: Character.defaultId, name: 'TA');

  @override
  bool updateShouldNotify(CharacterScope old) => old.character != character;
}

/// 手機設定的清單裡看得到的名字。
String appLabel(BuildContext context, LinkModel model) =>
    model.info.label.isEmpty ? CharacterScope.of(context).name : model.info.label;

/// 按鈕上的 `view` 是哪一個畫面：`page:` 是 App 自己的，其他是電腦給的卡。
Widget pageFor(LinkBackend backend, String view, String title) => switch (AppPlace.of(view)) {
  (place: AppPlace.panel, :final tab) => PanelPage(backend: backend, tab: tab),
  (place: AppPlace.diary, tab: _) => DiaryPage(backend: backend),
  (place: AppPlace.calendar, tab: _) => CalendarPage(backend: backend),
  (place: AppPlace.bond, tab: _) => BondPage(backend: backend),
  (place: AppPlace.search, tab: _) => SearchPage(backend: backend),
  (place: AppPlace.work, tab: _) => WorkPage(backend: backend),
  (place: AppPlace.postcards, tab: _) => PostcardsPage(backend: backend),
  null => ViewPage(backend: backend, name: view, title: title),
};

/// 他翻了TA的哪一頁。電腦的卡和設定頁不是TA的東西，不算。
void toldOpened(LinkBackend backend, String view) {
  final what = switch (AppPlace.of(view)?.place) {
    AppPlace.diary => 'diary',
    AppPlace.calendar => 'calendar',
    AppPlace.bond => 'bond',
    AppPlace.search => 'past',
    AppPlace.postcards => 'album',
    AppPlace.panel || AppPlace.work => null,
    null => view == 'status' ? 'status' : null,
  };
  if (what != null) HisActs.of(backend).did(what);
}

/// 打開一個畫面。標題先用電腦給的名稱，沒有就用按鈕上的字。
void openView(BuildContext context, LinkBackend backend, String view, String title) {
  toldOpened(backend, view);
  openPage(context, pageFor(backend, view, title));
}

void openPage(BuildContext context, Widget page) =>
    unawaited(Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => page)));
