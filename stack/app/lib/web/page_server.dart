// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/companion/companion_server.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: serves an exact list of files given by the caller instead of the companion's asset and pack folders; sends a content policy that keeps the page off the network.
import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

const _contentTypes = {
  'html': 'text/html; charset=utf-8',
  'js': 'text/javascript; charset=utf-8',
  'css': 'text/css; charset=utf-8',
  'json': 'application/json; charset=utf-8',
  'frag': 'text/plain; charset=utf-8',
  'vert': 'text/plain; charset=utf-8',
  'wasm': 'application/wasm',
  'png': 'image/png',
  'jpg': 'image/jpeg',
  'jpeg': 'image/jpeg',
  'webp': 'image/webp',
  'svg': 'image/svg+xml',
  'wav': 'audio/wav',
  'mp3': 'audio/mpeg',
};

/// 內嵌網頁只能用自己帶來的東西：[own] 是頁面自己的來源，沒有就連自己也不連。
String pagePolicy({String own = ''}) => [
  "default-src $own data: blob:",
  "script-src $own 'unsafe-inline' 'unsafe-eval' blob:",
  "style-src $own 'unsafe-inline'",
  "connect-src $own data: blob:",
  "frame-src 'none'",
  "object-src 'none'",
  "form-action 'none'",
  "base-uri 'none'",
].join('; ');

/// 開在 127.0.0.1 隨機埠的一小份網站，只給自己的網頁元件看。手機上別的 App 也連得到這個埠，
/// 所以每個網址都要帶這次才有的隨機字串，而且只給 [files] 列出來的檔。
class PageServer {
  PageServer._(this._server, this._token, this._files);

  /// [files]：頁面要的路徑（`app/index.html`）對應怎麼拿到內容。
  static Future<PageServer> start(Map<String, FutureOr<List<int>> Function()> files) async {
    final random = Random.secure();
    final token = base64Url.encode(List.generate(24, (_) => random.nextInt(256))).replaceAll('=', '');
    final server = await HttpServer.bind(InternetAddress.loopbackIPv4, 0);
    return PageServer._(server, token, files).._listen();
  }

  final HttpServer _server;
  final String _token;
  final Map<String, FutureOr<List<int>> Function()> _files;
  final _requests = <Future<void>>{};
  Future<void>? _closing;

  Uri url(String path, {Map<String, String> query = const {}}) => Uri(
    scheme: 'http',
    host: '127.0.0.1',
    port: _server.port,
    pathSegments: [_token, ...path.split('/')],
    queryParameters: query.isEmpty ? null : query,
  );

  /// 等還在讀的檔也結束，才算關好。
  Future<void> close() => _closing ??= () async {
    await _server.close(force: true);
    await Future.wait(List.of(_requests));
  }();

  void _listen() {
    _server.listen((request) {
      late final Future<void> pending;
      pending = _handle(request)
          .catchError((Object _) {
            // 頁面看到一半就關了。
          })
          .whenComplete(() => _requests.remove(pending));
      _requests.add(pending);
    });
  }

  Future<void> _handle(HttpRequest request) async {
    final response = request.response;
    List<String> segments;
    try {
      segments = request.uri.pathSegments;
    } on FormatException {
      segments = const [];
    }
    final get = request.method == 'GET';
    final file = segments.length > 1 && _same(segments.first, _token) && !segments.any((s) => s.contains('/'))
        ? _files[segments.skip(1).join('/')]
        : null;
    if (file == null || !get && request.method != 'HEAD') {
      response.statusCode = HttpStatus.notFound;
      return response.close();
    }
    final data = await file();
    final type = _contentTypes[segments.last.split('.').last.toLowerCase()];
    response.headers
      ..set(HttpHeaders.contentTypeHeader, type ?? 'application/octet-stream')
      ..set('X-Content-Type-Options', 'nosniff')
      ..set('Content-Security-Policy', pagePolicy(own: "'self'"))
      ..set('Referrer-Policy', 'no-referrer')
      ..set(HttpHeaders.cacheControlHeader, 'no-store');
    response.contentLength = data.length;
    if (get) response.add(data);
    await response.close();
  }
}

/// 不會在第一個不同的字就停下來的比對。
bool _same(String a, String b) {
  if (a.length != b.length) return false;
  var difference = 0;
  for (var i = 0; i < a.length; i++) {
    difference |= a.codeUnitAt(i) ^ b.codeUnitAt(i);
  }
  return difference == 0;
}
