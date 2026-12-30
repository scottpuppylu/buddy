// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/chat/widgets/message_menu.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: Flutter's own bottom sheet and list tiles, our own actions, a row of reactions on top; strings and comments in Traditional Chinese.
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../common/brief_notice.dart';
import '../common/feel.dart';
import '../link/acts.dart';
import '../theme/theme.dart';

/// 長按選單第一排的表情。
const kReactions = ['❤️', '👍', '😂', '😮', '😢', '🙏'];

/// 選單的一列。
class MenuItem {
  const MenuItem({required this.icon, required this.label, required this.onTap});

  final IconData icon;
  final String label;
  final VoidCallback onTap;
}

/// 一則訊息的選單：前幾行預覽、一排表情、能做的事。點了先收起選單才做。
Future<void> showMessageMenu(
  BuildContext context, {
  required String text,
  required List<MenuItem> items,
  Set<String> reacted = const {},
  void Function(String emoji, bool on)? onReact,
}) {
  Feel.press();
  return showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    builder: (sheet) {
      final theme = Theme.of(sheet);
      return SafeArea(
        top: false,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (menuPreview(text) case final preview when preview.isNotEmpty)
                Padding(
                  padding: const EdgeInsets.fromLTRB(20, 0, 20, 10),
                  child: Text(
                    preview,
                    maxLines: 3,
                    overflow: TextOverflow.ellipsis,
                    style: theme.textTheme.bodyMedium?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                  ),
                ),
              if (onReact != null)
                Padding(
                  padding: const EdgeInsets.fromLTRB(12, 0, 12, 8),
                  child: Row(
                    children: [
                      for (final emoji in kReactions)
                        Expanded(
                          child: _ReactionKey(
                            emoji: emoji,
                            on: reacted.contains(emoji),
                            onTap: () {
                              Navigator.pop(sheet);
                              onReact(emoji, !reacted.contains(emoji));
                            },
                          ),
                        ),
                    ],
                  ),
                ),
              for (final item in items)
                ListTile(
                  leading: Icon(item.icon, size: 22),
                  title: Text(item.label),
                  onTap: () {
                    Feel.tap();
                    Navigator.pop(sheet);
                    item.onTap();
                  },
                ),
              const SizedBox(height: 8),
            ],
          ),
        ),
      );
    },
  );
}

/// 預覽用的前幾行。長文只取前面，不拿整篇去排。
String menuPreview(String text) {
  final trimmed = text.trim();
  return trimmed.length <= 200 ? trimmed : trimmed.substring(0, 200);
}

class _ReactionKey extends StatelessWidget {
  const _ReactionKey({required this.emoji, required this.on, required this.onTap});

  final String emoji;
  final bool on;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => Semantics(
    button: true,
    selected: on,
    label: on ? '收回 $emoji' : '回應 $emoji',
    excludeSemantics: true,
    child: InkResponse(
      onTap: () {
        Feel.tap();
        onTap();
      },
      radius: 26,
      child: Center(
        child: DecoratedBox(
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            color: on ? Theme.of(context).colorScheme.primaryContainer : null,
          ),
          child: SizedBox.square(
            dimension: 48,
            child: Center(
              child: Text(emoji, style: const TextStyle(fontSize: 26, height: 1.2), textScaler: TextScaler.noScaling),
            ),
          ),
        ),
      ),
    ),
  );
}

/// 選一段文字：整頁原文，長按選字，右上角全部複製。
class SelectTextPage extends StatelessWidget {
  const SelectTextPage({super.key, required this.text, this.hers = false});

  final String text;
  final bool hers;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      title: const Text('選一段文字'),
      actions: [TextButton(onPressed: () => copyText(context, text, hers: hers), child: const Text('全部複製'))],
    ),
    body: SafeArea(
      top: false,
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 8, 20, 24),
        child: SizedBox(
          width: double.infinity,
          child: SelectableText(text, style: AppType.chatBody(context)),
        ),
      ),
    ),
  );
}

/// [hers]：TA說的話。複製了也要記一筆。
void copyText(BuildContext context, String text, {bool hers = false}) {
  if (hers) HisActs.maybeOf(context)?.did('copy');
  Clipboard.setData(ClipboardData(text: text));
  Feel.tap();
  showBriefNotice(context, '已複製');
}
