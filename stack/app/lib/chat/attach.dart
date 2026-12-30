// PlusKey, the panel's tiles and the tray (with its remove badge) copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/chat/widgets/attachments.dart and plus_panel.dart (picker calls from lib/state/attachments.dart)
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: no context ring, long press, generation labels, plugins or desktop paste; one tile colour; files stay on disk and are cleaned by the native side instead of being held in memory; words in Traditional Chinese.
import 'dart:async';
import 'dart:io';

import 'package:android_file_picker/android_file_picker.dart' show AndroidSAFOptions, FilePickerAndroidOptions;
import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:image_picker/image_picker.dart';

import '../common/edge_fade.dart';
import '../common/feel.dart';
import '../common/pressable.dart';
import '../link/link.dart';
import '../pages/image_page.dart';
import '../theme/squircle.dart';
import '../theme/theme.dart';
import 'files.dart';

/// 輸入框上的一個檔案；[file] 還沒有就是正在收。
class DraftFile {
  DraftFile(this.name);

  final String name;
  ChatFile? file;
}

/// 還沒送出的檔案。收進來就先複製、重新存過，原檔之後刪掉也送得出去。
class AttachDraft extends ChangeNotifier {
  AttachDraft(this._model, {required this.tell});

  /// 協定的上限：一則幾個。
  static const most = 8;

  final LinkModel _model;
  final void Function(String say) tell;
  final items = <DraftFile>[];
  bool _gone = false;

  bool get full => items.length >= most;
  int get room => most - items.length;

  /// 都收好了。
  bool get ready => items.every((item) => item.file != null);

  Future<void> add(List<Picked> picked) async {
    if (picked.length > room) tell('一次最多 $most 個，多的沒有放進來');
    final fresh = [for (final pick in picked.take(room)) (pick, DraftFile(pick.name))];
    if (fresh.isEmpty) return;
    items.addAll([for (final (_, item) in fresh) item]);
    notifyListeners();
    for (final (pick, item) in fresh) {
      final got = await _attach(pick);
      if (_gone) return;
      if (got.file case final file?) {
        _model.files.have({file.sha256: got.path});
        item.file = file;
      } else {
        // 他先按了 ✕ 的就不用講。
        if (items.remove(item)) tell('${pick.name}：${got.say}');
      }
      notifyListeners();
    }
  }

  Future<({ChatFile? file, String path, String say})> _attach(Picked pick) async {
    try {
      return await _model.backend.attach(pick.source, pick.name, mime: pick.mime);
    } on PlatformException {
      return (file: null, path: '', say: '這個檔案收不進來');
    }
  }

  void remove(DraftFile item) {
    if (items.remove(item)) notifyListeners();
  }

  /// 要送了：全部拿走，輸入框清空。
  List<ChatFile> take() {
    final files = [for (final item in items) ?item.file];
    items.clear();
    notifyListeners();
    return files;
  }

  /// 鍵盤貼進來的圖。
  Future<void> paste(KeyboardInsertedContent content) async {
    final data = content.data;
    if (data == null || data.isEmpty) return tell('這張貼不進來');
    if (full) return tell('一次最多 $most 個');
    final name = '貼上的圖.${content.mimeType.split('/').last}';
    final file = File('${Directory.systemTemp.path}/paste-${DateTime.now().microsecondsSinceEpoch}');
    await file.writeAsBytes(data);
    await add([(source: file.path, name: name, mime: content.mimeType)]);
  }

  /// 拍照時系統把 App 關掉過：拍好的那張補回來。
  Future<void> recover() async {
    try {
      final lost = await ImagePicker().retrieveLostData();
      if (!_gone && lost.files != null) await add(lost.files!.map(_photo).toList());
    } on Exception {
      // 沒有要補的，或這個平台沒有這件事。
    }
  }

  @override
  void dispose() {
    _gone = true;
    super.dispose();
  }
}

Picked _photo(XFile file) => (source: file.path, name: file.name, mime: file.mimeType);

/// 從相簿挑，最多 [room] 張。挑多張的上限至少要 2，只剩一個位置就改挑單張。
Future<List<Picked>> fromGallery(int room) async {
  final picker = ImagePicker();
  if (room > 1) return (await picker.pickMultiImage(limit: room, requestFullMetadata: false)).map(_photo).toList();
  final one = await picker.pickImage(source: ImageSource.gallery, requestFullMetadata: false);
  return [if (one != null) _photo(one)];
}

enum _Source { gallery, camera, files }

/// 打開「＋」的面板，選到的放進 [draft]。
Future<void> pickInto(BuildContext context, AttachDraft draft) async {
  final source = await showModalBottomSheet<_Source>(context: context, builder: (_) => const _PlusPanel());
  if (source == null) return;
  final picker = ImagePicker();
  try {
    // 位置資訊由原生端重新存圖時拿掉，這裡不要求看照片的完整資料，也就不用位置權限。
    final picked = switch (source) {
      _Source.gallery => await fromGallery(draft.room),
      _Source.camera => [
        ?switch (await picker.pickImage(source: ImageSource.camera, requestFullMetadata: false)) {
          final photo? => (source: photo.path, name: '拍的照片.jpg', mime: 'image/jpeg'),
          null => null,
        },
      ],
      _Source.files => [
        for (final file in await FilePicker.pickFiles(
          androidOptions: const FilePickerAndroidOptions(safOptions: AndroidSAFOptions(copyToCache: false)),
        ))
          (source: file.path ?? '${file.uri}', name: file.name, mime: null),
      ],
    };
    await draft.add(picked);
  } on PlatformException catch (error) {
    draft.tell(error.code.contains('camera_access') ? '手機沒讓 App 用相機，到系統設定允許後再試' : '沒打開，再試一次');
  }
}

class _PlusPanel extends StatelessWidget {
  const _PlusPanel();

  @override
  Widget build(BuildContext context) => SafeArea(
    top: false,
    child: Padding(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 20),
      child: Row(
        spacing: 8,
        children: [
          for (final (source, icon, label) in const [
            (_Source.gallery, AppIcons.gallery, '相簿'),
            (_Source.camera, AppIcons.camera, '拍照'),
            (_Source.files, AppIcons.files, '檔案'),
          ])
            Expanded(
              child: _PlusTile(icon: icon, label: label, onTap: () => Navigator.pop(context, source)),
            ),
        ],
      ),
    ),
  );
}

class _PlusTile extends StatelessWidget {
  const _PlusTile({required this.icon, required this.label, required this.onTap});

  final IconData icon;
  final String label;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Semantics(
      button: true,
      label: label,
      onTap: onTap,
      excludeSemantics: true,
      child: InkWell(
        onTap: onTap,
        customBorder: AppShape.card,
        child: Padding(
          padding: const EdgeInsets.symmetric(vertical: 10),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 60,
                height: 60,
                decoration: ShapeDecoration(
                  color: theme.colorScheme.primary.withValues(alpha: 0.12),
                  shape: Squircle.border(20),
                ),
                child: Icon(icon, size: 26, color: theme.colorScheme.primary),
              ),
              const SizedBox(height: 8),
              Text(label, maxLines: 1, overflow: TextOverflow.ellipsis, style: theme.textTheme.labelLarge),
            ],
          ),
        ),
      ),
    );
  }
}

/// 輸入框左邊的「＋」。放滿了是灰的。
class PlusKey extends StatelessWidget {
  const PlusKey({super.key, required this.onTap});

  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final enabled = onTap != null;
    return Semantics(
      button: true,
      enabled: enabled,
      label: '加圖片或檔案',
      excludeSemantics: true,
      onTap: onTap,
      child: Pressable(
        enabled: enabled,
        behavior: HitTestBehavior.translucent,
        child: InkResponse(
          onTap: enabled
              ? () {
                  Feel.tap();
                  onTap!();
                }
              : null,
          radius: 20,
          child: Container(
            width: 36,
            height: 36,
            decoration: BoxDecoration(color: scheme.onSurface.withValues(alpha: 0.06), shape: BoxShape.circle),
            child: Icon(AppIcons.add, size: 22, color: scheme.onSurface.withValues(alpha: enabled ? 1 : 0.38)),
          ),
        ),
      ),
    );
  }
}

/// 選好還沒送的，在文字上方排一排。
class AttachTray extends StatelessWidget {
  const AttachTray({super.key, required this.draft, required this.desk});

  final AttachDraft draft;
  final FileDesk desk;

  static const _tile = 56.0;

  @override
  Widget build(BuildContext context) {
    // 按 ✕ 收起來的途中，這裡還會再畫一次。
    final items = [...draft.items];
    return SizedBox(
      height: _tile + _overhang,
      child: HorizontalEdgeFade(
        child: ListView.separated(
          scrollDirection: Axis.horizontal,
          padding: EdgeInsets.zero,
          itemCount: items.length,
          separatorBuilder: (_, _) => const SizedBox(width: 8),
          itemBuilder: (context, i) => _Removable(
            key: ObjectKey(items[i]),
            label: '拿掉 ${items[i].name}',
            onRemove: () => draft.remove(items[i]),
            child: _body(context, items[i]),
          ),
        ),
      ),
    );
  }

  Widget _body(BuildContext context, DraftFile item) {
    final scheme = Theme.of(context).colorScheme;
    final file = item.file;
    if (file == null) {
      return Container(
        width: _tile,
        height: _tile,
        decoration: ShapeDecoration(color: scheme.onSurface.withValues(alpha: 0.06), shape: Squircle.border(12)),
        child: const Center(child: FileProgress(state: FileState(), size: 22)),
      );
    }
    if (file.kind != FileKind.image) return _FileTile(file: file);
    return Semantics(
      button: true,
      label: '圖片，點了放大',
      child: GestureDetector(
        onTap: () => unawaited(
          desk.push(
            ImagePage(
              desk: desk,
              images: [
                for (final other in draft.items)
                  if (other.file case final image? when image.kind == FileKind.image) image,
              ],
              start: draft.items.where((other) => other.file?.kind == FileKind.image).toList().indexOf(item),
            ),
          ),
        ),
        child: Squircle.clip(
          radius: 12,
          child: SizedBox.square(
            dimension: _tile,
            child: PictureBox(file: file, store: desk.store, width: _tile),
          ),
        ),
      ),
    );
  }
}

class _FileTile extends StatelessWidget {
  const _FileTile({required this.file});

  final ChatFile file;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    return Container(
      height: AttachTray._tile,
      constraints: const BoxConstraints(maxWidth: 200),
      padding: const EdgeInsets.symmetric(horizontal: 12),
      decoration: ShapeDecoration(color: scheme.onSurface.withValues(alpha: 0.06), shape: Squircle.border(12)),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        spacing: 10,
        children: [
          Icon(fileIcon(file.extension), size: 20, color: scheme.primary),
          Flexible(
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(file.name, maxLines: 1, overflow: TextOverflow.ellipsis, style: theme.textTheme.labelLarge),
                Text(
                  formatBytes(file.size),
                  maxLines: 1,
                  style: AppType.tabular(theme.textTheme.labelSmall!.copyWith(color: scheme.onSurfaceVariant)),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

/// How far the remove badge sticks out past a tray tile's corner.
const _overhang = 8.0;

class _Removable extends StatelessWidget {
  const _Removable({super.key, required this.child, required this.onRemove, required this.label});

  final Widget child;
  final VoidCallback onRemove;
  final String label;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    // The badge overhangs the tile's corner; the inset keeps all of it inside
    // the stack, so the whole circle is tappable.
    return Stack(
      children: [
        Padding(
          padding: const EdgeInsets.only(top: _overhang, right: _overhang),
          child: child,
        ),
        Positioned(
          top: 0,
          right: 0,
          child: Semantics(
            container: true,
            button: true,
            label: label,
            child: GestureDetector(
              onTap: onRemove,
              behavior: HitTestBehavior.opaque,
              child: Padding(
                padding: const EdgeInsets.all(4),
                child: Container(
                  width: 20,
                  height: 20,
                  decoration: BoxDecoration(
                    color: scheme.onSurface.withValues(alpha: 0.72),
                    shape: BoxShape.circle,
                    border: Border.all(color: scheme.surface, width: 1.5),
                  ),
                  child: Icon(AppIcons.close, size: 13, color: scheme.surface),
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }
}
