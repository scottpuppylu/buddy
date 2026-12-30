import 'dart:async';

import 'package:flutter/foundation.dart';

import '../chat/voice_player.dart';
import 'stage.dart';

/// 放TA的語音時，把每一刻多大聲告訴舞台，讓TA的嘴跟著開合。停、拉到別的地方都跟著。
class VoiceMouth extends ChangeNotifier {
  VoiceMouth({required this.player, required this.stage, required this.levels}) {
    player.addListener(_follow);
    _follow();
  }

  static const frameMs = 40;

  /// 差這麼多才算他拉到別的地方，不然每次報時間都要重來。
  static const _jump = Duration(milliseconds: 350);

  final VoicePlayer player;
  final CompanionStageController stage;

  /// 這個檔每 [frameMs] 毫秒多大聲；算不出來是 null。
  final Future<List<double>?> Function(String path) levels;

  String? _file;
  List<double>? _heard;
  Duration _from = Duration.zero;
  final _since = Stopwatch();

  /// TA正在說（放語音）。
  bool get speaking => _file != null;

  void _follow() {
    final file = player.playing;
    if (file == _file) {
      if (file != null && _heard != null && (player.at - _from - _since.elapsed).abs() > _jump) _tell();
      return;
    }
    _file = file;
    if (file == null) {
      _since.stop();
      stage.command('quiet');
    } else {
      _heard = null;
      unawaited(_listen(file));
    }
    notifyListeners();
  }

  Future<void> _listen(String file) async {
    final heard = await levels(file).catchError((Object _) => null);
    if (_file != file || heard == null) return;
    _heard = heard;
    _tell();
  }

  void _tell() {
    _from = player.at;
    _since
      ..reset()
      ..start();
    stage.command('loudness', {'levels': _heard!.skip(_from.inMilliseconds ~/ frameMs).toList(), 'frameMs': frameMs});
  }

  /// 舞台重開過：接著說。
  void again() {
    if (_file != null && _heard != null) _tell();
  }

  @override
  void dispose() {
    player.removeListener(_follow);
    super.dispose();
  }
}
