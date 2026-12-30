import 'package:flutter/material.dart';

import '../chat/rows.dart';
import '../common/brief_notice.dart';
import '../link/link.dart';
import '../theme/theme.dart';

/// 「今天 22:30」「明天 08:00」。
String quietLabel(DateTime until) =>
    '${DateUtils.isSameDay(until, DateTime.now()) ? '' : '明天 '}${timeLabel(until)}';

/// 現在別吵我：選多久；已經開著就可以提早結束。選好馬上生效。
Future<void> showQuietSheet(BuildContext context, LinkModel model) async {
  final now = DateTime.now();
  final on = model.info.quiet;
  final morning = DateTime(now.year, now.month, now.day + (now.hour < 8 ? 0 : 1), 8);
  final choice = await showModalBottomSheet<({DateTime? until, bool ask})>(
    context: context,
    isScrollControlled: true,
    builder: (context) {
      void pick(DateTime? until, {bool ask = false}) => Navigator.pop(context, (until: until, ask: ask));
      return SafeArea(
        top: false,
        child: SingleChildScrollView(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              ListTile(
                title: Text(on == null ? '現在別吵我' : '安靜到 ${quietLabel(on)}'),
                subtitle: const Text('TA傳的照樣收得到，只是手機不響。TA也會知道你在忙。'),
              ),
              if (on != null)
                ListTile(
                  leading: const Icon(AppIcons.notificationsOn),
                  title: const Text('可以吵我了'),
                  onTap: () => pick(null),
                ),
              for (final (label, until) in [
                ('30 分鐘', now.add(const Duration(minutes: 30))),
                ('1 小時', now.add(const Duration(hours: 1))),
                ('3 小時', now.add(const Duration(hours: 3))),
                ('到早上 8 點', morning),
              ])
                ListTile(title: Text(label), onTap: () => pick(until)),
              ListTile(
                title: const Text('自己選到幾點'),
                trailing: const Icon(AppIcons.disclosure, size: 16),
                onTap: () => pick(null, ask: true),
              ),
              const SizedBox(height: 8),
            ],
          ),
        ),
      );
    },
  );
  if (choice == null || !context.mounted) return;
  var until = choice.until;
  if (choice.ask) {
    final time = await showTimePicker(
      context: context,
      helpText: '安靜到幾點',
      initialTime: TimeOfDay.fromDateTime(now.add(const Duration(hours: 2))),
    );
    if (time == null || !context.mounted) return;
    until = DateTime(now.year, now.month, now.day, time.hour, time.minute);
    if (!until.isAfter(DateTime.now())) until = DateTime(now.year, now.month, now.day + 1, time.hour, time.minute);
  }
  await model.backend.setQuiet(until);
  if (context.mounted) showBriefNotice(context, until == null ? '好，有新訊息會響。' : '好，安靜到 ${quietLabel(until)}。');
}
