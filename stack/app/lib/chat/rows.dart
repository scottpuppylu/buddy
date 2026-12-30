import 'package:flutter/foundation.dart';

import '../link/link.dart';

/// 聊天列表的一列。列表只看 [key]、[stable]、[isMessage]。
@immutable
sealed class ChatRow {
  const ChatRow();

  String get key;

  /// 這一列會不會留著（「輸入中」不會）。
  bool get stable => true;

  /// 算不算一則訊息（未讀數用）。
  bool get isMessage => false;
}

class UserRow extends ChatRow {
  const UserRow(this.message);

  final ChatMessage message;

  @override
  String get key => message.key;

  @override
  bool get isMessage => true;

  /// 這支手機自己送的（不是從電腦補回來的舊訊息）。
  bool get local => message.seq == null && !message.past;

  bool get pending => message.send != SendState.stored;
}

class HerRow extends ChatRow {
  const HerRow(this.message, {required this.first});

  final ChatMessage message;

  /// 連續幾則裡的第一則，旁邊畫頭像。
  final bool first;

  @override
  String get key => message.key;

  @override
  bool get isMessage => true;
}

/// TA問能不能做的那一則，下面有按鈕。
class ApprovalRow extends ChatRow {
  const ApprovalRow(this.message, {required this.first});

  final ChatMessage message;
  final bool first;

  @override
  String get key => message.key;

  @override
  bool get isMessage => true;
}

class NoticeRow extends ChatRow {
  const NoticeRow(this.message);

  final ChatMessage message;

  @override
  String get key => message.key;

  @override
  bool get isMessage => true;
}

class DayRow extends ChatRow {
  const DayRow(this.day);

  final DateTime day;

  @override
  String get key => 'day:${day.year}-${day.month}-${day.day}';
}

class TypingRow extends ChatRow {
  const TypingRow();

  @override
  String get key => 'typing';

  @override
  bool get stable => false;
}

/// 把訊息排成列：換日插日期，TA連續幾則只有第一則畫頭像。
List<ChatRow> buildRows(List<ChatMessage> messages, {required bool typing}) {
  final rows = <ChatRow>[];
  final days = <String>{};
  ChatMessage? previous;
  for (final message in messages) {
    final at = message.at;
    final day = DayRow(DateTime(at.year, at.month, at.day));
    var fresh = false;
    // 時間偶爾往回跳一天（手機時鐘不準、補送）時，同一天的日期不重複畫。
    if (days.add(day.key)) {
      rows.add(day);
      fresh = true;
    }
    final first = fresh || previous == null || previous.mine || previous.kind == 'notice';
    rows.add(
      message.mine
          ? UserRow(message)
          : message.approval != null
          ? ApprovalRow(message, first: first)
          : message.kind == 'notice' && message.text.isNotEmpty && message.extra.onlyText
          ? NoticeRow(message)
          : HerRow(message, first: first),
    );
    previous = message;
  }
  if (typing) rows.add(const TypingRow());
  return rows;
}

const _weekdays = ['一', '二', '三', '四', '五', '六', '日'];

String dayLabel(DateTime day, {DateTime? now}) {
  final today = now ?? DateTime.now();
  final days = DateTime.utc(
    today.year,
    today.month,
    today.day,
  ).difference(DateTime.utc(day.year, day.month, day.day)).inDays;
  if (days == 0) return '今天';
  if (days == 1) return '昨天';
  final date = '${day.month} 月 ${day.day} 日（${_weekdays[day.weekday - 1]}）';
  return day.year == today.year ? date : '${day.year} 年 $date';
}

String timeLabel(DateTime at) => '${at.hour.toString().padLeft(2, '0')}:${at.minute.toString().padLeft(2, '0')}';
