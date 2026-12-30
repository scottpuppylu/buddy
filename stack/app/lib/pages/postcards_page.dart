import 'dart:async';

import 'package:flutter/material.dart';

import '../character/character.dart';
import '../chat/files.dart';
import '../common/ask_again.dart';
import '../common/brief_notice.dart';
import '../common/pressable.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../room/segmented_pill.dart';
import '../theme/theme.dart';
import 'open_page.dart';
import 'postcard_paper.dart';

String _date(DateTime at) =>
    '${at.year}.${at.month.toString().padLeft(2, '0')}.${at.day.toString().padLeft(2, '0')}';

/// 手帳：TA寄來的明信片，新的在前。看過、收藏都告訴電腦。
class PostcardsPage extends StatefulWidget {
  const PostcardsPage({super.key, required this.backend});

  final LinkBackend backend;

  @override
  State<PostcardsPage> createState() => _PostcardsPageState();
}

class _PostcardsPageState extends State<PostcardsPage> {
  late final _files = FileStore(widget.backend.file);
  final _cards = <Postcard>[];
  bool _kept = false;
  String _next = '';
  bool _more = true;
  bool _loading = false;
  int _unread = 0;
  String? _say;

  /// 換了「全部／收藏」之後，前一種的回覆就不要了。
  int _turn = 0;

  @override
  void dispose() {
    _files.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    if (_loading || !_more) return;
    _loading = true;
    final turn = _turn;
    if (_say != null) setState(() => _say = null);
    final reply = await widget.backend.call('postcards', {'before': _next, 'limit': 20, 'kept': _kept});
    if (!mounted || turn != _turn) return;
    _loading = false;
    setState(() {
      if (reply['ok'] != true) {
        _say = sayOf(reply);
        return;
      }
      final had = {for (final card in _cards) card.id};
      _cards.addAll([
        for (final item in reply['items'] as List? ?? const [])
          if (Postcard.of(item) case final card? when !had.contains(card.id)) card,
      ]);
      _unread = (reply['unread'] as num? ?? 0).toInt();
      _next = '${reply['next'] ?? ''}';
      _more = reply['more'] == true && _next.isNotEmpty;
    });
  }

  void _restart({bool? kept}) => setState(() {
    _turn++;
    _kept = kept ?? _kept;
    _cards.clear();
    _next = '';
    _more = true;
    _loading = false;
    _say = null;
  });

  Future<void> _open(Postcard card) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => PostcardPage(backend: widget.backend, files: _files, card: card, onChanged: _changed),
      ),
    );
    // 在裡面拿掉收藏的，回來時就不在「收藏」這一格了。
    if (mounted && _kept) setState(() => _cards.removeWhere((card) => !card.kept));
  }

  void _changed(Postcard card) {
    final at = _cards.indexWhere((one) => one.id == card.id);
    if (!mounted || at < 0) return;
    setState(() {
      if (card.read && !_cards[at].read && _unread > 0) _unread--;
      _cards[at] = card;
    });
  }

  @override
  Widget build(BuildContext context) {
    final quiet = DshColors.of(context).textTertiary;
    return Scaffold(
      appBar: AppBar(
        title: const Text('手帳'),
        actions: [
          if (_unread > 0)
            Padding(
              padding: const EdgeInsets.only(right: 20),
              child: Text('$_unread 張沒看過', style: Theme.of(context).textTheme.labelLarge?.copyWith(color: quiet)),
            ),
        ],
      ),
      body: SafeArea(
        top: false,
        child: Column(
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 4, 20, 8),
              child: SegmentedPill<bool>(
                segments: const [PillSegment(false, '全部'), PillSegment(true, '收藏')],
                selected: _kept,
                onChanged: (kept) => _restart(kept: kept),
              ),
            ),
            Expanded(
              child: _cards.isEmpty && !_more
                  ? Center(
                      child: SingleChildScrollView(
                        padding: const EdgeInsets.all(32),
                        child: Text(
                          _kept ? '還沒有收藏的。\n點開一張，按星星就收在這裡。' : '還沒有明信片。\nTA看到什麼想寄給你的時候，會放在這裡。',
                          textAlign: TextAlign.center,
                          style: TextStyle(color: quiet, height: 1.6),
                        ),
                      ),
                    )
                  : _grid(context),
            ),
          ],
        ),
      ),
    );
  }

  Widget _grid(BuildContext context) => LayoutBuilder(
    builder: (context, box) {
      final scale = MediaQuery.textScalerOf(context).scale(14) / 14;
      final columns = (box.maxWidth / (165 * scale)).floor().clamp(1, 4);
      return CustomScrollView(
        slivers: [
          SliverPadding(
            padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
            sliver: SliverGrid(
              gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
                crossAxisCount: columns,
                mainAxisSpacing: 14,
                crossAxisSpacing: 14,
                mainAxisExtent: 118 + 96 * scale,
              ),
              delegate: SliverChildBuilderDelegate(
                (context, i) => PostcardTile(card: _cards[i], files: _files, onTap: () => unawaited(_open(_cards[i]))),
                childCount: _cards.length,
              ),
            ),
          ),
          if (_more)
            SliverToBoxAdapter(
              child: Builder(
                builder: (context) {
                  if (_say == null) scheduleMicrotask(_load);
                  return AskAgain(say: _say, onAgain: () => unawaited(_load()));
                },
              ),
            ),
        ],
      );
    },
  );
}

/// 手帳裡的一張小卡：有圖就放圖，沒圖字就多放幾行。
class PostcardTile extends StatelessWidget {
  const PostcardTile({super.key, required this.card, required this.files, required this.onTap});

  final Postcard card;
  final FileStore files;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final image = card.image;
    return Pressable(
      onTap: onTap,
      semanticLabel: [
        '明信片',
        if (!card.read) '還沒看過',
        if (card.kept) '收藏的',
        if (card.at case final at?) '${at.month} 月 ${at.day} 日',
        card.text,
      ].join('，'),
      child: PostcardPaper(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            if (image != null)
              Expanded(
                child: LayoutBuilder(
                  builder: (context, box) => PictureBox(file: image, store: files, width: box.maxWidth),
                ),
              ),
            _Rest(
              grow: image == null,
              child: Padding(
                padding: const EdgeInsets.fromLTRB(12, 10, 12, 0),
                child: Text(
                  card.text,
                  maxLines: image == null ? 7 : 2,
                  overflow: TextOverflow.ellipsis,
                  style: theme.textTheme.bodySmall?.copyWith(color: scheme.onSurface, height: 1.5),
                ),
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(12, 6, 10, 10),
              child: Row(
                children: [
                  if (!card.read) ...[
                    DecoratedBox(
                      decoration: BoxDecoration(color: scheme.primary, shape: BoxShape.circle),
                      child: const SizedBox.square(dimension: 7),
                    ),
                    const SizedBox(width: 6),
                  ],
                  Expanded(
                    child: Text(
                      card.at == null ? '' : _date(card.at!),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: AppType.mono(size: 10.5, height: 1.3, color: DshColors.of(context).textTertiary),
                    ),
                  ),
                  if (card.kept) Icon(AppIcons.favoriteActive, size: 14, color: scheme.primary),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _Rest extends StatelessWidget {
  const _Rest({required this.grow, required this.child});

  final bool grow;
  final Widget child;

  @override
  Widget build(BuildContext context) => grow ? Expanded(child: child) : child;
}

/// 一整張明信片：郵票、郵戳、圖、TA寫的字、從哪裡看到的。打開就算看過。
class PostcardPage extends StatefulWidget {
  const PostcardPage({super.key, required this.backend, required this.files, required this.card, this.onChanged});

  final LinkBackend backend;
  final FileStore files;
  final Postcard card;
  final void Function(Postcard card)? onChanged;

  @override
  State<PostcardPage> createState() => _PostcardPageState();
}

class _PostcardPageState extends State<PostcardPage> {
  late var _card = widget.card;
  bool _busy = false;
  String? _id;

  @override
  void initState() {
    super.initState();
    unawaited(_start());
  }

  /// 從聊天點進來的只知道編號：收藏了沒要問電腦。
  Future<void> _start() async {
    if (!_card.sure) {
      final reply = await widget.backend.call('postcards', {'before': '', 'limit': 50, 'kept': false});
      final found = [
        for (final item in reply['items'] as List? ?? const [])
          if (Postcard.of(item) case final card? when card.id == _card.id) card,
      ].firstOrNull;
      if (!mounted) return;
      if (found != null) setState(() => _card = found);
    }
    if (_card.read) return;
    final reply = await widget.backend.call('postcard_act', {'id': newId(), 'op': 'read', 'card': _card.id});
    if (reply['ok'] == true) _set(_card.copyWith(read: true));
  }

  void _set(Postcard card) {
    _card = card;
    widget.onChanged?.call(card);
    if (mounted) setState(() {});
  }

  Future<void> _keep() async {
    if (_busy) return;
    setState(() => _busy = true);
    final kept = !_card.kept;
    final reply = await widget.backend.call('postcard_act', {
      'id': _id ??= newId(),
      'op': kept ? 'keep' : 'unkeep',
      'card': _card.id,
    });
    if (!const {'network', 'busy'}.contains(reply['why'])) _id = null;
    if (!mounted) return;
    _busy = false;
    if (reply['ok'] == true) {
      _set(_card.copyWith(kept: kept, read: true));
    } else {
      setState(() {});
    }
    final say = sayOf(reply);
    showBriefNotice(context, say.isNotEmpty ? say : reply['ok'] == true ? '好了。' : '沒送到，再按一次看看。');
  }

  @override
  Widget build(BuildContext context) {
    final desk = FileDesk(
      store: widget.files,
      backend: widget.backend,
      images: () => [?_card.image],
      push: (page) => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => page)),
      told: (what, file) => HisActs.of(widget.backend).did(what),
    );
    return Scaffold(
      appBar: AppBar(
        title: const Text('明信片'),
        actions: [
          IconButton(
            tooltip: _card.kept ? '從收藏拿掉' : '收藏',
            isSelected: _card.kept,
            icon: Icon(
              _card.kept ? AppIcons.favoriteActive : AppIcons.favorite,
              color: _card.kept ? Theme.of(context).colorScheme.primary : null,
            ),
            onPressed: _busy ? null : () => unawaited(_keep()),
          ),
          const SizedBox(width: 8),
        ],
      ),
      body: SafeArea(
        top: false,
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(20, 8, 20, 32),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 520),
              child: PostcardFace(card: _card, desk: desk, character: CharacterScope.of(context)),
            ),
          ),
        ),
      ),
    );
  }
}

/// The written side of a postcard.
class PostcardFace extends StatelessWidget {
  const PostcardFace({super.key, required this.card, required this.desk, required this.character});

  final Postcard card;
  final FileDesk desk;
  final Character character;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final ink = cardInk(context);
    final at = card.at;
    final image = card.image;
    return PostcardPaper(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (image != null)
            Semantics(
              button: true,
              label: '圖片，點了看整張',
              child: GestureDetector(
                onTap: () => unawaited(desk.openImage(image)),
                child: AspectRatio(
                  aspectRatio: switch ((image.width, image.height)) {
                    (final w?, final h?) when w > 0 && h > 0 => (w / h).clamp(0.75, 1.8),
                    _ => 4 / 3,
                  },
                  child: LayoutBuilder(
                    builder: (context, box) => PictureBox(file: image, store: desk.store, width: box.maxWidth),
                  ),
                ),
              ),
            ),
          Padding(
            padding: const EdgeInsets.fromLTRB(22, 20, 18, 20),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Expanded(
                      child: Padding(
                        padding: const EdgeInsets.only(top: 6, right: 8),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          spacing: 10,
                          children: [
                            if (at != null)
                              Text(
                                _date(at),
                                style: AppType.mono(size: 11, color: DshColors.of(context).textTertiary, height: 1.2),
                              ),
                            Text(
                              '${character.name}寄來的',
                              style: theme.textTheme.titleMedium?.copyWith(fontWeight: FontWeight.w600, height: 1.35),
                            ),
                          ],
                        ),
                      ),
                    ),
                    // The postmark only crosses the stamp's lower corner; both stay inside this block.
                    ExcludeSemantics(
                      child: SizedBox(
                        width: 124,
                        height: 104,
                        child: Stack(
                          children: [
                            Positioned(
                              right: 2,
                              top: 0,
                              child: PostageStamp(
                                ink: ink,
                                paper: cardPaper(context),
                                tilt: 0.06,
                                child: CharacterAvatar(character, size: 46),
                              ),
                            ),
                            if (at != null)
                              Positioned(
                                left: 0,
                                top: 50,
                                child: Postmark(
                                  ink: ink.withValues(alpha: ink.a * 0.85),
                                  center: '${at.month}.${at.day}',
                                  label: character.name,
                                  size: 54,
                                ),
                              ),
                          ],
                        ),
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 20),
                SelectableText(
                  card.text,
                  style: AppType.chatBody(context, height: 1.7).copyWith(letterSpacing: 0.1),
                ),
                if (card.about.isNotEmpty) ...[
                  const SizedBox(height: 22),
                  const DashedRule(),
                  const SizedBox(height: 12),
                  Text(
                    card.about,
                    style: theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                  ),
                ],
              ],
            ),
          ),
        ],
      ),
    );
  }
}
