// FileCard, its icon table and formatBytes copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/chat/widgets/attachments.dart (and lib/state/attachments.dart)
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: one neutral badge colour, a trailing mark for "not here yet / coming / more", words in Traditional Chinese. Getting the file, the pictures in the bubble and the menu are our own.
import 'dart:async';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../common/brief_notice.dart';
import '../common/feel.dart';
import '../link/link.dart';
import '../pages/image_page.dart';
import '../pages/text_page.dart';
import '../theme/squircle.dart';
import '../theme/theme.dart';
import 'message_menu.dart';
import 'voice_bubble.dart';
import 'voice_player.dart';

/// 泡泡裡的檔案要用到的東西：檔案在哪、交給誰、要翻的是哪幾張圖、怎麼開一頁。
class FileDesk {
  const FileDesk({
    required this.store,
    required this.backend,
    this.voice,
    required this.images,
    required this.push,
    this.told,
  });

  final FileStore store;
  final LinkBackend backend;
  /// 沒有的話語音就當一般檔案。
  final VoicePlayer? voice;

  /// 看圖時左右翻得到的全部圖片，舊的在前。
  final List<ChatFile> Function() images;
  final Future<void> Function(Widget page) push;

  /// 他對這個檔做了什麼（`photo`、`file`、`voice`、`keep`……）。是不是TA給的由外面看。
  final void Function(String what, ChatFile file)? told;

  /// 先確定手機上有，再拿去做 [deed]。要講的話由 [context] 的畫面講；做到了回 true。
  Future<bool> handle(BuildContext context, FileDeed deed, ChatFile file) async {
    final path = await store.want(file);
    if (path == null) {
      if (context.mounted) showBriefNotice(context, store.of(file.sha256).value.say);
      return false;
    }
    final done = await backend.handle(deed, file, path);
    if (done.say case final say? when context.mounted) showBriefNotice(context, say);
    if (done.ok) {
      told?.call(switch (deed) {
        FileDeed.save => 'keep',
        FileDeed.share => 'share',
        FileDeed.open => 'file',
      }, file);
    }
    return done.ok;
  }

  /// 圖片一次全部存起來，只講一句。
  Future<void> saveAll(BuildContext context, List<ChatFile> files) async {
    if (files.length == 1) {
      await handle(context, FileDeed.save, files.single);
      return;
    }
    var saved = 0;
    for (final file in files) {
      final path = await store.want(file);
      if (path == null || !(await backend.handle(FileDeed.save, file, path)).ok) continue;
      saved++;
      told?.call('keep', file);
    }
    if (!context.mounted) return;
    showBriefNotice(context, saved == files.length ? '$saved 個都存好了' : '存好 $saved 個，${files.length - saved} 個沒存成');
  }

  Future<void> openImage(ChatFile file) {
    final all = images();
    final at = all.indexWhere((image) => image.sha256 == file.sha256);
    return at < 0 ? push(ImagePage(desk: this, images: [file])) : push(ImagePage(desk: this, images: all, start: at));
  }

  /// 文字在 App 裡看，其他交給別的 App。
  Future<void> open(BuildContext context, ChatFile file, String path) async {
    if (file.readable) {
      told?.call('file', file);
      return push(TextPage(desk: this, file: file, path: path));
    }
    await handle(context, FileDeed.open, file);
  }

  /// 長按選單裡和檔案有關的幾列。
  List<MenuItem> menu(BuildContext context, List<ChatFile> files) => [
    MenuItem(
      icon: AppIcons.save,
      label: files.length > 1 ? '全部存到手機' : '存到手機',
      onTap: () => unawaited(saveAll(context, files)),
    ),
    if (files.length == 1)
      MenuItem(
        icon: AppIcons.shareFile,
        label: '分享檔案',
        onTap: () => unawaited(handle(context, FileDeed.share, files.single)),
      ),
  ];
}

String formatBytes(int bytes) {
  if (bytes < 1024) return '$bytes B';
  if (bytes < 1024 * 1024) return '${(bytes / 1024).round()} KB';
  final mb = bytes / (1024 * 1024);
  return '${mb < 10 ? mb.toStringAsFixed(1) : mb.round()} MB';
}

/// 一則訊息的全部檔案：圖片排在一起，其他一個一張卡。
class MessageFiles extends StatelessWidget {
  const MessageFiles({super.key, required this.files, required this.desk, required this.onMenu, this.end = false});

  final List<ChatFile> files;
  final FileDesk desk;
  final VoidCallback onMenu;

  /// 靠右（他自己傳的）。
  final bool end;

  @override
  Widget build(BuildContext context) {
    final images = [...files.where((file) => file.kind == FileKind.image)];
    final others = [...files.where((file) => file.kind != FileKind.image)];
    return Column(
      crossAxisAlignment: end ? CrossAxisAlignment.end : CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      spacing: 6,
      children: [
        if (images.isNotEmpty) _Pictures(images: images, desk: desk, onMenu: onMenu, end: end),
        for (final file in others)
          file.kind == FileKind.voice && desk.voice != null
              ? VoiceBubble(
                  key: ValueKey(file.sha256),
                  file: file,
                  store: desk.store,
                  voice: desk.voice!,
                  onMenu: onMenu,
                  onHear: () => desk.told?.call('voice', file),
                )
              : FileCard(key: ValueKey(file.sha256), file: file, desk: desk, onMenu: onMenu),
      ],
    );
  }
}

class _Pictures extends StatelessWidget {
  const _Pictures({required this.images, required this.desk, required this.onMenu, required this.end});

  final List<ChatFile> images;
  final FileDesk desk;
  final VoidCallback onMenu;
  final bool end;

  static const _gap = 4.0;

  /// 單張照原本的比例，太長太扁的裁一點。沒說多大的先給 4:3，圖來了不跳動。
  static Size _single(ChatFile file, double room) {
    final width = file.width ?? 0, height = file.height ?? 0;
    final ratio = (width > 0 && height > 0 ? width / height : 4 / 3).clamp(0.5, 2.2);
    final wide = math.min(room, 240.0);
    return ratio >= 1 ? Size(wide, wide / ratio) : Size(wide * math.max(ratio, 0.62), wide * math.max(ratio, 0.62) / ratio);
  }

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, constraints) {
      Widget tile(ChatFile file, Size size) => Semantics(
        button: true,
        label: '圖片，點了放大',
        child: GestureDetector(
          onTap: () {
            Feel.tap();
            unawaited(desk.openImage(file));
          },
          onLongPress: onMenu,
          child: ClipPath(
            clipper: const ShapeBorderClipper(shape: AppShape.card),
            child: SizedBox.fromSize(
              size: size,
              child: PictureBox(file: file, store: desk.store, width: size.width),
            ),
          ),
        ),
      );
      if (images.length == 1) return tile(images.single, _single(images.single, constraints.maxWidth));
      final side = (math.min(constraints.maxWidth, 252.0) - _gap) / 2;
      return SizedBox(
        width: side * 2 + _gap,
        child: Wrap(
          alignment: end ? WrapAlignment.end : WrapAlignment.start,
          spacing: _gap,
          runSpacing: _gap,
          children: [for (final image in images) tile(image, Size.square(side))],
        ),
      );
    },
  );
}

/// 填滿格子的一張圖：自己去拿（先拿小的），拿不到就講原因，點了再試。
class PictureBox extends StatefulWidget {
  const PictureBox({super.key, required this.file, required this.store, required this.width});

  final ChatFile file;
  final FileStore store;
  final double width;

  @override
  State<PictureBox> createState() => _PictureBoxState();
}

class _PictureBoxState extends State<PictureBox> {
  /// 原圖已經在手機上就直接用，不再跟電腦要小圖。
  ChatFile get _file => widget.store.path(widget.file.sha256) != null ? widget.file : widget.file.thumb ?? widget.file;

  @override
  void initState() {
    super.initState();
    _want();
  }

  @override
  void didUpdateWidget(PictureBox oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.file.sha256 != widget.file.sha256) _want();
  }

  /// 排在這一格畫完之後：同一張圖可能在別處也畫著，不能在排版途中叫它重畫。
  void _want() {
    final file = _file, store = widget.store;
    if (store.of(file.sha256).value.idle) unawaited(Future.microtask(() => store.want(file)));
  }

  @override
  Widget build(BuildContext context) {
    final file = _file;
    final scheme = Theme.of(context).colorScheme;
    return ColoredBox(
      color: scheme.surfaceContainerHigh,
      child: ValueListenableBuilder(
        valueListenable: widget.store.of(file.sha256),
        builder: (context, state, _) {
          if (state.path case final path?) {
            return Image.file(
              File(path),
              fit: BoxFit.cover,
              gaplessPlayback: true,
              cacheWidth: (widget.width * 1.5 * MediaQuery.devicePixelRatioOf(context)).round(),
              errorBuilder: (_, _, _) => const PictureTrouble('這張打不開'),
            );
          }
          if (state.why.isEmpty) return Center(child: FileProgress(state: state, size: 26));
          return GestureDetector(
            onTap: () => unawaited(widget.store.want(file)),
            child: PictureTrouble(state.why == 'not_found' ? state.say : '沒拿到，點一下再試'),
          );
        },
      ),
    );
  }
}

class PictureTrouble extends StatelessWidget {
  const PictureTrouble(this.say, {super.key, this.color});

  final String say;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    final muted = color ?? DshColors.of(context).textTertiary;
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(8),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          spacing: 6,
          children: [
            Icon(AppIcons.imageBroken, size: 24, color: muted),
            Text(
              say,
              textAlign: TextAlign.center,
              style: Theme.of(context).textTheme.labelMedium?.copyWith(color: muted),
            ),
          ],
        ),
      ),
    );
  }
}

/// 傳了多少的一圈；還沒開始傳時只是慢慢轉。
class FileProgress extends StatelessWidget {
  const FileProgress({super.key, required this.state, required this.size, this.color});

  final FileState state;
  final double size;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    final part = state.got > 0 ? state.part : null;
    return Semantics(
      label: part == null ? '傳送中' : '已傳 ${(part * 100).round()}%',
      excludeSemantics: true,
      child: SizedBox.square(
        dimension: size,
        child: CircularProgressIndicator(value: part, strokeWidth: 2.5, color: color),
      ),
    );
  }
}

/// 一個檔案：類型、名字、大小。點了打開；手機上還沒有就先拿。
class FileCard extends StatefulWidget {
  const FileCard({super.key, required this.file, required this.desk, required this.onMenu});

  final ChatFile file;
  final FileDesk desk;
  final VoidCallback onMenu;

  @override
  State<FileCard> createState() => _FileCardState();
}

class _FileCardState extends State<FileCard> {
  /// 這麼快拿到就直接打開；更久的話人已經在做別的事，不突然跳出來。
  static const _soon = Duration(seconds: 3);

  Future<void> _tap() async {
    final ChatFile file = widget.file;
    final desk = widget.desk;
    if (desk.store.of(file.sha256).value.busy) return;
    Feel.tap();
    final asked = DateTime.now();
    final path = await desk.store.want(file);
    if (path == null || !mounted || DateTime.now().difference(asked) > _soon) return;
    // 這段時間又打開了別的畫面：不蓋上去。
    if (ModalRoute.of(context)?.isCurrent ?? true) await desk.open(context, file, path);
  }

  Future<void> _more() {
    final ChatFile file = widget.file;
    return showMessageMenu(
      context,
      text: file.name,
      items: [
        MenuItem(
          icon: AppIcons.openWith,
          label: '用別的 App 打開',
          onTap: () => unawaited(widget.desk.handle(context, FileDeed.open, file)),
        ),
        ...widget.desk.menu(context, [file]),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final file = widget.file;
    final full = switch (file.name) {
      'answer.md' => '看全部',
      'deep-research.md' => '看完整的研究',
      _ => null,
    };
    final extension = file.extension.length > 6 ? '' : file.extension;
    return ConstrainedBox(
      constraints: const BoxConstraints(minWidth: 180, maxWidth: 280),
      child: Material(
        color: scheme.surfaceContainerHigh,
        shape: AppShape.bubble,
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: () => unawaited(_tap()),
          onLongPress: widget.onMenu,
          child: ValueListenableBuilder(
            valueListenable: widget.desk.store.of(file.sha256),
            builder: (context, state, _) {
              final meta = state.why.isNotEmpty
                  ? (state.why == 'not_found' ? state.say : '沒拿到，點一下再試')
                  : [
                      if (full == null && extension.isNotEmpty) extension.toUpperCase(),
                      if (file.size > 0) formatBytes(file.size),
                    ].join(' · ');
              return Padding(
                padding: const EdgeInsets.fromLTRB(10, 10, 6, 10),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  mainAxisAlignment: MainAxisAlignment.spaceBetween, // 名字很短時，圖示照樣靠右
                  children: [
                    Flexible(
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          DecoratedBox(
                            decoration: ShapeDecoration(
                              color: scheme.primary.withValues(alpha: 0.12),
                              shape: Squircle.border(10),
                            ),
                            child: SizedBox.square(
                              dimension: 40,
                              child: Icon(
                                full == null ? fileIcon(extension) : AppIcons.fullText,
                                size: 20,
                                color: scheme.primary,
                              ),
                            ),
                          ),
                          const SizedBox(width: 12),
                          Flexible(
                            child: Column(
                              mainAxisSize: MainAxisSize.min,
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(full ?? file.name, maxLines: 2, overflow: TextOverflow.ellipsis, style: theme.textTheme.labelLarge),
                                if (meta.isNotEmpty)
                                  Text(
                                    meta,
                                    style: AppType.tabular(
                                      theme.textTheme.labelSmall!.copyWith(
                                        color: state.why.isEmpty ? scheme.onSurfaceVariant : DshColors.of(context).danger,
                                      ),
                                    ),
                                  ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 4),
                        ],
                      ),
                    ),
                    SizedBox.square(
                      dimension: 40,
                      child: state.path != null
                          ? IconButton(
                              tooltip: '存檔或分享',
                              icon: const Icon(AppIcons.moreVertical, size: 18),
                              onPressed: () => unawaited(_more()),
                            )
                          : Center(
                              child: state.busy
                                  ? FileProgress(state: state, size: 20)
                                  : Icon(AppIcons.download, size: 18, color: scheme.onSurfaceVariant),
                            ),
                    ),
                  ],
                ),
              );
            },
          ),
        ),
      ),
    );
  }
}

/// 照副檔名挑的圖示。
IconData fileIcon(String extension) => switch (extension) {
  'pdf' => AppIcons.pdf,
  'doc' || 'docx' || 'odt' || 'rtf' => AppIcons.document,
  'xls' || 'xlsx' || 'csv' || 'tsv' || 'ods' => AppIcons.spreadsheet,
  'ppt' || 'pptx' || 'key' => AppIcons.slides,
  'zip' || 'tar' || 'gz' || 'tgz' || 'xz' || '7z' || 'rar' => AppIcons.zip,
  'md' || 'txt' || 'log' => AppIcons.plainText,
  'png' || 'jpg' || 'jpeg' || 'gif' || 'webp' || 'heic' || 'bmp' || 'svg' => AppIcons.image,
  'mp3' || 'wav' || 'm4a' || 'flac' || 'ogg' => AppIcons.audio,
  'mp4' || 'mov' || 'mkv' || 'webm' => AppIcons.video,
  'py' || 'js' || 'ts' || 'dart' || 'json' || 'yaml' || 'yml' || 'sh' || 'java' || 'kt' || 'c' || 'cpp' || 'h' ||
  'go' || 'rs' || 'html' || 'css' || 'sql' || 'toml' || 'xml' => AppIcons.code,
  _ => AppIcons.file,
};
