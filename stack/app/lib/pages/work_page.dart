import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/rows.dart';
import '../common/ask_again.dart';
import '../common/brief_notice.dart';
import '../common/feel.dart';
import '../link/link.dart';
import '../room/segmented_pill.dart';
import '../room/steps_card.dart';
import '../theme/theme.dart';
import 'diary_page.dart' show atOf;

/// 清單上面的三格。
enum _Shelf {
  now('還沒做完', '現在沒有等著TA做的事。想請TA做什麼，直接在聊天跟TA說。'),
  done('做完', '還沒有做完的事。'),
  missed('沒做成', '沒有沒做成的事。');

  const _Shelf(this.label, this.empty);

  final String label;
  final String empty;

  static _Shelf of(String state) => switch (state) {
    'asking' || 'doing' || 'waiting' => now,
    'done' => done,
    _ => missed,
  };
}

/// 他交代TA做的事：等著做、正在做、做完、沒做成。按鈕只照電腦給的 `can` 畫。
/// 有正在做或等著做的事、畫面也開著，才每 5 秒問一次。
class WorkPage extends StatefulWidget {
  const WorkPage({super.key, required this.backend});

  final LinkBackend backend;

  static const every = Duration(seconds: 5);

  @override
  State<WorkPage> createState() => _WorkPageState();
}

class _WorkPageState extends State<WorkPage> {
  late final _life = AppLifecycleListener(onStateChange: _onLife);
  final _items = <Map<String, Object?>>[];
  var _shelf = _Shelf.now;
  String _next = '';
  bool _more = true;
  bool _loaded = false;
  bool _loading = false;
  String? _say;
  Timer? _again;
  bool _awake = true;

  /// 沒送到的那次用過的編號：同一顆再按一次用同一個，電腦才不會做兩遍。
  final _ids = <String, String>{};
  final _sending = <String>{};

  @override
  void initState() {
    super.initState();
    _life;
    unawaited(_load());
  }

  @override
  void dispose() {
    _again?.cancel();
    _life.dispose();
    super.dispose();
  }

  void _onLife(AppLifecycleState state) {
    final awake = state == AppLifecycleState.resumed || state == AppLifecycleState.inactive;
    if (awake == _awake) return;
    _awake = awake;
    awake ? unawaited(_fresh()) : _again?.cancel();
  }

  static List<Map<String, Object?>> _rowsOf(Map<String, Object?> reply) => [
    for (final item in reply['items'] as List? ?? const [])
      if (jsonMap(item) case final row when row['id'] is String && row['text'] is String) row,
  ];

  Future<void> _load() async {
    if (_loading || !_more) return;
    _loading = true;
    if (_say != null) setState(() => _say = null);
    final reply = await widget.backend.call('work', {'before': _next, 'limit': 20});
    _loading = false;
    if (!mounted) return;
    setState(() {
      if (reply['ok'] != true) {
        _say = sayOf(reply);
        return;
      }
      final had = {for (final item in _items) item['id']};
      _items.addAll(_rowsOf(reply).where((item) => !had.contains(item['id'])));
      _next = '${reply['next'] ?? ''}';
      _more = reply['more'] == true && _next.isNotEmpty;
      _loaded = true;
    });
    _soon();
  }

  /// 重新拿最上面一頁：換掉還沒做完的和那一頁的，往下翻過的留著。拿不到就留著現在的畫面。
  Future<void> _fresh() async {
    if (_loading || !_loaded) return;
    _loading = true;
    final reply = await widget.backend.call('work', {'before': '', 'limit': 20});
    _loading = false;
    if (!mounted) return;
    if (reply['ok'] == true) {
      final top = _rowsOf(reply);
      final here = {for (final item in top) item['id']};
      setState(() {
        final last = top.isEmpty ? 0 : (top.last['at'] as num? ?? 0);
        final rest = [
          for (final item in _items)
            if (!here.contains(item['id']) &&
                _Shelf.of('${item['state']}') != _Shelf.now &&
                (item['at'] as num? ?? 0) <= last)
              item,
        ];
        _items
          ..clear()
          ..addAll(top)
          ..addAll(rest);
        if (rest.isEmpty) {
          _next = '${reply['next'] ?? ''}';
          _more = reply['more'] == true && _next.isNotEmpty;
        }
      });
    }
    _soon();
  }

  void _soon() {
    _again?.cancel();
    if (!_awake || !_items.any((item) => const {'doing', 'waiting'}.contains(item['state']))) return; // 等他回的不會自己變
    _again = Timer(WorkPage.every, () => unawaited(_fresh()));
  }

  Future<void> _act(String op, Map<String, Object?> item, {int? due, String helper = ''}) async {
    final key = [op, item['id'], helper, due].join('/');
    if (_sending.contains(key)) return;
    setState(() => _sending.add(key));
    final reply = await widget.backend.call('work_act', {
      'id': _ids.putIfAbsent(key, newId),
      'op': op,
      'work': item['id'],
      'due': ?due,
      if (helper.isNotEmpty) 'helper': helper,
    });
    if (!const {'network', 'busy'}.contains(reply['why'])) _ids.remove(key);
    if (!mounted) return;
    setState(() => _sending.remove(key));
    final say = sayOf(reply);
    showBriefNotice(context, say.isNotEmpty ? say : reply['ok'] == true ? '好了。' : '沒送到，再按一次看看。');
    await _fresh();
  }

  Future<void> _cancel(Map<String, Object?> item) async {
    final sure = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('不用TA做了？'),
        content: const Text('TA會停下這一件，別的事不受影響。已經做好的部分不會自己改回去。'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context), child: const Text('繼續做')),
          TextButton(onPressed: () => Navigator.pop(context, true), child: const Text('取消這件')),
        ],
      ),
    );
    if (sure ?? false) await _act('cancel', item);
  }

  Future<void> _due(Map<String, Object?> item) async {
    final due = await pickDue(context, has: _dueOf(item) != null);
    if (due != null) await _act('due', item, due: due);
  }

  @override
  Widget build(BuildContext context) {
    final rows = [
      for (final item in _items)
        if (_Shelf.of('${item['state']}') == _shelf) item,
    ];
    final asking = [...rows.where((item) => item['state'] == 'asking')];
    final doing = [...rows.where((item) => item['state'] == 'doing')];
    final waiting = [...rows.where((item) => item['state'] == 'waiting')];
    final shown = <Object>[
      if (_shelf != _Shelf.now)
        ...rows
      else ...[
        if (asking.isNotEmpty) 'TA停下來問你',
        ...asking,
        if (doing.isNotEmpty) '正在做',
        ...doing,
        if (waiting.isNotEmpty) '等著做',
        ...waiting,
      ],
    ];
    // 還沒做完的只在第一頁，往下翻是找做完和沒做成的。
    final tail = !_loaded || _more && _shelf != _Shelf.now;
    return Scaffold(
      appBar: AppBar(title: const Text('交代的事')),
      body: SafeArea(
        top: false,
        child: Column(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 4, 20, 8),
              child: SegmentedPill<_Shelf>(
                segments: [
                  for (final shelf in _Shelf.values)
                    PillSegment(
                      shelf,
                      shelf == _Shelf.now
                          ? switch (_items.where((item) => _Shelf.of('${item['state']}') == shelf).length) {
                              0 => shelf.label,
                              final count => '${shelf.label} $count',
                            }
                          : shelf.label,
                    ),
                ],
                selected: _shelf,
                onChanged: (shelf) => setState(() => _shelf = shelf),
              ),
            ),
            Expanded(
              child: shown.isEmpty && !tail
                  ? Center(
                      child: SingleChildScrollView(
                        padding: const EdgeInsets.all(32),
                        child: Text(
                          _shelf.empty,
                          textAlign: TextAlign.center,
                          style: TextStyle(color: DshColors.of(context).textTertiary),
                        ),
                      ),
                    )
                  : RefreshIndicator(
                      onRefresh: _fresh,
                      child: ListView.builder(
                        key: PageStorageKey(_shelf),
                        physics: const AlwaysScrollableScrollPhysics(),
                        padding: const EdgeInsets.fromLTRB(16, 4, 16, 32),
                        itemCount: shown.length + (tail ? 1 : 0),
                        itemBuilder: (context, i) {
                          if (i == shown.length) {
                            if (_say == null) scheduleMicrotask(_load);
                            return AskAgain(say: _say, onAgain: () => unawaited(_load()));
                          }
                          return switch (shown[i]) {
                            final Map<String, Object?> item => _WorkCard(
                              key: ValueKey(item['id']),
                              item: item,
                              busy: _sending.any((key) => key.contains('/${item['id']}/')),
                              onCancel: () => unawaited(_cancel(item)),
                              onRetry: () => unawaited(_act('retry', item)),
                              onDue: () => unawaited(_due(item)),
                              onStop: (helper) => unawaited(_act('stop', item, helper: helper)),
                            ),
                            final head => Padding(
                              padding: const EdgeInsets.fromLTRB(4, 8, 4, 8),
                              child: Text(
                                '$head',
                                style: Theme.of(
                                  context,
                                ).textTheme.labelLarge?.copyWith(color: Theme.of(context).colorScheme.primary),
                              ),
                            ),
                          };
                        },
                      ),
                    ),
            ),
          ],
        ),
      ),
    );
  }
}

DateTime? _dueOf(Map<String, Object?> item) => switch (item['due']) {
  final num at when at > 0 => atOf(at),
  _ => null,
};

/// 「今天 19:00」「明天 09:00」「12 月 30 日（三）09:00」。
String _when(DateTime at) {
  final now = DateTime.now();
  final tomorrow = DateUtils.isSameDay(at, DateUtils.addDaysToDate(now, 1));
  return '${tomorrow ? '明天' : dayLabel(at, now: now)} ${timeLabel(at)}';
}

/// 選一個期限：秒；0 是拿掉；null 是沒選。
Future<int?> pickDue(BuildContext context, {required bool has}) async {
  final now = DateTime.now();
  final picked = await showModalBottomSheet<(DateTime?, bool)>(
    context: context,
    isScrollControlled: true,
    builder: (context) => SafeArea(
      top: false,
      child: SingleChildScrollView(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const ListTile(title: Text('希望TA什麼時候前做好？'), subtitle: Text('TA會知道這個時間。過了也不會自己取消。')),
            for (final (label, at) in [
              ('1 小時內', now.add(const Duration(hours: 1))),
              ('3 小時內', now.add(const Duration(hours: 3))),
              ('今天結束前', DateTime(now.year, now.month, now.day, 23, 59)),
              ('明天結束前', DateTime(now.year, now.month, now.day + 1, 23, 59)),
            ])
              ListTile(title: Text(label), onTap: () => Navigator.pop(context, (at, false))),
            ListTile(
              title: const Text('自己選日期和時間'),
              trailing: const Icon(AppIcons.disclosure, size: 16),
              onTap: () => Navigator.pop(context, (null, true)),
            ),
            if (has) ListTile(title: const Text('拿掉期限'), onTap: () => Navigator.pop(context, (null, false))),
          ],
        ),
      ),
    ),
  );
  if (picked == null) return null;
  var at = picked.$1;
  if (picked.$2) {
    if (!context.mounted) return null;
    final day = await showDatePicker(
      context: context,
      firstDate: now,
      lastDate: now.add(const Duration(days: 365)),
      initialDate: now,
    );
    if (day == null || !context.mounted) return null;
    final time = await showTimePicker(context: context, initialTime: TimeOfDay.fromDateTime(now.add(const Duration(hours: 1))));
    if (time == null) return null;
    at = DateTime(day.year, day.month, day.day, time.hour, time.minute);
    if (!at.isAfter(DateTime.now())) {
      if (context.mounted) showBriefNotice(context, '這個時間已經過了，選晚一點的。');
      return null;
    }
  }
  return at == null ? 0 : at.millisecondsSinceEpoch ~/ 1000;
}

class _WorkCard extends StatefulWidget {
  const _WorkCard({
    super.key,
    required this.item,
    required this.busy,
    required this.onCancel,
    required this.onRetry,
    required this.onDue,
    required this.onStop,
  });

  final Map<String, Object?> item;
  final bool busy;
  final VoidCallback onCancel;
  final VoidCallback onRetry;
  final VoidCallback onDue;
  final void Function(String helper) onStop;

  @override
  State<_WorkCard> createState() => _WorkCardState();
}

class _WorkCardState extends State<_WorkCard> {
  bool _open = false;

  @override
  Widget build(BuildContext context) {
    final item = widget.item;
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final quiet = theme.textTheme.bodySmall?.copyWith(color: DshColors.of(context).textTertiary);
    final state = '${item['state']}';
    final now = _Shelf.of(state) == _Shelf.now;
    final can = {for (final one in item['can'] as List? ?? const []) one};
    final helpers = [for (final one in item['helpers'] as List? ?? const []) jsonMap(one)];
    final steps = [
      for (final one in item['steps'] as List? ?? const [])
        if (one is String) one,
    ];
    final why = item['why'];
    final at = atOf(item['at']);
    final due = _dueOf(item);
    final late = due != null && now && due.isBefore(DateTime.now());
    final from = switch (item['from']) {
      'discord' => '在 Discord 說的',
      'pet' => '在電腦說的',
      _ => '',
    };
    final (IconData icon, Color ink) = switch (state) {
      'asking' => (AppIcons.reply, scheme.onSurfaceVariant),
      'doing' => (AppIcons.inProgress, scheme.primary),
      'waiting' => (AppIcons.queued, scheme.onSurfaceVariant),
      'done' => (AppIcons.success, scheme.primary),
      'cancelled' => (AppIcons.stopped, scheme.onSurfaceVariant),
      _ => (AppIcons.error, scheme.error),
    };
    final label = switch (state) {
      'partial' => '只做到一半',
      'cancelled' => '取消了',
      'done' || 'asking' || 'doing' || 'waiting' => '',
      _ => '沒做成',
    };
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Material(
        color: scheme.surfaceContainerLow,
        shape: AppShape.card,
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: () => setState(() => _open = !_open),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(14, 12, 14, 8),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Padding(
                      padding: const EdgeInsets.only(top: 3),
                      child: Icon(icon, size: 18, color: ink),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Text(
                        '${item['text']}',
                        maxLines: _open ? null : 3,
                        overflow: _open ? null : TextOverflow.ellipsis,
                        style: AppType.chatBody(context, scale: 15 / 16, height: 1.45),
                      ),
                    ),
                  ],
                ),
                Padding(
                  padding: const EdgeInsets.only(left: 28, top: 4, bottom: 4),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    spacing: 2,
                    children: [
                      if (why is String && why.isNotEmpty || label.isNotEmpty)
                        Text(
                          [label, if (why is String) why].where((part) => part.isNotEmpty).join('：'),
                          style: theme.textTheme.bodySmall?.copyWith(color: scheme.onSurfaceVariant),
                        ),
                      if (at != null) Text([_when(at), from].where((part) => part.isNotEmpty).join(' · '), style: quiet),
                      if (due != null)
                        Text(
                          late ? '期限過了：${_when(due)}' : '期限 ${_when(due)}',
                          style: late
                              ? theme.textTheme.bodySmall?.copyWith(color: scheme.error, fontWeight: FontWeight.w600)
                              : quiet,
                        ),
                      for (final helper in helpers) _Helper(helper: helper, busy: widget.busy, onStop: widget.onStop),
                    ],
                  ),
                ),
                if (steps.isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(left: 22),
                    child: RoomSteps(steps: steps, title: now ? '做到目前為止' : '這次做了什麼'),
                  ),
                if (can.intersection(const {'cancel', 'retry', 'due'}).isNotEmpty)
                  Padding(
                    padding: const EdgeInsets.only(left: 16),
                    child: Wrap(
                      children: [
                        for (final (op, words, onTap) in [
                          ('retry', '再請TA做一次', widget.onRetry),
                          ('due', due == null ? '設期限' : '改期限', widget.onDue),
                          ('cancel', '不用做了', widget.onCancel),
                        ])
                          if (can.contains(op))
                            TextButton(onPressed: widget.busy ? null : feelTap(onTap), child: Text(words)),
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

/// TA派出去的一個幫手：做到哪、要不要停下來。
class _Helper extends StatelessWidget {
  const _Helper({required this.helper, required this.busy, required this.onStop});

  final Map<String, Object?> helper;
  final bool busy;
  final void Function(String helper) onStop;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final doing = helper['doing'];
    final say = switch (helper['state']) {
      'doing' => doing is String && doing.isNotEmpty ? doing : '還在做',
      'done' => '做完了',
      'stopped' => '停下來了',
      _ => '沒做成',
    };
    final on = helper['state'] == 'doing';
    return Padding(
      padding: const EdgeInsets.only(top: 6),
      child: DecoratedBox(
        decoration: ShapeDecoration(color: scheme.primary.withValues(alpha: 0.07), shape: AppShape.bubble),
        child: Padding(
          padding: const EdgeInsets.fromLTRB(12, 4, 4, 4),
          child: Row(
            children: [
              Expanded(
                child: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 6),
                  child: Text.rich(
                    TextSpan(
                      children: [
                        TextSpan(
                          text: '幫手 ${helper['name'] ?? ''}  ',
                          style: const TextStyle(fontWeight: FontWeight.w600),
                        ),
                        TextSpan(text: say, style: TextStyle(color: scheme.onSurfaceVariant)),
                      ],
                    ),
                    style: theme.textTheme.bodySmall,
                  ),
                ),
              ),
              if (on && (helper['can'] as List? ?? const []).contains('stop'))
                TextButton(
                  onPressed: busy ? null : feelTap(() => onStop('${helper['id']}')),
                  style: TextButton.styleFrom(
                    visualDensity: VisualDensity.compact,
                    padding: const EdgeInsets.symmetric(horizontal: 10),
                  ),
                  child: Text('停下來', semanticsLabel: '讓 ${helper['name'] ?? ''} 停下來'),
                ),
            ],
          ),
        ),
      ),
    );
  }
}
