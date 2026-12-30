// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/chat/widgets/user_bubble.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only the bubble, the pending line and their layout; no references, generation parameters, theme packs or credential masking. Her bubble, the approval button (button style from widgets/approval_card.dart), the typing dots, day and notice lines are our own.
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_linkify/flutter_linkify.dart';
import 'package:url_launcher/url_launcher.dart';

import '../character/character.dart';
import '../common/expand_reveal.dart';
import '../common/feel.dart';
import '../common/pressable.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../room/steps_card.dart';
import '../theme/theme.dart';
import 'card.dart';
import 'files.dart';
import 'link_card.dart';
import 'markdown.dart';
import 'message_stamp.dart';
import 'quote.dart';
import 'rows.dart';

/// 泡泡上能做的事。給 null 的那一項現在不能用（舊電腦、還沒送到的那則）。
class BubbleDeeds {
  const BubbleDeeds({required this.onMenu, required this.onGoTo, required this.host, required this.desk, this.onQuote, this.onReact, this.onPostcard});

  final VoidCallback onMenu;
  final void Function(String key) onGoTo;
  final ActionHost host;
  final FileDesk desk;
  final VoidCallback? onQuote;
  final void Function(String emoji, bool on)? onReact;

  /// 這一則是明信片：打開那一張。
  final VoidCallback? onPostcard;
}

/// 訊息文字：網址可以點開。純文字原樣畫出，不改寫；電腦標明是 Markdown 的才排版。
class _MessageText extends StatelessWidget {
  const _MessageText(this.text, {required this.color, this.markdown = false, this.hers = false});

  final String text;
  final Color color;
  final bool markdown;

  /// TA說的。點開TA給的網址要記一筆，他自己貼的不用。
  final bool hers;

  @override
  Widget build(BuildContext context) {
    final style = AppType.chatBody(context, color: color);
    if (markdown) return MarkdownBody(text: text, style: style);
    return Linkify(
      text: text,
      style: style,
      linkStyle: style.copyWith(decoration: TextDecoration.underline, decorationColor: color.withValues(alpha: 0.5)),
      linkifiers: const [_Urls()],
      options: const LinkifyOptions(humanize: false, removeWww: false),
      // 這個元件不看系統的字級，要自己帶。
      textScaleFactor: MediaQuery.textScalerOf(context).scale(style.fontSize!) / style.fontSize!,
      onOpen: (link) {
        if (hers) HisActs.maybeOf(context)?.did('link', name: Uri.tryParse(link.url)?.host ?? '');
        unawaited(_open(link.url));
      },
    );
  }

  static Future<void> _open(String url) async {
    final uri = Uri.tryParse(url);
    if (uri == null) return;
    try {
      await launchUrl(uri, mode: LaunchMode.externalApplication);
    } on Exception {
      // 手機上沒有能開網址的 App：當作沒點。
    }
  }
}

/// 網址後面黏著中文標點時（「…/」、…/。），標點不算網址；網址裡的中文字照留。
class _Urls extends UrlLinkifier {
  const _Urls();

  static final _stop = RegExp('[「」『』（）【】《》〈〉，。、！？；：…“”]');

  @override
  List<LinkifyElement> parse(List<LinkifyElement> elements, LinkifyOptions options) => [
    for (final part in super.parse(elements, options))
      if (part is UrlElement && part.text.contains(_stop)) ..._split(part, options) else part,
  ];

  List<LinkifyElement> _split(UrlElement part, LinkifyOptions options) {
    final at = part.text.indexOf(_stop);
    return [
      ...super.parse([TextElement(part.text.substring(0, at))], options),
      ...parse([TextElement(part.text.substring(at))], options),
    ];
  }
}

/// 引文加文字的那個泡泡。
class _TextBubble extends StatelessWidget {
  const _TextBubble({required this.message, required this.fill, required this.ink, required this.onGoTo});

  final ChatMessage message;
  final Color fill;
  final Color ink;
  final void Function(String key) onGoTo;

  @override
  Widget build(BuildContext context) => DecoratedBox(
    decoration: ShapeDecoration(color: fill, shape: AppShape.bubble),
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        mainAxisSize: MainAxisSize.min,
        children: [
          if (message.extra.quote case final quote? when quote.text.isNotEmpty) ...[
            const SizedBox(height: 4),
            BubbleQuote(quote.text, color: ink, onTap: quote.key.isEmpty ? null : () => onGoTo(quote.key)),
            const SizedBox(height: 6),
          ],
          _MessageText(message.text, color: ink, markdown: message.extra.markdown, hers: !message.mine),
        ],
      ),
    ),
  );
}

/// TA寄的明信片下面那一行：點了看整張。
class _PostcardLine extends StatelessWidget {
  const _PostcardLine({required this.about, required this.onTap});

  final String about;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    return Pressable(
      onTap: onTap,
      semanticLabel: ['明信片，點了看整張', if (about.isNotEmpty) about].join('，'),
      child: DecoratedBox(
        decoration: ShapeDecoration(color: scheme.primary.withValues(alpha: 0.1), shape: AppShape.bubble),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(12, 9, 10, 9),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(AppIcons.postcards, size: 16, color: scheme.primary),
              const SizedBox(width: 8),
              Flexible(
                child: Text(
                  ['明信片', if (about.isNotEmpty) about].join(' · '),
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: theme.textTheme.bodySmall?.copyWith(color: scheme.onSurface),
                ),
              ),
              const SizedBox(width: 6),
              Icon(AppIcons.disclosure, size: 12, color: DshColors.of(context).textTertiary),
            ],
          ),
        ),
      ),
    );
  }
}

/// 泡泡角落的表情。自己按的那些點一下就收回。
class _Reactions extends StatelessWidget {
  const _Reactions({required this.extra, required this.onReact});

  final MessageExtra extra;
  final void Function(String emoji, bool on)? onReact;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final mine = extra.mine.toSet();
    final all = {...extra.mine, ...extra.hers};
    return Transform.translate(
      offset: const Offset(0, -6),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 10),
        child: Wrap(
          spacing: 4,
          children: [
            for (final emoji in all)
              Semantics(
                button: mine.contains(emoji),
                label: '${[if (mine.contains(emoji)) '你', if (extra.hers.contains(emoji)) 'TA'].join('和')}回應了 $emoji',
                excludeSemantics: true,
                child: GestureDetector(
                  onTap: mine.contains(emoji) && onReact != null ? () => onReact!(emoji, false) : null,
                  child: DecoratedBox(
                    decoration: ShapeDecoration(
                      color: scheme.surfaceContainerHighest,
                      shape: StadiumBorder(side: BorderSide(color: scheme.surface, width: 1.5)),
                    ),
                    child: Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                      child: Text(
                        mine.contains(emoji) && extra.hers.contains(emoji) ? '$emoji 2' : emoji,
                        style: Theme.of(context).textTheme.labelMedium?.copyWith(height: 1.3),
                      ),
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

String _stamp(ChatMessage message) => switch (message.extra.from) {
  'discord' => '${timeLabel(message.at)}・在 Discord',
  'pet' => '${timeLabel(message.at)}・在電腦',
  _ => timeLabel(message.at),
};

/// 使用者的氣泡：右對齊，底下是還沒送到時的狀態和按鈕。
class UserBubble extends StatelessWidget {
  const UserBubble({
    super.key,
    required this.message,
    required this.openStamp,
    required this.deeds,
    required this.onRetry,
    required this.onDiscard,
    this.onCancel,
    this.sending,
    this.onDeadline,
  });

  final ChatMessage message;
  final ValueNotifier<String?> openStamp;
  final BubbleDeeds deeds;
  final VoidCallback onRetry;
  final VoidCallback onDiscard;

  /// 檔案還沒傳完，不送了。
  final VoidCallback? onCancel;
  final ValueListenable<Sending?>? sending;

  /// 還沒送出去時設「超過這時間就別做」。
  final VoidCallback? onDeadline;

  @override
  Widget build(BuildContext context) {
    final surfaces = DshSurfaces.of(context);
    final expired = message.why == 'expired';
    final until = message.extra.expiresAt;
    final files = message.extra.files.isNotEmpty;
    final (String? label, IconData icon) = switch (message.send) {
      SendState.stored => (null, AppIcons.queued),
      SendState.waiting => (until == null ? '等待送出' : '等待送出，只到 ${timeLabel(until)}', AppIcons.queued),
      SendState.failed when expired => ('過時，沒送', AppIcons.expired),
      SendState.failed when message.extra.say.isNotEmpty => ('沒有送出：${message.extra.say}', AppIcons.error),
      SendState.failed => (message.why == 'too_long' ? '太長了，收不下' : '沒有送出', AppIcons.error),
    };
    return LayoutBuilder(
      builder: (context, constraints) => Column(
        crossAxisAlignment: CrossAxisAlignment.end,
        children: [
          ConstrainedBox(
            constraints: BoxConstraints(maxWidth: constraints.maxWidth * 0.82),
            child: AnimatedOpacity(
              opacity: label == null ? 1 : 0.72,
              duration: AppMotion.of(context, AppMotion.quick),
              child: GestureDetector(
                onTap: () => _toggle(openStamp, message.key),
                onLongPress: deeds.onMenu,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  mainAxisSize: MainAxisSize.min,
                  spacing: 6,
                  children: [
                    if (message.extra.files.isNotEmpty)
                      MessageFiles(files: message.extra.files, desk: deeds.desk, onMenu: deeds.onMenu, end: true),
                    if (message.text.isNotEmpty || message.extra.files.isEmpty)
                      _TextBubble(
                        message: message,
                        fill: surfaces.userBubble,
                        ink: surfaces.onUserBubble,
                        onGoTo: deeds.onGoTo,
                      ),
                  ],
                ),
              ),
            ),
          ),
          if (message.extra.hers.isNotEmpty || message.extra.mine.isNotEmpty)
            _Reactions(extra: message.extra, onReact: deeds.onReact),
          MessageStampLine(id: message.key, open: openStamp, label: () => _stamp(message), end: true),
          ListenableBuilder(
            listenable: sending ?? const AlwaysStoppedAnimation(0),
            builder: (context, _) => _PendingSlot(
              label: switch (sending?.value) {
                final now? when message.send == SendState.waiting && now.key == message.key && now.size > 0 =>
                  '傳送中 ${(now.sent * 100 / now.size).floor()}%',
                _ => label,
              },
              icon: icon,
              actions: [
                if (message.send == SendState.waiting && files && onCancel != null) ('不送了', onCancel!),
                if (message.send == SendState.waiting && onDeadline != null)
                  (until == null ? '設期限' : '改期限', onDeadline!),
                if (message.send == SendState.failed) ...[
                  if (!const {'too_long', 'too_big', 'missing'}.contains(message.why)) (expired ? '照樣送出' : '重新送出', onRetry),
                  ('刪掉這則', onDiscard),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}

void _toggle(ValueNotifier<String?> open, String key) => open.value = open.value == key ? null : key;

/// [_PendingMeta] 的位置：送達時（同一列，標籤變成 null）這一行慢慢收起，
/// 氣泡平穩落位，不會突然矮一截。收起途中還畫著最後一次的狀態。
class _PendingSlot extends StatefulWidget {
  const _PendingSlot({required this.label, required this.icon, required this.actions});

  final String? label;
  final IconData icon;
  final List<(String, VoidCallback)> actions;

  @override
  State<_PendingSlot> createState() => _PendingSlotState();
}

class _PendingSlotState extends State<_PendingSlot> {
  late _PendingMeta? _last = _meta();

  _PendingMeta? _meta() => switch (widget.label) {
    final label? => _PendingMeta(label: label, icon: widget.icon, actions: widget.actions),
    null => null,
  };

  @override
  void didUpdateWidget(_PendingSlot oldWidget) {
    super.didUpdateWidget(oldWidget);
    // Echoed: keep the last line (without its buttons) while it folds away.
    _last =
        _meta() ??
        switch (_last) {
          final last? => _PendingMeta(label: last.label, icon: last.icon, actions: const []),
          null => null,
        };
  }

  @override
  Widget build(BuildContext context) => ExpandReveal(
    open: widget.label != null,
    duration: AppMotion.standard,
    curve: AppMotion.std,
    child: Align(alignment: Alignment.centerRight, child: _last ?? const SizedBox.shrink()),
  );
}

/// 待送氣泡下方的狀態與文字按鈕；放不下時按可用寬度換行。
///
/// 右端與氣泡的直邊對齊（縮進 8）：只有狀態時狀態文字留 8；有按鈕時最後
/// 一個按鈕自帶左右 8 的點按區，文字同樣停在 8 處。
class _PendingMeta extends StatelessWidget {
  const _PendingMeta({required this.label, required this.icon, required this.actions});

  final String label;
  final IconData icon;
  final List<(String, VoidCallback)> actions;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = DshColors.of(context).textTertiary;
    final style = theme.textTheme.labelSmall?.copyWith(color: muted);
    return Padding(
      padding: EdgeInsets.only(top: actions.isEmpty ? 4 : 0, right: actions.isEmpty ? 8 : 0),
      child: Wrap(
        alignment: WrapAlignment.end,
        crossAxisAlignment: WrapCrossAlignment.center,
        spacing: 4,
        children: [
          Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(icon, size: 12, color: muted),
              const SizedBox(width: 4),
              Flexible(child: Text(label, style: style)),
            ],
          ),
          for (final (text, onTap) in actions)
            TextButton(
              onPressed: onTap,
              style: TextButton.styleFrom(
                minimumSize: const Size(0, 32),
                padding: const EdgeInsets.symmetric(horizontal: 8),
                tapTargetSize: MaterialTapTargetSize.padded,
                visualDensity: VisualDensity.compact,
                textStyle: theme.textTheme.labelSmall?.copyWith(fontWeight: FontWeight.w600),
              ),
              child: Text(text),
            ),
        ],
      ),
    );
  }
}

/// TA那一側的位置：頭像一欄固定寬，連續幾則只有第一則畫頭像。
class _HerSide extends StatelessWidget {
  const _HerSide({required this.character, required this.first, required this.child});

  static const _avatar = 36.0;

  final Character character;
  final bool first;
  final Widget child;

  @override
  Widget build(BuildContext context) => Row(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      SizedBox(width: _avatar, child: first ? CharacterAvatar(character, size: _avatar) : null),
      const SizedBox(width: 8),
      Expanded(
        child: LayoutBuilder(
          builder: (context, constraints) => Align(
            alignment: Alignment.centerLeft,
            child: ConstrainedBox(
              constraints: BoxConstraints(maxWidth: constraints.maxWidth * 0.9),
              child: child,
            ),
          ),
        ),
      ),
    ],
  );
}

class HerBubble extends StatelessWidget {
  const HerBubble({
    super.key,
    required this.message,
    required this.character,
    required this.first,
    required this.openStamp,
    required this.deeds,
    this.onApprove,
  });

  final ChatMessage message;
  final Character character;
  final bool first;
  final ValueNotifier<String?> openStamp;

  final BubbleDeeds deeds;

  /// 有「照這樣做」時：按下去做的事，回傳後按鈕恢復（成功會換成「已經答應」）。
  final Future<void> Function()? onApprove;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final extra = message.extra;
    final buttons = extra.buttons.toList();
    final result = extra.result;
    final shown = extra.card != null || message.text.isNotEmpty;
    final empty =
        !shown &&
        extra.files.isEmpty &&
        extra.linkCard == null &&
        extra.place == null &&
        buttons.isEmpty &&
        result == null &&
        message.approval == null;
    return _HerSide(
      character: character,
      first: first,
      child: SwipeToQuote(
        onQuote: deeds.onQuote,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: [
            if (shown)
              GestureDetector(
                onTap: () => _toggle(openStamp, message.key),
                onLongPress: deeds.onMenu,
                child: switch (extra.card) {
                  // 有卡片就只畫卡片，文字是給舊版看的同一件事。
                  final card? => MessageCardView(card: card, host: deeds.host),
                  null => _TextBubble(
                    message: message,
                    fill: scheme.surfaceContainerHigh,
                    ink: scheme.onSurface,
                    onGoTo: deeds.onGoTo,
                  ),
                },
              ),
            if (extra.files.isNotEmpty)
              Padding(
                padding: EdgeInsets.only(top: shown ? 6 : 0),
                child: MessageFiles(files: extra.files, desk: deeds.desk, onMenu: deeds.onMenu),
              ),
            if (deeds.onPostcard case final open? when extra.postcard != null)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: _PostcardLine(about: extra.postcard!.about, onTap: open),
              ),
            if (extra.linkCard case final link?)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: LinkCardView(card: link, store: deeds.desk.store, onMenu: deeds.onMenu),
              ),
            if (extra.place case final place?)
              Padding(
                padding: const EdgeInsets.only(top: 6),
                child: MapButton(place: place),
              ),
            if (empty)
              Text(
                '（這一則這個版本還不會顯示，到 Discord 看）',
                style: theme.textTheme.bodyMedium?.copyWith(color: DshColors.of(context).textTertiary),
              ),
            if (extra.hers.isNotEmpty || extra.mine.isNotEmpty) _Reactions(extra: extra, onReact: deeds.onReact),
            if (message.approval case final approval?)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: ApprovalButton(label: approval.label, state: message.approvalState, onApprove: onApprove),
              ),
            if (buttons.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: ActionArea(actions: buttons, host: deeds.host),
              ),
            if (result != null)
              Padding(
                padding: const EdgeInsets.only(top: 6, left: 4),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    if (result.text.isNotEmpty)
                      Text(
                        result.text,
                        style: theme.textTheme.bodyMedium?.copyWith(color: scheme.onSurfaceVariant),
                      ),
                    if (result.actions.isNotEmpty)
                      Padding(
                        padding: const EdgeInsets.only(top: 6),
                        child: ActionArea(actions: result.actions, host: deeds.host),
                      ),
                  ],
                ),
              ),
            if (extra.steps.isNotEmpty) RoomSteps(steps: extra.steps),
            MessageStampLine(id: message.key, open: openStamp, label: () => _stamp(message)),
          ],
        ),
      ),
    );
  }
}

class ApprovalButton extends StatefulWidget {
  const ApprovalButton({super.key, required this.label, required this.state, required this.onApprove});

  final String label;
  final ApprovalState state;
  final Future<void> Function()? onApprove;

  @override
  State<ApprovalButton> createState() => _ApprovalButtonState();
}

class _ApprovalButtonState extends State<ApprovalButton> {
  bool _busy = false;

  Future<void> _approve() async {
    final approve = widget.onApprove;
    if (_busy || approve == null) return;
    Feel.tap();
    setState(() => _busy = true);
    try {
      await approve();
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = DshColors.of(context).textTertiary;
    if (widget.state != ApprovalState.open) {
      return Text(
        widget.state == ApprovalState.approved ? '已經答應' : '這個按鈕過期了',
        style: theme.textTheme.labelMedium?.copyWith(color: muted),
      );
    }
    return FilledButton(
      onPressed: _busy ? null : () => unawaited(_approve()),
      style: FilledButton.styleFrom(
        minimumSize: const Size(0, 44),
        padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (_busy) ...[
            const SizedBox.square(dimension: 16, child: CircularProgressIndicator(strokeWidth: 2)),
            const SizedBox(width: 8),
          ],
          Flexible(child: Text(widget.label)),
        ],
      ),
    );
  }
}

/// 日期和系統通知：置中的一行小字。
class CenterLine extends StatelessWidget {
  const CenterLine(this.text, {super.key});

  final String text;

  @override
  Widget build(BuildContext context) => Center(
    child: SelectableText(
      text,
      textAlign: TextAlign.center,
      style: AppType.tabular(
        Theme.of(context).textTheme.labelMedium!.copyWith(color: DshColors.of(context).textTertiary),
      ),
    ),
  );
}

/// TA正在打字。系統要求減少動畫時三個點不動。
class TypingBubble extends StatefulWidget {
  const TypingBubble({super.key, required this.character});

  final Character character;

  @override
  State<TypingBubble> createState() => _TypingBubbleState();
}

class _TypingBubbleState extends State<TypingBubble> with SingleTickerProviderStateMixin {
  late final _turn = AnimationController(vsync: this, duration: const Duration(milliseconds: 1200));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (AppMotion.reduced(context)) {
      _turn.stop();
    } else if (!_turn.isAnimating) {
      unawaited(_turn.repeat());
    }
  }

  @override
  void dispose() {
    _turn.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Semantics(
      label: '${widget.character.name}正在輸入',
      excludeSemantics: true,
      child: _HerSide(
        character: widget.character,
        first: true,
        child: DecoratedBox(
          decoration: ShapeDecoration(color: scheme.surfaceContainerHigh, shape: AppShape.bubble),
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
            child: RepaintBoundary(
              child: AnimatedBuilder(
                animation: _turn,
                builder: (context, _) => Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    for (var i = 0; i < 3; i++)
                      Padding(
                        padding: EdgeInsets.only(left: i == 0 ? 0 : 5),
                        child: Opacity(
                          opacity: 0.35 + 0.55 * math.max(0, math.sin((_turn.value - i * 0.16) * 2 * math.pi)),
                          child: DecoratedBox(
                            decoration: BoxDecoration(color: scheme.onSurfaceVariant, shape: BoxShape.circle),
                            child: const SizedBox.square(dimension: 7),
                          ),
                        ),
                      ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
