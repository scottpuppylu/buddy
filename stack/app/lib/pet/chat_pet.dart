import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../link/link.dart';
import '../room/touch.dart';
import '../theme/theme.dart';
import 'looks.dart';
import 'pet_pack.dart';
import 'pet_sprite.dart';
import 'pet_state.dart';

/// 沒有舞台的聊天頁，TA縮成一隻小鯨魚站在輸入框上緣。
///
/// 只跟著TA現在的樣子動（睡了、在想、剛傳來訊息），不叫模型，也不自己編話：
/// 摸TA照樣告訴電腦，電腦有回一句才放在旁邊。沒有圖就什麼都不畫。
class ChatPet extends StatefulWidget {
  const ChatPet({super.key, required this.model, required this.log, required this.keyboard});

  final LinkModel model;

  /// 對話列表；參數是最下面要讓出多高。
  final Widget Function(double bottom) log;
  final bool keyboard;

  /// 身體多高（dp）。畫出來會對齊到整數個像素。
  static const height = 42.0;
  static const _side = 18.0;

  @override
  State<ChatPet> createState() => _ChatPetState();
}

class _ChatPetState extends State<ChatPet> {
  static PetPack? _pack;

  /// [_pack] 是哪個外觀的；換了就重新拿。
  static ({String id, String dir})? _packOf;
  static const _saying = Duration(seconds: 5);

  final _random = math.Random();
  late final _touch = RoomTouch(link: widget.model.backend, onSay: _say);

  /// 只播一次的動作，播完回到現在的樣子。
  PetAnimation? _once;
  Timer? _onceOver;
  Timer? _idle;
  Timer? _quiet;
  String? _said;
  String? _last;

  /// 往上翻舊的時候讓開，不擋字。
  bool _away = false;

  LinkInfo get _info => widget.model.info;

  @override
  void initState() {
    super.initState();
    _last = _hers;
    widget.model.addListener(_look);
    if (_packOf != _info.look) unawaited(_load());
    _rest();
  }

  Future<void> _load() async {
    final look = _packOf = _info.look;
    final pack = await loadPet(look).then<PetPack?>((pack) => pack, onError: (_) => null);
    if (_packOf != look) return; // 拿圖的時候又換了
    _pack = pack;
    if (mounted) setState(() => _once = null);
  }

  @override
  void dispose() {
    widget.model.removeListener(_look);
    _touch.close();
    _onceOver?.cancel();
    _idle?.cancel();
    _quiet?.cancel();
    super.dispose();
  }

  String? get _hers => widget.model.messages.where((message) => !message.mine).lastOrNull?.key;

  PetStateName get _state => _info.pc.her.state == 'asleep'
      ? PetStateName.sleeping
      : _info.typing && _info.status == LinkStatus.connected
      ? PetStateName.thinking
      : PetStateName.idle;

  /// TA剛傳來一則：高興一下。第一次載入的舊訊息不算。
  void _look() {
    if (_packOf != _info.look) unawaited(_load());
    final hers = _hers;
    final fresh = _last != null && hers != _last && hers != null;
    _last = hers;
    if (fresh && _state != PetStateName.sleeping) _play((pack) => _either(pack, PetStateName.attention));
  }

  PetAnimation _either(PetPack pack, PetStateName state) {
    final bonus = pack.bonusOf(state);
    return bonus != null && _random.nextDouble() < bonus.chance
        ? pack.animations[bonus.anims[_random.nextInt(bonus.anims.length)]]!
        : pack.animFor(state);
  }

  void _play(PetAnimation? Function(PetPack pack) pick, {int? ms}) {
    final pack = _pack;
    final anim = pack == null ? null : pick(pack);
    if (anim == null) return;
    _onceOver?.cancel();
    setState(() => _once = anim);
    _onceOver = Timer(Duration(milliseconds: ms ?? pack!.playOf(anim)), () => setState(() => _once = null));
  }

  /// 沒事的時候偶爾看看旁邊、噴一下水。
  void _rest() {
    _idle = Timer(const PetEvery().draw(_random.nextDouble()), () {
      final idles = _pack?.idles ?? const [];
      if (_once == null && _state == PetStateName.idle && idles.isNotEmpty) {
        final one = idles[_random.nextInt(idles.length)];
        _play((pack) => pack.animations[one.anim], ms: one.ms == 0 ? null : one.ms);
      }
      _rest();
    });
  }

  void _tap(TapUpDetails at, double width) {
    if (_info.can('touch')) _touch.add((part: 'body', kind: 'tap'));
    if (_state == PetStateName.sleeping) return;
    _play((pack) => pack.reactionOutOf(at.localPosition.dx < width / 2 ? 'tapLeft' : 'tapRight', _random));
  }

  void _say(String words) {
    _quiet?.cancel();
    setState(() => _said = words);
    _quiet = Timer(_saying, () => setState(() => _said = null));
  }

  bool _scrolled(ScrollNotification note) {
    if (note.depth == 0 && note.metrics.axis == Axis.vertical) {
      final away = note.metrics.extentAfter > 40;
      if (away != _away) WidgetsBinding.instance.addPostFrameCallback((_) => mounted ? setState(() => _away = away) : null);
    }
    return false;
  }

  @override
  Widget build(BuildContext context) {
    final pack = _pack;
    if (pack == null) return widget.log(0);
    final scale = petScale(pack, ChatPet.height, MediaQuery.devicePixelRatioOf(context));
    final body = pack.contentBox;
    final shown = !_away && !widget.keyboard;
    final wide = MediaQuery.sizeOf(context).width;
    final side = math.max(0.0, (wide - AppSpace.readingWidth) / 2) + ChatPet._side;
    return Stack(
      children: [
        Positioned.fill(
          child: NotificationListener<ScrollNotification>(
            onNotification: _scrolled,
            child: widget.log(widget.keyboard ? 0 : pack.baseline * scale - body.top * scale + 4),
          ),
        ),
        Positioned(
          right: side,
          bottom: 0,
          child: IgnorePointer(
            ignoring: !shown,
            child: AnimatedOpacity(
              opacity: shown ? 1 : 0,
              duration: AppMotion.of(context, const Duration(milliseconds: 180)),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (_said case final said?) _Said(said),
                  ListenableBuilder(
                    listenable: widget.model,
                    builder: (_, _) => Semantics(
                      button: true,
                      label: '摸摸TA',
                      child: GestureDetector(
                        behavior: HitTestBehavior.opaque,
                        onTapUp: (at) => _tap(at, body.width * scale),
                        // 腳踩在輸入框上緣，圖四周的空白不佔位子。
                        child: SizedBox(
                          width: body.width * scale,
                          height: (pack.baseline - body.top) * scale,
                          child: OverflowBox(
                            maxWidth: double.infinity,
                            maxHeight: double.infinity,
                            alignment: Alignment.topLeft,
                            child: Transform.translate(
                              offset: -body.topLeft * scale,
                              child: PetSprite(
                                pack: pack,
                                anim: _once ?? pack.animFor(_state),
                                scale: scale,
                                paused: !shown,
                              ),
                            ),
                          ),
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ],
    );
  }
}

/// 摸TA時TA回的那一句。
class _Said extends StatelessWidget {
  const _Said(this.words);

  final String words;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Semantics(
      liveRegion: true,
      child: Container(
        constraints: BoxConstraints(maxWidth: MediaQuery.sizeOf(context).width * 0.6),
        margin: const EdgeInsets.only(right: 8),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
        decoration: ShapeDecoration(
          color: scheme.surfaceContainerHigh,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(16),
            side: BorderSide(color: scheme.outlineVariant),
          ),
        ),
        child: Text(words, maxLines: 2, overflow: TextOverflow.ellipsis, style: Theme.of(context).textTheme.bodyMedium),
      ),
    );
  }
}
