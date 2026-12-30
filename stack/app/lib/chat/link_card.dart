import 'dart:async';

import 'package:flutter/material.dart';

import '../common/feel.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'card.dart';
import 'files.dart';

/// TA給的網址是什麼：圖、標題、一點內容、哪個網站。整張按下去就是打開。
class LinkCardView extends StatelessWidget {
  const LinkCardView({super.key, required this.card, required this.store, required this.onMenu});

  final LinkCard card;
  final FileStore store;
  final VoidCallback onMenu;

  static const _width = 264.0;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    return Semantics(
      link: true,
      child: Material(
        color: scheme.surfaceContainerHigh,
        shape: AppShape.bubble,
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: () {
            Feel.tap();
            HisActs.maybeOf(context)?.did('link', name: card.site);
            unawaited(openOutside(context, card.url));
          },
          onLongPress: onMenu,
          child: SizedBox(
            width: _width,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              mainAxisSize: MainAxisSize.min,
              children: [
                if (card.image case final image?)
                  ValueListenableBuilder(
                    valueListenable: store.of(image.sha256),
                    // 圖拿不到就只剩字，連結照樣能開。
                    builder: (context, state, child) => state.why.isEmpty ? child! : const SizedBox.shrink(),
                    child: SizedBox(
                      height: _width / 1.91,
                      child: IgnorePointer(child: PictureBox(file: image, store: store, width: _width)),
                    ),
                  ),
                Padding(
                  padding: const EdgeInsets.fromLTRB(14, 10, 14, 12),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min,
                    spacing: 2,
                    children: [
                      Text(
                        card.site,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: theme.textTheme.labelSmall?.copyWith(color: DshColors.of(context).textTertiary),
                      ),
                      if (card.title.isNotEmpty)
                        Text(card.title, maxLines: 2, overflow: TextOverflow.ellipsis, style: theme.textTheme.titleSmall),
                      if (card.line.isNotEmpty)
                        Text(
                          card.line,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: theme.textTheme.bodySmall?.copyWith(color: scheme.onSurfaceVariant),
                        ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// 「在地圖打開」。按了才開，只給店名或地址，不給他在哪裡。
class MapButton extends StatelessWidget {
  const MapButton({super.key, required this.place});

  final MapPlace place;

  static Uri urlOf(MapPlace place) => Uri.parse('geo:0,0?q=${Uri.encodeComponent(place.query)}');

  @override
  Widget build(BuildContext context) => FilledButton.tonalIcon(
    onPressed: () {
      Feel.tap();
      HisActs.maybeOf(context)?.did('map', name: place.label);
      unawaited(openOutside(context, urlOf(place)));
    },
    icon: const Icon(AppIcons.map, size: 18),
    label: Text('在地圖打開 ${place.label}', maxLines: 2, overflow: TextOverflow.ellipsis),
    style: FilledButton.styleFrom(
      minimumSize: const Size(0, 40),
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
      foregroundColor: Theme.of(context).colorScheme.primary,
      backgroundColor: Theme.of(context).colorScheme.primary.withValues(alpha: 0.14),
    ),
  );
}
