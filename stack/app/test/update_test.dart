import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/link/link.dart';

import 'app_test.dart' show open, settle;
import 'fake_link.dart';

final _hash = 'a' * 64;
LinkInfo _info({int code = 5, UpdateState update = const UpdateState()}) => LinkInfo(
  status: LinkStatus.connected,
  name: '夥伴',
  version: '0.2.0',
  code: 4,
  update: update,
  pc: PcInfo.of({
    'caps': ['update', 'blob_get'],
    'app': {'version': '0.3.0', 'code': code, 'size': 1000000, 'sha256': _hash, 'file': 'f_1'},
  }),
);

void main() {
  testWidgets('有新版才提示；按更新、看進度、斷線可以再試', (tester) async {
    final link = FakeLink(state: _info());
    await open(tester, link);
    await tester.tap(find.text('有新版 0.3.0，點這裡更新'));
    await settle(tester);
    await tester.tap(find.text('更新'));
    await settle(tester);
    expect(link.calls, contains('update'));
    link.put(_info(update: const UpdateState(phase: UpdatePhase.loading, got: 420000)));
    await settle(tester);
    expect(find.text('下載中 42%'), findsOneWidget);
    await tester.tap(find.text('不下載了'));
    expect(link.calls, contains('cancelUpdate'));
    link.put(
      _info(
        update: const UpdateState(phase: UpdatePhase.failed, say: '斷線了'),
      ),
    );
    await settle(tester);
    link.calls.clear();
    await tester.tap(find.text('再試一次'));
    expect(link.calls, contains('update'));
  });

  testWidgets('一樣新、比較舊、舊電腦都不提示；關掉後設定裡還找得到', (tester) async {
    final link = FakeLink(state: _info(code: 4));
    await open(tester, link);
    expect(find.textContaining('有新版'), findsNothing);
    link.put(_info());
    await settle(tester);
    await tester.tap(find.byTooltip('先不要'));
    await settle(tester);
    expect(find.textContaining('有新版'), findsNothing);
    await tester.tap(find.byTooltip('設定'));
    await settle(tester);
    await tester.scrollUntilVisible(find.text('版本 0.2.0'), 200);
    expect(find.text('有新版 0.3.0（1.0 MB）'), findsOneWidget);
  });
}
