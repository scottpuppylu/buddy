import 'dart:async';

import 'package:flutter/material.dart';

import '../link/link.dart';
import '../pages/open_page.dart';
import '../theme/theme.dart';

/// TA在別的 App 裡：浮在畫面上、當手機助理。
List<Widget> floatSettings(BuildContext context, LinkModel model, Widget title) {
  final info = model.info;
  return [
    title,
    SwitchListTile(
      title: const Text('浮在別的 App 上'),
      subtitle: Text(
        info.hidden
            ? '今天先藏起來了，明天早上再出來。'
            : 'TA縮成小小一隻站在螢幕邊。點一下摸TA，點兩下說話，長按有更多。玩遊戲、看全螢幕影片、鎖著手機時TA會自己讓開。',
      ),
      value: info.floating,
      onChanged: (on) => unawaited(_float(context, model, on)),
    ),
    if (info.hidden)
      ListTile(title: const Text('現在就叫TA出來'), onTap: () => unawaited(model.backend.setFloating(true))),
    if (info.canAssist)
      ListTile(
        title: const Text('設成手機助理'),
        subtitle: Text(
          info.assistant ? '已經是TA了。長按電源鍵，或從螢幕下面的角落往內滑，就叫TA出來。' : '長按電源鍵就叫TA出來。會打開手機設定，在「數位助理應用程式」選${appLabel(context, model)}。',
        ),
        trailing: Icon(info.assistant ? AppIcons.selected : AppIcons.disclosure),
        onTap: () => unawaited(model.backend.openAssistantSettings()),
      ),
    if (info.assistant)
      SwitchListTile(
        title: const Text('叫TA時帶上這一頁的文字'),
        subtitle: const Text('打開後，TA出來時會拿到那一頁看得到的字，跟著你說的第一句一起傳。密碼和正在打的字不會拿。'),
        value: info.sharePage,
        onChanged: (on) => unawaited(model.backend.setSharePage(on)),
      ),
  ];
}

/// 權限在他打開這個開關時才要，先講為什麼。
Future<void> _float(BuildContext context, LinkModel model, bool on) async {
  if (on && !model.info.canFloat) {
    final go = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('讓TA站在別的 App 上面'),
        content: Text('要先到手機設定，在清單裡點${appLabel(context, model)}，把「重疊顯示於其他應用程式上方」打開（有的手機字不太一樣），再回來這裡。只用來放TA和TA的對話框，不會看別的 App 裡有什麼。不打開也能照常聊天。'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('先不要')),
          TextButton(onPressed: () => Navigator.pop(context, true), child: const Text('去打開')),
        ],
      ),
    );
    if (go != true) return;
  }
  await model.backend.setFloating(on);
}
