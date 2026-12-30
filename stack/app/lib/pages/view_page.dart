import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/card.dart';
import '../link/link.dart';
import '../link/unlock.dart';
import 'open_page.dart';

/// 打開來看的一張卡（控制台、提醒、狀態……）。內容和按鈕都是電腦給的，這一頁只負責畫。
class ViewPage extends StatelessWidget {
  const ViewPage({super.key, required this.backend, required this.name, required this.title});

  final LinkBackend backend;
  final String name;
  final String title;

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: Text(title)),
    body: SafeArea(
      top: false,
      child: ViewBody(backend: backend, name: name, title: title),
    ),
  );
}

class ViewBody extends StatefulWidget {
  const ViewBody({
    super.key,
    required this.backend,
    required this.name,
    this.title = '',
    this.shrink = false,
    this.header,
  });

  final LinkBackend backend;
  final String name;
  final String title;

  /// 放在底部面板裡：高度跟著內容。
  final bool shrink;

  /// 放在卡片上面，卡片還沒到也看得到。
  final Widget? header;

  @override
  State<ViewBody> createState() => _ViewBodyState();
}

class _ViewBodyState extends State<ViewBody> {
  late final StreamSubscription<LinkEvent> _events;
  ViewCard? _view;
  Map<String, Act> _acts = {};
  ActionResult? _result;

  /// 又按了一顆：下面那句是上一次的，新的結果一到就換掉。
  bool _oldResult = false;
  bool _loading = true;
  final _scroll = ScrollController();

  @override
  void initState() {
    super.initState();
    _events = widget.backend.events.listen(_on);
    unawaited(_load());
  }

  @override
  void dispose() {
    unawaited(_events.cancel());
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    setState(() => _loading = true);
    final view = await widget.backend.view(widget.name);
    if (!mounted) return;
    setState(() {
      _loading = false;
      // 重新整理失敗時留著舊的那張，不變成空白。
      if (view.card != null || _view?.card == null) {
        _view = view;
        _acts = {};
        _result = null;
      }
    });
  }

  void _on(LinkEvent event) {
    if (event is! ViewChanged) return;
    final update = event.update;
    if (update.key != (_view?.key ?? 'view:${widget.name}')) return;
    final another = update.card != null && update.card!.title != _view?.card?.title;
    setState(() {
      if (_oldResult) _result = null;
      _oldResult = false;
      if (update.card case final card?) {
        _view = ViewCard(key: update.key, card: card);
        _acts = {};
      }
      if (update.actId case final id?) {
        _acts = {
          for (final MapEntry(:key, :value) in _acts.entries)
            key: value.id == id ? Act(id: id, state: ActState.done, at: value.at, value: value.value) : value,
        };
        _result = update.result;
      }
    });
    // 換成另一張卡，從頭看起；同一張重畫就留在原來的地方。
    if (another && _scroll.hasClients) _scroll.jumpTo(0);
  }

  Future<String?> _act(CardAction action, String id, String? value) async {
    final key = _view?.key ?? '';
    final view = _view;
    final started = DateTime.now();
    _oldResult = true;
    // 先記著：結果可能比回覆先到。
    setState(() => _acts = {..._acts, action.token: Act(id: id, state: ActState.sent, at: started, value: value)});
    final reply = await widget.backend.act(key, action, id: id, value: value);
    // 等回答的時候整張卡可能已經換新，新卡上沒有這顆。
    if (mounted && identical(view, _view) && _acts[action.token]?.state != ActState.done) {
      setState(
        () => _acts = {..._acts, action.token: Act(id: reply.id, state: reply.state, at: started, value: value)},
      );
    }
    return reply.say;
  }

  @override
  Widget build(BuildContext context) {
    final card = _view?.card;
    if (card == null) {
      final waiting = Padding(
        padding: const EdgeInsets.symmetric(vertical: 48),
        child: Center(
          heightFactor: widget.shrink ? 1 : null,
          child: _loading
              ? const CircularProgressIndicator()
              : Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    Padding(
                      padding: const EdgeInsets.symmetric(horizontal: 32),
                      child: Text(
                        _view?.say.isNotEmpty == true ? _view!.say : '現在拿不到，等一下再試。',
                        textAlign: TextAlign.center,
                      ),
                    ),
                    const SizedBox(height: 12),
                    TextButton(onPressed: () => unawaited(_load()), child: const Text('再試一次')),
                  ],
                ),
        ),
      );
      if (widget.header == null) return waiting;
      return SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 0),
        child: Column(mainAxisSize: MainAxisSize.min, children: [widget.header!, waiting]),
      );
    }
    final host = ActionHost(
      acts: _acts,
      act: _act,
      // 這一頁自己的「重新整理」：重拿一次，不再疊一頁。
      open: (name, label) => name == widget.name ? unawaited(_load()) : openView(context, widget.backend, name, label),
      unlock: (action) => unlockAction(context, widget.backend, action),
    );
    final theme = Theme.of(context);
    final list = ListView(
      controller: _scroll,
      shrinkWrap: widget.shrink,
      physics: const AlwaysScrollableScrollPhysics(),
      padding: const EdgeInsets.fromLTRB(20, 8, 20, 32),
      children: [
        ?widget.header,
        MessageCardView(card: card, host: host, framed: false, pageTitle: widget.title),
      ],
    );
    final body = RefreshIndicator(onRefresh: _load, child: list);
    final result = _result;
    // 做完的那一句固定在最下面：卡片再長，按完也看得到。沒有結果時外層也一樣，不然一出現就捲回最上面。
    return Column(
      mainAxisSize: widget.shrink ? MainAxisSize.min : MainAxisSize.max,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Flexible(fit: widget.shrink ? FlexFit.loose : FlexFit.tight, child: body),
        if (result != null && (result.text.isNotEmpty || result.actions.isNotEmpty))
          ColoredBox(
            color: theme.colorScheme.surfaceContainerHigh,
            child: ConstrainedBox(
              constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.35),
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(20, 12, 20, 12),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    if (result.text.isNotEmpty) Text(result.text, style: theme.textTheme.bodyMedium),
                    if (result.actions.isNotEmpty) ...[
                      const SizedBox(height: 6),
                      ActionArea(actions: result.actions, host: host),
                    ],
                  ],
                ),
              ),
            ),
          ),
      ],
    );
  }
}
