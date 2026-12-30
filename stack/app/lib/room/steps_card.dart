import 'dart:math';

import 'package:flutter/material.dart';

import '../common/expand_reveal.dart';
import '../common/feel.dart';
import '../chat/chat_row_list.dart';
import '../theme/theme.dart';

/// TA做這件事的步驟：平常收成一行，點開才看。
class RoomSteps extends StatefulWidget {
  const RoomSteps({super.key, required this.steps, this.title = '這次做了什麼'});

  final List<String> steps;
  final String title;

  @override
  State<RoomSteps> createState() => _RoomStepsState();
}

class _RoomStepsState extends State<RoomSteps> {
  bool _open = false;

  void _toggle() {
    setState(() => _open = !_open);
    if (_open) Future<void>.delayed(AppMotion.of(context, AppMotion.collapse), _show);
  }

  /// 展開的部分被輸入框蓋住就捲上來；最多捲到這張卡的頂端。
  void _show() {
    if (!mounted || !_open) return;
    final list = Scrollable.maybeOf(context);
    final box = context.findRenderObject();
    final view = list?.context.findRenderObject();
    if (list == null || box is! RenderBox || view is! RenderBox) return;
    final top = box.localToGlobal(Offset.zero, ancestor: view).dy;
    final inset = context.findAncestorWidgetOfExactType<ChatRowList>()?.bottomInset ?? 0;
    final under = min(top, top + box.size.height + AppSpace.sm - (view.size.height - inset));
    if (under <= 0) return;
    final to = min(list.position.pixels + under, list.position.maxScrollExtent);
    final time = AppMotion.of(context, AppMotion.standard);
    time == Duration.zero ? list.position.jumpTo(to) : list.position.animateTo(to, duration: time, curve: AppMotion.std);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final quiet = DshColors.of(context).textTertiary;
    final style = theme.textTheme.bodySmall?.copyWith(color: theme.colorScheme.onSurfaceVariant);
    return Semantics(
      button: true,
      expanded: _open,
      child: InkWell(
        customBorder: AppShape.card,
        onTap: feelTap(_toggle),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 8),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: [
              Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(AppIcons.todo, size: 15, color: quiet),
                  const SizedBox(width: 6),
                  Flexible(
                    child: Text(
                      widget.title,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: style,
                    ),
                  ),
                  const SizedBox(width: 4),
                  Icon(_open ? AppIcons.collapse : AppIcons.keyDown, size: 13, color: quiet),
                ],
              ),
              ExpandReveal(
                open: _open,
                child: Padding(
                  padding: const EdgeInsets.only(left: 21, top: 4),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      for (final (i, step) in widget.steps.indexed)
                        Padding(
                          padding: const EdgeInsets.symmetric(vertical: 2),
                          child: Text('${i + 1}. $step', style: style),
                        ),
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
