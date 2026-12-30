import 'package:flutter/material.dart';

import '../link/link.dart';
import '../settings/float_settings.dart';
import '../settings/phone_settings.dart';
import '../settings/receive_settings.dart';
import '../settings/settings_page.dart';

/// 第一次配對好：要不要開哪些，開了會怎樣。每一列和設定頁同一份，所以在這裡開了，那邊也是開的。
class StartPage extends StatelessWidget {
  const StartPage({super.key, required this.model, required this.onDone});

  final LinkModel model;
  final VoidCallback onDone;

  @override
  Widget build(BuildContext context) {
    final words = Theme.of(context).textTheme.bodyMedium;
    return Scaffold(
      appBar: AppBar(title: const Text('配對好了')),
      body: SafeArea(
        child: Column(
          children: [
            Expanded(
              child: ListenableBuilder(
                listenable: model,
                builder: (context, _) => ListView(
                  padding: const EdgeInsets.only(bottom: 16),
                  children: [
                    Padding(
                      padding: const EdgeInsets.fromLTRB(16, 8, 16, 0),
                      child: Text('要不要開下面這些，都由你決定。不開也能聊天，之後在右上角的「設定」隨時能改。', style: words),
                    ),
                    ReceiveSettings(model: model, title: const SettingsSection('收得到TA的訊息'), quiet: false),
                    ...phoneSettings(context, model, const SettingsSection('TA看得到我的手機')),
                    if (model.info.can('phone'))
                      Padding(
                        padding: const EdgeInsets.fromLTRB(16, 4, 16, 0),
                        child: Text('開給TA看的，會先到你的電腦，再送到TA用的模型，跟平常聊天一樣。別人傳給你的通知也包含在內。', style: words),
                      ),
                    ...floatSettings(context, model, const SettingsSection('在別的 App 裡')),
                  ],
                ),
              ),
            ),
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 8, 16, 12),
              child: SizedBox(
                width: double.infinity,
                child: FilledButton(onPressed: onDone, child: const Text('好了，去找TA')),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
