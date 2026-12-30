// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/companion/companion_server.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only the list of what the page may read; everything comes out of the App (the pack under numbered names, listed in pack.json), served by web/page_server.dart.
import 'dart:async';
import 'dart:convert';

import 'package:flutter/services.dart';

const _stage = 'assets/companion';
const _pack = '$_stage/pack';

/// 舞台自己的檔。和 `assets/companion/` 一樣。
const _pageFiles = ['index.html', 'bridge.js', 'bare.js', 'float.js', 'scene.js', 'stage.js', 'stage.css'];

/// 舞台那一頁能讀的所有檔；這個安裝檔沒有放TA的模型就是 null。
Future<Map<String, FutureOr<List<int>> Function()>?> companionStageFiles([AssetBundle? bundle]) async {
  final assets = bundle ?? rootBundle;
  final Map<String, Object?> pack;
  try {
    pack = jsonDecode(await assets.loadString('$_pack/pack.json')) as Map<String, Object?>;
  } on Object {
    return null;
  }
  Future<List<int>> read(String key) async {
    final data = await assets.load(key);
    return data.buffer.asUint8List(data.offsetInBytes, data.lengthInBytes);
  }

  const mine = 'character/';
  final index = [
    for (final path in pack.keys)
      if (path.startsWith(mine)) path.substring(mine.length),
  ];
  return {
    for (final name in _pageFiles) 'app/$name': () => read('$_stage/$name'),
    for (final MapEntry(:key, :value) in pack.entries) 'pack/$key': () => read('$_pack/$value'),
    'pack/character/index.json': () => utf8.encode(jsonEncode(index)),
  };
}
