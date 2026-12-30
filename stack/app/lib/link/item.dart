import 'dart:convert';
import 'dart:math';

import 'package:flutter/foundation.dart';

import 'files.dart';

export 'files.dart';

/// 電腦送來的 JSON 變成畫面用的東西。看不懂的欄位和種類一律略過，不報錯。
/// 格式見 stack/bridge/APP1_PROTOCOL.md。
Map<String, Object?> jsonMap(Object? raw) {
  if (raw is String) {
    if (raw.isEmpty) return const {};
    try {
      return jsonMap(jsonDecode(raw));
    } on FormatException {
      return const {};
    }
  }
  return raw is Map ? {for (final entry in raw.entries) '${entry.key}': entry.value} : const {};
}

String _text(Object? raw) => raw is String ? raw : '';
int? _int(Object? raw) => raw is num ? raw.toInt() : null;
List<Object?> _list(Object? raw) => raw is List ? raw : const [];
List<String> _texts(Object? raw) => [
  for (final value in _list(raw))
    if (value is String) value,
];
DateTime? _time(Object? raw) => switch (_int(raw)) {
  final seconds? => DateTime.fromMillisecondsSinceEpoch(seconds * 1000),
  null => null,
};

/// 手機產生的編號（UUID v4）。重送同一件事用同一個。
String newId() {
  final random = Random.secure();
  final bytes = [for (var i = 0; i < 16; i++) random.nextInt(256)];
  bytes[6] = bytes[6] & 0x0f | 0x40;
  bytes[8] = bytes[8] & 0x3f | 0x80;
  final hex = [for (final byte in bytes) byte.toRadixString(16).padLeft(2, '0')].join();
  return [
    hex.substring(0, 8),
    hex.substring(8, 12),
    hex.substring(12, 16),
    hex.substring(16, 20),
    hex.substring(20),
  ].join('-');
}

/// App 自己的畫面（`page:` 開頭的那些）。設定頁可以直接到某個分頁。
enum AppPlace {
  panel,
  diary,
  calendar,
  bond,
  search,
  work,
  postcards;

  /// `page:panel/mem` 這種。不認得的是 null。
  static ({AppPlace place, String tab})? of(String view) {
    if (!view.startsWith('page:')) return null;
    final [name, ...rest] = view.substring(5).split('/');
    final place = values.asNameMap()[name];
    if (place == null || rest.isNotEmpty && place != panel) return null;
    return (place: place, tab: rest.join('/'));
  }
}

enum ActionType { say, choice, command, feedback, input, select, link, open }

@immutable
class ActionOption {
  const ActionOption({required this.value, required this.label, this.chosen = false});

  final String value;
  final String label;
  final bool chosen;
}

/// 一顆按鈕。`approve`（同意動電腦）不在這裡，見 [ApprovalAction]。
@immutable
class CardAction {
  const CardAction({
    required this.type,
    required this.label,
    this.token = '',
    this.danger = false,
    this.confirm = '',
    this.unlock = false,
    this.expiresAt,
    this.state = 'ready',
    this.title = '',
    this.hint = '',
    this.max,
    this.multiline = false,
    this.value = '',
    this.again = false,
    this.options = const [],
    this.url,
    this.view = '',
  });

  /// 不認得的種類、沒有 `token`、不是 https 的連結：回 null，那顆不畫。
  static CardAction? of(Object? raw) {
    final map = jsonMap(raw);
    final type = ActionType.values.asNameMap()[map['type']];
    final label = _text(map['label']);
    if (type == null || label.isEmpty) return null;
    final id = _text(map['token']);
    final url = Uri.tryParse(_text(map['url']));
    final view = _text(map['view']);
    final usable = switch (type) {
      ActionType.link => url != null && url.scheme == 'https' && url.host.isNotEmpty,
      ActionType.open => view.isNotEmpty && (!view.startsWith('page:') || AppPlace.of(view) != null),
      _ => id.isNotEmpty,
    };
    if (!usable) return null;
    return CardAction(
      type: type,
      label: label,
      token: id,
      danger: map['style'] == 'danger',
      confirm: _text(map['confirm']),
      unlock: map['unlock'] == true,
      expiresAt: _time(map['expires_at']),
      state: map['state'] is String ? map['state']! as String : 'ready',
      title: _text(map['title']),
      hint: _text(map['hint']),
      max: _int(map['max']),
      multiline: map['multiline'] == true,
      value: _text(map['value']),
      again:
          map['again'] == true &&
          map['style'] != 'danger' &&
          map['unlock'] != true &&
          const {ActionType.command, ActionType.input, ActionType.select}.contains(type),
      options: [
        for (final option in _list(map['options']).map(jsonMap))
          if (option['value'] is String)
            ActionOption(
              value: option['value']! as String,
              label: _text(option['label']),
              chosen: option['chosen'] == true,
            ),
      ],
      url: type == ActionType.link ? url : null,
      view: view,
    );
  }

  static List<CardAction> listOf(Object? raw) => [for (final item in _list(raw)) ?of(item)];

  final ActionType type;
  final String label;
  final String token;
  final bool danger;

  /// 有字就先問一次。
  final String confirm;

  /// 要先解鎖手機才能送。
  final bool unlock;
  final DateTime? expiresAt;
  final String state;
  final String title;
  final String hint;
  final int? max;
  final bool multiline;

  /// 打開輸入框時先填好的字。
  final String value;

  /// 可以一直按：做完不變灰，每按一次是新的一件事。
  final bool again;
  final List<ActionOption> options;
  final Uri? url;
  final String view;

  /// 收到就算做完：結果是一句話，不會再有一筆來說好了。
  bool get once => type == ActionType.say || type == ActionType.choice;
}

@immutable
class CardSection {
  const CardSection({this.title = '', this.lines = const [], this.actions = const []});

  final String title;
  final List<String> lines;
  final List<CardAction> actions;

  bool get isEmpty => title.isEmpty && lines.isEmpty && actions.isEmpty;
}

@immutable
class MessageCard {
  const MessageCard({this.title = '', this.sections = const [], this.footer = ''});

  static MessageCard? of(Object? raw) {
    final map = jsonMap(raw);
    // 網址卡是加在字下面的，不能換掉那一則的字，見 [LinkCard]。
    if (map['kind'] == 'link') return null;
    final card = MessageCard._of(map);
    return card.isEmpty ? null : card;
  }

  factory MessageCard._of(Map<String, Object?> map) {
    return MessageCard(
      title: _text(map['title']),
      sections: [
        for (final item in _list(map['sections']).map(jsonMap))
          if (CardSection(
                title: _text(item['title']),
                lines: _texts(item['lines']),
                actions: CardAction.listOf(item['actions']),
              )
              case final section when !section.isEmpty)
            section,
      ],
      footer: _text(map['footer']),
    );
  }

  final String title;
  final List<CardSection> sections;
  final String footer;

  bool get isEmpty => title.isEmpty && sections.isEmpty && footer.isEmpty;

  Iterable<CardAction> get actions => sections.expand((section) => section.actions);
}

/// 網址的小卡：縮圖、標題、描述、網站名字，整張按下去打開。畫在那一則的字下面。
@immutable
class LinkCard {
  const LinkCard({required this.title, required this.url, this.line = '', this.site = '', this.image});

  /// 不是網址卡，或沒有能打開的網址：null。
  static LinkCard? of(Object? raw) {
    final map = jsonMap(raw);
    if (map['kind'] != 'link') return null;
    final card = MessageCard._of(map);
    final url = card.actions.where((action) => action.type == ActionType.link).firstOrNull?.url;
    if (url == null) return null;
    return LinkCard(
      title: card.title,
      url: url,
      line: card.sections.expand((section) => section.lines).join('\n'),
      site: card.footer.isEmpty ? url.host : card.footer,
      image: ChatFile.of({
        'id': map['image'],
        'kind': 'image',
        'name': card.title,
        'sha256': map['image_sha256'],
        'size': map['image_size'],
      }),
    );
  }

  final String title;
  final Uri url;
  final String line;
  final String site;
  final ChatFile? image;
}

/// 「在地圖打開」：他按了才打開地圖 App，不帶他在哪裡。
@immutable
class MapPlace {
  const MapPlace({required this.query, required this.label});

  static MapPlace? of(Object? raw) {
    final map = jsonMap(raw);
    final query = _text(map['q']).trim();
    final label = _text(map['label']).trim();
    return query.isEmpty ? null : MapPlace(query: query, label: label.isEmpty ? query : label);
  }

  final String query;
  final String label;
}

/// 引用的那一則。
@immutable
class Quote {
  const Quote({required this.key, required this.mine, required this.text});

  static Quote? of(Object? raw) {
    final map = jsonMap(raw);
    final key = _text(map['key']);
    final text = _text(map['text']);
    return key.isEmpty && text.isEmpty ? null : Quote(key: key, mine: map['role'] == 'me', text: text);
  }

  final String key;
  final bool mine;
  final String text;
}

/// 一顆按鈕按下去之後。`sent` 是收到了、還在等結果。
enum ActState { sent, done, expired, failed }

@immutable
class Act {
  const Act({required this.id, required this.state, required this.at, this.value});

  /// 沒結果的多久之後可以再按。
  static const patience = Duration(seconds: 30);

  final String id;
  final ActState state;
  final DateTime at;

  /// 選了或填了什麼。
  final String? value;

  static Map<String, Act> mapOf(Object? raw) => {
    for (final MapEntry(:key, :value) in jsonMap(raw).entries)
      if (jsonMap(value) case {'id': final String id} && final map)
        key: Act(
          id: id,
          state: ActState.values.asNameMap()[map['state']] ?? ActState.failed,
          at: _time(map['at']) ?? DateTime(1970),
          value: map['value'] as String?,
        ),
  };
}

/// 按鈕做完來的一句話，可能又帶按鈕。
@immutable
class ActionResult {
  const ActionResult({required this.text, this.actions = const []});

  static ActionResult? of(Object? raw) {
    final map = jsonMap(raw);
    final result = ActionResult(text: _text(map['text']), actions: CardAction.listOf(map['actions']));
    return result.text.isEmpty && result.actions.isEmpty ? null : result;
  }

  final String text;
  final List<CardAction> actions;
}

/// TA寄的一張明信片。
@immutable
class Postcard {
  const Postcard({
    required this.id,
    required this.text,
    this.at,
    this.about = '',
    this.image,
    this.kept = false,
    this.read = false,
    this.sure = true,
  });

  static Postcard? of(Object? raw) {
    final map = jsonMap(raw);
    final id = _text(map['id']);
    if (id.isEmpty) return null;
    return Postcard(
      id: id,
      at: _time(map['at']),
      text: _text(map['text']),
      about: _text(map['about']),
      image: ChatFile.of(map['image']),
      kept: map['kept'] == true,
      read: map['read'] == true,
    );
  }

  final String id;
  final String text;
  final DateTime? at;

  /// TA寫的來源，可能是空的。
  final String about;
  final ChatFile? image;
  final bool kept;
  final bool read;

  /// 收藏了沒、看過沒是電腦說的。從聊天那一則湊出來的不知道。
  final bool sure;

  Postcard copyWith({bool? kept, bool? read}) => Postcard(
    id: id,
    text: text,
    at: at,
    about: about,
    image: image,
    kept: kept ?? this.kept,
    read: read ?? this.read,
    sure: sure,
  );
}

/// 一則訊息除了文字以外的東西，存在手機資料庫的 `extra`。
@immutable
class MessageExtra {
  const MessageExtra({
    this.markdown = false,
    this.from = 'app',
    this.requestId = '',
    this.quote,
    this.card,
    this.linkCard,
    this.place,
    this.files = const [],
    this.actions = const [],
    this.acts = const {},
    this.result,
    this.mine = const [],
    this.hers = const [],
    this.expiresAt,
    this.act = '',
    this.actAt,
    this.steps = const [],
    this.say = '',
    this.postcard,
  });

  factory MessageExtra.of(Object? raw) {
    final map = jsonMap(raw);
    if (map.isEmpty) return const MessageExtra();
    final reacts = jsonMap(map['reacts']);
    return MessageExtra(
      markdown: map['format'] == 'md',
      from: map['from'] is String ? map['from']! as String : 'app',
      requestId: _text(map['request_id']),
      quote: Quote.of(map['quote']),
      card: MessageCard.of(map['card']),
      linkCard: LinkCard.of(map['card']),
      place: MapPlace.of(map['map']),
      files: ChatFile.listOf(map['files']),
      actions: CardAction.listOf(map['actions']),
      acts: Act.mapOf(map['acts']),
      result: ActionResult.of(map['result']),
      mine: _texts(reacts['me']),
      hers: _texts(reacts['her']),
      expiresAt: _time(map['expires_at']),
      act: _text(jsonMap(map['act'])['id']),
      actAt: _time(jsonMap(map['act'])['at']),
      steps: _texts(jsonMap(map['extra'])['steps']),
      say: _text(map['say']),
      postcard: Postcard.of(jsonMap(map['extra'])['postcard']),
    );
  }

  /// 這一則是TA寄的明信片。只有編號和來源，字和圖在那一則裡，見 [ChatMessage.postcard]。
  final Postcard? postcard;

  final bool markdown;

  /// 這句在哪裡說的：`app`、`discord`、`pet`。
  final String from;

  /// TA這幾則是同一輪回話。
  final String requestId;
  final Quote? quote;
  /// 只有字，沒有卡片、按鈕或檔案。
  bool get onlyText => card == null && linkCard == null && place == null && files.isEmpty && actions.isEmpty;

  final MessageCard? card;
  final LinkCard? linkCard;
  final MapPlace? place;
  final List<ChatFile> files;
  final List<CardAction> actions;
  final Map<String, Act> acts;
  final ActionResult? result;

  /// 他按的表情、TA按的表情。
  final List<String> mine;
  final List<String> hers;

  /// 他說「超過這時間就別做」。
  final DateTime? expiresAt;

  /// TA說這句時做的動作（動作清單的代號），空的就是沒有。
  final String act;
  final DateTime? actAt;

  /// TA做這件事的步驟。
  final List<String> steps;

  /// 沒送成時電腦給的那一句。
  final String say;

  /// 👍👎 不佔畫面，放在長按選單。
  Iterable<CardAction> get feedback => actions.where((action) => action.type == ActionType.feedback);
  Iterable<CardAction> get buttons => actions.where((action) => action.type != ActionType.feedback);
}

/// TA現在在做什麼。
@immutable
class HerNow {
  const HerNow({this.state = 'idle', this.mood = '', this.doing = '', this.say = '', this.face = ''});

  factory HerNow.of(Object? raw) {
    final map = jsonMap(raw);
    return HerNow(
      state: map['state'] is String ? map['state']! as String : 'idle',
      mood: _text(map['mood']),
      doing: _text(map['doing']),
      say: _text(map['say']),
      face: _text(map['face']),
    );
  }

  final String state;
  final String mood;
  final String doing;

  /// 電腦寫好的一句。
  final String say;

  /// TA現在的表情，空的就是平常的臉。
  final String face;

  /// 名字下面那一行；沒有要說的就是空字串。
  String get line => say.isNotEmpty
      ? say
      : doing.isNotEmpty
      ? doing
      : mood;
}

/// 電腦上的安裝檔。
@immutable
class AppUpdate {
  const AppUpdate({
    required this.version,
    required this.code,
    required this.size,
    required this.sha256,
    required this.file,
  });

  static AppUpdate? of(Object? raw) {
    final map = jsonMap(raw);
    final code = _int(map['code']);
    final size = _int(map['size']);
    final hash = _text(map['sha256']);
    final file = _text(map['file']);
    if (code == null || size == null || size <= 0 || hash.length != 64 || file.isEmpty) return null;
    return AppUpdate(version: _text(map['version']), code: code, size: size, sha256: hash.toLowerCase(), file: file);
  }

  final String version;
  final int code;
  final int size;
  final String sha256;
  final String file;
}

/// 電腦有哪些功能、TA現在的樣子（`status` 回的）。舊電腦什麼都沒有。
@immutable
class PcInfo {
  const PcInfo({this.caps = const {}, this.views = const {}, this.her = const HerNow(), this.app});

  factory PcInfo.of(Object? raw) {
    final map = jsonMap(raw);
    if (map.isEmpty) return const PcInfo();
    return PcInfo(
      caps: {..._texts(map['caps'])},
      views: {
        for (final view in _list(map['views']).map(jsonMap))
          if (view['name'] is String && _text(view['label']).isNotEmpty) view['name']! as String: _text(view['label']),
      },
      her: HerNow.of(map['her']),
      app: AppUpdate.of(map['app']),
    );
  }

  final Set<String> caps;

  /// 可以打開的卡：`name` → 顯示的名稱。
  final Map<String, String> views;
  final HerNow her;
  final AppUpdate? app;
}

/// 一張打開來看的卡（控制台、提醒……）。
@immutable
class ViewCard {
  const ViewCard({this.key = '', this.card, this.say = ''});

  factory ViewCard.of(Object? raw) {
    final map = jsonMap(raw);
    if (map['ok'] != true) return ViewCard(say: _text(map['say']));
    return ViewCard(key: _text(map['key']), card: MessageCard.of(map['card']));
  }

  final String key;
  final MessageCard? card;

  /// 拿不到時給人看的一句。
  final String say;
}

/// 開著的那張卡有變化：換一張新的，或一顆按鈕做完了。
@immutable
class ViewUpdate {
  const ViewUpdate({required this.key, this.card, this.actId, this.result});

  factory ViewUpdate.of(Object? raw) {
    final map = jsonMap(raw);
    final done = map['type'] == 'action_done';
    return ViewUpdate(
      key: _text(map['ref']),
      card: done ? null : MessageCard.of(map['card']),
      actId: done ? _text(jsonMap(map['extra'])['id']) : null,
      result: done ? ActionResult.of(map) : null,
    );
  }

  final String key;
  final MessageCard? card;
  final String? actId;
  final ActionResult? result;
}

/// 按一顆按鈕的回答。[say] 有字就要給人看。
@immutable
class ActReply {
  const ActReply({required this.id, required this.state, this.say});

  final String id;
  final ActState state;
  final String? say;
}
