import 'package:flutter_test/flutter_test.dart';
import 'package:buddy_app/chat/rows.dart';

import 'fake_link.dart';

void main() {
  test('換日插一次日期；時間往回跳不重複畫', () {
    final a = DateTime(2026, 12, 17, 23, 59), b = DateTime(2026, 12, 18, 0, 1);
    final rows = buildRows([her(1, 'a', at: a), her(2, 'b', at: b), her(3, 'c', at: a)], typing: true);
    expect(rows.map((r) => r.key), ['day:2026-12-17', 'k1', 'day:2026-12-18', 'k2', 'k3', 'typing']);
    expect(rows.last.stable, isFalse);
    expect(rows.map((r) => r.key).toSet(), hasLength(rows.length), reason: '列表要求 key 不重複');
  });

  test('連續幾則只有第一則有頭像', () {
    final rows = buildRows([her(1, 'a'), her(2, 'b')], typing: false).whereType<HerRow>().toList();
    expect([for (final r in rows) r.first], [true, false]);
  });

  test('日期的說法', () {
    final now = DateTime(2026, 1, 1, 0, 5);
    expect(dayLabel(DateTime(2026, 1, 1), now: now), '今天');
    expect(dayLabel(DateTime(2025, 12, 31, 23), now: now), '昨天');
    expect(dayLabel(DateTime(2025, 12, 30), now: now), '2025 年 12 月 30 日（二）');
    expect(timeLabel(DateTime(2026, 1, 1, 9, 5)), '09:05');
  });
}
