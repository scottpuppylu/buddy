import 'dart:async';

import 'package:flutter/material.dart';

import '../link/link.dart';
import '../theme/theme.dart';
import 'quiet_sheet.dart';

/// 收訊息：一直連著、響不響、別吵我、省電。設定頁和第一次打開的那一頁共用。
class ReceiveSettings extends StatefulWidget {
  const ReceiveSettings({super.key, required this.model, required this.title, this.quiet = true});

  final LinkModel model;
  final Widget title;

  /// 要不要放「現在別吵我」。
  final bool quiet;

  @override
  State<ReceiveSettings> createState() => _ReceiveSettingsState();
}

class _ReceiveSettingsState extends State<ReceiveSettings> {
  bool _busy = false;

  LinkBackend get backend => widget.model.backend;

  Future<void> _alwaysOn(bool on) async {
    if (_busy) return;
    setState(() => _busy = true);
    final why = await backend.setAlwaysOn(on);
    if (!mounted) return;
    setState(() => _busy = false);
    if (why != null) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(why == 'permission' ? '要先允許通知，才能一直連著' : '手機沒有讓它啟動，等一下再試')),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final info = widget.model.info;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        widget.title,
        SwitchListTile(
          title: const Text('一直連著'),
          subtitle: const Text('打開後，沒開 App 也收得到訊息。通知列會留一則不出聲的通知。'),
          value: info.alwaysOn,
          onChanged: _busy ? null : (on) => unawaited(_alwaysOn(on)),
        ),
        ListTile(
          title: const Text('TA傳訊息時響不響'),
          subtitle: Text(info.notifications ? '會響。鎖定畫面不顯示內容。要改聲音，點這裡。' : '不會響，手機還沒允許。點這裡允許。'),
          trailing: Icon(info.notifications ? AppIcons.notificationsOn : AppIcons.notificationsOff),
          onTap: () => unawaited(info.notifications ? backend.openNotificationSettings() : backend.requestNotifications()),
        ),
        if (widget.quiet && info.can('quiet'))
          ListTile(
            title: const Text('現在別吵我'),
            subtitle: Text(switch (info.quiet) {
              final until? => '安靜到 ${quietLabel(until)}，訊息照收。點這裡可以提早結束。',
              null => '選一段時間手機不響，訊息照收，TA也會知道。',
            }),
            trailing: Icon(info.quiet == null ? AppIcons.disclosure : AppIcons.notificationsOff),
            onTap: () => unawaited(showQuietSheet(context, widget.model)),
          ),
        ListTile(
          title: const Text('不受省電限制'),
          subtitle: Text(info.batteryExempt ? '已允許。' : '沒有允許時，手機放著不動可能會晚一點才收到。'),
          trailing: Icon(info.batteryExempt ? AppIcons.selected : AppIcons.lowPower),
          onTap: info.batteryExempt ? null : () => unawaited(backend.requestBatteryExemption()),
        ),
      ],
    );
  }
}
