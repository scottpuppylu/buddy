import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';


/// 角色：名稱和圖都從 `assets/characters/<id>/character.json` 讀，程式裡不寫死。
/// 要換角色就加一個資料夾、改 [Character.defaultId]（之後改成設定）。
@immutable
class Character {
  const Character({required this.id, required this.name, this.avatar, this.pixelArt = false});

  static const defaultId = 'whale-girl';

  /// 編譯時給的名字（build_release.ps1 的 XL_APP_NAME）：還沒配對時的名字、最近使用的 App 上寫的。沒給就用角色檔裡的。
  static const _given = String.fromEnvironment('XL_APP_NAME');

  final String id;
  final String name;

  /// 圖檔不進 repo（授權不允許重新發布），沒有圖時頭像畫名稱第一個字。
  final ImageProvider? avatar;
  final bool pixelArt;

  /// 配對後照電腦那邊的名字；[name] 是空的（還沒配對）就用角色檔裡的。
  Character called(String name) => name.isEmpty || name == this.name
      ? this
      : Character(id: id, name: name, avatar: avatar, pixelArt: pixelArt);

  static Future<Character> load({String id = defaultId, AssetBundle? bundle}) async {
    final assets = bundle ?? rootBundle;
    final dir = 'assets/characters/$id';
    try {
      final json = jsonDecode(await assets.loadString('$dir/character.json')) as Map<String, Object?>;
      ImageProvider? avatar;
      if (json['avatar'] case final String file) {
        try {
          await assets.load('$dir/$file');
          avatar = AssetImage('$dir/$file', bundle: bundle);
        } on FlutterError {
          avatar = null;
        }
      }
      return Character(
        id: id,
        name: _given.isNotEmpty ? _given : json['name'] as String? ?? id,
        avatar: avatar,
        pixelArt: json['pixelArt'] == true,
      );
    } on FlutterError {
      return Character(id: id, name: id);
    }
  }
}

class CharacterAvatar extends StatelessWidget {
  const CharacterAvatar(this.character, {super.key, this.size = 36});

  final Character character;
  final double size;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final avatar = character.avatar;
    return Semantics(
      label: character.name,
      image: true,
      excludeSemantics: true,
      child: DecoratedBox(
        decoration: ShapeDecoration(color: scheme.surfaceContainerHighest, shape: const CircleBorder()),
        child: ClipOval(
          child: SizedBox.square(
            dimension: size,
            child: avatar == null
                ? Center(
                    child: Text(
                      character.name.characters.firstOrNull ?? '',
                      style: TextStyle(fontSize: size * 0.45, color: scheme.onSurfaceVariant),
                    ),
                  )
                : Padding(
                    padding: EdgeInsets.all(size * 0.06),
                    child: Image(
                      image: avatar,
                      fit: BoxFit.contain,
                      filterQuality: character.pixelArt ? FilterQuality.none : FilterQuality.medium,
                      gaplessPlayback: true,
                    ),
                  ),
          ),
        ),
      ),
    );
  }
}
