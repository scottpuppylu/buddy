import 'dart:async';

import 'package:flutter/material.dart';

import '../character/character.dart';
import '../chat/bubbles.dart';
import '../chat/console_panel.dart';
import '../chat/rows.dart';
import '../link/link.dart';

/// 另外放的一串：系統通知、TA的日常。不響，也不混進聊天。
class RoomPage extends StatefulWidget {
  const RoomPage({super.key, required this.model, required this.room, required this.character, required this.deedsFor});

  final LinkModel model;
  final Room room;
  final Character character;

  /// 泡泡上能做的事和聊天裡一樣；引用會回到聊天再寫。
  final BubbleDeeds Function(ChatMessage message) deedsFor;

  @override
  State<RoomPage> createState() => _RoomPageState();
}

class _RoomPageState extends State<RoomPage> {
  static const _page = 60;

  final _openStamp = ValueNotifier<String?>(null);
  late final StreamSubscription<LinkEvent> _events;
  List<ChatMessage>? _messages;
  int _limit = _page;

  @override
  void initState() {
    super.initState();
    _events = widget.model.backend.events.listen((event) {
      if (event is MessagesChanged) unawaited(_load());
    });
    unawaited(_load());
  }

  @override
  void dispose() {
    unawaited(_events.cancel());
    _openStamp.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final rows = await widget.model.backend.messages(_limit, room: widget.room.id);
    if (!mounted) return;
    setState(() => _messages = rows);
    if (rows.isNotEmpty) await widget.model.backend.seen(widget.room.id, rows.last.key);
  }

  bool _older(ScrollNotification scroll) {
    if (scroll.metrics.extentAfter < 400 && (_messages?.length ?? 0) >= _limit) {
      _limit += _page;
      unawaited(_load());
    }
    return false;
  }

  @override
  Widget build(BuildContext context) {
    final rows = buildRows(_messages ?? const [], typing: false).reversed.toList();
    return Scaffold(
      appBar: AppBar(title: Text(widget.room.label)),
      body: SafeArea(
        top: false,
        child: _messages == null
            ? const SizedBox.expand()
            : rows.isEmpty
            ? Center(
                child: Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 32),
                  child: CenterLine('還沒有東西。${widget.room.empty}'),
                ),
              )
            : NotificationListener<ScrollNotification>(
                onNotification: _older,
                child: ListView.builder(
                  reverse: true,
                  padding: const EdgeInsets.fromLTRB(16, 8, 16, 16),
                  itemCount: rows.length,
                  itemBuilder: (context, i) => Padding(
                    padding: const EdgeInsets.symmetric(vertical: 6),
                    child: switch (rows[i]) {
                      DayRow(:final day) => CenterLine(dayLabel(day)),
                      HerRow(:final message, :final first) => _bubble(message, first),
                      ApprovalRow(:final message, :final first) => _bubble(message, first),
                      NoticeRow(:final message) => _bubble(message, false),
                      UserRow(:final message) => _bubble(message, false),
                      TypingRow() => const SizedBox.shrink(),
                    },
                  ),
                ),
              ),
      ),
    );
  }

  Widget _bubble(ChatMessage message, bool first) => HerBubble(
    key: ValueKey(message.key),
    message: message,
    character: widget.character,
    first: first && widget.room == Room.daily,
    openStamp: _openStamp,
    deeds: widget.deedsFor(message),
  );
}
