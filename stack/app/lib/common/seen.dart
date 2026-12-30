import 'package:flutter/widgets.dart';

/// 這個 App 現在看不看得到。分割畫面時他在用另一半、拉下通知列（inactive），畫面都還在。
bool appSeen([AppLifecycleState? state]) => switch (state ?? WidgetsBinding.instance.lifecycleState) {
  null || AppLifecycleState.resumed || AppLifecycleState.inactive => true,
  _ => false,
};
