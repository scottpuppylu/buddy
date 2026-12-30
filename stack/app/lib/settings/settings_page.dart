import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/rows.dart';
import '../link/link.dart';
import '../link/unlock.dart';
import '../room/settings.dart';
import '../theme/theme.dart';
import 'float_settings.dart';
import 'phone_settings.dart';
import 'receive_settings.dart';
import 'update_sheet.dart';

/// 設定：一直連著、通知、電池、連線狀態、解除配對。
class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key, required this.model});

  final LinkModel model;

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> {
  bool _busy = false;

  LinkBackend get backend => widget.model.backend;

  /// 關掉也要先解鎖一次，不然別人拿到手機先關掉就好了。
  Future<void> _askUnlock(bool on) async {
    if (_busy) return;
    setState(() => _busy = true);
    final passed = on || await unlockFirst(context, backend, '關掉之前，先確認是你');
    if (passed) await backend.setAskUnlock(on);
    if (mounted) setState(() => _busy = false);
  }

  Future<void> _unpair() async {
    final clear = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('解除配對？'),
        content: const Text('這支手機會忘掉金鑰，之後要重新掃 QR 碼。電腦上的對話不會受影響。'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context), child: const Text('取消')),
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('解除，留著對話')),
          TextButton(
            onPressed: () => Navigator.pop(context, true),
            style: TextButton.styleFrom(foregroundColor: DshColors.of(context).danger),
            child: const Text('解除，對話也刪掉'),
          ),
        ],
      ),
    );
    if (clear == null || !mounted) return;
    final navigator = Navigator.of(context);
    await backend.unpair(clear: clear);
    if (navigator.mounted) navigator.popUntil((route) => route.isFirst);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('設定')),
    body: ListenableBuilder(
      listenable: widget.model,
      builder: (context, _) {
        final info = widget.model.info;
        final seen = info.lastContact;
        return ListView(
          children: [
            ReceiveSettings(model: widget.model, title: const SettingsSection('收訊息')),
            ...phoneSettings(context, widget.model, const SettingsSection('TA看得到我的手機')),
            ...floatSettings(context, widget.model, const SettingsSection('在別的 App 裡')),
            ...roomSettings(context, widget.model, const SettingsSection('房間')),
            const SettingsSection('安全'),
            SwitchListTile(
              title: const Text('先解鎖再同意'),
              subtitle: const Text('按「照這樣做」之前，先用指紋、臉或螢幕鎖確認是你。手機沒設螢幕鎖就不會問。'),
              value: info.askUnlock,
              onChanged: _busy ? null : (on) => unawaited(_askUnlock(on)),
            ),
            const SettingsSection('連線'),
            ListTile(
              title: Text(linkStatusText(info.status)),
              subtitle: Text(
                [
                  if (info.address.isNotEmpty) info.address,
                  if (seen != null) '上次連上：${dayLabel(seen)} ${timeLabel(seen)}',
                ].join('\n'),
              ),
              trailing: info.status == LinkStatus.connected
                  ? null
                  : TextButton(onPressed: () => unawaited(backend.retryNow()), child: const Text('現在再試')),
            ),
            ListTile(
              title: Text('解除配對', style: TextStyle(color: DshColors.of(context).danger)),
              onTap: () => unawaited(_unpair()),
            ),
            const SettingsSection('關於'),
            if (info.version.isNotEmpty)
              ListTile(
                title: Text('版本 ${info.version}'),
                subtitle: switch (info.newer) {
                  final app? => Text('有新版 ${app.version}（${formatSize(app.size)}）'),
                  null => info.can('update') ? const Text('已經是最新的。') : null,
                },
                trailing: info.newer == null ? null : const Icon(AppIcons.checkUpdate),
                onTap: info.newer == null ? null : () => unawaited(showUpdateSheet(context, widget.model)),
              ),
            ListTile(
              title: const Text('開源授權'),
              subtitle: const Text('這個 App 有用到 DSH Go（AGPL-3.0）和 ntfy（Apache-2.0）等開源程式。'),
              onTap: () => showLicensePage(context: context),
            ),
          ],
        );
      },
    ),
  );
}

String linkStatusText(LinkStatus status) => switch (status) {
  LinkStatus.connected => '已連線',
  LinkStatus.connecting => '連線中',
  LinkStatus.offline => '連不上電腦',
  LinkStatus.rejected => '電腦說這支手機沒有配對',
  LinkStatus.unpaired => '還沒有配對',
};

class SettingsSection extends StatelessWidget {
  const SettingsSection(this.label, {super.key});

  final String label;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.fromLTRB(16, 20, 16, 4),
    child: Text(
      label,
      style: Theme.of(context).textTheme.labelLarge?.copyWith(color: Theme.of(context).colorScheme.primary),
    ),
  );
}
