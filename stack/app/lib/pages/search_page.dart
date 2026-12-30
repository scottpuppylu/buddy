// The search field, the result tile and the highlighted text are copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/shell/session_search_page.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: a hit is one thing one of us said, with the line before and after it, not a session; the PC does the searching; folders, archived sessions, keyboard selection and glass are left out.
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../chat/rows.dart';
import '../common/ask_again.dart';
import '../common/pressable.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'history_page.dart';
import 'open_page.dart';

/// 找以前說過的話。電腦找，手機只畫；點一筆到那天的對話。
class SearchPage extends StatefulWidget {
  const SearchPage({super.key, required this.backend});

  final LinkBackend backend;

  @override
  State<SearchPage> createState() => _SearchPageState();
}

class _SearchPageState extends State<SearchPage> {
  static const _longest = 100;
  final _text = TextEditingController();
  final _focus = FocusNode();
  Timer? _typing;

  /// 現在畫的是找哪個字的結果；還沒找過是空的。
  String _found = '';
  List<Map<String, Object?>> _items = const [];
  Object? _next;
  bool _more = false;
  bool _loading = false;
  String? _say;
  int _turn = 0;

  @override
  void initState() {
    super.initState();
    _text.addListener(_typed);
  }

  @override
  void dispose() {
    _typing?.cancel();
    _text.dispose();
    _focus.dispose();
    super.dispose();
  }

  String get _words => _text.text.trim();

  void _typed() {
    // 還在選字（注音）的時候先不找。
    if (_text.value.composing.isValid && !_text.value.composing.isCollapsed) return;
    if (_words == _asking) return;
    _typing?.cancel();
    _typing = Timer(const Duration(milliseconds: 350), () => unawaited(_search()));
  }

  String _asking = '';

  Future<void> _search({bool next = false}) async {
    _typing?.cancel();
    if (!mounted || next && (_loading || !_more)) return;
    final words = next ? _found : _words;
    final turn = ++_turn;
    _asking = words;
    if (words.isEmpty) {
      return setState(() {
        _found = '';
        _items = const [];
        _more = _loading = false;
        _say = null;
      });
    }
    setState(() {
      _loading = true;
      _say = null;
    });
    final reply = await widget.backend.call('search', {'q': words, 'limit': 20, if (next) 'before': _next});
    if (!mounted || turn != _turn) return;
    setState(() {
      _loading = false;
      if (reply['ok'] != true) {
        _say = sayOf(reply);
        if (!next) {
          _items = const [];
          _more = false;
        }
        return;
      }
      _found = words;
      _items = [if (next) ..._items, for (final item in reply['items'] as List? ?? const []) jsonMap(item)];
      _next = reply['next'];
      _more = reply['more'] == true;
    });
  }

  void _open(Map<String, Object?> item) {
    if (item['key'] case final String key) {
      _focus.unfocus();
      openPage(context, HistoryPage(backend: widget.backend, around: key));
    }
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(
      titleSpacing: 0,
      title: Padding(
        padding: const EdgeInsets.only(right: 12),
        child: _SearchField(controller: _text, focusNode: _focus, onSubmit: () => unawaited(_search())),
      ),
    ),
    body: SafeArea(
      top: false,
      child: Column(
        children: [
          SizedBox(height: 2, child: _loading && _items.isNotEmpty ? const LinearProgressIndicator() : null),
          Expanded(child: _body(context)),
        ],
      ),
    ),
  );

  Widget _body(BuildContext context) {
    final again = AskAgain(
      say: _say,
      onAgain: () => unawaited(_search(next: _items.isNotEmpty)),
    );
    if (_items.isEmpty) {
      if (_loading || _say != null) return Center(child: again);
      return Center(
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 32),
          child: Text(
            _found.isEmpty ? '打幾個字，找你和TA以前說過的話。' : '沒有找到「$_found」。',
            textAlign: TextAlign.center,
            style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: DshColors.of(context).textTertiary),
          ),
        ),
      );
    }
    return NotificationListener<ScrollNotification>(
      onNotification: (scroll) {
        if (scroll.metrics.extentAfter < 400 && _say == null) unawaited(_search(next: true));
        return false;
      },
      child: ListView.builder(
        keyboardDismissBehavior: ScrollViewKeyboardDismissBehavior.onDrag,
        padding: const EdgeInsets.fromLTRB(8, 4, 8, 24),
        itemCount: _items.length + (_say == null ? 0 : 1),
        itemBuilder: (context, i) => i == _items.length
            ? again
            : SearchResultTile(item: _items[i], words: _found, onTap: () => _open(_items[i])),
      ),
    );
  }
}

class _SearchField extends StatelessWidget {
  const _SearchField({required this.controller, required this.focusNode, required this.onSubmit});

  final TextEditingController controller;
  final FocusNode focusNode;
  final VoidCallback onSubmit;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final tertiary = DshColors.of(context).textTertiary;
    const none = InputBorder.none;
    return DecoratedBox(
      decoration: ShapeDecoration(color: theme.colorScheme.surfaceContainerHigh, shape: AppShape.pill),
      child: ConstrainedBox(
        constraints: const BoxConstraints(minHeight: 44),
        child: TextField(
          controller: controller,
          focusNode: focusNode,
          autofocus: true,
          textInputAction: TextInputAction.search,
          inputFormatters: [LengthLimitingTextInputFormatter(_SearchPageState._longest)],
          onSubmitted: (_) => onSubmit(),
          style: theme.textTheme.bodyLarge?.copyWith(fontSize: 15, height: 1.3),
          textAlignVertical: TextAlignVertical.center,
          decoration: InputDecoration(
            filled: false,
            border: none,
            enabledBorder: none,
            focusedBorder: none,
            isCollapsed: true,
            hintText: '找以前說過的',
            hintStyle: theme.textTheme.bodyLarge?.copyWith(fontSize: 15, height: 1.3, color: tertiary),
            prefixIcon: Icon(AppIcons.search, size: 20, color: tertiary),
            prefixIconConstraints: const BoxConstraints(minWidth: 42, minHeight: 44),
            suffixIcon: ValueListenableBuilder<TextEditingValue>(
              valueListenable: controller,
              builder: (context, value, _) => value.text.isEmpty
                  ? const SizedBox.shrink()
                  : IconButton(
                      tooltip: '清掉',
                      onPressed: () {
                        controller.clear();
                        focusNode.requestFocus();
                      },
                      style: IconButton.styleFrom(
                        tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                        minimumSize: const Size(40, 40),
                      ),
                      icon: Icon(AppIcons.clear, size: 18, color: tertiary),
                    ),
            ),
            suffixIconConstraints: const BoxConstraints(minWidth: 40, minHeight: 44),
          ),
        ),
      ),
    );
  }
}

/// 找到的一句：誰說的、什麼時候、那一句，前後各一句淡淡地放在上下。
class SearchResultTile extends StatelessWidget {
  const SearchResultTile({super.key, required this.item, required this.words, required this.onTap});

  final Map<String, Object?> item;
  final String words;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final tertiary = DshColors.of(context).textTertiary;
    final around = jsonMap(item['context']);
    final at = item['at'];
    final date = at is num ? searchDateLabel(DateTime.fromMillisecondsSinceEpoch((at * 1000).round())) : '';
    final text = excerptAround(item['text'] is String ? item['text']! as String : '', words);
    Widget near(Object? raw) => Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final line in (raw as List? ?? const []).map(jsonMap))
          Text(
            '${_who(line)}：${_flat(line['text'])}',
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: theme.textTheme.bodySmall!.copyWith(color: tertiary, height: 1.5),
          ),
      ],
    );
    return Pressable(
      scale: 0.985,
      behavior: HitTestBehavior.translucent,
      child: Material(
        type: MaterialType.transparency,
        child: InkWell(
          onTap: onTap,
          customBorder: AppShape.card,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 10, 12, 11),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(
                      child: Text(
                        _who(item),
                        style: theme.textTheme.labelLarge?.copyWith(color: scheme.onSurfaceVariant),
                      ),
                    ),
                    Text(date, style: AppType.tabular(theme.textTheme.labelSmall!.copyWith(color: tertiary))),
                  ],
                ),
                near(around['before']),
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 2),
                  child: HighlightedText(
                    text,
                    words: words,
                    maxLines: 3,
                    style: theme.textTheme.bodyLarge!.copyWith(fontSize: 15, height: 1.45, color: scheme.onSurface),
                    highlight: TextStyle(color: scheme.primary, fontWeight: FontWeight.w600),
                  ),
                ),
                near(around['after']),
              ],
            ),
          ),
        ),
      ),
    );
  }

  static String _who(Map<String, Object?> line) => line['role'] == 'me' ? '你' : 'TA';
}

String _flat(Object? raw) => raw is String ? raw.replaceAll(RegExp(r'\s+'), ' ').trim() : '';

/// 只放得下三行：找到的字太後面時，從它前面一點開始。
@visibleForTesting
String excerptAround(String raw, String words) {
  final text = _flat(raw);
  final at = text.toLowerCase().indexOf(_flat(words).toLowerCase());
  if (at <= 36) return text;
  // 不從一個表情符號中間切開。
  final from = text.characters.takeWhile(_until(at - 24)).join().length;
  return '…${text.substring(from)}';
}

bool Function(String) _until(int length) {
  var seen = 0;
  return (character) => (seen += character.length) <= length;
}

class HighlightedText extends StatelessWidget {
  const HighlightedText(
    this.text, {
    super.key,
    required this.words,
    required this.style,
    required this.highlight,
    this.maxLines,
  });

  final String text;

  /// 要標出來的字。在 [text] 裡找不到就不標。
  final String words;
  final TextStyle style;
  final TextStyle highlight;
  final int? maxLines;

  @override
  Widget build(BuildContext context) {
    final spans = <TextSpan>[];
    var at = 0;
    if (_flat(words) case final words when words.isNotEmpty) {
      for (final hit in RegExp(RegExp.escape(words), caseSensitive: false).allMatches(text)) {
        if (hit.start > at) spans.add(TextSpan(text: text.substring(at, hit.start)));
        spans.add(TextSpan(text: hit[0], style: highlight));
        at = hit.end;
      }
    }
    if (at < text.length) spans.add(TextSpan(text: text.substring(at)));
    return Text.rich(
      TextSpan(style: style, children: spans),
      maxLines: maxLines,
      overflow: maxLines == null ? null : TextOverflow.ellipsis,
    );
  }
}

String searchDateLabel(DateTime at, {DateTime? now}) {
  final today = now ?? DateTime.now();
  final diff = DateTime.utc(
    today.year,
    today.month,
    today.day,
  ).difference(DateTime.utc(at.year, at.month, at.day)).inDays;
  if (diff <= 0) return timeLabel(at);
  if (diff == 1) return '昨天';
  return at.year == today.year ? '${at.month} 月 ${at.day} 日' : '${at.year}/${at.month}/${at.day}';
}
