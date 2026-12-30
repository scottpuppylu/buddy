import 'dart:async';

import 'package:flutter/material.dart';

import '../link/acts.dart';
import '../link/link.dart';
import '../settings/looks_page.dart';
import '../theme/theme.dart';
import 'appearance_sheet.dart';
import 'moves_page.dart';
import 'room_prefs.dart';
import 'segmented_pill.dart';

/// 設定頁裡房間的那幾列。沒有房間就什麼都不放。
List<Widget> roomSettings(BuildContext context, LinkModel model, Widget heading) {
  final LinkModel(backend: link, :info) = model;
  final room = RoomScope.maybeOf(context);
  if (room == null) return const [];
  return [
    heading,
    ListTile(
      title: const Text('房間的樣子'),
      subtitle: const Text('明暗、顏色、背景，也可以放自己的照片。'),
      trailing: const Icon(AppIcons.disclosure),
      onTap: () => unawaited(showCompanionAppearanceSheet(context, room, acts: HisActs.of(link), name: info.name)),
    ),
    ListTile(
      title: const Text('打開先看到'),
      subtitle: Padding(
        padding: const EdgeInsets.only(top: 8),
        child: SegmentedPill<HomeView>(
          segments: const [
            PillSegment(HomeView.room, 'TA的房間'),
            PillSegment(HomeView.chat, '聊天'),
          ],
          selected: room.home,
          onChanged: (home) => room.home = home,
        ),
      ),
    ),
    SwitchListTile(
      title: const Text('聊天頁的小鯨魚'),
      subtitle: const Text('先看到聊天時，TA縮成一隻站在輸入框上。'),
      value: room.pet,
      onChanged: (on) => room.pet = on,
    ),
    if (info.can('looks'))
      ListTile(
        title: const Text('TA的外觀'),
        subtitle: const Text('替聊天頁和浮著的那隻小的，從創意工坊挑一個樣子。'),
        trailing: const Icon(AppIcons.disclosure),
        onTap: () => unawaited(
          Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => LooksPage(model: model))),
        ),
      ),
    if (info.can('moves'))
      ListTile(
        title: const Text('TA的動作'),
        subtitle: const Text('TA回話時可以做哪些，也可以改名、先看一次。'),
        trailing: const Icon(AppIcons.disclosure),
        onTap: () => unawaited(
          Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => MovesPage(link: link, room: room))),
        ),
      ),
  ];
}
