import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/rows.dart';
import '../common/ask_again.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'diary_page.dart';

/// 我們的事：一顆珍珠是一件TA記下的事，新的在前。只照TA寫的顯示，不數、不排名次。
class BondPage extends StatefulWidget {
  const BondPage({super.key, required this.backend});

  final LinkBackend backend;

  @override
  State<BondPage> createState() => _BondPageState();
}

class _BondPageState extends State<BondPage> {
  final _items = <Map<String, Object?>>[];
  Object? _next;
  bool _more = true;
  bool _loading = false;
  String? _say;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    if (_loading || !_more) return;
    _loading = true;
    if (_say != null) setState(() => _say = null);
    final reply = await widget.backend.call('bond', {'limit': 50, 'before': ?_next});
    _loading = false;
    if (!mounted) return;
    setState(() {
      if (reply['ok'] != true) {
        _say = sayOf(reply);
        return;
      }
      _items.addAll([for (final item in reply['items'] as List? ?? const []) jsonMap(item)]);
      _next = reply['next'];
      _more = reply['more'] == true;
    });
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('我們的事')),
    body: SafeArea(
      top: false,
      child: _items.isEmpty && !_more
          ? const Center(child: Text('TA還沒記下我們的事。'))
          : ListView.builder(
              padding: const EdgeInsets.fromLTRB(20, 8, 20, 32),
              itemCount: _items.length + (_more ? 1 : 0),
              itemBuilder: (context, i) {
                if (i == _items.length) {
                  // 上一次沒拿到就等他按，不自己一直問。
                  if (_say == null) scheduleMicrotask(_load);
                  return AskAgain(say: _say, onAgain: () => unawaited(_load()));
                }
                return ThingRow(item: _items[i], dated: true);
              },
            ),
    ),
  );
}

/// 一件我們的事：一顆珍珠、TA寫的原句、哪一天。
class ThingRow extends StatelessWidget {
  const ThingRow({super.key, required this.item, this.dated = false});

  final Map<String, Object?> item;
  final bool dated;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final text = item['text'];
    final at = atOf(item['at']);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 10),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Padding(padding: EdgeInsets.only(top: 3), child: Pearl(size: 18)),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(text is String ? text : '', style: AppType.chatBody(context, scale: 15 / 16, height: 1.5)),
                if (dated && at != null)
                  Padding(
                    padding: const EdgeInsets.only(top: 2),
                    child: Text(
                      dayLabel(at),
                      style: theme.textTheme.bodySmall?.copyWith(color: DshColors.of(context).textTertiary),
                    ),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// 一顆珍珠，和月曆上的泡泡同一種畫法。
class Pearl extends StatelessWidget {
  const Pearl({super.key, required this.size});

  final double size;

  @override
  Widget build(BuildContext context) {
    final color = Theme.of(context).colorScheme.primary;
    return Container(
      width: size,
      height: size,
      decoration: BoxDecoration(
        shape: BoxShape.circle,
        gradient: RadialGradient(
          center: const Alignment(-0.35, -0.45),
          colors: [Color.lerp(color, Colors.white, 0.75)!, Color.lerp(color, Colors.white, 0.25)!],
        ),
      ),
    );
  }
}
