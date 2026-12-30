import 'dart:async';

import 'package:flutter/material.dart';
import 'package:local_auth/local_auth.dart';
import 'package:local_auth_android/local_auth_android.dart';

import '../common/brief_notice.dart';
import 'link.dart';

/// 目的：手機沒鎖就被別人拿走時，不能替主人按「同意」（他在設定裡可以關掉）。其他事都不擋。
///
/// 可以往下做就回 true。設定裡關掉、手機沒設螢幕鎖：直接 true。
Future<bool> unlockFirst(BuildContext context, LinkBackend backend, String reason) async {
  final info = await backend.info();
  if (!info.askUnlock) return true;
  if (!context.mounted) return false;
  final say = await backend.unlock(reason);
  if (say != null) debugPrint('unlock: not passed, nothing sent${say.isEmpty ? '' : ' ($say)'}');
  if (say != null && info.can('facts_guard')) unawaited(_report(backend, say));
  if (say != null && say.isNotEmpty && context.mounted) showBriefNotice(context, say);
  return say == null;
}

/// 沒過的讓電腦記一筆，事後查得到。只說為什麼，不帶他按的是什麼。
Future<void> _report(LinkBackend backend, String say) => backend.call('facts', {
  'id': newId(),
  'items': [
    {
      'kind': 'guard',
      'what': 'unlock',
      'why': say.isEmpty
          ? 'cancel'
          : say == _lockout
          ? 'lockout'
          : 'error',
      'at': DateTime.now().millisecondsSinceEpoch ~/ 1000,
    },
  ],
});

const _lockout = '試太多次了，先用螢幕鎖解開手機，等一下再按';

/// 電腦說要先解鎖的按鈕（[CardAction.unlock]）。
Future<bool> unlockAction(BuildContext context, LinkBackend backend, CardAction action) =>
    unlockFirst(context, backend, '「${action.label}」之前，先確認是你');

/// 叫出系統的解鎖畫面。成功（或沒有鎖可以解）回 null；自己取消回空字；其他回給人看的一句。
Future<String?> openUnlock(String reason) async {
  try {
    final passed = await LocalAuthentication().authenticate(
      localizedReason: reason,
      authMessages: const [AndroidAuthMessages(signInTitle: '先確認是你', signInHint: '', cancelButton: '取消')],
    );
    return passed ? null : '';
  } on LocalAuthException catch (e) {
    return unlockAnswer(e.code);
  }
}

@visibleForTesting
String? unlockAnswer(LocalAuthExceptionCode code) => switch (code) {
  // 同時收指紋和螢幕鎖，兩種都沒有才會到這裡：手機根本沒鎖，不能因此按不了。
  LocalAuthExceptionCode.noCredentialsSet ||
  LocalAuthExceptionCode.noBiometricHardware ||
  LocalAuthExceptionCode.noBiometricsEnrolled => null,
  LocalAuthExceptionCode.userCanceled ||
  LocalAuthExceptionCode.systemCanceled ||
  LocalAuthExceptionCode.timeout ||
  LocalAuthExceptionCode.authInProgress => '',
  LocalAuthExceptionCode.temporaryLockout || LocalAuthExceptionCode.biometricLockout => _lockout,
  _ => '手機現在叫不出解鎖畫面，等一下再按',
};
