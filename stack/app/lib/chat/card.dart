import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:url_launcher/url_launcher.dart';

import '../common/brief_notice.dart';
import '../common/feel.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../theme/theme.dart';

/// 按鈕按下去要找誰：一則訊息，或一張打開來看的卡。
class ActionHost {
  const ActionHost({required this.acts, required this.act, required this.open, required this.unlock});

  /// 每顆按到哪了（用 [CardAction.token] 找）。
  final Map<String, Act> acts;

  /// 送出去。[id] 是這次的編號；沒結果再按時還是同一個。回傳要給人看的一句，沒有就 null。
  final Future<String?> Function(CardAction action, String id, String? value) act;

  /// 打開一張卡。
  final void Function(String view, String label) open;

  /// 先解鎖手機。沒過就不送。
  final Future<bool> Function(CardAction action) unlock;
}

/// 一顆按鈕現在的樣子。
enum ActLook { ready, waiting, done, expired, off }

/// 整張卡一起看：同一則的 `choice` 選了一顆，其他就鎖住。
ActLook lookOf(CardAction action, Map<String, Act> acts, Iterable<CardAction> siblings, DateTime now) {
  final act = acts[action.token];
  if (!action.again && (action.state == 'done' || act?.state == ActState.done)) return ActLook.done;
  if (action.state == 'expired' || act?.state == ActState.expired) return ActLook.expired;
  if (action.state == 'off') return ActLook.off;
  if (act != null && act.state == ActState.sent && now.difference(act.at) < Act.patience) return ActLook.waiting;
  if (action.expiresAt case final at? when !now.isBefore(at)) return ActLook.expired;
  if (action.type == ActionType.choice &&
      siblings.any(
        (other) =>
            other.type == ActionType.choice &&
            other.token != action.token &&
            (other.state == 'done' || acts[other.token]?.state == ActState.done),
      )) {
    return ActLook.off;
  }
  return ActLook.ready;
}

/// 按一顆按鈕：先問、先填、先選，再送出去。連結和卡片直接打開。
Future<void> pressAction(BuildContext context, CardAction action, ActionHost host) async {
  Feel.tap();
  if (action.type == ActionType.link) {
    HisActs.maybeOf(context)?.did('link', name: action.label);
    return openOutside(context, action.url!);
  }
  if (action.type == ActionType.open) return host.open(action.view, action.label);
  String? value;
  if (action.type == ActionType.input) {
    value = await showInputSheet(context, action);
    if (value == null || !context.mounted) return;
  } else if (action.type == ActionType.select) {
    value = await _showOptions(context, action);
    if (value == null || !context.mounted) return;
  }
  if (action.confirm.isNotEmpty) {
    if (!await _confirm(context, action)) return;
  }
  // 取消就停在這裡：還沒送，不算按過。
  if (action.unlock && !await host.unlock(action)) return;
  final earlier = host.acts[action.token];
  // 可以一直按的：每次是新的一件事，只有同樣的內容沒送到時才算同一件。
  final same = !action.again || earlier?.state == ActState.failed && earlier?.value == value;
  final say = await host.act(action, same ? earlier?.id ?? newId() : newId(), value);
  if (say != null && context.mounted) showBriefNotice(context, say);
}

/// 交給別的 App 打開；沒有就講一聲。
Future<void> openOutside(BuildContext context, Uri url) async {
  var opened = false;
  try {
    opened = await launchUrl(url, mode: LaunchMode.externalApplication);
  } on Exception {
    // 下面一起講。
  }
  if (!opened && context.mounted) showBriefNotice(context, '這支手機沒有能打開它的 App');
}

Future<bool> _confirm(BuildContext context, CardAction action) async =>
    await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        content: Text(action.confirm),
        actions: [
          // 不寫「取消」：TA的按鈕本身就可能叫「取消」（取消提醒），兩顆會分不出來。
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('先不要')),
          TextButton(
            onPressed: () => Navigator.pop(context, true),
            style: action.danger ? TextButton.styleFrom(foregroundColor: DshColors.of(context).danger) : null,
            child: Text(action.label),
          ),
        ],
      ),
    ) ??
    false;

/// 要填字的按鈕：底部面板，標題、提示、字數上限。原本填的是一個時間，就改用選的。取消回 null。
Future<String?> showInputSheet(BuildContext context, CardAction action) {
  final when = action.multiline ? null : _timeIn(action.value);
  if (when != null) return _pickTime(context, action, when);
  return showModalBottomSheet<String>(
    context: context,
    isScrollControlled: true,
    builder: (context) => _InputSheet(action: action),
  );
}

final _timeShape = RegExp(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$');
DateTime? _timeIn(String value) => _timeShape.hasMatch(value) ? DateTime.tryParse(value) : null;

// 先選哪一天，再選幾點。送出去的寫法和原本的一樣。
Future<String?> _pickTime(BuildContext context, CardAction action, DateTime when) async {
  final title = action.title.isEmpty ? action.label : action.title;
  final now = DateTime.now();
  final today = DateTime(now.year, now.month, now.day);
  final day = await showDatePicker(
    context: context,
    helpText: title,
    initialDate: when.isBefore(today) ? today : when,
    firstDate: today,
    lastDate: DateTime(math.max(now.year, when.year) + 5, 12, 31),
  );
  if (day == null || !context.mounted) return null;
  final time = await showTimePicker(context: context, helpText: title, initialTime: TimeOfDay.fromDateTime(when));
  if (time == null) return null;
  String two(int n) => n.toString().padLeft(2, '0');
  return '${day.year}-${two(day.month)}-${two(day.day)} ${two(time.hour)}:${two(time.minute)}';
}

class _InputSheet extends StatefulWidget {
  const _InputSheet({required this.action});

  final CardAction action;

  @override
  State<_InputSheet> createState() => _InputSheetState();
}

class _InputSheetState extends State<_InputSheet> {
  late final _text = TextEditingController.fromValue(
    TextEditingValue(
      text: widget.action.value,
      selection: TextSelection.collapsed(offset: widget.action.value.length),
    ),
  );

  @override
  void dispose() {
    _text.dispose();
    super.dispose();
  }

  void _done() {
    final text = _text.text.trim();
    if (text.isNotEmpty) Navigator.pop(context, text);
  }

  @override
  Widget build(BuildContext context) {
    final action = widget.action;
    return SafeArea(
      top: false,
      child: SingleChildScrollView(
        padding: EdgeInsets.fromLTRB(20, 0, 20, 12 + MediaQuery.viewInsetsOf(context).bottom),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(action.title.isEmpty ? action.label : action.title, style: Theme.of(context).textTheme.titleMedium),
            const SizedBox(height: 12),
            TextField(
              controller: _text,
              autofocus: true,
              maxLength: action.max,
              minLines: action.multiline ? 3 : 1,
              maxLines: action.multiline ? 6 : 1,
              textInputAction: action.multiline ? TextInputAction.newline : TextInputAction.done,
              onSubmitted: action.multiline ? null : (_) => _done(),
              decoration: InputDecoration(hintText: action.hint.isEmpty ? null : action.hint, hintMaxLines: 3),
            ),
            const SizedBox(height: 8),
            Align(
              alignment: Alignment.centerRight,
              child: ListenableBuilder(
                listenable: _text,
                builder: (context, _) =>
                    FilledButton(onPressed: _text.text.trim().isEmpty ? null : _done, child: const Text('好了')),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// 下拉：底部選單，現在的那個打勾。
Future<String?> _showOptions(BuildContext context, CardAction action) => showModalBottomSheet<String>(
  context: context,
  isScrollControlled: true,
  constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.7),
  builder: (context) => SafeArea(
    top: false,
    child: Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, 8),
          child: Text(
            action.title.isEmpty ? action.label : action.title,
            style: Theme.of(context).textTheme.titleMedium,
          ),
        ),
        Flexible(
          child: ListView(
            shrinkWrap: true,
            children: [
              for (final option in action.options)
                ListTile(
                  title: Text(option.label.isEmpty ? option.value : option.label),
                  trailing: option.chosen ? const Icon(AppIcons.selected) : null,
                  selected: option.chosen,
                  onTap: () {
                    Feel.tap();
                    Navigator.pop(context, option.value);
                  },
                ),
            ],
          ),
        ),
      ],
    ),
  ),
);

/// 一排按鈕，放不下就換行。
class ActionArea extends StatefulWidget {
  const ActionArea({super.key, required this.actions, required this.host, this.siblings});

  final Iterable<CardAction> actions;
  final ActionHost host;

  /// 同一則裡全部的按鈕（`choice` 只能選一顆）。
  final Iterable<CardAction>? siblings;

  @override
  State<ActionArea> createState() => _ActionAreaState();
}

class _ActionAreaState extends State<ActionArea> {
  Timer? _next;

  /// 按下去還沒存進資料庫的那一下，先當作等待中，連點兩下不會送兩次。
  final _pressing = <String>{};

  @override
  void dispose() {
    _next?.cancel();
    super.dispose();
  }

  /// 到下一顆會變的時候（等太久、過期）再畫一次。
  void _wake(DateTime now) {
    _next?.cancel();
    _next = null;
    Duration? soonest;
    void at(DateTime when) {
      final wait = when.difference(now);
      if (wait > Duration.zero && (soonest == null || wait < soonest!)) soonest = wait;
    }

    for (final action in widget.actions) {
      if (action.expiresAt case final until?) at(until);
      final act = widget.host.acts[action.token];
      if (act?.state == ActState.sent) at(act!.at.add(Act.patience));
    }
    if (soonest case final wait? when wait < const Duration(days: 1)) {
      _next = Timer(wait + const Duration(milliseconds: 50), () {
        if (mounted) setState(() {});
      });
    }
  }

  Future<void> _press(CardAction action) async {
    if (!_pressing.add(action.token.isEmpty ? action.label : action.token)) return;
    try {
      await pressAction(
        context,
        action,
        ActionHost(
          acts: widget.host.acts,
          open: widget.host.open,
          unlock: widget.host.unlock,
          act: (action, id, value) {
            if (mounted) setState(() => _sending = action.token);
            return widget.host.act(action, id, value);
          },
        ),
      );
    } finally {
      _pressing.remove(action.token.isEmpty ? action.label : action.token);
      if (mounted) setState(() => _sending = null);
    }
  }

  String? _sending;

  @override
  Widget build(BuildContext context) {
    final now = DateTime.now();
    _wake(now);
    final siblings = widget.siblings ?? widget.actions;
    return Wrap(
      spacing: 8,
      runSpacing: 4,
      children: [
        for (final action in widget.actions)
          _ActionButton(
            action: action,
            look: _sending == action.token && action.token.isNotEmpty
                ? ActLook.waiting
                : lookOf(action, widget.host.acts, siblings, now),
            picked: widget.host.acts[action.token]?.value,
            onTap: () => unawaited(_press(action)),
          ),
      ],
    );
  }
}

class _ActionButton extends StatelessWidget {
  const _ActionButton({required this.action, required this.look, required this.onTap, this.picked});

  final CardAction action;
  final ActLook look;
  final VoidCallback onTap;

  /// 下拉剛選的那個；電腦換了新的卡，就看卡上寫的。
  final String? picked;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = DshColors.of(context);
    final chosen =
        action.options.where((option) => option.value == picked).firstOrNull ??
        action.options.where((option) => option.chosen).firstOrNull;
    final label = switch (action.type) {
      ActionType.select when chosen != null => '${action.label}：${chosen.label}',
      _ => action.label,
    };
    final done = look == ActLook.done;
    final Widget? icon = switch (look) {
      ActLook.waiting => const SizedBox.square(dimension: 14, child: CircularProgressIndicator(strokeWidth: 2)),
      ActLook.done => const Icon(AppIcons.done, size: 16),
      ActLook.expired => const Icon(AppIcons.expired, size: 16),
      _ => switch (action.type) {
        ActionType.select => const Icon(AppIcons.dropdown, size: 16),
        ActionType.link => const Icon(AppIcons.openExternal, size: 16),
        ActionType.open => const Icon(AppIcons.disclosure, size: 16),
        ActionType.input => const Icon(AppIcons.edit, size: 16),
        _ => null,
      },
    };
    // 前面放狀態，後面放「點了會打開什麼」。
    final trailing = look == ActLook.ready || look == ActLook.off;
    return Semantics(
      hint: switch (look) {
        ActLook.done => action.type == ActionType.choice ? '選了這個' : '做完了',
        ActLook.expired => '過期了',
        ActLook.waiting => '等結果',
        _ => null,
      },
      child: FilledButton.tonal(
        onPressed: look == ActLook.ready ? onTap : null,
        style: FilledButton.styleFrom(
          minimumSize: const Size(0, 40),
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
          tapTargetSize: MaterialTapTargetSize.padded,
          foregroundColor: action.danger ? colors.danger : theme.colorScheme.primary,
          // 能按的有顏色，不能按的退到背景裡。
          backgroundColor: action.danger ? colors.dangerContainer : theme.colorScheme.primary.withValues(alpha: 0.14),
          disabledForegroundColor: done ? theme.colorScheme.primary : null,
          disabledBackgroundColor: theme.colorScheme.onSurface.withValues(alpha: 0.05),
        ),
        child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            if (icon != null && !trailing) ...[icon, const SizedBox(width: 6)],
            Flexible(child: Text(look == ActLook.expired ? '$label（過期了）' : label)),
            if (icon != null && trailing) ...[const SizedBox(width: 6), icon],
          ],
        ),
      ),
    );
  }
}

/// 標題去掉前面的圖案：「⏰ 提醒」和「提醒」是同一個。
String _words(String title) => title.replaceFirst(RegExp(r'^[^\p{L}\p{N}]+', unicode: true), '');

/// 一張卡：標題、幾段（每段幾行字和按鈕）、頁尾。字照電腦給的畫，不排版。
class MessageCardView extends StatelessWidget {
  const MessageCardView({super.key, required this.card, required this.host, this.framed = true, this.pageTitle = ''});

  final MessageCard card;
  final ActionHost host;

  /// 放在聊天裡時有底和框；單獨一頁時沒有。
  final bool framed;

  /// 頁面上面已經寫的標題；卡片的標題一樣就不再寫一次。
  final String pageTitle;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.colorScheme.onSurfaceVariant;
    final siblings = card.actions.toList();
    final title = pageTitle.isNotEmpty && _words(card.title) == _words(pageTitle) ? '' : card.title;
    final body = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        if (title.isNotEmpty) Text(title, style: theme.textTheme.titleMedium),
        for (final (index, section) in card.sections.indexed) ...[
          if (index > 0 || title.isNotEmpty) SizedBox(height: framed ? 12 : 20),
          if (section.title.isNotEmpty) ...[
            Text(section.title, style: theme.textTheme.labelLarge?.copyWith(color: theme.colorScheme.primary)),
            const SizedBox(height: 4),
          ],
          for (final line in section.lines)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 1),
              child: Text(line, style: AppType.tabular(AppType.chatBody(context, scale: 15 / 16, height: 1.5))),
            ),
          if (section.actions.isNotEmpty) ...[
            const SizedBox(height: 6),
            ActionArea(actions: section.actions, siblings: siblings, host: host),
          ],
        ],
        if (card.footer.isNotEmpty) ...[
          SizedBox(height: framed ? 12 : 20),
          Text(card.footer, style: theme.textTheme.bodySmall?.copyWith(color: muted)),
        ],
      ],
    );
    if (!framed) return SizedBox(width: double.infinity, child: body);
    return LayoutBuilder(
      builder: (context, constraints) => DecoratedBox(
        decoration: ShapeDecoration(color: theme.colorScheme.surfaceContainerHigh, shape: AppShape.bubble),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(16, 12, 16, 12),
          child: ConstrainedBox(
            constraints: BoxConstraints(minWidth: math.max(0, math.min(180, constraints.maxWidth - 32))),
            child: body,
          ),
        ),
      ),
    );
  }
}
