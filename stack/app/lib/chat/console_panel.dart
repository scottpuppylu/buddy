// The tiles are copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/chat/widgets/plus_panel.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: one tint, a dot for unread, our own entries; the attachment tiles and conversation cards are replaced by the console card the PC sends.
import 'package:flutter/material.dart';

import '../link/link.dart';
import '../pages/view_page.dart';
import '../theme/theme.dart';
import 'rows.dart';

/// 從控制台要去的地方。
enum Room {
  system('system', '系統通知', '備份、更新這類的事會放在這裡，不會響。'),
  daily('daily', 'TA的日常', 'TA自己貼的日常會放在這裡，不會響。');

  const Room(this.id, this.label, this.empty);

  final String id;
  final String label;
  final String empty;
}

/// 按了面板上的哪一格。
sealed class PanelChoice {
  const PanelChoice();
}

final class OpenRoom extends PanelChoice {
  const OpenRoom(this.room);
  final Room room;
}

final class OpenView extends PanelChoice {
  const OpenView(this.name, this.label);
  final String name;
  final String label;
}

/// 「現在別吵我」。
final class OpenQuiet extends PanelChoice {
  const OpenQuiet();
}

/// 控制台面板有沒有東西可以放。舊電腦沒有，就不放那顆按鈕。
bool hasConsole(LinkInfo info) =>
    info.pc.views.isNotEmpty ||
    info.can('quiet') ||
    Room.values.any((room) => info.can(room.id)) ||
    _Panel._places.any((place) => info.can(place.$1));

/// 控制台：上面一排固定入口，下面是電腦給的控制台卡（顯示卡三顆在裡面）。
Future<PanelChoice?> showConsolePanel(BuildContext context, LinkModel model) => showModalBottomSheet<PanelChoice>(
  context: context,
  isScrollControlled: true,
  builder: (context) => SafeArea(
    top: false,
    child: ConstrainedBox(
      constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.82),
      child: _Panel(model: model),
    ),
  ),
);

class _Panel extends StatelessWidget {
  const _Panel({required this.model});

  final LinkModel model;

  static const _views = [('menu', AppIcons.allFeatures, '全部功能'), ('remind', AppIcons.reminder, '提醒')];

  /// App 自己的畫面，電腦有那個功能才放。
  static const _places = [
    ('work', 'work', AppIcons.todo, '交代的事'),
    ('postcards', 'postcards', AppIcons.postcards, '手帳'),
    ('panel', 'diary', AppIcons.skill, '日記'),
    ('calendar', 'calendar', AppIcons.calendar, '月曆'),
    ('bond', 'bond', AppIcons.companionRoom, '我們的事'),
    ('panel', 'panel', AppIcons.configure, '設定頁'),
  ];
  static const _columns = 4;

  @override
  Widget build(BuildContext context) {
    final info = model.info;
    final tiles = [
      for (final (name, icon, label) in _views)
        if (info.pc.views.containsKey(name)) (icon, label, false, OpenView(name, label)),
      for (final room in Room.values)
        if (info.can(room.id))
          (
            room == Room.system ? AppIcons.notifications : AppIcons.newPost,
            room.label,
            model.unseen(room.id),
            OpenRoom(room),
          ),
      for (final (cap, page, icon, label) in _places)
        if (info.can(cap)) (icon, label, false, OpenView('page:$page', label)),
      if (info.can('quiet'))
        (
          info.quiet == null ? AppIcons.notifications : AppIcons.notificationsOff,
          info.quiet == null ? '別吵我' : '到 ${timeLabel(info.quiet!)}',
          false,
          const OpenQuiet(),
        ),
    ];
    final header = Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        for (var from = 0; from < tiles.length; from += _columns)
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              for (var i = from; i < from + _columns; i++)
                // 放不滿一排的時候照樣佔一格，上下才對得齊；只有一排就平均分。
                if (i < tiles.length)
                  Expanded(
                    child: _Tile(
                      icon: tiles[i].$1,
                      label: tiles[i].$2,
                      dot: tiles[i].$3,
                      onTap: () => Navigator.pop(context, tiles[i].$4),
                    ),
                  )
                else if (tiles.length > _columns)
                  const Expanded(child: SizedBox.shrink()),
            ],
          ),
      ],
    );
    if (!info.pc.views.containsKey('console')) {
      return Padding(padding: const EdgeInsets.fromLTRB(16, 0, 16, 24), child: header);
    }
    return ViewBody(
      backend: model.backend,
      name: 'console',
      shrink: true,
      header: tiles.isEmpty ? null : Padding(padding: const EdgeInsets.only(bottom: 12), child: header),
    );
  }
}

class _Tile extends StatelessWidget {
  const _Tile({required this.icon, required this.label, required this.dot, required this.onTap});

  final IconData icon;
  final String label;
  final bool dot;
  final VoidCallback onTap;

  static const _square = 56.0;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    return Semantics(
      button: true,
      label: dot ? '$label，有新的' : label,
      onTap: onTap,
      excludeSemantics: true,
      child: InkWell(
        onTap: onTap,
        customBorder: AppShape.card,
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 10),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Badge(
                isLabelVisible: dot,
                smallSize: 10,
                backgroundColor: scheme.primary,
                child: Container(
                  width: _square,
                  height: _square,
                  decoration: ShapeDecoration(color: scheme.primary.withValues(alpha: 0.12), shape: AppShape.bubble),
                  child: Icon(icon, size: 24, color: scheme.primary),
                ),
              ),
              const SizedBox(height: 8),
              Text(label, maxLines: 1, overflow: TextOverflow.ellipsis, style: theme.textTheme.labelMedium),
            ],
          ),
        ),
      ),
    );
  }
}
