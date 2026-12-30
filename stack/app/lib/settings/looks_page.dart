import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';

import '../common/brief_notice.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../pet/looks.dart';
import '../pet/pet_pack.dart';
import '../pet/pet_sprite.dart';
import '../pet/pet_state.dart';
import '../theme/theme.dart';
import 'update_sheet.dart';

/// 創意工坊：替聊天頁和浮著的TA挑一個外觀。清單、圖、檔案都是他的電腦去拿來的，手機不連外面。
class LooksPage extends StatefulWidget {
  const LooksPage({super.key, required this.model});

  final LinkModel model;

  @override
  State<LooksPage> createState() => _LooksPageState();
}

class _LooksPageState extends State<LooksPage> {
  final _scroll = ScrollController();
  List<PetLook> _mine = const [];
  List<ShopLook> _shop = const [];
  int? _next = 0;
  int _total = 0;
  bool _busy = false;
  String? _why;
  String _words = '';
  Timer? _typing;

  LinkBackend get _link => widget.model.backend;

  @override
  void initState() {
    super.initState();
    _scroll.addListener(() {
      if (_scroll.position.extentAfter < 600) unawaited(_more());
    });
    unawaited(_owned());
    unawaited(_more());
  }

  @override
  void dispose() {
    _typing?.cancel();
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _owned() async {
    final mine = await _link.looks();
    if (mounted) setState(() => _mine = mine);
  }

  Future<void> _more() async {
    final after = _next;
    if (_busy || after == null) return;
    setState(() => _busy = true);
    final words = _words;
    final page = await shopLooks(_link, words: words, after: after);
    if (!mounted) return;
    if (words != _words) {
      setState(() => _busy = false);
      return _more();
    }
    setState(() {
      _busy = false;
      _why = page.say;
      if (page.say == null) {
        _shop = [..._shop, ...page.looks];
        _total = page.total;
        _next = page.next;
      }
    });
  }

  void _find(String words) {
    _typing?.cancel();
    _typing = Timer(const Duration(milliseconds: 400), () {
      setState(() {
        _words = words.trim();
        _shop = const [];
        _next = 0;
        _why = null;
      });
      unawaited(_more());
    });
  }

  Future<void> _wear(String id, String name) async {
    await _link.wearLook(id);
    if (!mounted) return;
    HisActs.of(_link).did('look', name: name, latest: true);
    showBriefNotice(context, '換成「$name」了');
  }

  Future<void> _open(ShopLook look) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(builder: (_) => LookPage(model: widget.model, look: look)),
    );
    await _owned();
  }

  Future<void> _drop(PetLook look) async {
    final sure = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text('從手機拿掉「${look.name}」？'),
        content: const Text('之後想要，再從工坊拿一次就好。'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('留著')),
          TextButton(onPressed: () => Navigator.pop(context, true), child: const Text('拿掉')),
        ],
      ),
    );
    if (sure != true) return;
    await _link.dropLook(look.id);
    await _owned();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('TA的外觀')),
    body: ListenableBuilder(
      listenable: widget.model,
      builder: (context, _) {
        final worn = widget.model.info.look.id;
        final text = Theme.of(context).textTheme;
        return CustomScrollView(
          controller: _scroll,
          slivers: [
            SliverToBoxAdapter(
              child: Padding(
                padding: const EdgeInsets.fromLTRB(16, 4, 16, 12),
                child: Text('換的是聊天頁和浮著的那隻小的，房間裡的TA不變。', style: text.bodyMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant)),
              ),
            ),
            SliverList.list(
              children: [
                _Mine(name: '原本的樣子', by: '一開始就在的那隻', on: worn.isEmpty, onTap: () => unawaited(_wear('', '原本的樣子'))),
                for (final look in _mine)
                  _Mine(
                    key: ValueKey(look.id),
                    name: look.name,
                    by: look.author,
                    on: worn == look.id,
                    onTap: () => unawaited(_wear(look.id, look.name)),
                    onDrop: () => unawaited(_drop(look)),
                  ),
              ],
            ),
            SliverToBoxAdapter(
              child: Padding(
                padding: const EdgeInsets.fromLTRB(16, 20, 16, 8),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      _total == 0 ? '工坊' : '工坊（$_total 個）',
                      style: text.labelLarge?.copyWith(color: Theme.of(context).colorScheme.primary),
                    ),
                    const SizedBox(height: 8),
                    TextField(
                      decoration: const InputDecoration(hintText: '找名稱或作者', prefixIcon: Icon(AppIcons.search)),
                      onChanged: _find,
                    ),
                  ],
                ),
              ),
            ),
            SliverPadding(
              padding: const EdgeInsets.symmetric(horizontal: 16),
              sliver: SliverGrid.builder(
                gridDelegate: SliverGridDelegateWithMaxCrossAxisExtent(
                  maxCrossAxisExtent: 180,
                  mainAxisSpacing: 12,
                  crossAxisSpacing: 12,
                  mainAxisExtent: 132 + MediaQuery.textScalerOf(context).scale(44),
                ),
                itemCount: _shop.length,
                itemBuilder: (context, index) =>
                    _Tile(link: _link, look: _shop[index], on: worn == _shop[index].id, onTap: () => unawaited(_open(_shop[index]))),
              ),
            ),
            SliverToBoxAdapter(
              child: Padding(
                padding: const EdgeInsets.all(24),
                child: Center(
                  child: switch (_why) {
                    final why? => Column(
                      children: [
                        Text(why, textAlign: TextAlign.center),
                        TextButton(onPressed: () => unawaited(_more()), child: const Text('再試一次')),
                      ],
                    ),
                    null when _busy => const CircularProgressIndicator(),
                    null when _shop.isEmpty => const Text('找不到，換個字試試。'),
                    null => null,
                  },
                ),
              ),
            ),
          ],
        );
      },
    ),
  );
}

/// 已經在手機上的一個。點一下就換。
class _Mine extends StatelessWidget {
  const _Mine({super.key, required this.name, required this.by, required this.on, required this.onTap, this.onDrop});

  final String name;
  final String by;
  final bool on;
  final VoidCallback onTap;
  final VoidCallback? onDrop;

  @override
  Widget build(BuildContext context) => Material(
    // 自己一層：不然捲上去時，選到的那一列的底色會畫到標題列後面。
    type: MaterialType.transparency,
    child: ListTile(
      selected: on,
      title: Text(name, maxLines: 1, overflow: TextOverflow.ellipsis),
      subtitle: by.isEmpty ? null : Text(by, maxLines: 1, overflow: TextOverflow.ellipsis),
      leading: on ? const Icon(AppIcons.selected) : const SizedBox(width: 24),
      trailing: onDrop == null ? null : IconButton(tooltip: '拿掉', icon: const Icon(AppIcons.close), onPressed: onDrop),
      onTap: on ? null : onTap,
    ),
  );
}

class _Tile extends StatelessWidget {
  const _Tile({required this.link, required this.look, required this.on, required this.onTap});

  final LinkBackend link;
  final ShopLook look;
  final bool on;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final text = Theme.of(context).textTheme;
    return Material(
      color: scheme.surfaceContainerHigh,
      borderRadius: BorderRadius.circular(16),
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Expanded(child: Center(child: LookCover(link: link, look: look))),
              const SizedBox(height: 8),
              Text(look.name, maxLines: 1, overflow: TextOverflow.ellipsis, style: text.titleSmall),
              Text(
                on ? '現在是這個' : look.author,
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: text.bodySmall?.copyWith(color: on ? scheme.primary : Theme.of(context).colorScheme.onSurfaceVariant),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// 預覽圖。跟電腦拿；拿不到就留一個空的圖示。
class LookCover extends StatefulWidget {
  const LookCover({super.key, required this.link, required this.look});

  final LinkBackend link;
  final ShopLook look;

  @override
  State<LookCover> createState() => _LookCoverState();
}

class _LookCoverState extends State<LookCover> {
  String? _path;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void didUpdateWidget(LookCover old) {
    super.didUpdateWidget(old);
    if (old.look.sha == widget.look.sha) return;
    _path = null;
    unawaited(_load());
  }

  Future<void> _load() async {
    final cover = widget.look.cover;
    if (cover == null) return;
    final got = await widget.link.file(cover);
    if (mounted && widget.look.cover?.sha256 == cover.sha256) setState(() => _path = got.path);
  }

  @override
  Widget build(BuildContext context) => switch (_path) {
    final path? => Image.file(
      File(path),
      fit: BoxFit.contain,
      cacheHeight: 512,
      semanticLabel: widget.look.name,
      errorBuilder: (_, _, _) => const Icon(AppIcons.gallery, size: 40),
    ),
    null => Icon(AppIcons.gallery, size: 40, color: DshColors.of(context).textTertiary),
  };
}

/// 一個外觀：大圖、誰做的、授權；換上之後就在這裡動給他看。
class LookPage extends StatefulWidget {
  const LookPage({super.key, required this.model, required this.look});

  final LinkModel model;
  final ShopLook look;

  @override
  State<LookPage> createState() => _LookPageState();
}

class _LookPageState extends State<LookPage> {
  bool _busy = false;
  String? _why;

  Future<void> _wear() async {
    setState(() {
      _busy = true;
      _why = null;
    });
    final link = widget.model.backend;
    final why = await wearFromShop(link, widget.look);
    if (why == null) HisActs.of(link).did('look', name: widget.look.name, latest: true);
    if (!mounted) return;
    setState(() {
      _busy = false;
      _why = why;
    });
    if (why == null) showBriefNotice(context, '換好了');
  }

  @override
  Widget build(BuildContext context) {
    final look = widget.look;
    final text = Theme.of(context).textTheme;
    final soft = text.bodyMedium?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant);
    return Scaffold(
      appBar: AppBar(title: Text(look.name)),
      body: ListenableBuilder(
        listenable: widget.model,
        builder: (context, _) {
          final now = widget.model.info.look;
          final on = now.id == look.id;
          return ListView(
            padding: const EdgeInsets.fromLTRB(20, 12, 20, 32),
            children: [
              Container(
                height: 240,
                alignment: Alignment.center,
                padding: const EdgeInsets.all(20),
                decoration: BoxDecoration(
                  color: Theme.of(context).colorScheme.surfaceContainerHigh,
                  borderRadius: BorderRadius.circular(24),
                ),
                child: on ? _Moving(key: ValueKey(now.dir), look: now) : LookCover(link: widget.model.backend, look: look),
              ),
              const SizedBox(height: 20),
              Text(look.name, style: text.headlineSmall),
              if (look.author.isNotEmpty) Text(look.author, style: soft),
              if (look.about.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 12), child: Text(look.about, style: text.bodyLarge)),
              const SizedBox(height: 16),
              Text(
                [
                  '授權：${look.licenseWords}',
                  if (look.source.isNotEmpty) '出處：${look.source}',
                  '大小：${look.size < 100000 ? '${(look.size / 1000).ceil()} KB' : formatSize(look.size)}${look.at.isEmpty ? '' : '，${look.at} 更新'}',
                ].join('\n'),
                style: soft,
              ),
              const SizedBox(height: 24),
              if (on)
                OutlinedButton(
                  onPressed: () => unawaited(widget.model.backend.wearLook('')),
                  child: const Text('換回原本的樣子'),
                )
              else
                FilledButton(
                  onPressed: _busy ? null : () => unawaited(_wear()),
                  child: Text(_busy ? '電腦正在拿…' : '換成這個'),
                ),
              if (_why case final why?)
                Padding(
                  padding: const EdgeInsets.only(top: 12),
                  child: Text(why, style: text.bodyMedium?.copyWith(color: DshColors.of(context).danger)),
                ),
            ],
          );
        },
      ),
    );
  }
}

/// 換上的那隻，在大圖的位置動。
class _Moving extends StatefulWidget {
  const _Moving({super.key, required this.look});

  final ({String id, String dir}) look;

  @override
  State<_Moving> createState() => _MovingState();
}

class _MovingState extends State<_Moving> {
  PetPack? _pack;

  @override
  void initState() {
    super.initState();
    unawaited(
      loadPet(widget.look).then((pack) {
        if (mounted) setState(() => _pack = pack);
      }, onError: (_) {}),
    );
  }

  @override
  Widget build(BuildContext context) {
    final pack = _pack;
    if (pack == null) return const SizedBox.shrink();
    final anim = pack.animFor(PetStateName.idle);
    final scale = 180 / pack.canvas.height;
    return SizedBox(
      width: pack.canvas.width * scale,
      height: pack.canvas.height * scale,
      child: FittedBox(
        child: SizedBox(
          width: pack.canvas.width * scale,
          height: pack.canvas.height * scale,
          child: PetSprite(pack: pack, anim: anim, scale: scale),
        ),
      ),
    );
  }
}
