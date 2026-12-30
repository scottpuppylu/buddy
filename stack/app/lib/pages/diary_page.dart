import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/message_menu.dart';
import '../chat/rows.dart';
import '../common/ask_again.dart';
import '../common/feel.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'open_page.dart';

DateTime? dayOf(Object? raw) => raw is String && raw.length == 10 ? DateTime.tryParse(raw) : null;
String dayKey(DateTime day) =>
    '${day.year}-${day.month.toString().padLeft(2, '0')}-${day.day.toString().padLeft(2, '0')}';

/// 電腦給的時間（秒，可能有小數）。
DateTime? atOf(Object? raw) => raw is num ? DateTime.fromMillisecondsSinceEpoch((raw * 1000).round()) : null;

/// TA的小日記：一次看一天，左右滑到前後有寫的那天；改過的可以看舊的寫法。
class DiaryPage extends StatefulWidget {
  const DiaryPage({super.key, required this.backend, this.day = ''});

  final LinkBackend backend;

  /// 空的是最近寫的那天。
  final String day;

  @override
  State<DiaryPage> createState() => _DiaryPageState();
}

class _DiaryPageState extends State<DiaryPage> {
  final _scroll = ScrollController();

  /// 有寫的日子，由舊到新。
  List<String> _days = const [];
  late String _day = widget.day;
  Map<String, Object?>? _entry;
  List<Map<String, Object?>> _versions = const [];
  String? _say;
  bool _loading = true;
  int _turn = 0;

  @override
  void initState() {
    super.initState();
    unawaited(_load(widget.day));
  }

  @override
  void dispose() {
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _load(String day, {Object? version}) async {
    final turn = ++_turn;
    setState(() {
      _loading = true;
      _say = null;
    });
    final reply = await widget.backend.call('panel_diary', {'day': day, 'version': version});
    if (!mounted || turn != _turn) return;
    final data = jsonMap(reply['data']);
    setState(() {
      _loading = false;
      if (reply['ok'] != true) {
        _say = sayOf(reply);
        return;
      }
      _day = data['day'] is String ? data['day']! as String : day;
      _entry = data['entry'] is Map ? jsonMap(data['entry']) : null;
      _versions = [for (final item in data['versions'] as List? ?? const []) jsonMap(item)];
      _days = {
        for (final item in data['days'] as List? ?? const [])
          if (jsonMap(item)['day'] case final String day) day,
        if (_entry != null) _day,
      }.toList()..sort();
    });
    if (_scroll.hasClients) _scroll.jumpTo(0);
  }

  void _step(int by) {
    final to = _days.indexOf(_day) + by;
    if (_loading || !_days.contains(_day) || to < 0 || to >= _days.length) return;
    Feel.tap();
    unawaited(_load(_days[to]));
  }

  Future<void> _pickDay() async {
    final day = await showModalBottomSheet<String>(
      context: context,
      isScrollControlled: true,
      constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.7),
      builder: (context) => SafeArea(
        top: false,
        child: ListView(
          shrinkWrap: true,
          children: [
            for (final day in _days.reversed)
              ListTile(
                title: Text(dayLabel(DateTime.parse(day))),
                selected: day == _day,
                trailing: day == _day ? const Icon(AppIcons.selected) : null,
                onTap: () => Navigator.pop(context, day),
              ),
          ],
        ),
      ),
    );
    if (day != null && day != _day && mounted) unawaited(_load(day));
  }

  Future<void> _pickVersion() async {
    final shown = _entry?['id'];
    final version = await showModalBottomSheet<Object>(
      context: context,
      builder: (context) => SafeArea(
        top: false,
        child: ListView(
          shrinkWrap: true,
          children: [
            for (final (index, item) in _versionsNewFirst.indexed)
              ListTile(
                title: Text(_versionName(index)),
                subtitle: Text(_stamp(item['at'])),
                selected: item['id'] == shown,
                trailing: item['id'] == shown ? const Icon(AppIcons.selected) : null,
                onTap: () => Navigator.pop(context, item['id']),
              ),
          ],
        ),
      ),
    );
    if (version != null && version != shown && mounted) unawaited(_load(_day, version: version));
  }

  void _menu(String text) => unawaited(
    showMessageMenu(
      context,
      text: text,
      items: [
        MenuItem(icon: AppIcons.copy, label: '複製', onTap: () => copyText(context, text, hers: true)),
        MenuItem(
          icon: AppIcons.selectText,
          label: '選一段文字',
          onTap: () => openPage(context, SelectTextPage(text: text, hers: true)),
        ),
      ],
    ),
  );

  List<Map<String, Object?>> get _versionsNewFirst =>
      [..._versions]..sort((a, b) => ((b['at'] as num?) ?? 0).compareTo((a['at'] as num?) ?? 0));

  String _versionName(int index) => index == 0
      ? '最後寫的'
      : index == _versions.length - 1
      ? '最早寫的'
      : '第 ${_versions.length - index} 次寫的';

  String _stamp(Object? raw) => switch (atOf(raw)) {
    final at? => dayKey(at) == _day ? timeLabel(at) : '${dayLabel(at)} ${timeLabel(at)}',
    null => '',
  };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final day = dayOf(_day);
    final at = _days.indexOf(_day);
    final entry = _entry;
    final text = entry?['text'];
    final version = _versionsNewFirst.indexWhere((item) => item['id'] == entry?['id']);
    return Scaffold(
      appBar: AppBar(title: const Text('TA的小日記')),
      body: SafeArea(
        top: false,
        child: Column(
          children: [
            if (day != null)
              Padding(
                padding: const EdgeInsets.symmetric(horizontal: 8),
                child: Row(
                  children: [
                    IconButton(
                      tooltip: '前一篇',
                      icon: const Icon(AppIcons.pagePrevious, size: 18),
                      onPressed: at > 0 ? () => _step(-1) : null,
                    ),
                    Expanded(
                      child: TextButton(
                        onPressed: _days.length > 1 ? () => unawaited(_pickDay()) : null,
                        child: Text(
                          dayLabel(day),
                          style: theme.textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w600),
                        ),
                      ),
                    ),
                    IconButton(
                      tooltip: '後一篇',
                      icon: const Icon(AppIcons.pageNext, size: 18),
                      onPressed: at >= 0 && at < _days.length - 1 ? () => _step(1) : null,
                    ),
                  ],
                ),
              ),
            SizedBox(height: 2, child: _loading && day != null ? const LinearProgressIndicator() : null),
            Expanded(
              child: _say != null || _loading && day == null
                  ? Center(
                      child: AskAgain(say: _say, onAgain: () => unawaited(_load(_day))),
                    )
                  : text is! String
                  ? Center(child: Text(day == null ? 'TA還沒寫過日記。' : '這天沒有日記。', style: theme.textTheme.bodyMedium))
                  : GestureDetector(
                      behavior: HitTestBehavior.opaque,
                      // 可以直接選字的文字會把左右滑吃掉，所以長按出選單。
                      onLongPress: () => _menu(text),
                      onHorizontalDragEnd: (drag) {
                        final speed = drag.primaryVelocity ?? 0;
                        if (speed.abs() > 300) _step(speed > 0 ? -1 : 1);
                      },
                      child: ListView(
                        controller: _scroll,
                        padding: const EdgeInsets.fromLTRB(24, 12, 24, 32),
                        children: [
                          Text(text, style: AppType.chatBody(context, height: 1.8)),
                          const SizedBox(height: 16),
                          Text(
                            [_stamp(entry?['at']), if (version > 0) _versionName(version)].join('・'),
                            style: theme.textTheme.bodySmall?.copyWith(color: DshColors.of(context).textTertiary),
                          ),
                          if (_versions.length > 1)
                            Align(
                              alignment: Alignment.centerLeft,
                              child: TextButton.icon(
                                style: TextButton.styleFrom(padding: EdgeInsets.zero),
                                onPressed: () => unawaited(_pickVersion()),
                                icon: const Icon(AppIcons.history, size: 16),
                                label: Text('這天TA寫了 ${_versions.length} 次'),
                              ),
                            ),
                        ],
                      ),
                    ),
            ),
          ],
        ),
      ),
    );
  }
}
