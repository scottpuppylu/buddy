import 'dart:async';

import 'package:flutter/foundation.dart';

import 'item.dart';

enum FileKind { image, file, voice }

/// 訊息裡的一個檔案。沒有編號或雜湊就拿不到，不畫。
@immutable
class ChatFile {
  const ChatFile({
    required this.id,
    required this.kind,
    required this.name,
    required this.sha256,
    this.mime = '',
    this.size = 0,
    this.width,
    this.height,
    this.secs,
    this.thumb,
    this.chart = false,
  });

  static ChatFile? of(Object? raw) {
    final map = jsonMap(raw);
    final id = map['id'];
    final hash = map['sha256'];
    if (id is! String || id.isEmpty || hash is! String || hash.length != 64) return null;
    final name = map['name'] is String ? map['name']! as String : '';
    int? number(String field) => switch (map[field]) {
      final num value => value.toInt(),
      _ => null,
    };
    final kind = switch (map['kind']) {
      'image' || 'chart' => FileKind.image,
      'voice' => FileKind.voice,
      _ => FileKind.file,
    };
    final small = map['thumb_sha256'];
    return ChatFile(
      id: id,
      kind: kind,
      name: name.isEmpty ? '檔案' : name,
      mime: map['mime'] is String ? map['mime']! as String : '',
      size: number('size') ?? 0,
      sha256: hash.toLowerCase(),
      width: number('w'),
      height: number('h'),
      secs: number('secs'),
      chart: map['kind'] == 'chart',
      thumb: map['thumb'] is String && small is String && small.length == 64
          ? ChatFile(
              id: map['thumb']! as String,
              kind: kind,
              name: name,
              sha256: small.toLowerCase(),
              size: number('thumb_size') ?? 0,
            )
          : null,
    );
  }

  static List<ChatFile> listOf(Object? raw) => [
    if (raw is List)
      for (final item in raw)
        ?of(item),
  ];

  final String id;
  final FileKind kind;
  final String name;
  final String mime;
  final int size;
  final String sha256;
  final int? width;
  final int? height;
  final int? secs;

  /// 這張圖是圖表。看的時候和照片一樣。
  final bool chart;

  /// 小圖；沒有就直接用原圖。
  final ChatFile? thumb;

  /// 交給原生端送出去的那幾欄。編號由它給新的，每送一次都是另外一次。
  Map<String, Object?> toJson() => {
    'kind': kind.name,
    'name': name,
    'mime': mime,
    'size': size,
    'sha256': sha256,
    'w': width,
    'h': height,
  };

  /// 檔名的副檔名，小寫；沒有是空字串。
  String get extension {
    final dot = name.lastIndexOf('.');
    return dot <= 0 || dot == name.length - 1 ? '' : name.substring(dot + 1).toLowerCase();
  }

  bool get isMarkdown => const {'md', 'markdown'}.contains(extension) || mime == 'text/markdown';

  /// 太大的文字檔用別的 App 開，不在這裡卡住畫面。
  bool get readable => size <= 1 << 18 && (isMarkdown || const {'txt', 'log', 'csv', 'json'}.contains(extension));

  /// 一則只有檔案時，用一句話講是什麼（引用、選單的標題）。
  static String gist(List<ChatFile> files) => [
    for (final file in files)
      switch (file.kind) {
        FileKind.image => '[圖片]',
        FileKind.voice => '[語音]',
        FileKind.file => '[檔案] ${file.name}',
      },
  ].join(' ');
}

/// 一個檔案在手機上的狀況。
@immutable
class FileState {
  const FileState({this.path, this.got = 0, this.size = 0, this.busy = false, this.why = '', this.say = ''});

  /// 有這個就是整個拿到了。
  final String? path;
  final int got;
  final int size;

  /// 正在傳。
  final bool busy;
  final String why;

  /// 沒拿到時給人看的一句。
  final String say;

  bool get idle => path == null && !busy && why.isEmpty;

  /// 0 到 1；還不知道是 null。
  double? get part => size <= 0 ? null : (got / size).clamp(0, 1).toDouble();
}

@immutable
class FileReply {
  const FileReply({this.path, this.why = '', this.say = ''});

  final String? path;
  final String why;
  final String say;
}

/// 每個檔案一份狀態，用內容的雜湊認；同一張圖出現幾次都一起變。
class FileStore {
  FileStore(this._ask);

  final Future<FileReply> Function(ChatFile file) _ask;
  final _states = <String, ValueNotifier<FileState>>{};
  final _asked = <String, ChatFile>{};
  bool _gone = false;

  ValueNotifier<FileState> of(String sha256) =>
      _states.putIfAbsent(sha256, () => ValueNotifier(const FileState()));

  String? path(String sha256) => _states[sha256]?.value.path;

  /// 手機裡已經有的。
  void have(Map<String, String> paths) => paths.forEach((sha256, path) {
    if (this.path(sha256) != path) of(sha256).value = FileState(path: path);
  });

  /// 又傳了一塊。
  void moved(String sha256, int got, int size) {
    final state = of(sha256);
    if (state.value.path == null) state.value = FileState(got: got, size: size, busy: true);
  }

  /// 要這個檔案：已經有就直接給，正在拿就等同一次。拿不到回 null，原因在 [of]。
  Future<String?> want(ChatFile file) async {
    final state = of(file.sha256);
    if (state.value.path case final path?) return path;
    state.value = FileState(got: state.value.got, size: file.size, busy: true);
    _asked[file.sha256] = file;
    final reply = await _ask(file);
    if (_gone) return reply.path;
    if (state.value.path == null) {
      state.value = reply.path == null
          ? FileState(got: state.value.got, size: file.size, why: reply.why, say: reply.say)
          : FileState(path: reply.path);
    }
    if (reply.why != 'network') _asked.remove(file.sha256);
    return state.value.path;
  }

  /// 網路回來了：剛剛因為斷線停下來的接著拿。
  void again() {
    for (final file in _asked.values.toList()) {
      if (!of(file.sha256).value.busy) unawaited(want(file));
    }
  }

  void dispose() {
    _gone = true;
    for (final state in _states.values) {
      state.dispose();
    }
  }
}
