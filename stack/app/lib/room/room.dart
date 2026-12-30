// How her stage, the water, her words and the log stand together follows DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/companion/companion_page.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: written anew for this App's own chat and computer: no bond, no lines of its own, no packs, workshop, hive or voice.
import 'dart:async';
import 'dart:math';

import 'package:flutter/material.dart';

import '../character/character.dart';
import '../chat/voice_player.dart';
import '../common/feel.dart';
import '../common/pressable.dart';
import '../common/seen.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'appearance.dart';
import 'appearance_sheet.dart';
import 'backdrop.dart';
import 'chrome.dart';
import 'island.dart';
import 'log.dart';
import 'log_water.dart';
import 'moves.dart';
import 'room_prefs.dart';
import 'shore.dart';
import 'speech.dart';
import 'stage.dart';
import 'stay.dart';
import 'tide.dart';
import 'touch.dart';
import 'voice_mouth.dart';

/// 點心球、泡泡球、軟墊各玩多久。
const _activityTime = {'snack': Duration(seconds: 45), 'play': Duration(seconds: 90), 'rest': Duration(minutes: 15)};

/// 首頁：TA站在房間裡，聊天在TA腳下的水裡。
class RoomBody extends StatefulWidget {
  const RoomBody({
    super.key,
    required this.room,
    required this.model,
    required this.character,
    required this.name,
    required this.field,
    required this.log,
    required this.banners,
    required this.composer,
    required this.fold,
    this.voice,
    this.now = DateTime.now,
  });

  final RoomPrefs room;
  final LinkModel model;
  final Character character;
  final String name;

  /// 輸入框。點進去時TA會看過來聽。
  final FocusNode field;

  /// 聊天列表，[bottom] 是被輸入框蓋住的高度。
  final Widget Function(double bottom) log;
  final List<Widget> banners;
  final Widget composer;

  /// TA收進頂列多少，頂列的頭像讓位。
  final ValueNotifier<double> fold;

  /// 放TA語音的那一個。放的時候TA對著嘴說。
  final VoicePlayer? voice;
  final DateTime Function() now;

  @override
  State<RoomBody> createState() => RoomBodyState();
}

class RoomBodyState extends State<RoomBody> {
  final _stage = CompanionStageController();
  final _carried = ValueNotifier(Matrix4.identity());
  late final _speech = RoomSpeech(onSaid: _said, onAct: _act, now: widget.now);
  late final _touch = RoomTouch(link: _link, onSay: _speech.aside, now: widget.now);
  late final _mouth = switch (widget.voice) {
    final player? => VoiceMouth(player: player, stage: _stage, levels: _link.levels),
    null => null,
  };
  late final _stay = RoomStay(link: _link, now: widget.now);
  late final AppLifecycleListener _lifecycle;
  late final StreamSubscription<void> _calls;
  late final StreamSubscription<void> _dragged;
  late CompanionAppearance _look;

  /// 一開始看得到TA：上次是整頁的對話，這次從一半開始。
  late RoomTalk _talk = widget.room.talk == RoomTalk.away ? RoomTalk.away : RoomTalk.half;

  int _run = 0;
  bool _ready = false;
  String? _failed;
  CompanionModel? _model;
  bool _toldMoves = false;

  double _ashore = 0;

  /// TA照這個高度站：水漲了往上退，不踩進水裡；一句話裡水忽高忽低時照最高的站，說完才回去。
  double _still = 0;
  double _bottom = 0;
  double _keyboard = 0;
  double _safeBottom = 0;
  (Offset, double)? _portrait;

  String? _mood;
  String? _face;
  bool? _covered;
  String _stageMood = 'idle';
  String _activity = 'idle';
  Timer? _speaking;
  Timer? _back;
  LinkStatus? _status;

  List<String> _openers = const [];
  bool _askedOpeners = false;

  LinkBackend get _link => widget.model.backend;
  LinkInfo get _info => widget.model.info;
  double get _foot => max(_keyboard, _safeBottom);

  @override
  void initState() {
    super.initState();
    widget.model.addListener(_onModel);
    widget.field.addListener(_tellMood);
    _speech.addListener(_tellMood);
    _mouth?.addListener(_tellMood);
    _lifecycle = AppLifecycleListener(onStateChange: _onLifecycle);
    _dragged = widget.room.dragged.listen((_) => _play('drag'));
    _look = widget.room.appearance;   // 現在就記；等第一次換了才讀，那一次會被當成沒換
    widget.room.addListener(_onLook);
    if (widget.room.fromWidget) {
      widget.room.fromWidget = false;
      _acts.did('widget');
    }
    _calls = widget.room.calls.listen((_) {
      if (!mounted) return;
      _acts.did('widget');
      Navigator.of(context).popUntil((route) => route.isFirst);
      _go(RoomTalk.away);
    });
    _stay.enter();
    _onModel();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _keyboard = MediaQuery.viewInsetsOf(context).bottom;
    _safeBottom = MediaQuery.viewPaddingOf(context).bottom;
    final covered = ModalRoute.isCurrentOf(context) == false;
    if (covered != _covered) {
      _covered = covered;
      _stage.command('covered', {'on': covered});
    }
  }

  @override
  void dispose() {
    widget.model.removeListener(_onModel);
    widget.field.removeListener(_tellMood);
    _speech.dispose();
    _mouth?.dispose();
    _lifecycle.dispose();
    unawaited(_calls.cancel());
    unawaited(_dragged.cancel());
    widget.room.removeListener(_onLook);
    _touch.close();
    _stay.close();
    _speaking?.cancel();
    _back?.cancel();
    _carried.dispose();
    super.dispose();
  }

  void _onLifecycle(AppLifecycleState state) {
    switch (state) {
      case AppLifecycleState.resumed:
        _stay.enter();
      case AppLifecycleState.paused:
        unawaited(widget.room.device.screenOn().then((on) => _stay.leave(screenOff: !on)));
        unawaited(widget.room.device.redrawWidget());
      default:
        break;
    }
  }

  HisActs get _acts => HisActs.of(_link);

  /// 陪TA玩的一下（泡泡球、軟墊、拖TA、縮成玻璃球）。舊電腦會當成點了一下，就不送。
  void _play(String kind) {
    if (_info.can('touch') && _info.can('play')) _touch.add((part: 'body', kind: kind));
  }

  /// 換了房間的樣子。試了好幾種只說最後那個；只是把鯨嶼轉到另一面不算又換一次。
  void _onLook() {
    final (look, old) = (widget.room.appearance, _look);
    if (look == old) return;
    _look = look;
    if (look.copyWith(islandShots: old.islandShots) == old) return;
    _acts.did('room', name: look.label, latest: true);
  }

  // ── 電腦那邊的消息 ───────────────────────────────────────────

  void _onModel() {
    final info = _info;
    final connected = info.status == LinkStatus.connected;
    _speech.take(widget.model.messages, typing: info.typing && connected);
    _stay.wanted = info.can('stay');
    if (info.status != _status) {
      _status = info.status;
    }
    if (connected) {
      _tellMoves();
      unawaited(_askOpeners());
    }
    _tellFace();
    _tellMood();
  }

  Future<void> _askOpeners() async {
    if (widget.model.messages.isNotEmpty) {
      _askedOpeners = false;
      if (_openers.isNotEmpty && mounted) setState(() => _openers = const []);
      return;
    }
    if (_askedOpeners || !widget.model.ready || !_info.can('openers')) return;
    _askedOpeners = true;
    final reply = await _link.call('openers', const {});
    if (!mounted || widget.model.messages.isNotEmpty) return;
    setState(() {
      _openers = [
        if (reply['items'] case final List<Object?> items)
          for (final item in items)
            if (item is String && item.isNotEmpty) item,
      ].take(3).toList();
    });
  }

  void _tellMoves() {
    final model = _model;
    if (_toldMoves || model == null || !_info.can('moves')) return;
    _toldMoves = true;
    unawaited(
      _link.call('moves', roomMovesList(model)).then((reply) {
        if (reply['ok'] != true) _toldMoves = false;
      }),
    );
  }

  void _said(String words) {
    if (words.isEmpty) return;
    _stage.command('say', {'chars': words.length});
    _speaking?.cancel();
    _speaking = Timer(Duration(milliseconds: min(12000, words.length * 85) + 600), _tellMood);
  }

  /// 補收的舊訊息、舞台看不到的時候不做，也不留到之後。
  void _act(ChatMessage message) {
    final act = message.extra.act;
    if (!_ready || !_seen) return;
    if (widget.now().difference(message.extra.actAt ?? message.at).abs() > const Duration(minutes: 1)) return;
    if (_model case final model? when (roomMovesList(model)['list']! as List<Map<String, String>>).any((one) => one['id'] == act)) {
      roomPlay(_stage, act);
    }
  }

  /// 舞台現在看不看得到。
  bool get _seen => appSeen() && TickerMode.valuesOf(context).enabled;

  // ── 告訴舞台 ─────────────────────────────────────────────────

  bool get _asleep => _info.pc.her.state == 'asleep';

  /// 睡著被他弄醒了，醒一下子再睡回去。
  bool get _woken => _back?.isActive ?? false;

  void _wake() {
    _back?.cancel();
    _back = Timer(const Duration(seconds: 20), _tellMood);
  }

  String get _wantMood => _speech.thinking
      ? 'thinking'
      : (_speaking?.isActive ?? false) || (_mouth?.speaking ?? false)
      ? 'speaking'
      : widget.field.hasFocus
      ? 'listening'
      : _asleep && !_woken
      ? 'sleeping'
      : 'idle';

  void _tellMood() {
    final mood = _wantMood;
    if (mood != _mood) {
      _mood = mood;
      _stage.command('mood', {'mood': mood});
    }
    if (mounted) setState(() {});
  }

  void _tellFace() {
    final face = _asleep || _info.pc.her.face.isEmpty ? 'calm' : _info.pc.her.face;
    if (face == _face) return;
    _face = face;
    _stage.command('feel', {'name': face});
  }

  void _place() {
    _floor();
    // 頂列蓋在房間上面，它的高度已經算在 padding 裡。
    final under = MediaQuery.paddingOf(context).top;
    switch (_talk) {
      case RoomTalk.away:
        _stage.command('place', {'mode': 'room', 'under': under});
      case RoomTalk.half:
        _stage.command('place', {'mode': 'top', 'share': roomLogHalfTop + 0.04, 'under': under});
      case RoomTalk.full:
        if (_portrait case (final center, final radius)) {
          _stage.command('place', {'mode': 'portrait', 'cx': center.dx, 'cy': center.dy, 'r': radius});
        }
    }
  }

  // ── 舞台說的 ─────────────────────────────────────────────────

  void _onReady(CompanionModel model) {
    setState(() {
      _ready = true;
      _failed = null;
      _model = model;
    });
    // 重開過的舞台什麼都不記得，全部再說一次。
    _mood = _face = null;
    _tellFace();
    _tellMood();
    _mouth?.again();
    _place();
    _stage.command('covered', {'on': _covered ?? false});
    if (_info.status == LinkStatus.connected) _tellMoves();
  }

  void _onTouch(String zone, String kind) {
    kind == 'hug' ? Feel.press() : Feel.tap();
    if (_woken) _wake();
    final at = roomTouched(zone, kind);
    if (at != null && _info.can('touch')) _touch.add(at);
  }

  void _onStageMood(String mood) {
    setState(() => _stageMood = mood);
    // 電腦說TA在睡，舞台卻醒了：是他碰的。
    if (_asleep && _mood == 'sleeping' && mood != 'sleeping') {
      _mood = mood;
      _wake();
    }
  }

  void _onObject(String id) {
    Feel.tap();
    _stage.command('activity', {'name': id, 'remainingMs': _activityTime[id]!.inMilliseconds});
    if (id != 'snack') return _play(id);
    if (_info.can('feed')) _touch.add((part: 'face', kind: 'feed'), what: '點心');
  }

  CompanionActivity get _doing => switch (_wantMood) {
    'thinking' => CompanionActivity.thinking,
    'speaking' => CompanionActivity.speaking,
    'listening' => CompanionActivity.listening,
    _ when _asleep || _stageMood == 'sleeping' => CompanionActivity.sleeping,
    _ => switch (_activity) {
      'snack' => CompanionActivity.snacking,
      'play' => CompanionActivity.playing,
      'rest' => CompanionActivity.resting,
      _ when _info.pc.her.state == 'out' => CompanionActivity.away,
      _ => CompanionActivity.idle,
    },
  };

  // ── 對話開多少 ───────────────────────────────────────────────

  /// 要看某一則、要引用：對話沒開就先打開。
  void showLog({bool full = false}) {
    if (_talk == RoomTalk.away || (full && _talk == RoomTalk.half)) _go(full ? RoomTalk.full : RoomTalk.half);
  }

  /// 只看TA，對話收起來。
  void hideLog() => _go(RoomTalk.away);

  void _go(RoomTalk talk) {
    if (talk == _talk) return;
    setState(() => _talk = talk);
    widget.room.talk = talk;
    if (talk == RoomTalk.full) _play('orb');
    _place();
  }

  void _onPortrait(Offset center, double radius) {
    _portrait = (center, radius);
    if (_talk == RoomTalk.full) _place();
  }

  /// TA的點心和軟墊擺在水面上，水高了跟著往上。
  void _floor() {
    final under = companionShoreAir + _bottom + _safeBottom;
    _stage.command('floor', {'low': under + _ashore, 'stand': under + _still});
  }

  /// 水還沒漲時的高度。
  double _low() => companionShoreAir + _ashore + _bottom + _foot;

  void _retry() => setState(() {
    _failed = null;
    _ready = false;
    _run++;
  });

  Widget _stageView(CompanionAppearance appearance) {
    final events = CompanionStageEvents(
      onReady: _onReady,
      onFailed: (why) => setState(() {
        _failed = why;
        _ready = false;
      }),
      onTouch: _onTouch,
      onMood: _onStageMood,
      onObject: _onObject,
      onActivity: (name) => setState(() => _activity = name),
    );
    return ValueListenableBuilder(
      valueListenable: _carried,
      builder: (_, carried, child) => Transform(transform: carried, child: child),
      child: ExcludeSemantics(
        child:
            widget.room.stage?.call(_stage, events) ??
            CompanionStage(
              key: ValueKey(_run),
              room: widget.room,
              controller: _stage,
              events: events,
              customBackdrop: appearance.usesCustomStageBackdrop,
            ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final appearance = widget.room.appearance;
    final open = _talk != RoomTalk.away;
    return PopScope(
      canPop: !open,
      onPopInvokedWithResult: (popped, _) {
        if (!popped) _go(RoomTalk.away);
      },
      child: CompanionTide(
        open: open,
        full: _talk == RoomTalk.full,
        child: Builder(
          builder: (context) {
            final rise = CompanionTide.riseOf(context)!;
            return LayoutBuilder(
              builder: (context, constraints) => Stack(
                fit: StackFit.expand,
                children: [
                  // 海底是舞台自己畫的，畫好就不用再墊一層。
                  if (!_ready || appearance.usesCustomStageBackdrop) CompanionRoomBackdrop(appearance: appearance),
                  if (_failed == null || _failed == companionStageSlow) _stageView(appearance),
                  // 海底白天和自己的照片上面可能很亮（或很暗），墊一層讓名字和按鈕看得清楚。
                  if (appearance.backdrop case CompanionBackdropKind.water || CompanionBackdropKind.image)
                    Positioned(
                      left: 0,
                      right: 0,
                      top: 0,
                      height: MediaQuery.paddingOf(context).top + 48,
                      child: IgnorePointer(
                        child: DecoratedBox(
                          decoration: BoxDecoration(
                            gradient: LinearGradient(
                              begin: Alignment.topCenter,
                              end: Alignment.bottomCenter,
                              stops: const [0, 0.55, 1],
                              colors: [for (final alpha in const [0.72, 0.55, 0.0]) _veil(context, alpha)],
                            ),
                          ),
                        ),
                      ),
                    ),
                  AnimatedPositioned(
                    duration: AppMotion.of(context, CompanionStageEase.duration),
                    curve: const CompanionStageEase(),
                    left: 24,
                    right: 24,
                    top: MediaQuery.paddingOf(context).top,
                    bottom: open ? constraints.maxHeight * (1 - roomLogHalfTop) : _low(),
                    child: IgnorePointer(
                      ignoring: _failed == null,
                      child: AnimatedSwitcher(
                        duration: AppMotion.of(context, AppMotion.slow),
                        child: _ready
                            ? null
                            : _Standing(
                                character: widget.character,
                                line: switch (_failed) {
                                  null => null,
                                  final why => '$why，先用頭像陪你',
                                },
                                onRetry: _failed == null || _failed == companionStageMissing ? null : _retry,
                              ),
                      ),
                    ),
                  ),
                  Positioned.fill(
                    child: CompanionTideLog(
                      child: open
                          ? RoomLog(
                              full: _talk == RoomTalk.full,
                              face: _failed == null ? null : widget.character,
                              bottomInset: _foot + _bottom,
                              low: _low,
                              activity: _doing,
                              said: _speech.count,
                              onExpand: () => _go(RoomTalk.full),
                              onShrink: () => _go(RoomTalk.half),
                              onClose: () => _go(RoomTalk.away),
                              onPortrait: _onPortrait,
                              onCarry: (at) => _carried.value = at,
                              fold: widget.fold,
                              child: widget.log(_foot + _bottom + 8),
                            )
                          : null,
                    ),
                  ),
                  Positioned(
                    left: 0,
                    right: 0,
                    bottom: 0,
                    child: CompanionShore(
                      rise: rise,
                      said: _speech.count,
                      child: Padding(
                        padding: EdgeInsets.only(bottom: _foot),
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: [
                            CompanionAshore(
                              rise: rise,
                              onHeight: (height) {
                                if (!mounted) return;
                                setState(() => _ashore = height);
                                _still = _speech.saying ? max(_still, height) : height;
                                _floor();
                              },
                              child: _shore(context),
                            ),
                            CompanionMeasured(
                              onHeight: (height) {
                                if (!mounted) return;
                                setState(() => _bottom = height);
                                _floor();
                              },
                              child: Column(
                                mainAxisSize: MainAxisSize.min,
                                crossAxisAlignment: CrossAxisAlignment.stretch,
                                children: [
                                  for (final banner in widget.banners)
                                    Padding(
                                      padding: const EdgeInsets.fromLTRB(companionEdge, 4, companionEdge, 4),
                                      child: ClipRRect(borderRadius: AppShape.radiusMd, child: banner),
                                    ),
                                  widget.composer,
                                ],
                              ),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }

  Color _veil(BuildContext context, double alpha) =>
      Theme.of(context).colorScheme.surface.withValues(alpha: alpha);

  /// 輸入框上面：他剛說的、TA說的、開場可以點的話題、打開對話。
  Widget _shore(BuildContext context) {
    final theme = Theme.of(context);
    final mine = _speech.mine;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: companionEdge),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          CompanionRise(
            child: mine == null
                ? null
                : Align(
                    key: ValueKey(mine),
                    alignment: Alignment.centerRight,
                    child: Padding(
                      padding: const EdgeInsets.fromLTRB(48, 4, 10, 4),
                      child: Text(
                        mine,
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        textAlign: TextAlign.end,
                        style: theme.textTheme.bodyMedium?.copyWith(color: theme.colorScheme.onSurfaceVariant),
                      ),
                    ),
                  ),
          ),
          CompanionSpeech(text: _speech.text, thinking: _speech.thinking, onPullBack: showLog),
          if (_openers.isNotEmpty)
            SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              clipBehavior: Clip.none,
              child: Row(
                spacing: 8,
                children: [for (final line in _openers) _Opener(line: line, onTap: () => _openWith(line))],
              ),
            ),
          if (_speech.look case final look?)
            CompanionPill(icon: AppIcons.companionInvite, label: look, lines: 2, onTap: feelTap(showLog)),
          GestureDetector(
            behavior: HitTestBehavior.opaque,
            onVerticalDragEnd: (details) {
              if ((details.primaryVelocity ?? 0) < -200) showLog();
            },
            child: Row(
              children: [
                Expanded(
                  child: CompanionPill(icon: AppIcons.conversations, label: '對話', onTap: feelTap(showLog)),
                ),
                if (widget.room.appearance.backdrop == CompanionBackdropKind.island)
                  Padding(
                    padding: const EdgeInsets.only(bottom: 8),
                    child: IconButton(
                      tooltip: '轉轉鯨嶼',
                      icon: const Icon(AppIcons.fullscreen, size: 20),
                      onPressed: feelTap(() => unawaited(openIsland(context, widget.room, _acts))),
                    ),
                  ),
                Padding(
                  padding: const EdgeInsets.only(bottom: 8),
                  child: IconButton(
                    tooltip: '房間的樣子',
                    icon: const Icon(AppIcons.theme, size: 20),
                    onPressed: feelTap(
                      () => unawaited(showCompanionAppearanceSheet(context, widget.room, acts: _acts, name: widget.name)),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  void _openWith(String line) {
    setState(() => _openers = const []);
    unawaited(_link.send(line));
  }
}

/// 舞台還沒好或開不起來時站在那裡的頭像。
class _Standing extends StatelessWidget {
  const _Standing({required this.character, this.line, this.onRetry});

  final Character character;

  /// 開不起來的原因；還在路上就是 null。
  final String? line;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) => Center(
    child: FittedBox(
      fit: BoxFit.scaleDown,
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 280),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          spacing: 14,
          children: [
            CharacterAvatar(character, size: 168),
            Text(
              line ?? 'TA正走過來',
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                color: Theme.of(context).colorScheme.onSurfaceVariant,
              ),
            ),
            if (onRetry != null) OutlinedButton(onPressed: onRetry, child: const Text('再試一次')),
          ],
        ),
      ),
    ),
  );
}

/// 開場可以點的一句。樣子照 DSH Go 的 `companion_empty.dart`。
class _Opener extends StatelessWidget {
  const _Opener({required this.line, required this.onTap});

  final String line;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Pressable(
        onTap: feelTap(onTap),
        child: DecoratedBox(
          decoration: BoxDecoration(
            color: scheme.primary.withValues(alpha: 0.12),
            borderRadius: BorderRadius.circular(20),
          ),
          child: Padding(
            padding: const EdgeInsets.fromLTRB(15, 9, 15, 10),
            child: Text(
              line,
              style: Theme.of(context).textTheme.bodyMedium?.copyWith(color: scheme.onSurfaceVariant),
            ),
          ),
        ),
      ),
    );
  }
}
