import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/web/page_server.dart';
import 'package:buddy_app/web/web_back.dart';
import 'package:buddy_app/web/web_shell.dart';

void main() {
  Future<HttpClientResponse> ask(Uri url, {String method = 'GET'}) async =>
      (await HttpClient().openUrl(method, url)).close();

  test('小網站：只給清單內的檔、要對的字串、只收 GET 和 HEAD，而且不准頁面連外', () async {
    final server = await PageServer.start({
      'app/index.html': () => utf8.encode('嗨'),
      'pack/a.json': () => utf8.encode('{}'),
    });
    addTearDown(server.close);
    final page = server.url('app/index.html', query: {'a': 'b'});
    expect(page.host, '127.0.0.1');
    final ok = await ask(page);
    expect(ok.statusCode, 200);
    expect(await utf8.decodeStream(ok), '嗨');
    expect(ok.headers.value('content-security-policy'), allOf(contains("connect-src 'self'"), isNot(contains('http'))));
    expect((await ask(page, method: 'HEAD')).statusCode, 200);
    expect((await ask(server.url('pack/a.json'))).headers.contentType?.mimeType, 'application/json');
    final token = page.pathSegments.first;
    for (final bad in [
      page.replace(path: '/app/index.html'),
      page.replace(path: '/${token.substring(1)}A/app/index.html'),
      page.replace(path: '/$token'),
      page.replace(path: '/$token/app/other.js'),
      page.replace(path: '/$token/app/%2e%2e%2fpack/a.json'),
      page.replace(path: '/$token/pack/a.json/'),
    ]) {
      expect((await ask(bad)).statusCode, 404, reason: '$bad');
    }
    expect((await ask(page, method: 'POST')).statusCode, 404);
    final other = await PageServer.start({});
    addTearDown(other.close);
    expect(other.url('a').pathSegments.first, isNot(token));
  });

  test('去別的網址：自己這頁照走，外面交給瀏覽器，手機自己的別的埠和怪網址不去', () {
    final page = Uri.parse('http://127.0.0.1:4000/t/app/index.html');
    expect(webNavigation(page, 'http://127.0.0.1:4000/t/app/index.html#a'), WebNavigation.stay);
    expect(webNavigation(page, 'https://example.com/a'), WebNavigation.external);
    for (final no in [
      'http://127.0.0.1:4001/',
      'http://localhost:4000/',
      'intent://x',
      'file:///sdcard/a',
      'javascript:1',
      'about:blank',
      'buddy://pair?x',
    ]) {
      expect(webNavigation(page, no), WebNavigation.block, reason: no);
    }
    expect(webNavigation(const WholePage('').url, 'https://page.buddy.invalid/#a'), WebNavigation.stay);
  });

  test('整頁文字：不准連外那行在頁面自己的東西前面', () {
    for (final html in ['<!doctype html><html><HEAD lang="zh"><script>1</script></HEAD></html>', '<p>沒有 head</p>']) {
      final out = WholePage(html).guarded;
      expect(
        out.indexOf('Content-Security-Policy'),
        lessThan(out.contains('<script>') ? out.indexOf('<script>') : out.indexOf('<p>')),
      );
    }
  });

  test('返回一次一步：頁面先收、再上一頁、再離開；卡住的頁面不會把人關在裡面', () async {
    var layers = 2, history = 1;
    final went = <String>[];
    var alive = true;
    WebBackDispatcher make(Future<Object?>? Function() ask) => WebBackDispatcher(
      askPage: ask,
      canGoBack: () async => history > 0,
      goBack: () async => history--,
      leave: () async => went.add('leave'),
      isActive: () => alive,
      answerTimeout: const Duration(milliseconds: 20),
    );
    final backs = make(() async => layers > 0 ? '${layers-- > 0}' : false);
    final steps = await Future.wait([for (var i = 0; i < 4; i++) backs.press()]);
    expect(steps, [WebBackOutcome.page, WebBackOutcome.page, WebBackOutcome.history, WebBackOutcome.leave]);
    expect(await make(() => Completer<Object?>().future).press(), WebBackOutcome.leave);
    expect(await make(() => Future.error('x')).press(), WebBackOutcome.leave);
    alive = false;
    expect(await make(() => null).press(), WebBackOutcome.dropped);
    expect(went, hasLength(3));
  });
}
