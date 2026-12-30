import 'dart:async';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import '../chat/files.dart';
import '../chat/image_gallery.dart';
import '../common/feel.dart';
import '../link/link.dart';
import '../theme/theme.dart';

/// 看圖：放大、左右翻、存到手機、分享給別的 App。拿原圖，拿到之前先墊小圖。
class ImagePage extends StatefulWidget {
  const ImagePage({super.key, required this.desk, required this.images, this.start = 0});

  final FileDesk desk;
  final List<ChatFile> images;
  final int start;

  @override
  State<ImagePage> createState() => _ImagePageState();
}

class _ImagePageState extends State<ImagePage> {
  late int _at = widget.start;

  /// 這次打開之後存過的，按鈕換成打勾。
  final _saved = <String>{};

  FileStore get _store => widget.desk.store;

  @override
  void initState() {
    super.initState();
    _want(_at);
  }

  void _want(int index) {
    final file = widget.images[index];
    widget.desk.told?.call(file.chart ? 'chart' : 'photo', file);
    if (_store.of(file.sha256).value.idle) unawaited(Future.microtask(() => _store.want(file)));
  }

  Future<void> _save(BuildContext context, ChatFile file) async {
    Feel.tap();
    if (await widget.desk.handle(context, FileDeed.save, file) && mounted) setState(() => _saved.add(file.sha256));
  }

  Widget _picture(BuildContext context, int index) {
    final file = widget.images[index];
    final small = _store.path(file.thumb?.sha256 ?? '');
    return ValueListenableBuilder(
      valueListenable: _store.of(file.sha256),
      builder: (context, state, _) {
        if (state.path case final path?) {
          return Center(
            child: Image.file(
              File(path),
              fit: BoxFit.contain,
              gaplessPlayback: true,
              errorBuilder: (_, _, _) => const PictureTrouble('這張打不開', color: Colors.white70),
            ),
          );
        }
        return Stack(
          fit: StackFit.expand,
          children: [
            if (small != null) Opacity(opacity: 0.6, child: Image.file(File(small), fit: BoxFit.contain)),
            if (state.why.isEmpty)
              Center(child: FileProgress(state: state, size: 36, color: Colors.white))
            else
              Center(
                child: TextButton(
                  onPressed: () => unawaited(_store.want(file)),
                  child: PictureTrouble(
                    state.why == 'not_found' ? state.say : '沒拿到，點一下再試',
                    color: Colors.white70,
                  ),
                ),
              ),
          ],
        );
      },
    );
  }

  @override
  Widget build(BuildContext context) {
    final file = widget.images[_at];
    final saved = _saved.contains(file.sha256);
    return AnnotatedRegion<SystemUiOverlayStyle>(
      value: SystemUiOverlayStyle.light.copyWith(
        statusBarColor: Colors.transparent,
        systemNavigationBarColor: Colors.transparent,
      ),
      child: Scaffold(
        backgroundColor: Colors.black,
        body: SafeArea(
          child: IconTheme.merge(
            data: const IconThemeData(color: Colors.white),
            child: Column(
              children: [
                SizedBox(
                  height: 56,
                  child: Row(
                    children: [
                      const SizedBox(width: 4),
                      IconButton(
                        tooltip: '關閉',
                        color: Colors.white,
                        icon: const Icon(AppIcons.close),
                        onPressed: () => Navigator.of(context).maybePop(),
                      ),
                      Expanded(
                        child: Text(
                          widget.images.length > 1 ? '${_at + 1} / ${widget.images.length}' : '',
                          textAlign: TextAlign.center,
                          style: const TextStyle(color: Colors.white, fontSize: 15),
                        ),
                      ),
                      const SizedBox(width: 52),
                    ],
                  ),
                ),
                Expanded(
                  child: ImagePager(
                    itemCount: widget.images.length,
                    initialPage: widget.start,
                    itemBuilder: _picture,
                    onPageChanged: (index) {
                      setState(() => _at = index);
                      _want(index);
                    },
                  ),
                ),
                // 按鈕要在 Scaffold 裡面的 context 才找得到放提示的地方。
                Builder(
                  builder: (context) => Padding(
                    padding: const EdgeInsets.symmetric(vertical: 8),
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceEvenly,
                      children: [
                        TextButton.icon(
                          style: TextButton.styleFrom(foregroundColor: Colors.white, minimumSize: const Size(0, 48)),
                          onPressed: () => unawaited(_save(context, file)),
                          icon: Icon(saved ? AppIcons.done : AppIcons.save, size: 20),
                          label: Text(saved ? '存好了' : '存到相簿'),
                        ),
                        TextButton.icon(
                          style: TextButton.styleFrom(foregroundColor: Colors.white, minimumSize: const Size(0, 48)),
                          onPressed: () => unawaited(widget.desk.handle(context, FileDeed.share, file)),
                          icon: const Icon(AppIcons.share, size: 20),
                          label: const Text('轉傳'),
                        ),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
