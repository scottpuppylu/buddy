// The sheet's layout and its notice and progress boxes are copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/update/update_sheet.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: one install route (the system installer); no release notes, patches, mirrors or browser fallback; Traditional Chinese.
import 'dart:async';

import 'package:flutter/material.dart';

import '../link/link.dart';
import '../theme/theme.dart';

/// 「21.8 MB」。
String formatSize(int bytes) => '${(bytes / 1000000).toStringAsFixed(1)} MB';

/// 有新版：下載、檢查、安裝都在這裡看。關掉也會繼續下載。
Future<void> showUpdateSheet(BuildContext context, LinkModel model) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  builder: (_) => SafeArea(top: false, child: _UpdateSheet(model: model)),
);

class _UpdateSheet extends StatelessWidget {
  const _UpdateSheet({required this.model});

  final LinkModel model;

  @override
  Widget build(BuildContext context) => ListenableBuilder(
    listenable: model,
    builder: (context, _) {
      final info = model.info;
      final app = info.newer;
      final theme = Theme.of(context);
      final muted = theme.textTheme.bodySmall?.copyWith(color: DshColors.of(context).textTertiary);
      final status = app == null ? null : _status(context, info.update, app);
      return SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(24, 0, 24, 16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(app == null ? '已經是最新的' : '新版 ${app.version}', style: theme.textTheme.titleLarge),
            const SizedBox(height: 2),
            Text(['現在是 ${info.version}', if (app != null) formatSize(app.size)].join(' · '), style: muted),
            const SizedBox(height: 16),
            if (status != null) ...[status, const SizedBox(height: 16)],
            if (app != null) ...[
              Text('裝的時候 App 會關掉，裝好再打開就行。對話和設定都會留著。', style: muted),
              const SizedBox(height: 16),
              _actions(context, info.update),
            ],
          ],
        ),
      );
    },
  );

  Widget? _status(BuildContext context, UpdateState update, AppUpdate app) {
    final colors = DshColors.of(context);
    final scheme = Theme.of(context).colorScheme;
    switch (update.phase) {
      case UpdatePhase.idle:
        return null;
      case UpdatePhase.loading:
        return _Progress(
          title: '下載中 ${(update.got * 100 / app.size).floor()}%',
          trailing: '${formatSize(update.got)} / ${formatSize(app.size)}',
          value: update.got / app.size,
          note: '關掉這一頁也會繼續下載。',
        );
      case UpdatePhase.checking:
        return const _Progress(title: '檢查安裝檔', note: '確認和電腦上的一樣、簽章也對。');
      case UpdatePhase.installing:
        return const _Progress(title: '正在裝', note: '手機跳出畫面問要不要更新時，按「更新」。裝好 App 會自己關掉，點通知「更新好了」就回來。');
      case UpdatePhase.permission:
        return _Notice(
          icon: AppIcons.permissions,
          background: colors.warningContainer,
          foreground: colors.onWarningContainer,
          title: '要先允許它安裝',
          text: update.say.isEmpty ? '在系統設定裡打開「允許這個來源的應用程式」，回到這裡就會接著裝。安裝檔已經下載好了。' : update.say,
        );
      case UpdatePhase.ready:
        return _Notice(
          icon: AppIcons.info,
          background: scheme.surfaceContainerHighest,
          foreground: scheme.onSurfaceVariant,
          title: '已經下載好',
          text: update.say,
        );
      case UpdatePhase.failed:
        return _Notice(
          icon: AppIcons.error,
          background: colors.dangerContainer,
          foreground: colors.onDangerContainer,
          title: '沒有更新成',
          text: update.say,
        );
    }
  }

  Widget _actions(BuildContext context, UpdateState update) {
    void close() => Navigator.pop(context);
    void go() => unawaited(model.backend.update());
    final (
      String secondary,
      VoidCallback onSecondary,
      String primary,
      VoidCallback? onPrimary,
    ) = switch (update.phase) {
      UpdatePhase.idle => ('以後再說', close, '更新', go),
      UpdatePhase.loading => ('不下載了', () => unawaited(model.backend.cancelUpdate()), '放著下載', close),
      UpdatePhase.checking => ('關掉', close, '檢查中', null),
      UpdatePhase.installing => ('關掉', close, '再開一次', go),
      UpdatePhase.permission || UpdatePhase.ready => ('以後再說', close, '安裝', go),
      UpdatePhase.failed => ('以後再說', close, '再試一次', go),
    };
    return Row(
      children: [
        Expanded(
          child: OutlinedButton(onPressed: onSecondary, child: Text(secondary)),
        ),
        const SizedBox(width: 12),
        Expanded(
          child: FilledButton(onPressed: onPrimary, child: Text(primary)),
        ),
      ],
    );
  }
}

/// 有底色的一塊：圖示、標題、說明。
class _Notice extends StatelessWidget {
  const _Notice({
    required this.icon,
    required this.background,
    required this.foreground,
    required this.title,
    required this.text,
  });

  final IconData icon;
  final Color background;
  final Color foreground;
  final String title;
  final String text;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return DecoratedBox(
      decoration: ShapeDecoration(color: background, shape: AppShape.card),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(14, 12, 14, 12),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Padding(
              padding: const EdgeInsets.only(top: 1),
              child: Icon(icon, size: 20, color: foreground),
            ),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(title, style: theme.textTheme.titleSmall?.copyWith(color: foreground)),
                  const SizedBox(height: 2),
                  Text(text, style: theme.textTheme.bodyMedium?.copyWith(color: foreground, height: 1.5)),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// 標題、大小、一條細的進度，下面一句說明。
class _Progress extends StatelessWidget {
  const _Progress({required this.title, required this.note, this.trailing, this.value});

  final String title;
  final String? trailing;
  final double? value;
  final String note;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(child: Text(title, style: theme.textTheme.titleSmall)),
            if (trailing case final trailing?)
              Text(trailing, style: AppType.monoLabel(color: theme.colorScheme.onSurfaceVariant)),
          ],
        ),
        const SizedBox(height: 8),
        ClipRRect(
          borderRadius: AppShape.radiusXs,
          child: LinearProgressIndicator(value: value, minHeight: 4),
        ),
        const SizedBox(height: 8),
        Text(note, style: theme.textTheme.bodySmall?.copyWith(color: DshColors.of(context).textTertiary)),
      ],
    );
  }
}
