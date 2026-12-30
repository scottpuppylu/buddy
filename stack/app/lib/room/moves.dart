import '../link/link.dart';
import 'stage.dart';

/// TA會的一個動作或表情。[id] 開頭 `e:` 是表情、`m:` 是動作，後面是檔案原名；`a:` 是舞台幫TA做的動作。
typedef RoomMove = ({String id, String name, bool face, bool on});

/// 舞台幫TA做的動作叫什麼。沒列的（說話時的小點頭那類）是TA自己動的，不給挑。
const _gestures = {
  'nod': '點頭',
  'shake': '搖頭',
  'tilt': '歪頭',
  'lookUp': '抬頭',
  'duck': '低頭',
  'wave': '揮手',
  'hop': '跳一下',
  'tail': '搖尾巴',
  'sway': '左右搖一搖',
  'stretch': '伸懶腰',
  'yawn': '打哈欠',
};

/// 角色包的表情檔名（簡體、帶編號）換成看得懂的名字。空字串是做了也看不出來的，不報；沒列的照原名。
const _faces = {
  '01 口型切换': '',
  '02 3嘴': '嘟嘴',
  '02 龇牙': '露齒笑',
  '03 脸黑': '臉黑',
  '04 脸红': '臉紅',
  '05 O O': '瞪圓眼睛',
  '05 》《': '用力閉眼',
  '06 X X': '昏倒眼',
  '07 流口水': '流口水',
  '08 O嘴': '小小張嘴',
  '08 担心嘴': '擔心',
  '08 栗子嘴': '栗子嘴',
  '11 尾巴消失': '收起尾巴',
  '12 耳朵消失': '收起耳朵',
  '13 水印消除': '',
};

/// 告訴電腦這個安裝檔裡的TA會哪些動作。
Map<String, Object?> roomMovesList(CompanionModel model) => {
  'list': [
    for (final MapEntry(:key, :value) in _gestures.entries)
      if (model.actions.contains(key)) {'id': 'a:$key', 'name': value, 'kind': 'move'},
    for (final name in model.expressions)
      if (_faces[name] != '') {'id': 'e:$name', 'name': _faces[name] ?? name, 'kind': 'face'},
    for (final name in model.motions) {'id': 'm:$name', 'name': name, 'kind': 'move'},
  ].where((move) => move['id']!.length <= 80).take(60).toList(),
};

List<RoomMove> roomMovesOf(Map<String, Object?> reply) => [
  if (reply['moves'] case final List<Object?> list)
    for (final one in list)
      if (one case {'id': final String id, 'name': final String name})
        (id: id, name: name, face: one['kind'] == 'face', on: one['on'] == true),
];

/// 讓舞台做一個動作。不認得的代號回 false。
bool roomPlay(CompanionStageController stage, String id) {
  final name = id.length > 2 ? id.substring(2) : '';
  if (name.isEmpty) return false;
  switch (id.substring(0, 2)) {
    case 'e:':
      stage.command('emotion', {'name': name, 'native': true});
    case 'a:':
      stage.command('action', {'name': name});
    case 'm:':
      stage.command('action', {'name': name, 'native': true});
    default:
      return false;
  }
  return true;
}

/// TA的動作清單現在長怎樣；拿不到就是 null 和原因。
Future<({List<RoomMove>? moves, int most, String? say})> roomMoves(LinkBackend link, [Map<String, Object?>? body]) async {
  final reply = await link.call('moves', body ?? const {});
  if (reply['ok'] != true) {
    return (moves: null, most: 0, say: reply['say'] is String ? reply['say']! as String : '拿不到，等一下再試');
  }
  return (moves: roomMovesOf(reply), most: (reply['most'] as num?)?.toInt() ?? 24, say: null);
}
