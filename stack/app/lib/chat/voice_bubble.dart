import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../common/brief_notice.dart';
import '../common/feel.dart';
import '../link/link.dart';
import '../theme/theme.dart';
import 'files.dart';
import 'voice_player.dart';

/// TA的語音：按一下就放，再按停；拉得到想聽的地方。
class VoiceBubble extends StatefulWidget {
  const VoiceBubble({
    super.key,
    required this.file,
    required this.store,
    required this.voice,
    required this.onMenu,
    this.onHear,
  });

  final ChatFile file;
  final FileStore store;
  final VoicePlayer voice;
  final VoidCallback onMenu;

  /// 開始放這一段（停在中間再接著放不算）。
  final VoidCallback? onHear;

  @override
  State<VoiceBubble> createState() => _VoiceBubbleState();
}

class _VoiceBubbleState extends State<VoiceBubble> {
  /// 手指正拉到哪裡，0 到 1。
  double? _drag;

  FileStore get _store => widget.store;
  VoicePlayer get _voice => widget.voice;
  String get _id => widget.file.sha256;

  @override
  void initState() {
    super.initState();
    // 看到就先拿好，按下去馬上有聲音。
    if (_store.of(_id).value.idle) unawaited(Future.microtask(() => _store.want(widget.file)));
  }

  Future<void> _tap() async {
    if (_store.of(_id).value.busy) return;
    Feel.tap();
    final path = await _store.want(widget.file);
    if (path == null || !mounted) return;
    final fresh = !_voice.isOn(_id) || (!_voice.isPlaying(_id) && _voice.at == Duration.zero);
    if (await _voice.toggle(_id, path)) {
      if (fresh) widget.onHear?.call();
    } else if (mounted) {
      showBriefNotice(context, '這段放不出來，長按可以存起來用別的 App 聽');
    }
  }

  static String _clock(Duration time) => '${time.inMinutes}:${(time.inSeconds % 60).toString().padLeft(2, '0')}';

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    return Material(
      color: scheme.surfaceContainerHigh,
      shape: AppShape.bubble,
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: () => unawaited(_tap()),
        onLongPress: widget.onMenu,
        child: SizedBox(
          width: 240,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(8, 8, 14, 8),
            child: ListenableBuilder(
              listenable: Listenable.merge([_store.of(_id), _voice]),
              builder: (context, _) {
                final state = _store.of(_id).value;
                final on = _voice.isOn(_id);
                final playing = _voice.isPlaying(_id);
                final length = on && _voice.length > Duration.zero
                    ? _voice.length
                    : Duration(seconds: widget.file.secs ?? 0);
                final part = _drag ?? (on && length > Duration.zero ? _voice.at.inMilliseconds / length.inMilliseconds : 0.0);
                final at = _drag == null ? _voice.at : length * _drag!;
                final trouble = state.why.isNotEmpty;
                return Row(
                  children: [
                    Semantics(
                      button: true,
                      label: playing ? '停' : '聽這段語音',
                      excludeSemantics: true,
                      child: Container(
                        width: 40,
                        height: 40,
                        alignment: Alignment.center,
                        decoration: BoxDecoration(color: scheme.primary, shape: BoxShape.circle),
                        child: state.busy
                            ? FileProgress(state: state, size: 20, color: scheme.onPrimary)
                            : Icon(
                                playing ? AppIcons.mediaPause : AppIcons.mediaPlay,
                                size: 20,
                                color: scheme.onPrimary,
                              ),
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: trouble
                          ? Text(
                              state.why == 'not_found' ? state.say : '沒拿到，點一下再試',
                              style: theme.textTheme.labelMedium?.copyWith(color: DshColors.of(context).danger),
                            )
                          : SliderTheme(
                              data: SliderThemeData(
                                trackHeight: 3,
                                padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 12),
                                thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 5, disabledThumbRadius: 5),
                                overlayShape: const RoundSliderOverlayShape(overlayRadius: 12),
                                activeTrackColor: scheme.primary,
                                thumbColor: scheme.primary,
                                inactiveTrackColor: scheme.onSurface.withValues(alpha: 0.16),
                                disabledActiveTrackColor: scheme.primary,
                                disabledThumbColor: scheme.primary,
                                disabledInactiveTrackColor: scheme.onSurface.withValues(alpha: 0.16),
                              ),
                              child: Slider(
                                value: math.min(1, math.max(0, part)),
                                semanticFormatterCallback: (value) => _clock(length * value),
                                onChanged: on ? (value) => setState(() => _drag = value) : null,
                                onChangeEnd: (value) {
                                  setState(() => _drag = null);
                                  unawaited(_voice.seek(length * value));
                                },
                              ),
                            ),
                    ),
                    if (!trouble && length > Duration.zero) ...[
                      const SizedBox(width: 6),
                      Text(
                        _clock(on && (playing || at > Duration.zero) ? at : length),
                        style: AppType.tabular(theme.textTheme.labelMedium!.copyWith(color: scheme.onSurfaceVariant)),
                      ),
                    ],
                  ],
                );
              },
            ),
          ),
        ),
      ),
    );
  }
}
