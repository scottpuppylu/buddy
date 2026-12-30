// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/remote/pairing_page.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: the scan, confirm, busy and failed steps only, without accounts, hosts, the 8-digit code, picking an image or other systems' scanners; the link itself is checked by the native side (XlPair.kt).
import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

import '../link/link.dart';
import '../pages/open_page.dart';
import '../room/room_prefs.dart';
import '../theme/theme.dart';

/// 相機那一塊。測試沒有相機，換成假的。
typedef ScannerBuilder = Widget Function(BuildContext context, ValueChanged<String> onCode);

enum _Step { scanning, confirming, pairing, failed }

/// 掃電腦上的 QR 碼配對：掃 → 確認名稱 → 連線。配對碼只在這裡出現，不記錄、不通知、不複製。
class PairPage extends StatefulWidget {
  const PairPage({super.key, required this.model, this.again = false, this.scanner});

  final LinkModel model;

  /// 從聊天畫面回來重新配對：成功後退回聊天畫面。
  final bool again;
  final ScannerBuilder? scanner;

  @override
  State<PairPage> createState() => _PairPageState();
}

class _PairPageState extends State<PairPage> {
  _Step _step = _Step.scanning;
  String? _link;
  String _name = '';
  String? _why;

  @override
  void initState() {
    super.initState();
    widget.model.pairLink.addListener(_fromOutside);
    if (widget.model.pairLink.value != null) WidgetsBinding.instance.addPostFrameCallback((_) => _fromOutside());
  }

  @override
  void dispose() {
    widget.model.pairLink.removeListener(_fromOutside);
    super.dispose();
  }

  void _fromOutside() {
    final link = widget.model.pairLink.value;
    if (link == null || !mounted) return;
    widget.model.pairLink.value = null;
    // 正在配對時又掃到的不理，也不留著，不然配好後又跳出來。
    if (_step == _Step.pairing) return;
    _scanned(link);
  }

  /// 這裡只看是不是配對連結和名稱，金鑰格式由原生端檢查。
  void _scanned(String text) {
    final uri = Uri.tryParse(text.trim());
    if (uri == null || uri.scheme != 'buddy' || uri.host != 'pair') {
      unawaited(widget.model.backend.notPairLink());
      setState(() {
        _step = _Step.failed;
        _why = 'not_pair';
      });
      return;
    }
    setState(() {
      _link = text.trim();
      _name = uri.queryParameters['n']?.trim() ?? '';
      _step = _Step.confirming;
    });
  }

  Future<void> _pair() async {
    final link = _link;
    if (link == null) return;
    final room = RoomScope.maybeOf(context);
    setState(() => _step = _Step.pairing);
    final why = await widget.model.backend.pair(link);
    if (why == null) room?.paired(); // 配對成功這一頁就會被換掉，所以先記
    if (!mounted) return;
    if (why != null) {
      setState(() {
        _step = _Step.failed;
        _why = why;
      });
      return;
    }
    _link = null;
    if (widget.again) await Navigator.of(context).maybePop();
  }

  void _restart() => setState(() {
    _step = _Step.scanning;
    _link = null;
    _why = null;
  });

  @override
  Widget build(BuildContext context) => Scaffold(
    appBar: AppBar(title: const Text('配對電腦')),
    body: SafeArea(
      child: ListView(
        padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
        children: [
          Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 480),
              child: AnimatedSwitcher(
                duration: AppMotion.of(context, const Duration(milliseconds: 220)),
                child: switch (_step) {
                  // 從連結進來的下一格就接手，不開相機，也就不會先問相機權限。
                  _Step.scanning when widget.model.pairLink.value != null => const SizedBox.shrink(),
                  _Step.scanning => _ScanStep(label: appLabel(context, widget.model), onCode: _scanned, scanner: widget.scanner),
                  _Step.confirming => _ConfirmStep(name: _name, onPair: () => unawaited(_pair()), onCancel: _restart),
                  _Step.pairing => const _Busy(label: '正在連到電腦'),
                  _Step.failed => _FailedStep(why: pairWhy(_why, appLabel(context, widget.model)), onAgain: _restart),
                },
              ),
            ),
          ),
        ],
      ),
    ),
  );
}

/// 配對失敗的原因，寫成看得懂的話。
String pairWhy(String? why, String label) => switch (why) {
  'not_pair' => '這不是配對用的 QR 碼。請掃電腦上「$label App 配對」頁的 QR，有兩個就掃下面那個。',
  'link' => '這個配對碼不完整或版本不對。請在電腦的「$label App 配對」頁按「產生新的 QR」再掃一次。',
  'address' => '配對碼裡沒有可以連的網址。等電腦對外的網址準備好，再按一次「產生新的 QR」。',
  'expired' => '這個配對碼過期或已經用過了。請在電腦的「$label App 配對」頁按「產生新的 QR」再掃一次。',
  'network' => '連不到電腦。請確認手機有網路、電腦開著，再試一次。',
  _ => '電腦回的內容看不懂。請在電腦的「$label App 配對」頁按「產生新的 QR」再掃一次。',
};

class _Card extends StatelessWidget {
  const _Card({required this.child});

  final Widget child;

  @override
  Widget build(BuildContext context) => GlassSurface(
    tier: GlassTier.card,
    borderRadius: AppShape.radiusLg,
    child: Padding(padding: const EdgeInsets.all(18), child: child),
  );
}

class _Busy extends StatelessWidget {
  const _Busy({required this.label});

  final String label;

  @override
  Widget build(BuildContext context) => _Card(
    child: Row(
      children: [
        const SizedBox.square(dimension: 20, child: CircularProgressIndicator(strokeWidth: 2.2)),
        const SizedBox(width: 14),
        Expanded(child: Text(label, style: Theme.of(context).textTheme.bodyLarge)),
      ],
    ),
  );
}

/// 第一次用的人要先在電腦上打開配對頁。名稱、網址、按鈕照 stack/bridge/app_gateway.py 的配對頁，那邊改了這裡要跟著改。
class _WhereToLook extends StatelessWidget {
  const _WhereToLook({required this.label});

  final String label;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final style = theme.textTheme.bodyMedium?.copyWith(color: theme.colorScheme.onSurfaceVariant, height: 1.5);
    final strong = TextStyle(color: theme.colorScheme.onSurface, fontWeight: FontWeight.w600);
    final steps = [
      TextSpan(
        children: [
          TextSpan(text: '用$label那台電腦的瀏覽器打開 '),
          TextSpan(text: '127.0.0.1:15955', style: strong),
          const TextSpan(text: '（手機上打不開）'),
        ],
      ),
      TextSpan(
        children: [
          TextSpan(text: '在「$label App 配對」頁按 '),
          TextSpan(text: '產生新的 QR', style: strong),
        ],
      ),
      const TextSpan(text: '用下面的相機掃。頁面上有兩個 QR 時，掃下面那個，上面的是下載安裝檔'),
    ];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text('QR 碼在電腦上', style: theme.textTheme.titleMedium),
        const SizedBox(height: 6),
        for (final (index, step) in steps.indexed)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text('${index + 1}. ', style: style),
                Expanded(child: Text.rich(step, style: style)),
              ],
            ),
          ),
      ],
    );
  }
}

class _ScanStep extends StatelessWidget {
  const _ScanStep({required this.label, required this.onCode, this.scanner});

  final String label;
  final ValueChanged<String> onCode;
  final ScannerBuilder? scanner;

  Future<void> _paste(BuildContext context) async {
    final data = await Clipboard.getData(Clipboard.kTextPlain);
    final text = data?.text?.trim() ?? '';
    if (!context.mounted) return;
    if (text.isEmpty) {
      ScaffoldMessenger.maybeOf(context)?.showSnackBar(const SnackBar(content: Text('剪貼簿是空的')));
      return;
    }
    onCode(text);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _WhereToLook(label: label),
        const SizedBox(height: 14),
        AspectRatio(
          aspectRatio: 1,
          child: ClipRSuperellipse(
            borderRadius: AppShape.radiusLg,
            child: scanner?.call(context, onCode) ?? _CameraScanner(onCode: onCode),
          ),
        ),
        const SizedBox(height: 14),
        Text(
          '網頁打不開？在電腦的$label設定頁搜尋「手機 App」，打開後等一分鐘再試。',
          textAlign: TextAlign.center,
          style: theme.textTheme.bodyMedium?.copyWith(color: theme.colorScheme.onSurfaceVariant, height: 1.5),
        ),
        const SizedBox(height: 6),
        Center(
          child: TextButton.icon(
            onPressed: () => unawaited(_paste(context)),
            icon: const Icon(AppIcons.paste, size: 18),
            label: const Text('貼上連結'),
          ),
        ),
      ],
    );
  }
}

class _ConfirmStep extends StatelessWidget {
  const _ConfirmStep({required this.name, required this.onPair, required this.onCancel});

  final String name;
  final VoidCallback onPair;
  final VoidCallback onCancel;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _Card(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(name.isEmpty ? '要和這台電腦配對嗎？' : '要和「$name」配對嗎？', style: theme.textTheme.titleMedium),
              const SizedBox(height: 8),
              Text(
                '只掃你自己電腦上顯示的 QR 碼。配對後，手機和電腦之間傳的都有加密，別人看不到。TA要讀才能回，所以內容也會送到TA用的模型，跟在 Discord 聊天一樣。',
                style: theme.textTheme.bodyMedium?.copyWith(color: theme.colorScheme.onSurfaceVariant, height: 1.5),
              ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        FilledButton(onPressed: onPair, child: const Text('配對')),
        const SizedBox(height: 4),
        TextButton(onPressed: onCancel, child: const Text('取消')),
      ],
    );
  }
}

class _FailedStep extends StatelessWidget {
  const _FailedStep({required this.why, required this.onAgain});

  final String why;
  final VoidCallback onAgain;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _Card(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  Icon(AppIcons.warning, size: 20, color: DshColors.of(context).danger),
                  const SizedBox(width: 10),
                  Expanded(child: Text('沒有配對成功', style: theme.textTheme.titleMedium)),
                ],
              ),
              const SizedBox(height: 8),
              Text(
                why,
                style: theme.textTheme.bodyMedium?.copyWith(color: theme.colorScheme.onSurfaceVariant, height: 1.5),
              ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        FilledButton(onPressed: onAgain, child: const Text('再掃一次')),
      ],
    );
  }
}

class _CameraScanner extends StatefulWidget {
  const _CameraScanner({required this.onCode});

  final ValueChanged<String> onCode;

  @override
  State<_CameraScanner> createState() => _CameraScannerState();
}

class _CameraScannerState extends State<_CameraScanner> {
  final _controller = MobileScannerController(
    formats: const [BarcodeFormat.qrCode],
    detectionSpeed: DetectionSpeed.noDuplicates,
  );
  bool _reported = false;

  @override
  void dispose() {
    unawaited(_controller.dispose());
    super.dispose();
  }

  void _report(BarcodeCapture capture) {
    if (!mounted || _reported) return;
    for (final code in capture.barcodes) {
      final text = code.rawValue;
      if (text == null || text.isEmpty) continue;
      _reported = true;
      unawaited(_controller.stop());
      widget.onCode(text);
      return;
    }
  }

  @override
  Widget build(BuildContext context) => Stack(
    fit: StackFit.expand,
    children: [
      MobileScanner(
        controller: _controller,
        onDetect: _report,
        errorBuilder: (context, error) => _CameraUnavailable(
          message: error.errorCode == MobileScannerErrorCode.permissionDenied
              ? '沒有相機權限。可以到手機設定打開，或用下面的「貼上連結」。'
              : '相機打不開。可以用下面的「貼上連結」。',
        ),
      ),
      const IgnorePointer(child: CustomPaint(painter: _FramePainter())),
    ],
  );
}

class _CameraUnavailable extends StatelessWidget {
  const _CameraUnavailable({required this.message});

  final String message;

  @override
  Widget build(BuildContext context) {
    final colors = DshColors.of(context);
    return ColoredBox(
      color: Theme.of(context).colorScheme.surfaceContainerHighest,
      child: Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(AppIcons.qrCode, size: 36, color: colors.textTertiary),
              const SizedBox(height: 12),
              Text(
                message,
                textAlign: TextAlign.center,
                style: Theme.of(context).textTheme.bodyMedium
                    ?.copyWith(color: Theme.of(context).colorScheme.onSurfaceVariant, height: 1.5),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Four corner brackets around the middle of the preview.
class _FramePainter extends CustomPainter {
  const _FramePainter();

  @override
  void paint(Canvas canvas, Size size) {
    final side = size.shortestSide * 0.64;
    final rect = Rect.fromCenter(center: size.center(Offset.zero), width: side, height: side);
    final arm = side * 0.16;
    final paint = Paint()
      ..color = Colors.white.withValues(alpha: 0.9)
      ..style = PaintingStyle.stroke
      ..strokeWidth = 3
      ..strokeCap = StrokeCap.round;
    for (final (corner, dx, dy) in [
      (rect.topLeft, 1.0, 1.0),
      (rect.topRight, -1.0, 1.0),
      (rect.bottomLeft, 1.0, -1.0),
      (rect.bottomRight, -1.0, -1.0),
    ]) {
      canvas
        ..drawLine(corner, corner.translate(arm * dx, 0), paint)
        ..drawLine(corner, corner.translate(0, arm * dy), paint);
    }
  }

  @override
  bool shouldRepaint(_FramePainter oldDelegate) => false;
}
