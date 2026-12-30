import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../character/character.dart';
import '../common/brief_notice.dart';
import '../common/seen.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../link/unlock.dart';
import '../pages/history_page.dart';
import '../pages/open_page.dart';
import '../pages/postcards_page.dart';
import '../pages/room_page.dart';
import '../pages/search_page.dart';
import '../pair/pair_page.dart';
import '../pet/chat_pet.dart';
import '../room/backdrop.dart';
import '../room/room.dart';
import '../room/room_prefs.dart';
import '../settings/quiet_sheet.dart';
import '../settings/settings_page.dart';
import '../settings/update_sheet.dart';
import '../theme/theme.dart';
import 'attach.dart';
import 'bubbles.dart';
import 'card.dart';
import 'chat_row_list.dart';
import 'composer.dart';
import 'console_panel.dart';
import 'files.dart';
import 'message_menu.dart';
import 'quote.dart';
import 'rows.dart';
import 'voice_player.dart';

/// 聊天畫面：TA傳的、他傳的、待送出的、照這樣做的按鈕、輸入中。
///
/// 列表和輸入框搬 DSH Go（`chat_row_list.dart`、`composer.dart`），這裡只接上連線。
class ChatPage extends StatefulWidget {
  const ChatPage({super.key, required this.model, required this.character});

  final LinkModel model;
  final Character character;

  @override
  State<ChatPage> createState() => _ChatPageState();
}

class _ChatPageState extends State<ChatPage> {
  final _list = GlobalKey<ChatRowListState>();
  final _draft = TextEditingController();
  final _openStamp = ValueNotifier<String?>(null);
  late final AppLifecycleListener _lifecycle;
  int _covers = 0;

  /// 這次打開 App 先不更新的那一版。設定裡一直都在。
  int? _skipped;

  /// 只有聊天，沒有TA的房間（設定裡「打開先看到」選聊天時）。
  bool _plain = false;
  StreamSubscription<void>? _fromWidget;

  bool get _covered => _covers > 0;

  /// 配對畫面開著：新掃到的它自己會接。
  bool _pairing = false;

  /// 正要引用的那一則。
  ChatMessage? _quoting;
  final _field = FocusNode();

  final _voice = VoicePlayer();

  /// 選好還沒送的檔案。
  late final _tray = AttachDraft(model, tell: (say) => mounted ? showBriefNotice(context, say) : null);

  /// 連著卻這麼久還沒送到（電腦在忙），就也讓他設期限。
  static const _slow = Duration(seconds: 10);
  Timer? _slowTimer;

  List<ChatMessage>? _rowsFrom;
  bool _rowsTyping = false;
  List<ChatRow> _rows = const [];

  LinkModel get model => widget.model;

  @override
  void initState() {
    super.initState();
    _lifecycle = AppLifecycleListener(onStateChange: (_) => _tellVisible());
    model.openKey.addListener(_open);
    model.pairLink.addListener(_pairAgain);
    _tellVisible();
    model.shared.addListener(_takeShared);
    unawaited(_tray.recover());
    if (model.openKey.value != null) WidgetsBinding.instance.addPostFrameCallback((_) => _open());
    if (model.pairLink.value != null) WidgetsBinding.instance.addPostFrameCallback((_) => _pairAgain());
    if (model.shared.value != null) WidgetsBinding.instance.addPostFrameCallback((_) => _takeShared());
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    final room = RoomScope.maybeOf(context);
    if (room == null || _fromWidget != null) return;
    _plain = room.home == HomeView.chat && !room.fromWidget;
    // 從桌面小工具點進來是來找TA的，到房間去。
    _fromWidget = room.calls.listen((_) {
      if (!mounted || !_plain) return;
      _acts.did('widget');
      Navigator.of(context).popUntil((route) => route.isFirst);
      setState(() => _plain = false);
    });
  }

  @override
  void dispose() {
    unawaited(_fromWidget?.cancel());
    model.openKey.removeListener(_open);
    model.pairLink.removeListener(_pairAgain);
    model.shared.removeListener(_takeShared);
    unawaited(model.backend.setChatVisible(false));
    _acts.flush();
    _lifecycle.dispose();
    _draft.dispose();
    _tray.dispose();
    _voice.dispose();
    _field.dispose();
    _slowTimer?.cancel();
    _openStamp.dispose();
    _fold.dispose();
    super.dispose();
  }

  /// 正在看這個畫面時不跳通知，也才算看過。拉下通知列（inactive）時畫面還在，照樣算。
  void _tellVisible() {
    unawaited(model.backend.setChatVisible(appSeen() && !_covered));
  }

  Future<void> _open() async {
    final key = model.openKey.value;
    if (key == null || !mounted) return;
    model.openKey.value = null;
    Navigator.of(context).popUntil((route) => route.isFirst);
    // 浮著的TA：到房間、到聊天。
    if (key == 'home') {
      setState(() => _plain = false);
      await WidgetsBinding.instance.endOfFrame;
      return _room.currentState?.hideLog();
    }
    if (key == 'chat') return _room.currentState?.showLog();
    if (key == Room.system.id) return _goRoom(Room.system);
    if (!await model.ensureLoaded(key) || !mounted) return;
    await _land(key);
  }

  /// 首頁是房間時，對話要先打開才看得到那一則。
  final _room = GlobalKey<RoomBodyState>();

  /// TA的球收進頂列多少，頭像讓位。
  final _fold = ValueNotifier(0.0);

  Future<void> _land(String key) async {
    if (_room.currentState case final room?) {
      room.showLog();
      await WidgetsBinding.instance.endOfFrame;
    }
    await WidgetsBinding.instance.endOfFrame;
    if (mounted) await _list.currentState?.landOn(key);
  }

  /// 點了引文：到原本那一則。
  Future<void> _goTo(String key) async {
    final found = await model.ensureLoaded(key);
    if (!mounted) return;
    if (found && _covered) Navigator.of(context).popUntil((route) => route.isFirst);
    if (!found) {
      if (model.info.can('history')) {
        _acts.did('past');
        return _push(HistoryPage(backend: model.backend, around: key));
      }
      return showBriefNotice(context, '這支手機上沒有那一則了');
    }
    await _land(key);
  }

  /// 已經配對時又掃到配對連結：打開配對畫面讓他確認，不會自己換掉。開著別的頁面就先收掉，不然看起來像沒反應。
  void _pairAgain() {
    if (model.pairLink.value == null || _pairing || !mounted) return;
    Navigator.of(context).popUntil((route) => route.isFirst);
    unawaited(_openPair());
  }

  Future<void> _openPair() async {
    _pairing = true;
    try {
      await _push(PairPage(model: model, again: true));
    } finally {
      _pairing = false;
    }
  }

  /// 別的 App 分享過來的：回到聊天，放進輸入框，不自己送。原本打到一半的字留著。
  void _takeShared() {
    final got = model.shared.value;
    if (got == null || !mounted) return;
    model.shared.value = null;
    // 開著的小選單也要收掉，不然會蓋住輸入框（_covered 只算整頁）。
    Navigator.of(context).popUntil((route) => route.isFirst);
    if (got.text.isNotEmpty) {
      final text = [_draft.text, got.text].where((part) => part.trim().isNotEmpty).join('\n');
      _draft.value = TextEditingValue(text: text, selection: TextSelection.collapsed(offset: text.length));
    }
    if (got.files.isEmpty) return;
    if (!model.info.can('upload')) return showBriefNotice(context, '電腦那邊還不能收檔案，更新電腦上的${widget.character.name}後再傳');
    unawaited(_tray.add(got.files));
  }

  void _send() {
    final text = _draft.text;
    if (!_tray.ready || (text.trim().isEmpty && _tray.items.isEmpty)) return;
    final files = _tray.take();
    _draft.clear();
    final quote = _quoting?.key;
    if (quote != null) setState(() => _quoting = null);
    // 電腦回得快時，這句一出現就有編號，列表認不出是剛送的，所以送的當下就回到最下面。
    _list.currentState?.jumpToBottom();
    unawaited(model.backend.send(text.trim().isEmpty ? '' : text, quote: quote, files: files));
  }

  Future<void> _approve(ChatMessage message) async {
    if (!await unlockFirst(context, model.backend, '同意之前，先確認是你')) return;
    final why = await model.backend.approve(message);
    if (why != null && why != 'expired' && mounted) {
      ScaffoldMessenger.of(context).showSnackBar(briefNoticeBar('沒有送到，等一下再按一次'));
    }
  }

  void _quote(ChatMessage message) {
    if (_covered) Navigator.of(context).popUntil((route) => route.isFirst);
    setState(() => _quoting = message);
    _room.currentState?.showLog();
    _field.requestFocus();
  }

  Future<void> _react(ChatMessage message, String emoji, bool on) async {
    final say = await model.backend.react(message.key, emoji, on: on);
    if (say != null && mounted) showBriefNotice(context, say);
  }

  /// 只有已經到電腦的訊息，而且電腦會處理，才能引用和回應。
  bool _reachable(ChatMessage message, String cap) =>
      message.send == SendState.stored && !message.past && model.info.can(cap);

  ActionHost _host(ChatMessage message) => ActionHost(
    acts: message.extra.acts,
    act: (action, id, value) async => (await model.backend.act(message.key, action, id: id, value: value)).say,
    open: (name, label) => unawaited(_view(name, label)),
    unlock: (action) => unlockAction(context, model.backend, action),
  );

  Future<void> _view(String name, String label) {
    toldOpened(model.backend, name);
    return _push(pageFor(model.backend, name, model.info.pc.views[name] ?? label));
  }

  HisActs get _acts => HisActs.of(model.backend);

  /// 只有TA給的才算；他自己傳的看幾次都不用記。
  void _told(String what, ChatFile file) {
    final hers = model.messages.any((message) => !message.mine && message.extra.files.any((one) => one.sha256 == file.sha256));
    if (hers) _acts.did(what, name: actName(what, file));
  }

  late final _desk = FileDesk(
    store: model.files,
    backend: model.backend,
    voice: _voice,
    images: () => [
      for (final message in model.messages)
        for (final file in message.extra.files)
          if (file.kind == FileKind.image) file,
    ],
    push: _push,
    told: _told,
  );

  BubbleDeeds _deeds(ChatMessage message) {
    final react = !message.mine && _reachable(message, 'react')
        ? (String emoji, bool on) => unawaited(_react(message, emoji, on))
        : null;
    final quote = message.gist.isNotEmpty && _reachable(message, 'quote') ? () => _quote(message) : null;
    return BubbleDeeds(
      host: _host(message),
      desk: _desk,
      onGoTo: (key) => unawaited(_goTo(key)),
      onQuote: quote,
      onReact: react,
      onPostcard: switch (message.postcard) {
        final card? when model.info.can('postcards') => () => unawaited(
          _push(PostcardPage(backend: model.backend, files: model.files, card: card)),
        ),
        _ => null,
      },
      onMenu: () => unawaited(_menu(message, quote: quote, react: react)),
    );
  }

  Future<void> _menu(ChatMessage message, {VoidCallback? quote, void Function(String, bool)? react}) {
    final host = _host(message);
    final now = DateTime.now();
    final extra = message.extra;
    final said = message.text.isNotEmpty;
    return showMessageMenu(
      context,
      text: message.gist,
      reacted: extra.mine.toSet(),
      onReact: react,
      items: [
        if (quote != null) MenuItem(icon: AppIcons.quote, label: '引用', onTap: quote),
        if (said) MenuItem(icon: AppIcons.copy, label: '複製', onTap: () => copyText(context, message.text, hers: !message.mine)),
        if (said) MenuItem(
          icon: AppIcons.selectText,
          label: '選一段文字',
          onTap: () => unawaited(_push(SelectTextPage(text: message.text, hers: !message.mine))),
        ),
        if (extra.files.isNotEmpty) ..._desk.menu(context, extra.files),
        if (said) MenuItem(icon: AppIcons.share, label: '分享', onTap: () => _share(message)),
        // 檔案不在手機上了就沒辦法再送。
        if (message.mine &&
            message.send == SendState.stored &&
            !message.past &&
            (extra.files.isEmpty || model.info.can('upload')) &&
            extra.files.every((file) => model.files.path(file.sha256) != null))
          MenuItem(
            icon: AppIcons.retry,
            label: '再送一次',
            onTap: () => unawaited(model.backend.send(message.text, files: extra.files)),
          ),
        for (final action in extra.feedback)
          if (lookOf(action, extra.acts, extra.feedback, now) == ActLook.ready)
            MenuItem(
              icon: AppIcons.feedback,
              label: action.label,
              onTap: () => unawaited(pressAction(context, action, host)),
            ),
      ],
    );
  }

  void _share(ChatMessage message) {
    if (!message.mine) _acts.did('share');
    unawaited(model.backend.share(message.text));
  }

  /// 還沒送出去的那則：超過這時間就別做。
  Future<void> _deadline(ChatMessage message) async {
    final now = DateTime.now();
    final choice = await showModalBottomSheet<(DateTime?,)>(
      context: context,
      builder: (context) => SafeArea(
        top: false,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              const ListTile(title: Text('超過多久沒送到就別送了？'), subtitle: Text('過了時間會標成「過時，沒送」，不會自己補送。')),
              for (final (label, at) in [
                ('10 分鐘', now.add(const Duration(minutes: 10))),
                ('1 小時', now.add(const Duration(hours: 1))),
                ('3 小時', now.add(const Duration(hours: 3))),
                ('今天結束前', DateTime(now.year, now.month, now.day + 1)),
                if (message.extra.expiresAt != null) ('不設期限', null),
              ])
                ListTile(title: Text(label), onTap: () => Navigator.pop(context, (at,))),
            ],
          ),
        ),
      ),
    );
    if (choice != null) await model.backend.expire(message.key, choice.$1);
  }

  /// 過時的那則照樣送：當成新的一句，不帶期限。
  Future<void> _retry(ChatMessage message) async {
    if (message.why != 'expired') return model.backend.retry(message.key);
    await model.backend.send(message.text, quote: message.extra.quote?.key, files: message.extra.files);
    await model.backend.discard(message.key);
  }

  Future<void> _push(Widget page) =>
      _cover(() => Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => page)));

  /// 聊天被蓋住的時候不算在看。蓋的上面可以再蓋一層。
  Future<T> _cover<T>(Future<T> Function() open) async {
    _covers++;
    _tellVisible();
    try {
      return await open();
    } finally {
      _covers--;
      if (mounted) _tellVisible();
    }
  }

  Future<void> _goRoom(Room room) =>
      _push(RoomPage(model: model, room: room, character: widget.character, deedsFor: _deeds));

  Future<void> _console() async {
    final choice = await _cover(() => showConsolePanel(context, model));
    if (!mounted) return;
    switch (choice) {
      case OpenView(:final name, :final label):
        await _view(name, label);
      case OpenRoom(:final room):
        if (room == Room.daily) _acts.did('daily');
        await _goRoom(room);
      case OpenQuiet():
        await _cover(() => showQuietSheet(context, model));
      case null:
    }
  }

  List<ChatRow> _rowsFor(List<ChatMessage> messages, bool typing) {
    if (!identical(messages, _rowsFrom) || typing != _rowsTyping) {
      _rowsFrom = messages;
      _rowsTyping = typing;
      _rows = buildRows(messages, typing: typing);
    }
    return _rows;
  }

  bool _late(ChatMessage message) {
    if (message.send != SendState.waiting) return false;
    final left = _slow - DateTime.now().difference(message.at);
    if (left <= Duration.zero) return true;
    if (!(_slowTimer?.isActive ?? false)) _slowTimer = Timer(left, () => mounted ? setState(() {}) : null);
    return false;
  }

  Widget _row(ChatRow row) => switch (row) {
    UserRow(:final message) => UserBubble(
      message: message,
      openStamp: _openStamp,
      deeds: _deeds(message),
      onRetry: () => unawaited(_retry(message)),
      onDiscard: () => unawaited(model.backend.discard(message.key)),
      onCancel: () => unawaited(model.backend.cancel(message.key)),
      sending: model.sending,
      // 連著的時候通常馬上就送到了，不用問。
      onDeadline: model.info.can('expires_at') && (model.info.status != LinkStatus.connected || _late(message))
          ? () => unawaited(_deadline(message))
          : null,
    ),
    HerRow(:final message, :final first) => HerBubble(
      message: message,
      character: widget.character,
      first: first,
      openStamp: _openStamp,
      deeds: _deeds(message),
    ),
    ApprovalRow(:final message, :final first) => HerBubble(
      message: message,
      character: widget.character,
      first: first,
      openStamp: _openStamp,
      deeds: _deeds(message),
      onApprove: () => _approve(message),
    ),
    NoticeRow(:final message) => CenterLine(message.text),
    DayRow(:final day) => CenterLine(dayLabel(day)),
    TypingRow() => TypingBubble(character: widget.character),
  };

  @override
  Widget build(BuildContext context) {
    final keyboard = MediaQuery.viewInsetsOf(context).bottom;
    final lines = Composer.linesFor(context);
    return ListenableBuilder(
      listenable: Listenable.merge([model, _tray]),
      builder: (context, _) {
        final info = model.info;
        final rows = _rowsFor(model.messages, info.typing && info.status == LinkStatus.connected);
        final name = info.name.isEmpty ? widget.character.name : info.name;
        final waiting = model.messages.where((m) => m.approval != null && m.approvalState == ApprovalState.open).length;
        final prefs = RoomScope.maybeOf(context);
        final room = _plain ? null : prefs;
        final banners = [
          if (info.status == LinkStatus.offline || info.status == LinkStatus.connecting) OfflineHint(info: info, onRetry: model.backend.retryNow),
          if (info.status == LinkStatus.rejected)
            MaterialBanner(
              content: const Text('電腦說這支手機沒有配對。對話還在，重新掃描就能接回來。'),
              actions: [
                TextButton(
                  onPressed: () => unawaited(_openPair()),
                  child: const Text('重新掃描'),
                ),
              ],
            ),
          if (info.newer case final app? when app.code != _skipped)
            _UpdateBar(
              version: app.version,
              onOpen: () => unawaited(_cover(() => showUpdateSheet(context, model))),
              onClose: () => setState(() => _skipped = app.code),
            ),
        ];
        Widget log(double bottom) => rows.isEmpty
            ? (model.ready ? const _Empty() : const SizedBox.expand())
            : ChatRowList(
                key: _list,
                rows: rows,
                buildRow: _row,
                waiting: waiting,
                bottomInset: bottom,
                onNearTop: model.loadOlder,
              );
        final composer = Padding(
          padding: const EdgeInsets.fromLTRB(AppSpace.floatInset, 4, AppSpace.floatInset, 8),
          child: Composer(
            controller: _draft,
            focusNode: _field,
            quote: switch (_quoting) {
              final message? => QuoteChip(quote: message.gist, onRemove: () => setState(() => _quoting = null)),
              null => null,
            },
            leading: info.can('upload')
                ? PlusKey(onTap: _tray.full ? null : () => unawaited(_cover(() => pickInto(context, _tray))))
                : null,
            attachments: _tray.items.isEmpty ? null : AttachTray(draft: _tray, desk: _desk),
            ready: _tray.ready,
            onPicture: info.can('upload') ? (content) => unawaited(_tray.paste(content)) : null,
            onSend: _send,
            hint: '傳訊息',
            keyboardInset: keyboard,
            maxLines: lines,
          ),
        );
        final page = Scaffold(
          extendBodyBehindAppBar: room != null,
          resizeToAvoidBottomInset: room == null,
          appBar: AppBar(
            backgroundColor: room == null ? null : Colors.transparent,
            titleSpacing: 16,
            title: _Title(
              character: widget.character,
              fold: room == null ? null : _fold,
              name: name,
              line: statusLine(info.status) ?? info.pc.her.line,
              onTap: info.pc.views.containsKey('status') ? () => unawaited(_view('status', 'TA的狀態')) : null,
            ),
            actions: [
              if (_plain)
                IconButton(
                  tooltip: '到TA的房間',
                  icon: const Icon(AppIcons.home),
                  onPressed: () => setState(() => _plain = false),
                ),
              if (info.can('search'))
                IconButton(
                  tooltip: '找以前說過的',
                  icon: const Icon(AppIcons.search),
                  onPressed: () {
                    _acts.did('past');
                    unawaited(_push(SearchPage(backend: model.backend)));
                  },
                ),
              if (hasConsole(info))
                IconButton(
                  tooltip: '控制台',
                  icon: Badge(
                    isLabelVisible: Room.values.any((room) => model.unseen(room.id)),
                    smallSize: 8,
                    backgroundColor: Theme.of(context).colorScheme.primary,
                    child: const Icon(AppIcons.panel),
                  ),
                  onPressed: () => unawaited(_console()),
                ),
              IconButton(
                tooltip: '設定',
                icon: const Icon(AppIcons.settings),
                onPressed: () => unawaited(_push(SettingsPage(model: model))),
              ),
            ],
          ),
          body: room == null
              ? SafeArea(
                  top: false,
                  child: Column(children: [...banners, Expanded(child: prefs?.pet ?? false ? ChatPet(model: model, log: log, keyboard: keyboard > 0) : log(0)), composer]),
                )
              : RoomBody(
                  key: _room,
                  room: room,
                  model: model,
                  character: widget.character,
                  name: name,
                  field: _field,
                  log: log,
                  banners: banners,
                  composer: composer,
                  fold: _fold,
                  voice: _voice,
                ),
        );
        if (room == null) return page;
        return PopScope(
          // 從聊天過來的，返回鍵先回聊天。
          canPop: room.home == HomeView.room,
          onPopInvokedWithResult: (popped, _) {
            if (!popped && room.talk == RoomTalk.away) setState(() => _plain = true);
          },
          child: Theme(
            data: companionRoomTheme(room.appearance, MediaQuery.platformBrightnessOf(context)),
            child: page,
          ),
        );
      },
    );
  }
}

/// 頭像、名字、下面一行TA現在在做什麼（連線有問題時換成連線狀態）。點了看TA的狀態。
class _Title extends StatelessWidget {
  const _Title({required this.character, required this.name, required this.line, this.fold, this.onTap});

  final Character character;

  /// 房間裡TA本人就在：頭像只在TA的球停過來時讓出位置。
  final ValueListenable<double>? fold;
  final String name;
  final String line;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Semantics(
    button: onTap != null,
    hint: onTap == null ? null : '看TA的狀態',
    child: InkWell(
      onTap: onTap,
      customBorder: AppShape.card,
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Row(
          children: [
            if (fold case final fold?)
              ValueListenableBuilder(
                valueListenable: fold,
                builder: (_, folded, avatar) => Opacity(opacity: 1 - folded, child: avatar),
                child: CharacterAvatar(character, size: 34),
              )
            else
              CharacterAvatar(character, size: 34),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(name, maxLines: 1, overflow: TextOverflow.ellipsis),
                  if (line.isNotEmpty)
                    Text(
                      line,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: Theme.of(context).textTheme.labelSmall
                          ?.copyWith(color: DshColors.of(context).textTertiary),
                    ),
                ],
              ),
            ),
          ],
        ),
      ),
    ),
  );
}

/// 連不上好幾分鐘了：說可能是什麼、他要做什麼。一下子斷線自己會接回來，不用說。
class OfflineHint extends StatefulWidget {
  const OfflineHint({super.key, required this.info, required this.onRetry});

  final LinkInfo info;
  final Future<void> Function() onRetry;

  static const after = Duration(minutes: 2);

  @override
  State<OfflineHint> createState() => _OfflineHintState();
}

class _OfflineHintState extends State<OfflineHint> {
  Timer? _timer;
  bool _long = false;

  @override
  void initState() {
    super.initState();
    _wait();
  }

  @override
  void didUpdateWidget(OfflineHint old) {
    super.didUpdateWidget(old);
    if (old.info.lastContact != widget.info.lastContact) _wait();
  }

  void _wait() {
    _timer?.cancel();
    final since = widget.info.lastContact;
    final left = since == null ? OfflineHint.after : since.add(OfflineHint.after).difference(DateTime.now());
    _long = left <= Duration.zero;
    if (!_long) {
      _timer = Timer(left, () {
        if (mounted) setState(() => _long = true);
      });
    }
  }

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => _long
      ? MaterialBanner(
          content: const Text(
            '好幾分鐘連不上電腦了。先看手機有沒有網路、電腦有沒有開。\n電腦重開過就會換網址，Discord 會來一則「連線換了網址」，電腦剛開的話可能要等幾分鐘到二十幾分鐘。App 看到那則通知通常會自己接回來；來了兩分鐘還沒好，再去 Discord 點它。',
          ),
          actions: [TextButton(onPressed: () => unawaited(widget.onRetry()), child: const Text('現在再試'))],
        )
      : const SizedBox.shrink();
}

/// 標題下的連線狀態。連上時不寫，平常不打擾。
String? statusLine(LinkStatus status) => switch (status) {
  LinkStatus.connected || LinkStatus.unpaired => null,
  LinkStatus.connecting => '連線中',
  LinkStatus.offline => '連不上電腦，訊息會先存著',
  LinkStatus.rejected => '沒有配對',
};

/// 有新版時頂列下面的一行，可以關掉。
class _UpdateBar extends StatelessWidget {
  const _UpdateBar({required this.version, required this.onOpen, required this.onClose});

  final String version;
  final VoidCallback onOpen;
  final VoidCallback onClose;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    return Material(
      color: scheme.primary.withValues(alpha: 0.1),
      child: InkWell(
        onTap: onOpen,
        child: Row(
          children: [
            const SizedBox(width: 16),
            Icon(AppIcons.checkUpdate, size: 18, color: scheme.primary),
            const SizedBox(width: 10),
            Expanded(child: Text('有新版 $version，點這裡更新', maxLines: 1, overflow: TextOverflow.ellipsis)),
            IconButton(tooltip: '先不要', icon: const Icon(AppIcons.close, size: 18), onPressed: onClose),
          ],
        ),
      ),
    );
  }
}

class _Empty extends StatelessWidget {
  const _Empty();

  @override
  Widget build(BuildContext context) => const Center(child: CenterLine('還沒有訊息'));
}
