// The month grid and its bubbles are copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/shell/visit_calendar.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: a filled bubble is a day with something in it, not a day the app was opened; streaks, totals, milestones, missed days and the lighting-up are left out; months come from the PC; tapping a day shows it below.
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../chat/files.dart';
import '../chat/rows.dart';
import '../common/ask_again.dart';
import '../common/feel.dart';
import '../common/smooth_size.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'bond_page.dart';
import 'diary_page.dart';
import 'open_page.dart';

String _monthKey(DateTime month) => dayKey(month).substring(0, 7);

/// 我們的月曆：有東西的日子是一顆泡泡，點了在下面看那天的日記、照片、我們的事。
/// 沒東西的日子就是一般的數字，不說哪天沒來、不算連續幾天。
class CalendarPage extends StatefulWidget {
  const CalendarPage({super.key, required this.backend});

  final LinkBackend backend;

  @override
  State<CalendarPage> createState() => _CalendarPageState();
}

class _CalendarPageState extends State<CalendarPage> {
  final _today = DateTime.now();
  late DateTime _month = DateTime(_today.year, _today.month);

  /// 拿過的月份：那個月有東西的日子。
  final _months = <String, Set<String>>{};
  String _first = '';
  String? _say;
  String? _picked;
  Map<String, Object?>? _day;
  String? _daySay;

  late final _files = FileStore(widget.backend.file);

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void dispose() {
    _files.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final month = _monthKey(_month);
    if (_say != null) setState(() => _say = null);
    final reply = await widget.backend.call('calendar', {'month': month});
    if (!mounted) return;
    setState(() {
      if (reply['ok'] != true) {
        if (month == _monthKey(_month)) _say = sayOf(reply);
        return;
      }
      _first = reply['first'] is String ? reply['first']! as String : '';
      _months[month] = {
        for (final item in reply['days'] as List? ?? const [])
          if (jsonMap(item)['day'] case final String day) day,
      };
    });
  }

  bool get _older => _first.isNotEmpty && _monthKey(_month).compareTo(_first) > 0;
  bool get _newer => _month.isBefore(DateTime(_today.year, _today.month));

  void _turn(int by) {
    if (by < 0 ? !_older : !_newer) return;
    Feel.tap();
    setState(() {
      _month = DateTime(_month.year, _month.month + by);
      _picked = null;
      _day = null;
      _daySay = null;
    });
    unawaited(_load());
  }

  Future<void> _pick(String day) async {
    setState(() {
      _picked = day;
      _day = null;
      _daySay = null;
    });
    final reply = await widget.backend.call('calendar', {'day': day});
    if (!mounted || _picked != day) return;
    setState(() => reply['ok'] == true ? _day = reply : _daySay = sayOf(reply));
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final days = _months[_monthKey(_month)];
    final picked = _picked;
    return Scaffold(
      appBar: AppBar(title: const Text('我們的月曆')),
      body: SafeArea(
        top: false,
        child: ListView(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 32),
          children: [
            Row(
              children: [
                IconButton(
                  tooltip: '上個月',
                  icon: const Icon(AppIcons.pagePrevious, size: 18),
                  onPressed: _older ? () => _turn(-1) : null,
                ),
                Expanded(
                  child: Text(
                    '${_month.year} 年 ${_month.month} 月',
                    textAlign: TextAlign.center,
                    style: AppType.tabular(const TextStyle(fontSize: 15, fontWeight: FontWeight.w600)),
                  ),
                ),
                IconButton(
                  tooltip: '下個月',
                  icon: const Icon(AppIcons.pageNext, size: 18),
                  onPressed: _newer ? () => _turn(1) : null,
                ),
              ],
            ),
            GestureDetector(
              behavior: HitTestBehavior.opaque,
              onHorizontalDragEnd: (drag) {
                final speed = drag.primaryVelocity ?? 0;
                if (speed.abs() > 300) _turn(speed > 0 ? -1 : 1);
              },
              child: SmoothSize(
                duration: AppMotion.of(context, AppMotion.standard),
                curve: AppMotion.std,
                alignment: Alignment.topCenter,
                child: AnimatedSwitcher(
                  duration: AppMotion.of(context, AppMotion.standard),
                  child: _Month(
                    key: ValueKey(_month),
                    month: _month,
                    today: dayKey(_today),
                    days: days ?? const {},
                    picked: picked,
                    onPick: (day) => unawaited(_pick(day)),
                  ),
                ),
              ),
            ),
            const SizedBox(height: 12),
            if (days == null)
              AskAgain(say: _say, onAgain: () => unawaited(_load()))
            else if (picked != null)
              _day == null
                  ? AskAgain(say: _daySay, onAgain: () => unawaited(_pick(picked)))
                  : _DayView(backend: widget.backend, files: _files, day: _day!)
            else
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 24),
                child: Text(
                  days.isEmpty ? '這個月還沒有東西。' : '點一顆泡泡，看那天的日記、照片和我們的事。',
                  textAlign: TextAlign.center,
                  style: theme.textTheme.bodyMedium?.copyWith(color: DshColors.of(context).textTertiary),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

/// 那一天：TA的日記、照片、我們的事。沒有的那段不寫。
class _DayView extends StatelessWidget {
  const _DayView({required this.backend, required this.files, required this.day});

  final LinkBackend backend;
  final FileStore files;
  final Map<String, Object?> day;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final key = day['day'] is String ? day['day']! as String : '';
    final date = dayOf(key);
    final diary = jsonMap(day['diary'])['text'];
    final photos = ChatFile.listOf(day['photos']);
    final desk = FileDesk(
      store: files,
      backend: backend,
      images: () => photos,
      push: (page) => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => page)),
    );
    final things = [for (final item in day['things'] as List? ?? const []) jsonMap(item)];
    Widget head(String text) => Padding(
      padding: const EdgeInsets.only(top: 16, bottom: 6),
      child: Text(text, style: theme.textTheme.labelLarge?.copyWith(color: theme.colorScheme.primary)),
    );
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 4),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (date != null) Text(dayLabel(date), style: theme.textTheme.titleMedium),
          if (diary is String) ...[
            head('TA的日記'),
            Text(diary, style: AppType.chatBody(context, scale: 15 / 16, height: 1.7)),
            TextButton(
              style: TextButton.styleFrom(padding: EdgeInsets.zero),
              onPressed: () => openPage(context, DiaryPage(backend: backend, day: key)),
              child: const Text('在日記裡看'),
            ),
          ],
          if (photos.isNotEmpty) ...[
            head('照片'),
            Wrap(
              spacing: 8,
              runSpacing: 8,
              children: [for (final photo in photos) _Photo(photo: photo, desk: desk)],
            ),
          ],
          if (things.isNotEmpty) ...[head('我們的事'), for (final thing in things) ThingRow(item: thing)],
          if (diary is! String && photos.isEmpty && things.isEmpty)
            const Padding(padding: EdgeInsets.symmetric(vertical: 16), child: Text('這天的東西已經收起來了。')),
        ],
      ),
    );
  }
}

class _Photo extends StatelessWidget {
  const _Photo({required this.photo, required this.desk});

  final ChatFile photo;
  final FileDesk desk;

  static const _side = 152.0;

  @override
  Widget build(BuildContext context) => Semantics(
    button: true,
    label: '照片，點了看整張',
    child: GestureDetector(
      onTap: () => unawaited(desk.openImage(photo)),
      child: ClipPath(
        clipper: const ShapeBorderClipper(shape: AppShape.card),
        child: SizedBox.square(
          dimension: _side,
          child: PictureBox(file: photo, store: desk.store, width: _side),
        ),
      ),
    ),
  );
}

class _Month extends StatelessWidget {
  const _Month({
    super.key,
    required this.month,
    required this.today,
    required this.days,
    required this.picked,
    required this.onPick,
  });

  final DateTime month;
  final String today;
  final Set<String> days;
  final String? picked;
  final void Function(String day) onPick;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final local = MaterialLocalizations.of(context);
    final start = local.firstDayOfWeekIndex;
    final lead = (month.weekday % 7 - start) % 7;
    final count = DateTime(month.year, month.month + 1, 0).day;
    final rows = ((lead + count) / 7).ceil();
    return LayoutBuilder(
      builder: (context, box) {
        final cell = math.min(box.maxWidth / 7, 52.0);
        Widget at(int index) {
          final date = index - lead + 1;
          if (date < 1 || date > count) return SizedBox.square(dimension: cell);
          final day = dayKey(DateTime(month.year, month.month, date));
          final some = days.contains(day);
          return _Bubble(
            date: date,
            some: some,
            today: day == today,
            picked: day == picked,
            size: cell,
            label: '${month.month} 月 $date 日${some ? '，有東西' : ''}',
            onTap: some ? () => onPick(day) : null,
          );
        }

        return Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  for (var i = 0; i < 7; i++)
                    SizedBox(
                      width: cell,
                      height: 24,
                      child: Center(
                        child: Text(
                          local.narrowWeekdays[(start + i) % 7],
                          style: TextStyle(fontSize: 11, color: scheme.onSurfaceVariant),
                        ),
                      ),
                    ),
                ],
              ),
              for (var r = 0; r < rows; r++)
                Row(mainAxisSize: MainAxisSize.min, children: [for (var c = 0; c < 7; c++) at(r * 7 + c)]),
            ],
          ),
        );
      },
    );
  }
}

class _Bubble extends StatefulWidget {
  const _Bubble({
    required this.date,
    required this.some,
    required this.today,
    required this.picked,
    required this.size,
    required this.label,
    this.onTap,
  });

  final int date;

  /// 那天有東西。
  final bool some;
  final bool today;
  final bool picked;
  final double size;
  final String label;
  final VoidCallback? onTap;

  @override
  State<_Bubble> createState() => _BubbleState();
}

class _BubbleState extends State<_Bubble> with SingleTickerProviderStateMixin {
  /// A tap: the bubble gives, and a small one rises from it.
  late final _pop = AnimationController(vsync: this, duration: const Duration(milliseconds: 700));

  void _tap() {
    Feel.tap();
    widget.onTap!();
    if (!AppMotion.reduced(context)) unawaited(_pop.forward(from: 0));
  }

  @override
  void dispose() {
    _pop.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final tap = widget.onTap == null ? null : _tap;
    return Semantics(
      container: true,
      button: tap != null,
      selected: widget.picked,
      label: widget.label,
      excludeSemantics: true,
      onTap: tap,
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: tap,
        child: AnimatedBuilder(
          animation: _pop,
          builder: (context, child) => Transform.scale(
            scale: 1 - 0.12 * math.sin(math.pi * math.min(_pop.value / 0.4, 1)),
            child: CustomPaint(
              painter: _BubblePainter(
                filled: widget.some,
                picked: widget.picked,
                pop: _pop.value,
                color: scheme.primary,
                outline: widget.today && !widget.some ? scheme.primary : null,
              ),
              child: child,
            ),
          ),
          child: SizedBox.square(
            dimension: widget.size,
            child: Center(
              child: Text(
                '${widget.date}',
                style: AppType.tabular(
                  TextStyle(
                    fontSize: math.min(13, widget.size * 0.3),
                    fontWeight: widget.today ? FontWeight.w600 : FontWeight.w400,
                    color: widget.some
                        ? scheme.onPrimary
                        : widget.today
                        ? scheme.primary
                        : scheme.onSurfaceVariant,
                    height: 1,
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _BubblePainter extends CustomPainter {
  const _BubblePainter({
    required this.filled,
    required this.picked,
    required this.pop,
    required this.color,
    required this.outline,
  });

  final bool filled;
  final bool picked;
  final double pop;
  final Color color;
  final Color? outline;

  @override
  void paint(Canvas canvas, Size size) {
    final c = size.center(Offset.zero);
    final r = size.shortestSide * 0.34;
    if (outline case final outline?) {
      canvas.drawCircle(
        c,
        r,
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.6
          ..color = outline,
      );
    }
    if (filled) {
      // A bubble: lighter where the light comes from, and a glint.
      canvas.drawCircle(
        c,
        r,
        Paint()
          ..shader = RadialGradient(
            center: const Alignment(-0.35, -0.45),
            colors: [Color.lerp(color, Colors.white, 0.55)!, Color.lerp(color, Colors.white, 0.12)!],
          ).createShader(Rect.fromCircle(center: c, radius: r)),
      );
      canvas
        ..save()
        ..translate(c.dx - r * 0.4, c.dy - r * 0.44)
        ..rotate(-0.6)
        ..drawOval(
          Rect.fromCenter(center: Offset.zero, width: r * 0.46, height: r * 0.22),
          Paint()..color = Colors.white.withValues(alpha: 0.5),
        )
        ..restore();
    }
    if (picked) {
      canvas.drawCircle(
        c,
        r * 1.22,
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.6
          ..color = color,
      );
    }
    if (pop > 0 && pop < 1) {
      final t = Curves.easeOut.transform(pop);
      final at = Offset(c.dx + r * 0.3 * math.sin(t * math.pi), c.dy - r * (1.05 + 1.4 * t));
      final small = r * 0.2 * (1 - 0.3 * t);
      canvas.drawCircle(
        at,
        small,
        Paint()
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.2
          ..color = color.withValues(alpha: 0.7 * (1 - pop)),
      );
      canvas.drawCircle(
        at.translate(-small * 0.35, -small * 0.35),
        small * 0.22,
        Paint()..color = color.withValues(alpha: 0.5 * (1 - pop)),
      );
    }
  }

  @override
  bool shouldRepaint(_BubblePainter old) =>
      old.filled != filled || old.picked != picked || old.pop != pop || old.color != color || old.outline != outline;
}
