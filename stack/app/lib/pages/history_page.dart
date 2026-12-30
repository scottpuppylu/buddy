import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/bubbles.dart';
import '../chat/card.dart';
import '../chat/files.dart';
import '../chat/message_menu.dart';
import '../chat/rows.dart';
import '../chat/voice_player.dart';
import '../common/ask_again.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../link/past.dart';
import '../theme/theme.dart';
import 'open_page.dart';

/// 以前說過的話：從某一則的前後開始，往上往下都能一直翻。只看，不能在這裡回。
class HistoryPage extends StatefulWidget {
  const HistoryPage({super.key, required this.backend, required this.around});

  final LinkBackend backend;

  /// 要看的那一則的 key。
  final String around;

  @override
  State<HistoryPage> createState() => _HistoryPageState();
}

class _HistoryPageState extends State<HistoryPage> {
  final _openStamp = ValueNotifier<String?>(null);
  final _center = GlobalKey();
  late final _pager = PastPager(widget.backend);
  late final _files = FileStore(widget.backend.file);
  final _voice = VoicePlayer();
  List<ChatMessage>? _messages;
  String? _say;
  bool _busy = false;

  /// 上次沒拿到，這時間之前不跟著捲動再問。
  DateTime _wait = DateTime(0);

  @override
  void initState() {
    super.initState();
    unawaited(_start());
  }

  @override
  void dispose() {
    _openStamp.dispose();
    _files.dispose();
    _voice.dispose();
    super.dispose();
  }

  Future<void> _start() async {
    setState(() => _say = null);
    final page = await _pager.start(widget.around);
    if (!mounted) return;
    setState(() => page == null ? _say = sayOf(_pager.failed!) : _messages = page);
  }

  Future<void> _more({required bool older}) async {
    if (_busy || DateTime.now().isBefore(_wait) || !(older ? _pager.more : _pager.moreNewer)) return;
    _busy = true;
    final page = older ? await _pager.older() : await _pager.newer();
    _busy = false;
    if (!mounted) return;
    if (page == null) {
      _wait = DateTime.now().add(const Duration(seconds: 5));
      return;
    }
    final here = _messages!;
    final fresh = withoutKept(page, here);
    setState(() => _messages = older ? [...fresh, ...here] : [...here, ...fresh]);
  }

  bool _scrolled(ScrollMetrics metrics) {
    if (metrics.extentBefore < 600) unawaited(_more(older: true));
    if (metrics.extentAfter < 600) unawaited(_more(older: false));
    return false;
  }

  /// 要看的那一則：同一個 key；沒有就用最靠近中間的。
  int _at(List<ChatRow> rows) {
    final at = rows.indexWhere((row) => row.key == widget.around);
    return at >= 0 ? at : rows.length ~/ 2;
  }

  @override
  Widget build(BuildContext context) {
    final messages = _messages;
    return Scaffold(
      appBar: AppBar(title: const Text('以前說過的')),
      body: SafeArea(
        top: false,
        child: messages == null
            ? Center(
                child: AskAgain(say: _say, onAgain: () => unawaited(_start())),
              )
            : messages.isEmpty
            ? const Center(child: CenterLine('這裡沒有東西'))
            : _list(buildRows(messages, typing: false)),
      ),
    );
  }

  Widget _list(List<ChatRow> rows) {
    final at = _middle ?? (_middle = rows[_at(rows)].key);
    final split = rows.indexWhere((row) => row.key == at);
    const side = EdgeInsets.symmetric(horizontal: 16);
    // 中間那則釘住：往上長的加在上面，正在看的不會被推走。
    return NotificationListener<ScrollMetricsNotification>(
      onNotification: (event) => _scrolled(event.metrics),
      child: NotificationListener<ScrollUpdateNotification>(
        onNotification: (event) => _scrolled(event.metrics),
        child: CustomScrollView(
          center: _center,
          anchor: 0.3,
          slivers: [
            SliverPadding(
              padding: side,
              sliver: SliverList.builder(itemCount: split, itemBuilder: (context, i) => _row(rows[split - 1 - i])),
            ),
            SliverPadding(
              key: _center,
              padding: side.copyWith(bottom: 24),
              sliver: SliverList.builder(
                itemCount: rows.length - split,
                itemBuilder: (context, i) => _row(rows[split + i]),
              ),
            ),
          ],
        ),
      ),
    );
  }

  String? _middle;

  Widget _row(ChatRow row) {
    final child = switch (row) {
      DayRow(:final day) => CenterLine(dayLabel(day)),
      UserRow(:final message) => UserBubble(
        message: message,
        openStamp: _openStamp,
        deeds: _deeds(message),
        onRetry: () {},
        onDiscard: () {},
      ),
      HerRow(:final message, :final first) || ApprovalRow(:final message, :final first) => HerBubble(
        message: message,
        character: CharacterScope.of(context),
        first: first,
        openStamp: _openStamp,
        deeds: _deeds(message),
      ),
      NoticeRow(:final message) => CenterLine(message.text),
      TypingRow() => const SizedBox.shrink(),
    };
    return Padding(
      key: ValueKey(row.key),
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: DecoratedBox(
        decoration: ShapeDecoration(
          shape: AppShape.card,
          color: row.key == widget.around ? Theme.of(context).colorScheme.tertiary.withValues(alpha: 0.16) : null,
        ),
        child: Padding(padding: const EdgeInsets.symmetric(vertical: 4), child: child),
      ),
    );
  }

  /// 舊的話只能看、複製、分享：按鈕早就沒用了，引用要在聊天裡。
  BubbleDeeds _deeds(ChatMessage message) => BubbleDeeds(
    host: ActionHost(acts: const {}, act: (_, _, _) async => null, open: (_, _) {}, unlock: (_) async => false),
    desk: FileDesk(
      store: _files,
      backend: widget.backend,
      voice: _voice,
      images: () => const [],
      push: (page) => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => page)),
      told: message.mine ? null : (what, file) => HisActs.of(widget.backend).did(what, name: actName(what, file)),
    ),
    onGoTo: (key) => openPage(context, HistoryPage(backend: widget.backend, around: key)),
    onMenu: () => unawaited(
      showMessageMenu(
        context,
        text: message.text,
        items: [
          MenuItem(icon: AppIcons.copy, label: '複製', onTap: () => copyText(context, message.text, hers: !message.mine)),
          MenuItem(
            icon: AppIcons.selectText,
            label: '選一段文字',
            onTap: () => openPage(context, SelectTextPage(text: message.text, hers: !message.mine)),
          ),
          MenuItem(icon: AppIcons.share, label: '分享', onTap: () {
            if (!message.mine) HisActs.of(widget.backend).did('share');
            unawaited(widget.backend.share(message.text));
          }),
        ],
      ),
    ),
  );
}
