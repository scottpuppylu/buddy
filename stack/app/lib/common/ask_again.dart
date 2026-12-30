import 'package:flutter/material.dart';

/// 還在等電腦（[say] 是 null），或拿不到：寫一句，給一顆「再試一次」。
class AskAgain extends StatelessWidget {
  const AskAgain({super.key, required this.say, required this.onAgain});

  final String? say;
  final VoidCallback onAgain;

  @override
  Widget build(BuildContext context) => Center(
    heightFactor: 1,
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 32, vertical: 48),
      child: say == null
          ? const CircularProgressIndicator()
          : Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(say!.isEmpty ? '現在拿不到，等一下再試。' : say!, textAlign: TextAlign.center),
                const SizedBox(height: 12),
                TextButton(onPressed: onAgain, child: const Text('再試一次')),
              ],
            ),
    ),
  );
}

/// 電腦說不行時給人看的一句。
String sayOf(Map<String, Object?> reply) => reply['say'] is String ? reply['say']! as String : '';
