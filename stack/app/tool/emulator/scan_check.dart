// 掃碼套件拿掉 Google 的使用統計之後還讀不讀得到 QR 碼（AndroidManifest.xml、stack/bridge/tests/test_app_hosts.py）。升級 mobile_scanner 時跑一次。
// 用法：build_release.ps1 -Task emu -Entry tool/emulator/scan_check.dart -Out <資料夾>；QR 圖先放模擬器的 /data/local/tmp/qr.png，畫面會寫讀到什麼。
import 'package:flutter/material.dart';
import 'package:mobile_scanner/mobile_scanner.dart';

void main() {
  WidgetsFlutterBinding.ensureInitialized();
  runApp(const MaterialApp(home: Scaffold(body: Center(child: _Check()))));
}

class _Check extends StatefulWidget {
  const _Check();

  @override
  State<_Check> createState() => _CheckState();
}

class _CheckState extends State<_Check> {
  final _scanner = MobileScannerController(autoStart: false);
  late final _read = _scanner.analyzeImage('/data/local/tmp/qr.png');

  @override
  void dispose() {
    _scanner.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => FutureBuilder(
    future: _read,
    builder: (_, got) => Text(
      got.connectionState == ConnectionState.done
          ? '掃到：${got.error ?? got.data?.barcodes.map((b) => b.rawValue).join('、') ?? '沒有'}'
          : '讀取中',
    ),
  );
}
