import 'dart:async';

import 'package:audio_session/audio_session.dart';
import 'package:flutter/foundation.dart';
import 'package:just_audio/just_audio.dart';

/// 播TA的語音。整個 App 一個：放下一段，上一段就停。
class VoicePlayer extends ChangeNotifier {
  AudioPlayer? _player;
  AudioSession? _session;
  String? _on;
  String? _path;
  bool _gone = false;

  bool _playing = false;
  Duration _at = Duration.zero;
  Duration _length = Duration.zero;

  /// 現在放的（或停在中間的）是不是這一段。
  bool isOn(String sha256) => _on == sha256;
  bool isPlaying(String sha256) => _playing && _on == sha256;

  /// 正在放的檔；停著是 null。
  String? get playing => _playing ? _path : null;
  Duration get at => _at;
  Duration get length => _length;

  /// 放、停、接著放。放不出來回 false。
  Future<bool> toggle(String sha256, String path) async {
    try {
      final player = _player ??= await _make();
      if (_gone) return true;
      if (_on != sha256) {
        _on = sha256;
        _path = path;
        _at = _length = Duration.zero;
        notifyListeners();
        _length = await player.setFilePath(path) ?? Duration.zero;
        if (_on != sha256) return true;
      } else if (_playing) {
        await player.pause();
        await _quiet();
        return true;
      }
      // 放完或暫停才會回來，不等它。
      unawaited(player.play());
      return true;
    } on PlayerInterruptedException {
      // 還沒開始放就按了別段。
      return true;
    } on Exception {
      if (_on == sha256) _on = null;
      if (!_gone) notifyListeners();
      return false;
    }
  }

  Future<void> seek(Duration to) async {
    _at = to;
    notifyListeners();
    await _player?.seek(to);
  }

  Future<AudioPlayer> _make() async {
    // 走媒體音量；放的時候請音樂先停，放完還給它。來電、拔耳機由套件自己停。
    final session = _session = await AudioSession.instance;
    await session.configure(
      const AudioSessionConfiguration(
        androidAudioAttributes: AndroidAudioAttributes(
          contentType: AndroidAudioContentType.speech,
          usage: AndroidAudioUsage.media,
        ),
        androidAudioFocusGainType: AndroidAudioFocusGainType.gainTransient,
        androidWillPauseWhenDucked: true,
      ),
    );
    final player = AudioPlayer();
    player.positionStream.listen((at) {
      if (!_playing || at == _at) return;
      _at = at;
      notifyListeners();
    });
    player.playerStateStream.listen((state) {
      final done = state.processingState == ProcessingState.completed;
      if (done && state.playing) unawaited(_finish(player));
      final playing = state.playing && !done;
      if (playing == _playing) return;
      _playing = playing;
      notifyListeners();
    });
    return player;
  }

  /// 放完回到開頭，再按就是重聽。
  Future<void> _finish(AudioPlayer player) async {
    await player.pause();
    await player.seek(Duration.zero);
    _at = Duration.zero;
    if (!_gone) notifyListeners();
    await _quiet();
  }

  Future<void> _quiet() async => _session?.setActive(false);

  @override
  void dispose() {
    _gone = true;
    unawaited(_player?.dispose());
    super.dispose();
  }
}
