import 'dart:async';

import 'package:flutter/material.dart';

import '../common/ask_again.dart';
import '../link/link.dart';
import '../web/web_shell.dart';
import 'open_page.dart';

/// 設定頁和 App 之間：頁面只能問這幾件事，其他的不理。
///
/// 目的：頁面不能替主人傳話，也不能替他同意。看設定、改設定、開日記都照常。
class PanelBridge {
  PanelBridge({required this.ask, required this.send, required this.open, this.tab = ''});

  final Future<Map<String, Object?>> Function(String path, Map<String, Object?> body) ask;

  /// 對頁面說一句（`window.xlReceive`）。
  final Future<void> Function(Object message) send;

  /// 打開 App 自己的畫面。沒有那個畫面就回 false。
  final bool Function(String page) open;

  /// 直接到哪一頁。頁面拿到第一份資料之後才說。
  final String tab;
  bool _told = false;

  static const _asks = {'panel_state', 'panel_status', 'panel_act', 'panel_diary', 'panel_pet_chats'};

  Future<void> onMessage(String raw) async {
    final message = jsonMap(raw);
    final id = message['id'];
    final op = message['op'];
    if (id is! num || op is! String) return;
    final body = jsonMap(message['body']);
    if (op == 'open') {
      final opened = open('${body['page']}');
      return send({
        'id': id,
        'answer': opened ? {'ok': true} : {'ok': false, 'why': 'unsupported', 'say': 'App 還沒有這個畫面。'},
      });
    }
    if (!_asks.contains(op)) {
      debugPrint('panel: "$op" not passed on');
      return;
    }
    await send({'id': id, 'answer': op == 'panel_act' ? await _act(body) : _seen(await ask(op, body))});
    if (tab.isNotEmpty && !_told && op == 'panel_state') {
      _told = true;
      await send({'tab': tab});
    }
  }

  Future<Map<String, Object?>> _act(Map<String, Object?> body) async {
    // 編號只有 App 能給。
    return _seen(await ask('panel_act', {...body, 'id': newId()}));
  }

  static Map<String, Object?> _seen(Map<String, Object?> answer) =>
      const {'network', 'unpaired'}.contains(answer['why']) || answer.isEmpty
      ? const {'ok': false, 'why': 'offline', 'say': '連不上電腦。'}
      : answer;
}

/// 設定頁：電腦上的那一頁原樣搬進來。
class PanelPage extends StatefulWidget {
  const PanelPage({super.key, required this.backend, this.tab = ''});

  final LinkBackend backend;
  final String tab;

  @override
  State<PanelPage> createState() => _PanelPageState();
}

class _PanelPageState extends State<PanelPage> {
  final _shell = WebShellController();
  late final _bridge = PanelBridge(
    ask: widget.backend.call,
    send: _shell.send,
    open: (page) {
      if (!mounted || AppPlace.of('page:$page') == null) return false;
      openView(context, widget.backend, 'page:$page', '');
      return true;
    },
    tab: widget.tab,
  );
  String? _html;
  String? _say;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    setState(() => _say = null);
    final reply = await widget.backend.call('panel_page', {'name': 'panel'});
    if (!mounted) return;
    setState(() => reply['html'] is String ? _html = reply['html']! as String : _say = sayOf(reply));
  }

  @override
  Widget build(BuildContext context) => switch (_html) {
    final html? => WebPage(
      title: '設定頁',
      source: WholePage(html),
      controller: _shell,
      onMessage: (message) => unawaited(_bridge.onMessage(message)),
    ),
    null => Scaffold(
      appBar: AppBar(title: const Text('設定頁')),
      body: Center(
        child: AskAgain(say: _say, onAgain: () => unawaited(_load())),
      ),
    ),
  };
}
