import 'dart:async';

import 'package:flutter/material.dart';

import '../chat/rows.dart';
import '../common/ask_again.dart';
import '../link/link.dart';
import '../pages/open_page.dart';
import '../theme/theme.dart';

/// TA看得到我的手機：通知、正在用的 App、相簿、行事曆。都要他在手機上開權限；一顆開關全部先停。
List<Widget> phoneSettings(BuildContext context, LinkModel model, Widget title) {
  final phone = model.info.phone;
  if (!model.info.can('phone')) return const [];
  final label = appLabel(context, model);
  Widget row(PhoneSight what, String name, String on, String off) {
    final open = phone.sees(what);
    return ListTile(
      title: Text(name),
      subtitle: Text(open ? on : off),
      trailing: Icon(open ? AppIcons.selected : AppIcons.disclosure),
      onTap: () => unawaited(_allow(context, model, what, open: open)),
    );
  }

  return [
    title,
    SwitchListTile(
      title: const Text('先不要給TA看手機'),
      subtitle: Text(phone.paused ? '下面這幾樣都停了，停著的時候發生的事TA不會知道。' : '下面開著的，TA都會知道，要不要提由TA決定。送到你的電腦，跟聊天一樣給TA讀。'),
      value: phone.paused,
      onChanged: (on) => unawaited(model.backend.pausePhone(on)),
    ),
    row(PhoneSight.notices, '別的 App 的通知給TA看', '別的 App 來的通知TA都知道。驗證碼在手機上就先遮掉，不會送出去。', '還沒開。點這裡到手機設定，打開$label的通知存取權。'),
    row(PhoneSight.usage, '正在用的 App', 'TA知道你在用哪個 App、用了多久，看不到裡面的畫面。', '還沒開。點這裡到手機設定，打開$label的使用情況存取權。'),
    row(PhoneSight.photos, '相簿', 'TA想看的時候會看最近的照片，不會改也不會刪。', '還沒開。點這裡允許看相片。'),
    row(PhoneSight.calendar, '行事曆', 'TA想知道的時候會看接下來的行程，不會改也不會刪。', '還沒開。點這裡允許看行事曆。'),
    if (phone.notices || phone.usage)
      ListTile(
        title: const Text('挑不要給TA看的 App'),
        subtitle: Text(phone.skipped == 0 ? '現在全部都給。' : '${phone.skipped} 個不給，它們的通知和使用時間都不送。'),
        trailing: const Icon(AppIcons.disclosure),
        onTap: () => unawaited(
          Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => SkipAppsPage(backend: model.backend))),
        ),
      ),
    if (phone.notices && model.info.can('phone_muted'))
      ListTile(
        title: const Text('TA自己關掉的通知'),
        subtitle: const Text('哪個 App、哪個人不用再跟TA說，TA會自己決定。點這裡看有哪些，也能改回來。'),
        trailing: const Icon(AppIcons.disclosure),
        onTap: () => unawaited(
          Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => MutedAppsPage(backend: model.backend))),
        ),
      ),
  ];
}

/// 要去手機設定的那兩個，先說在那一頁要做什麼。
Future<void> _allow(BuildContext context, LinkModel model, PhoneSight what, {required bool open}) async {
  final page = what == PhoneSight.notices || what == PhoneSight.usage;
  if (page && !open) {
    final go = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(what == PhoneSight.notices ? '讓TA看得到通知' : '讓TA知道你在用哪個 App'),
        content: Text('會打開手機設定，把${appLabel(context, model)}那一項打開，再回來這裡。\n\n如果那一項是灰的、說「受限制的設定」：先點它一下，再到手機設定的「應用程式」找到${appLabel(context, model)}，按右上角的三個點，選「解除受限制的設定」（有的手機寫「允許」），回來就能開。'),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('先不要')),
          TextButton(onPressed: () => Navigator.pop(context, true), child: const Text('去打開')),
        ],
      ),
    );
    if (go != true) return;
  }
  await model.backend.allowPhone(what);
}

/// TA決定不用再聽的（整個 App，或只有一個人、一個群組；電腦記著）。通知照送照收，只是不主動跟TA說；他改回來，TA會知道。
class MutedAppsPage extends StatefulWidget {
  const MutedAppsPage({super.key, required this.backend});

  final LinkBackend backend;

  @override
  State<MutedAppsPage> createState() => _MutedAppsPageState();
}

class _MutedAppsPageState extends State<MutedAppsPage> {
  List<({String app, String say, int at})>? _apps;
  String? _say;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    unawaited(_ask());
  }

  /// 看現在有哪些；[back] 是要改回來的那一個。
  Future<void> _ask([String back = '']) async {
    setState(() {
      _busy = true;
      _say = null;
    });
    final reply = await widget.backend.call('phone_muted', {'back': back});
    if (!mounted) return;
    setState(() {
      _busy = false;
      _say = reply['ok'] == true ? null : sayOf(reply);
      if (reply['apps'] case final List<Object?> apps) {
        _apps = [
          for (final one in apps)
            if (one case {'app': final String app, 'at': final int at})
              (app: app, say: one['say'] is String ? one['say']! as String : app, at: at),
        ];
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final apps = _apps;
    return Scaffold(
      appBar: AppBar(title: const Text('TA自己關掉的通知')),
      body: apps == null || _say != null
          ? AskAgain(say: _say, onAgain: () => unawaited(_ask()))
          : ListView(
              children: [
                Padding(
                  padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
                  child: Text(
                    apps.isEmpty
                        ? '現在沒有。哪個 App、哪個人或群組的通知TA覺得不用聽，會自己關掉，關了會列在這裡。'
                        : '這幾個的通知TA還是翻得到，只是不會主動跟TA說。改回來TA會知道。',
                    style: Theme.of(context).textTheme.bodyMedium,
                  ),
                ),
                for (final (:app, :say, :at) in apps)
                  ListTile(
                    key: ValueKey(app),
                    title: Text(say),
                    subtitle: Text('${dayLabel(DateTime.fromMillisecondsSinceEpoch(at * 1000))}關的'),
                    trailing: TextButton(onPressed: _busy ? null : () => unawaited(_ask(app)), child: const Text('改回來')),
                  ),
              ],
            ),
    );
  }
}

/// 一個 App 一個開關；開著就是給TA看。
class SkipAppsPage extends StatefulWidget {
  const SkipAppsPage({super.key, required this.backend});

  final LinkBackend backend;

  @override
  State<SkipAppsPage> createState() => _SkipAppsPageState();
}

class _SkipAppsPageState extends State<SkipAppsPage> {
  List<PhoneApp>? _apps;
  String _find = '';

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    final apps = await widget.backend.phoneApps();
    // 不給的排前面，其他照名稱。
    apps.sort((a, b) => a.skip == b.skip ? a.name.toLowerCase().compareTo(b.name.toLowerCase()) : (a.skip ? -1 : 1));
    if (mounted) setState(() => _apps = apps);
  }

  Future<void> _set(PhoneApp app, bool given) async {
    setState(() => _apps = [for (final one in _apps!) one.pkg == app.pkg ? (pkg: one.pkg, name: one.name, skip: !given) : one]);
    await widget.backend.skipApp(app.pkg, skip: !given);
  }

  @override
  Widget build(BuildContext context) {
    final apps = _apps?.where((app) => app.name.toLowerCase().contains(_find.toLowerCase())).toList();
    return Scaffold(
      appBar: AppBar(title: const Text('哪些 App 給TA看')),
      body: apps == null
          ? const Center(child: CircularProgressIndicator())
          : ListView.builder(
              itemCount: apps.length + 1,
              itemBuilder: (context, index) {
                if (index == 0) {
                  return Padding(
                    padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
                    child: TextField(
                      decoration: const InputDecoration(hintText: '找 App', prefixIcon: Icon(AppIcons.search)),
                      onChanged: (text) => setState(() => _find = text.trim()),
                    ),
                  );
                }
                final app = apps[index - 1];
                return SwitchListTile(
                  key: ValueKey(app.pkg),
                  title: Text(app.name),
                  value: !app.skip,
                  onChanged: (on) => unawaited(_set(app, on)),
                );
              },
            ),
    );
  }
}
