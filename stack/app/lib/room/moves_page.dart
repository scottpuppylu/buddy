import 'dart:async';

import 'package:flutter/material.dart';

import '../common/brief_notice.dart';
import '../link/acts.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'moves.dart';
import 'room_prefs.dart';
import 'stage.dart';

/// 動作清單：TA回話時可以做哪些、叫什麼名字，點一下先看TA做一次。
class MovesPage extends StatefulWidget {
  const MovesPage({super.key, required this.link, required this.room});

  final LinkBackend link;
  final RoomPrefs room;

  @override
  State<MovesPage> createState() => _MovesPageState();
}

class _MovesPageState extends State<MovesPage> {
  final _stage = CompanionStageController();
  List<RoomMove>? _moves;
  int _most = 24;
  String? _why;
  String? _failed;
  bool _ready = false;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load([Map<String, Object?>? body]) async {
    final reply = await roomMoves(widget.link, body);
    if (!mounted) return;
    setState(() {
      if (reply.moves case final moves?) {
        _moves = moves;
        _most = reply.most;
        _why = null;
      } else if (_moves == null) {
        _why = reply.say;
      }
    });
    if (reply.moves == null && _moves != null) showBriefNotice(context, reply.say!);
  }

  Future<void> _set(RoomMove move, {String? name, bool? on}) => _load({
    'set': [
      {'id': move.id, 'name': ?name, 'on': ?on},
    ],
  });

  Future<void> _rename(RoomMove move) async {
    final name = await showDialog<String>(context: context, builder: (_) => _Rename(name: move.name));
    if (name != null && name != move.name) await _set(move, name: name);
  }

  @override
  Widget build(BuildContext context) {
    final moves = _moves;
    final theme = Theme.of(context);
    final quiet = theme.textTheme.bodySmall?.copyWith(color: DshColors.of(context).textTertiary);
    final on = moves?.where((move) => move.on).length ?? 0;
    final events = CompanionStageEvents(
      onReady: (model) => setState(() => _ready = true),
      onFailed: (why) => setState(() {
        _failed = why;
        _ready = false;
      }),
      onTouch: (_, _) {},
      onMood: (_) {},
      onObject: (_) {},
      onActivity: (_) {},
    );
    return Scaffold(
      appBar: AppBar(title: const Text('TA的動作')),
      body: Column(
        children: [
          SizedBox(
            height: MediaQuery.sizeOf(context).height * 0.3,
            width: double.infinity,
            child: _failed != null
                ? Center(child: Text(_failed!, style: quiet))
                : IgnorePointer(
                    child: ExcludeSemantics(
                      child:
                          widget.room.stage?.call(_stage, events) ??
                          CompanionStage(room: widget.room, controller: _stage, events: events, customBackdrop: true),
                    ),
                  ),
          ),
          Expanded(
            child: moves == null
                ? Center(
                    child: _why == null
                        ? const CircularProgressIndicator()
                        : Column(
                            mainAxisSize: MainAxisSize.min,
                            spacing: 12,
                            children: [
                              Text(_why!, textAlign: TextAlign.center),
                              OutlinedButton(onPressed: () => unawaited(_load()), child: const Text('再試一次')),
                            ],
                          ),
                  )
                : ListView(
                    padding: EdgeInsets.only(bottom: MediaQuery.paddingOf(context).bottom + 16),
                    children: [
                      Padding(
                        padding: const EdgeInsets.fromLTRB(16, 8, 16, 4),
                        child: Text(
                          moves.isEmpty
                              ? 'TA走進房間以後，這裡才會列出TA會的動作。'
                              : '打開的動作，TA回話時可以自己選來做，要不要做由TA決定。點名字看TA做一次，右邊的筆可以改名。'
                                    '${on > _most ? '\n開了 $on 個，TA只看得到最前面 $_most 個。' : ''}',
                          style: quiet,
                        ),
                      ),
                      for (final (title, face) in [('動作', false), ('表情', true)])
                        if (moves.any((move) => move.face == face)) ...[
                          Padding(
                            padding: const EdgeInsets.fromLTRB(16, 14, 16, 2),
                            child: Text(title, style: theme.textTheme.titleSmall),
                          ),
                          for (final move in moves)
                            if (move.face == face)
                              ListTile(
                                key: ValueKey(move.id),
                                contentPadding: const EdgeInsets.only(left: 16, right: 8),
                                title: Text(move.name),
                                onTap: _ready
                                    ? () {
                                        if (roomPlay(_stage, move.id)) HisActs.of(widget.link).did('move', name: move.name);
                                      }
                                    : null,
                                trailing: Row(
                                  mainAxisSize: MainAxisSize.min,
                                  children: [
                                    IconButton(
                                      tooltip: '改名',
                                      icon: const Icon(AppIcons.edit, size: 18),
                                      onPressed: () => unawaited(_rename(move)),
                                    ),
                                    Semantics(
                                      label: 'TA可以做${move.name}',
                                      child: Switch(
                                        value: move.on,
                                        onChanged: (value) => unawaited(_set(move, on: value)),
                                      ),
                                    ),
                                  ],
                                ),
                              ),
                        ],
                    ],
                  ),
          ),
        ],
      ),
    );
  }
}

class _Rename extends StatefulWidget {
  const _Rename({required this.name});

  final String name;

  @override
  State<_Rename> createState() => _RenameState();
}

class _RenameState extends State<_Rename> {
  late final _name = TextEditingController(text: widget.name);

  @override
  void dispose() {
    _name.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
    title: const Text('叫它什麼'),
    content: TextField(
      controller: _name,
      autofocus: true,
      maxLength: 20,
      decoration: const InputDecoration(helperText: '留空就改回原本的名字'),
      onSubmitted: (text) => Navigator.pop(context, text.trim()),
    ),
    actions: [
      TextButton(onPressed: () => Navigator.pop(context), child: const Text('取消')),
      TextButton(onPressed: () => Navigator.pop(context, _name.text.trim()), child: const Text('好')),
    ],
  );
}
