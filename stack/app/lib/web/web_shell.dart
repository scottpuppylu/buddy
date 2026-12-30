// The WebView's life (set up, renderer loss, pause, back) follows DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/web/web_view_page.dart , web_view_guard.dart and web_navigation.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only pages the App itself hands over, kept off the network; alert, confirm and prompt drawn by the App; one message channel each way; none of DSH Web's own scripts, insets or file cards.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:url_launcher/url_launcher.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';

import '../theme/theme.dart';
import 'page_server.dart';
import 'web_back.dart';

/// 外殼要開的頁面。兩種都是 App 自己拿到的內容，不是外面的網址。
sealed class WebSource {
  const WebSource();

  /// 頁面自己的網址。
  Uri get url;
}

/// [PageServer] 上的一頁：很多檔、要 `fetch` 自己的檔時用（會動的角色）。
class ServedPage extends WebSource {
  const ServedPage(this.url);

  @override
  final Uri url;
}

/// 一整頁文字，用固定的假網址開，`localStorage` 才留得住（電腦送來的設定頁）。
class WholePage extends WebSource {
  const WholePage(this.html);

  final String html;

  @override
  Uri get url => Uri.parse('https://page.buddy.invalid/');

  /// 加上「不准連外」那行。放在最前面，頁面自己的東西都在它後面。
  String get guarded {
    final policy = '<meta http-equiv="Content-Security-Policy" content="${pagePolicy()}">';
    final head = RegExp('<head[^>]*>', caseSensitive: false).firstMatch(html);
    return head == null ? '<!doctype html><head>$policy</head>$html' : html.replaceRange(head.end, head.end, policy);
  }
}

enum WebNavigation { stay, external, block }

/// 頁面想去別的網址：自己這一頁照走，外面的網站交給手機瀏覽器，其他都不去。
WebNavigation webNavigation(Uri page, String url) {
  final target = Uri.tryParse(url);
  if (target == null) return WebNavigation.block;
  if (target.scheme == page.scheme && target.host == page.host && target.port == page.port) return WebNavigation.stay;
  final web = target.scheme == 'http' || target.scheme == 'https';
  final here = target.host == '127.0.0.1' || target.host == 'localhost' || target.host == '[::1]';
  return web && target.host.isNotEmpty && !here ? WebNavigation.external : WebNavigation.block;
}

/// App 對頁面說話。頁面關著或還沒載好時，說了就算了。
class WebShellController {
  _WebShellState? _shell;

  /// 頁面的 `window.xlReceive(message)` 會收到。
  Future<void> send(Object? message) => run('window.xlReceive && window.xlReceive(${jsonEncode(message)})');

  /// 在頁面裡跑一句。舊頁面有自己的函式名稱時用。
  Future<void> run(String script) async => _shell?._run(script);

  Future<WebBackOutcome> back(Future<void> Function() leave) async {
    final shell = _shell;
    if (shell != null) return shell._back(leave);
    await leave();
    return WebBackOutcome.leave;
  }
}

/// 內嵌網頁。頁面用 `XlApp.postMessage(文字)` 對 App 說話。
class WebShell extends StatefulWidget {
  const WebShell({
    super.key,
    required this.source,
    this.controller,
    this.onMessage,
    this.onReady,
    this.transparent = false,
    this.active = true,
    this.onLost,
    this.gestureRecognizers = const {},
  });

  final WebSource source;
  final WebShellController? controller;
  final void Function(String message)? onMessage;

  /// 頁面載好了，每次重開都會叫。
  final VoidCallback? onReady;

  /// 透出後面的畫面。頁面自己也要沒有底色。
  final bool transparent;

  /// 看不到的時候給 false，頁面就停下來不耗電。App 到背景、被別頁蓋住會自己停。
  final bool active;

  /// 系統把網頁收掉時叫。給一個新的 [source] 就會自己重開。
  final VoidCallback? onLost;

  /// 頁面要自己接手勢（TA被摸的時候）才給。
  final Set<Factory<OneSequenceGestureRecognizer>> gestureRecognizers;

  @override
  State<WebShell> createState() => _WebShellState();
}

const _native = MethodChannel('app.buddy.phone/web');

/// 畫網頁的行程不見了，所有頁面一起沒了。
final _gone = () {
  final events = StreamController<void>.broadcast();
  _native.setMethodCallHandler((call) async {
    if (call.method == 'gone') events.add(null);
  });
  return events.stream;
}();

class _WebShellState extends State<WebShell> {
  WebViewController? _page;
  int? _id;
  bool _ready = false;
  bool _failed = false;
  bool _visible = true;
  bool _hidden = false;
  bool? _paused;
  bool _started = false;
  double _height = 0;
  Timer? _settle;
  late final StreamSubscription<void> _lost;
  late final AppLifecycleListener _lifecycle;

  @override
  void initState() {
    super.initState();
    widget.controller?._shell = this;
    _lost = _gone.listen((_) {
      setState(_close);
      widget.onLost?.call();
    });
    _lifecycle = AppLifecycleListener(
      onHide: () {
        _hidden = true;
        _syncPause();
      },
      onShow: () {
        _hidden = false;
        _syncPause();
      },
    );
    _open();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // 整頁被別頁蓋住時，Navigator 會把它的動畫關掉。
    _visible = TickerMode.valuesOf(context).enabled;
    _syncPause();
  }

  @override
  void didUpdateWidget(WebShell old) {
    super.didUpdateWidget(old);
    if (old.controller != widget.controller) {
      if (old.controller?._shell == this) old.controller?._shell = null;
      widget.controller?._shell = this;
    }
    _syncPause();
    if (old.source.url != widget.source.url || _html(old.source) != _html(widget.source)) {
      _close();
      _open();
    }
  }

  @override
  void dispose() {
    if (widget.controller?._shell == this) widget.controller?._shell = null;
    _settle?.cancel();
    unawaited(_lost.cancel());
    _lifecycle.dispose();
    _close();
    super.dispose();
  }

  static String? _html(WebSource source) => source is WholePage ? source.html : null;

  void _open() {
    final page = WebViewController();
    _page = page;
    _ready = _failed = false;
    _paused = null;
    unawaited(_setUp(page));
  }

  /// 拿掉現在這一頁；等畫面上沒有它了才真的銷毀。
  void _close() {
    final id = _id;
    _page = null;
    _id = null;
    _ready = false;
    if (id != null) {
      WidgetsBinding.instance.addPostFrameCallback((_) => unawaited(_tell('destroy', id)));
      WidgetsBinding.instance.ensureVisualUpdate();
    }
  }

  Future<void> _tell(String method, int id) => _native.invokeMethod<void>(method, id).catchError((Object _) {});

  Future<void> _setUp(WebViewController page) async {
    bool current() => mounted && page == _page;
    final source = widget.source;
    await page.setJavaScriptMode(JavaScriptMode.unrestricted);
    if (!mounted || page != _page) return;
    await page.setBackgroundColor(widget.transparent ? Colors.transparent : Theme.of(context).colorScheme.surface);
    await page.setNavigationDelegate(
      NavigationDelegate(
        onNavigationRequest: (request) {
          final where = webNavigation(source.url, request.url);
          if (where == WebNavigation.external && request.isMainFrame) {
            unawaited(launchUrl(Uri.parse(request.url), mode: LaunchMode.externalApplication).catchError((_) => false));
          }
          return where == WebNavigation.stay ? NavigationDecision.navigate : NavigationDecision.prevent;
        },
        // 頁面自己換 #後面的字也會報「載完」，那不是新的一頁。
        onPageStarted: (_) => _started = true,
        onPageFinished: (_) {
          if (!current() || _failed || !_started) return;
          _started = false;
          setState(() => _ready = true);
          widget.onReady?.call();
        },
        onWebResourceError: (error) {
          if (current() && (error.isForMainFrame ?? true)) setState(() => _failed = true);
        },
      ),
    );
    await page.addJavaScriptChannel(
      'XlApp',
      onMessageReceived: (message) {
        if (current()) widget.onMessage?.call(message.message);
      },
    );
    await page.setOnJavaScriptAlertDialog((request) => _ask<void>(request.message));
    await page.setOnJavaScriptConfirmDialog(
      (request) async => await _ask<bool>(request.message, cancel: true, yes: () => true) ?? false,
    );
    await page.setOnJavaScriptTextInputDialog(_prompt);
    // 要在導覽設定之後：原生端把那時候的處理者包起來。
    final platform = page.platform;
    final id = platform is AndroidWebViewController ? platform.webViewIdentifier : null;
    if (id != null) await _tell('attach', id);
    if (!current()) {
      if (id != null) await _tell('destroy', id);
      return;
    }
    _id = id;
    _paused = null;
    _syncPause();
    await switch (source) {
      ServedPage(:final url) => page.loadRequest(url),
      WholePage(:final guarded, :final url) => page.loadHtmlString(guarded, baseUrl: '$url'),
    };
  }

  void _syncPause() {
    final pause = _hidden || !_visible || !widget.active;
    final id = _id;
    if (id == null || pause == _paused) return;
    _paused = pause;
    unawaited(_tell(pause ? 'pause' : 'resume', id));
  }

  /// 鍵盤打開把頁面縮短：網頁只保證游標看得到，這裡等尺寸停下來再把整格捲進來。
  void _fit(double height) {
    final shorter = height < _height;
    _height = height;
    if (!shorter) return;
    _settle?.cancel();
    _settle = Timer(const Duration(milliseconds: 300), () => unawaited(_run(_showInput)));
  }

  static const _showInput =
      '(()=>{const e=document.activeElement;if(e&&e!==document.body&&e.scrollIntoViewIfNeeded)e.scrollIntoViewIfNeeded(false)})()';

  Future<void> _run(String script) async {
    if (!_ready) return;
    await _page?.runJavaScript(script).catchError((Object _) {});
  }

  late Future<void> Function() _leave;
  late final _backs = WebBackDispatcher(
    askPage: () => _ready && !_failed ? _page?.runJavaScriptReturningResult(WebBackDispatcher.script) : null,
    canGoBack: () async => await _page?.canGoBack() ?? false,
    goBack: () async => _page?.goBack(),
    leave: () => _leave(),
    isActive: () => mounted,
  );

  Future<WebBackOutcome> _back(Future<void> Function() leave) {
    _leave = leave;
    return _backs.press();
  }

  Future<T?> _ask<T>(String text, {bool cancel = false, T Function()? yes}) async {
    if (!mounted) return null;
    return showDialog<T>(
      context: context,
      builder: (context) => AlertDialog(
        content: SingleChildScrollView(child: Text(text)),
        actions: [
          if (cancel) TextButton(onPressed: () => Navigator.pop(context), child: const Text('取消')),
          FilledButton(onPressed: () => Navigator.pop(context, yes?.call()), child: const Text('好')),
        ],
      ),
    );
  }

  /// 取消時頁面拿到的是空字，不是 null：外掛只收文字。頁面用 `if (答案)` 判斷就兩種都對。
  Future<String> _prompt(JavaScriptTextInputDialogRequest request) async {
    if (!mounted) return '';
    final answer = await showDialog<String>(
      context: context,
      builder: (_) => _Prompt(text: request.message, value: request.defaultText ?? ''),
    );
    return answer ?? '';
  }

  @override
  Widget build(BuildContext context) {
    final page = _page;
    if (page == null || _failed) {
      return _Lost(
        text: _failed ? '這一頁沒有開起來' : '這一頁關掉了',
        onAgain: () {
          _close();
          setState(_open);
        },
      );
    }
    return LayoutBuilder(
      builder: (context, box) {
        _fit(box.maxHeight);
        return WebViewWidget(key: ObjectKey(page), controller: page, gestureRecognizers: widget.gestureRecognizers);
      },
    );
  }
}

class _Prompt extends StatefulWidget {
  const _Prompt({required this.text, required this.value});

  final String text;
  final String value;

  @override
  State<_Prompt> createState() => _PromptState();
}

class _PromptState extends State<_Prompt> {
  late final _input = TextEditingController(text: widget.value)
    ..selection = TextSelection(baseOffset: 0, extentOffset: widget.value.length);

  @override
  void dispose() {
    _input.dispose();
    super.dispose();
  }

  void _done() => Navigator.pop(context, _input.text);

  @override
  Widget build(BuildContext context) => AlertDialog(
    content: SingleChildScrollView(
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(widget.text),
          const SizedBox(height: 12),
          TextField(controller: _input, autofocus: true, onSubmitted: (_) => _done()),
        ],
      ),
    ),
    actions: [
      TextButton(onPressed: () => Navigator.pop(context), child: const Text('取消')),
      FilledButton(onPressed: _done, child: const Text('好')),
    ],
  );
}

class _Lost extends StatelessWidget {
  const _Lost({required this.text, required this.onAgain});

  final String text;
  final VoidCallback onAgain;

  @override
  Widget build(BuildContext context) => Center(
    child: Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        Text(text, style: TextStyle(color: DshColors.of(context).textTertiary)),
        TextButton(onPressed: onAgain, child: const Text('重新打開')),
      ],
    ),
  );
}

/// 有標題列的一整頁內嵌網頁。返回鍵先收頁面裡開著的東西。
class WebPage extends StatefulWidget {
  const WebPage({super.key, required this.title, required this.source, this.controller, this.onMessage, this.onReady});

  final String title;
  final WebSource source;
  final WebShellController? controller;
  final void Function(String message)? onMessage;
  final VoidCallback? onReady;

  @override
  State<WebPage> createState() => _WebPageState();
}

class _WebPageState extends State<WebPage> {
  final _own = WebShellController();
  WebShellController get _shell => widget.controller ?? _own;

  @override
  Widget build(BuildContext context) => PopScope(
    canPop: false,
    onPopInvokedWithResult: (popped, _) {
      if (!popped) unawaited(_shell.back(() async => Navigator.of(context).pop()));
    },
    // 鍵盤打開時 Scaffold 會把這一塊縮短，網頁自己把正在打字的那格捲進畫面。
    child: Scaffold(
      appBar: AppBar(title: Text(widget.title)),
      body: SafeArea(
        top: false,
        child: WebShell(
          source: widget.source,
          controller: _shell,
          onMessage: widget.onMessage,
          onReady: widget.onReady,
        ),
      ),
    ),
  );
}
