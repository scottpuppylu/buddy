// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/web/web_back.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: the page answers true or false through window.xlBack instead of DSH Web's named steps.
import 'dart:async';

/// 一次返回去了哪裡：頁面自己收了一層、回上一頁、離開、或頁面已經不在。
enum WebBackOutcome { page, history, leave, dropped }

/// 返回鍵一次一步：先問頁面有沒有開著的東西（`window.xlBack()` 回 true 就是它收掉了），
/// 再回網頁的上一頁，都沒有才離開。連按時一次做完再做下一次，不會兩次都關同一個。
class WebBackDispatcher {
  WebBackDispatcher({
    required this.askPage,
    required this.canGoBack,
    required this.goBack,
    required this.leave,
    required this.isActive,
    this.answerTimeout = const Duration(seconds: 2),
  });

  static const script = 'window.xlBack ? window.xlBack() === true : false';

  /// 在頁面裡跑 [script]；頁面還沒好就回 null。
  final Future<Object?>? Function() askPage;
  final Future<bool> Function() canGoBack;
  final Future<void> Function() goBack;
  final Future<void> Function() leave;
  final bool Function() isActive;

  /// 頁面卡住不回答，最多等這麼久，照樣往外走。
  final Duration answerTimeout;

  Future<void> _last = Future<void>.value();

  Future<WebBackOutcome> press() {
    final done = _last.then((_) => _step());
    _last = done.then<void>((_) {}, onError: (_) {});
    return done;
  }

  Future<WebBackOutcome> _step() async {
    if (!isActive()) return WebBackOutcome.dropped;
    if (askPage() case final asked?) {
      Object? answer;
      try {
        answer = await asked.timeout(answerTimeout);
      } catch (_) {
        // 沒回答，或頁面不能跑：當成它沒有東西要收。
      }
      if (answer == true || answer == 'true') return WebBackOutcome.page;
      if (!isActive()) return WebBackOutcome.dropped;
    }
    var history = false;
    try {
      history = await canGoBack();
    } catch (_) {}
    if (!isActive()) return WebBackOutcome.dropped;
    if (history) {
      await goBack();
      return WebBackOutcome.history;
    }
    await leave();
    return WebBackOutcome.leave;
  }
}
