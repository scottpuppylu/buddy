import 'dart:convert';
import 'dart:io';

import '../link/link.dart';
import 'pet_pack.dart';

/// 工坊裡的一個外觀（電腦的 app_workshop.py 給的）。
class ShopLook {
  const ShopLook({
    required this.id,
    required this.name,
    required this.sha,
    this.author = '',
    this.license = '',
    this.source = '',
    this.about = '',
    this.size = 0,
    this.at = '',
    this.cover,
  });

  static ShopLook? of(Object? raw) => switch (raw) {
    {'id': final String id, 'name': final String name, 'sha': final String sha} => ShopLook(
      id: id,
      name: name,
      sha: sha,
      author: '${raw['author'] ?? ''}',
      license: '${raw['license'] ?? ''}',
      source: '${raw['source'] ?? ''}',
      about: '${raw['about'] ?? ''}',
      size: raw['size'] is int ? raw['size']! as int : 0,
      at: '${raw['at'] ?? ''}',
      cover: _file(raw['cover'], FileKind.image, name),
    ),
    _ => null,
  };

  final String id;
  final String name;
  final String sha;
  final String author;
  final String license;
  final String source;
  final String about;
  final int size;
  final String at;
  final ChatFile? cover;

  /// 授權代號說成人話；不認得的照寫。
  String get licenseWords => switch (license) {
    'LicenseRef-Author-Permission' => '作者同意放在工坊給人用',
    '' => '沒有寫',
    _ => license,
  };
}

ChatFile? _file(Object? raw, FileKind kind, String name) => switch (raw) {
  {'file': final String id, 'sha256': final String sha, 'size': final int size} => ChatFile(
    id: id,
    kind: kind,
    name: name,
    sha256: sha,
    size: size,
  ),
  _ => null,
};

const _lost = '連不上電腦，等一下再試。';

/// 逛一頁。[say] 不是 null 就是沒拿到，[next] 是 null 就沒有下一頁了。
Future<({List<ShopLook> looks, int? next, int total, String? say})> shopLooks(
  LinkBackend link, {
  String words = '',
  int after = 0,
}) async {
  final reply = await link.call('looks', {'words': words, 'after': after});
  if (reply['ok'] != true) return (looks: const <ShopLook>[], next: null, total: 0, say: _say(reply));
  return (
    looks: [for (final raw in reply['looks'] as List? ?? const []) ?ShopLook.of(raw)],
    next: reply['next'] as int?,
    total: reply['total'] as int? ?? 0,
    say: null,
  );
}

String _say(Map<String, Object?> reply) => switch (reply['say']) {
  final String say when say.isNotEmpty => say,
  _ => _lost,
};

/// 請電腦下載、檢查好，再拿到手機放好、換上。成功回 null，失敗回給人看的一句。
Future<String?> wearFromShop(LinkBackend link, ShopLook look) async {
  final reply = await link.call('look_get', {'look': look.id});
  if (reply['ok'] != true) return _say(reply);
  final file = _file(reply, FileKind.file, '${look.id}.zip');
  if (file == null) return _lost;
  final got = await link.file(file);
  final path = got.path;
  if (path == null) return got.say.isEmpty ? _lost : got.say;
  final put = await link.putLook(path, id: look.id, name: look.name, author: look.author, sha: look.sha);
  if (!put) return '這個檔案有問題，沒有裝。';
  await link.wearLook(look.id);
  return null;
}

/// 讀 [look] 的圖。換過的外觀壞了就回原本那隻。
Future<PetPack> loadPet(({String id, String dir}) look) async {
  if (look.id.isNotEmpty) {
    try {
      final json = jsonDecode(await File('${look.dir}/pack.json').readAsString());
      if (json is Map<String, Object?>) return PetPack.parse({...json, 'id': 'look-${look.id}'}, dir: look.dir);
    } on Object {
      // 用原本那隻。
    }
  }
  return PetPack.load('whale-girl');
}
