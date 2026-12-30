// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/b3922cc8/app/lib/ui/chat/composer.dart
// Commit b3922cc8. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: text and send only: no desktop paste, voice, footer, full screen, stop key, theme packs or pets.
// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT
import 'dart:async';
import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter/services.dart';

import '../common/expand_reveal.dart';
import '../common/feel.dart';
import '../common/smooth_size.dart';
import '../theme/theme.dart';
import 'quote.dart';

/// The editor's line height, as a multiple of its font size.
const _lineHeight = 1.45;

const double _keySize = 36;
const double _keyGap = 6;

/// Under this height above the keyboard (a sliver of a split screen) the text
/// stays beside the key: a row of its own would push it off the top.
const double _rowsMinHeight = 150;

/// The composer's own text, a step under body text.
const double _fontSize = 15.0;

/// 輸入條:chrome 玻璃 + 28 圓角,1–6 行自動增高,右下角傳送。
///
/// 圓鍵是膠囊的"端蓋":四周都留 [_keyGap],單行時膠囊高 48、圓角 28,
/// 圓鍵與膠囊兩端同心。一行放不下時文字獨佔上面的整寬,鍵在下面自成一排。
///
/// 沒連上時也能送:訊息先存在手機裡,連上後自動送出。
class Composer extends StatefulWidget {
  const Composer({
    super.key,
    required this.controller,
    required this.onSend,
    required this.hint,
    this.focusNode,
    this.keyboardInset = 0,
    this.maxLines = 6,
    this.quote,
    this.leading,
    this.attachments,
    this.ready = true,
    this.onPicture,
  });

  final TextEditingController controller;
  final FocusNode? focusNode;
  final VoidCallback onSend;
  final String hint;

  /// The keyboard's height, from a page that still knows it.
  final double keyboardInset;

  /// Visible editor lines. Longer text scrolls inside.
  final int maxLines;

  /// 文字上方的引用片；沒有引用就是 null。
  final Widget? quote;

  /// 文字左邊的「＋」；電腦還不能收檔案就沒有。
  final Widget? leading;

  /// 文字上方還沒送出的檔案；有檔案時不打字也能送。
  final Widget? attachments;

  /// 檔案都準備好了，可以送。
  final bool ready;

  /// 鍵盤貼進來的圖（貼圖、GIF）。
  final ValueChanged<KeyboardInsertedContent>? onPicture;

  /// Editor lines for a page whose [pageContext] still carries the keyboard
  /// inset: six, or as many as fit in two fifths of the height above the
  /// keyboard at the current text size, never under two (two keep newlines
  /// and the field's own scrolling). A phone on its side with the keyboard
  /// up, or very large text, would otherwise push the chat to nothing; an
  /// upright phone under a tall keyboard keeps six up to about 1.2× text.
  static int linesFor(BuildContext pageContext) {
    final available = MediaQuery.sizeOf(pageContext).height - MediaQuery.viewInsetsOf(pageContext).bottom;
    final line = MediaQuery.textScalerOf(pageContext).scale(_fontSize) * _lineHeight;
    if (line <= 0 || available <= 0) return 2;
    return (available * 0.4 / line).floor().clamp(2, 6);
  }

  @override
  State<Composer> createState() => _ComposerState();
}

class _ComposerState extends State<Composer> with SingleTickerProviderStateMixin {
  final _fieldKey = GlobalKey();
  late final _draftEmpty = ValueNotifier(widget.controller.text.trim().isEmpty);

  void _draftChanged() {
    _draftEmpty.value = widget.controller.text.trimLeft().isEmpty;
    _syncOpen(fromDraft: true);
  }

  // One value for everything that moves when the composer opens: the corners, the text's
  // width, the height and the key. One motion, not several in step.
  late final AnimationController _openController = AnimationController(vsync: this, duration: AppMotion.collapse);
  late final CurvedAnimation _open = CurvedAnimation(parent: _openController, curve: AppMotion.collapseCurve);

  /// Width the field would have on one row, between the leading and trailing keys.
  /// Updated by [_RenderComposerRows.performLayout].
  double? _restWidth;

  /// Guards against queueing duplicate post-frame draft-wrap checks in one frame.
  bool _measureScheduled = false;

  /// Set when a draft or width update arrives mid-frame while a post-frame check
  /// is already queued, so we re-measure once the new text has actually rendered.
  bool _recheckAfterMeasure = false;

  double _keyboardPeak = 0;

  void _applyOpen(bool open) {
    _openController.duration = AppMotion.of(context, AppMotion.collapse);
    if (open && _openController.status != AnimationStatus.forward && !_openController.isCompleted) {
      unawaited(_openController.forward());
    } else if (!open && _openController.status != AnimationStatus.reverse && !_openController.isDismissed) {
      unawaited(_openController.reverse());
    }
  }

  /// Whether the draft wraps past one line if laid out at the collapsed single-row width.
  /// Must run post-frame so `RenderEditable` already holds the latest text and inline chips.
  bool _draftWrapsOnOneRow() {
    final rest = _restWidth;
    if (rest == null || rest <= 0 || widget.maxLines <= 1) return false;
    final box = _fieldKey.currentContext?.findRenderObject();
    if (box is! RenderBox || !box.attached) return false;
    final line = MediaQuery.textScalerOf(context).scale(_fontSize) * _lineHeight;
    final textPad = math.max(4.0, (_keySize - line) / 2);
    final singleLine = line + 2 * textPad;
    final height = box.getDryLayout(BoxConstraints.tightFor(width: rest)).height;
    return height > singleLine + line * 0.5;
  }

  void _scheduleMeasure({bool fromDraft = false}) {
    if (_measureScheduled) {
      final phase = WidgetsBinding.instance.schedulerPhase;
      if (phase == SchedulerPhase.postFrameCallbacks || (fromDraft && phase == SchedulerPhase.persistentCallbacks)) {
        _recheckAfterMeasure = true;
      }
      return;
    }
    _measureScheduled = true;
    WidgetsBinding.instance
      ..addPostFrameCallback((_) {
        _measureScheduled = false;
        if (_recheckAfterMeasure) {
          _recheckAfterMeasure = false;
          _scheduleMeasure();
          return;
        }
        _syncOpen(canMeasure: true);
      })
      ..ensureVisualUpdate();
  }

  void _onRestWidthChanged(double width) {
    final prev = _restWidth;
    _restWidth = width;
    if (prev != null && (width - prev).abs() <= 0.5) return;
    if (widget.controller.text.isNotEmpty) _scheduleMeasure();
  }

  void _syncOpen({bool canMeasure = false, bool fromDraft = false}) {
    if (!mounted) return;
    final text = widget.controller.text;
    if (text.isEmpty || MediaQuery.sizeOf(context).height - widget.keyboardInset < _rowsMinHeight) {
      _applyOpen(false);
      return;
    }
    if (widget.maxLines > 1 && text.contains('\n')) {
      _applyOpen(true);
      return;
    }
    if (!canMeasure) {
      _scheduleMeasure(fromDraft: fromDraft);
      return;
    }
    _applyOpen(_draftWrapsOnOneRow());
  }

  void _send() {
    if (!widget.ready || (_draftEmpty.value && widget.attachments == null)) return;
    Feel.moment(Haptic.send);
    widget.onSend();
  }

  /// Hardware keyboards: Ctrl/⌘+Enter sends. IME composition never sends.
  KeyEventResult _hardwareKey(FocusNode node, KeyEvent event) {
    if (event is! KeyDownEvent) return KeyEventResult.ignored;
    final composing = widget.controller.value.composing;
    if (composing.isValid && !composing.isCollapsed) return KeyEventResult.ignored;
    final keys = HardwareKeyboard.instance;
    final key = event.logicalKey;
    if ((keys.isControlPressed || keys.isMetaPressed) &&
        (key == LogicalKeyboardKey.enter || key == LogicalKeyboardKey.numpadEnter)) {
      _send();
      return KeyEventResult.handled;
    }
    return KeyEventResult.ignored;
  }

  @override
  void initState() {
    super.initState();
    widget.controller.addListener(_draftChanged);
  }

  /// The keyboard went down with the field still focused: let go of it, or it comes back
  /// up by itself when a menu closes or another page is left.
  void _keyboardMoved(double before) {
    _syncOpen();
    final inset = widget.keyboardInset;
    if (!(ModalRoute.of(context)?.isCurrent ?? true)) return;
    if (inset > before) {
      if (inset > _keyboardPeak) _keyboardPeak = inset;
    } else if (inset < _keyboardPeak * 0.5) {
      // Most of the way down, so not the keyboard just changing height.
      _keyboardPeak = 0;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) widget.focusNode?.unfocus();
      });
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    WidgetsBinding.instance.addPostFrameCallback((_) => _syncOpen(canMeasure: true));
  }

  @override
  void didUpdateWidget(Composer oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.controller != widget.controller) {
      oldWidget.controller.removeListener(_draftChanged);
      widget.controller.addListener(_draftChanged);
      _draftChanged();
    }
    if (oldWidget.keyboardInset != widget.keyboardInset) _keyboardMoved(oldWidget.keyboardInset);
    if (oldWidget.maxLines != widget.maxLines) _scheduleMeasure();
  }

  @override
  void dispose() {
    widget.controller.removeListener(_draftChanged);
    _draftEmpty.dispose();
    _open.dispose();
    _openController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final textStyle = theme.textTheme.bodyLarge?.copyWith(fontSize: _fontSize, height: _lineHeight);
    // One line centred in the key's height: the padding that makes it so, at
    // the current text size (very large text just grows the row).
    final line = MediaQuery.textScalerOf(context).scale(_fontSize) * _lineHeight;
    final textPad = math.max(4.0, (_keySize - line) / 2);
    final field = Focus(
      key: _fieldKey,
      canRequestFocus: false,
      skipTraversal: true,
      onKeyEvent: _hardwareKey,
      child: TextField(
        controller: widget.controller,
        focusNode: widget.focusNode,
        minLines: 1,
        maxLines: widget.maxLines,
        keyboardType: TextInputType.multiline,
        textInputAction: TextInputAction.newline,
        textCapitalization: TextCapitalization.sentences,
        style: textStyle,
        cursorColor: theme.colorScheme.primary,
        contentInsertionConfiguration: switch (widget.onPicture) {
          final insert? => ContentInsertionConfiguration(
            allowedMimeTypes: const ['image/png', 'image/jpeg', 'image/gif', 'image/webp'],
            onContentInserted: insert,
          ),
          null => null,
        },
        decoration: InputDecoration(
          hintText: widget.hint,
          hintMaxLines: 1,
          hintStyle: textStyle?.copyWith(color: DshColors.of(context).textTertiary),
          filled: false,
          isDense: true,
          border: InputBorder.none,
          enabledBorder: InputBorder.none,
          focusedBorder: InputBorder.none,
          disabledBorder: InputBorder.none,
          contentPadding: EdgeInsets.symmetric(vertical: textPad),
        ),
      ),
    );
    return _ComposerGlass(
      open: _open,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          ExpandReveal(
            open: widget.quote != null,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(12, 12, 12, 0),
              child: Align(alignment: Alignment.centerLeft, child: ClosingChild(widget.quote)),
            ),
          ),
          ExpandReveal(
            open: widget.attachments != null,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(12, 8, 12, 0),
              child: Align(alignment: Alignment.centerLeft, child: ClosingChild(widget.attachments)),
            ),
          ),
          Padding(
            padding: EdgeInsets.fromLTRB(widget.leading == null ? 18 : _keyGap, _keyGap, _keyGap, _keyGap),
            child: _ComposerRows(
              open: _open,
              onRestWidthChanged: _onRestWidthChanged,
              // A new line grows the glass here: opening is its own motion, with no
              // second one chasing it.
              text: SmoothSize(
                duration: AppMotion.of(context, AppMotion.quick),
                curve: AppMotion.std,
                alignment: Alignment.bottomCenter,
                child: field,
              ),
              leading: widget.leading ?? const SizedBox.shrink(),
              trailing: ValueListenableBuilder<bool>(
                valueListenable: _draftEmpty,
                builder: (context, empty, _) => _SendButton(
                  enabled: widget.ready && (!empty || widget.attachments != null),
                  onTap: _send,
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// The composer's glass. With [open], its corners tighten as the composer opens, from
/// the capsule into a rounded rectangle.
class _ComposerGlass extends StatelessWidget {
  const _ComposerGlass({required this.open, required this.child});

  final Animation<double> open;
  final Widget child;

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: open,
    builder: (context, child) => GlassSurface(
      tier: GlassTier.chrome,
      borderRadius: BorderRadius.lerp(AppShape.radiusXl, AppShape.radiusLg, open.value),
      child: child!,
    ),
    child: child,
  );
}

/// A phone's composer, between one row and two, as [open] goes from 0 to 1:
///
/// ```
/// (+) text…          (key)      →      text…
///                                      (+)               (key)
/// ```
///
/// It lays out rather than rebuilds on every step, and the keys travel with the bottom
/// edge, so they slide down as the text takes the width.
class _ComposerRows extends MultiChildRenderObjectWidget {
  _ComposerRows({
    required this.open,
    this.onRestWidthChanged,
    required Widget text,
    required Widget leading,
    required Widget trailing,
  }) : super(children: [text, leading, trailing]);

  final Animation<double> open;
  final ValueChanged<double>? onRestWidthChanged;

  @override
  RenderObject createRenderObject(BuildContext context) => _RenderComposerRows(open, onRestWidthChanged);

  @override
  void updateRenderObject(BuildContext context, _RenderComposerRows renderObject) {
    renderObject
      ..open = open
      ..onRestWidthChanged = onRestWidthChanged;
  }
}

class _ComposerRowsParentData extends ContainerBoxParentData<RenderBox> {}

class _RenderComposerRows extends RenderBox
    with
        ContainerRenderObjectMixin<RenderBox, _ComposerRowsParentData>,
        RenderBoxContainerDefaultsMixin<RenderBox, _ComposerRowsParentData> {
  _RenderComposerRows(this._open, this.onRestWidthChanged);

  ValueChanged<double>? onRestWidthChanged;

  /// Beside the text, on one row.
  static const _gap = 8.0;

  /// The text's own inset once it has the line to itself.
  static const _inset = 8.0;

  /// Between the text and the row under it.
  static const _rows = 2.0;

  Animation<double> _open;
  set open(Animation<double> value) {
    if (identical(value, _open)) return;
    if (attached) _open.removeListener(markNeedsLayout);
    _open = value;
    if (attached) _open.addListener(markNeedsLayout);
    markNeedsLayout();
  }

  @override
  void attach(PipelineOwner owner) {
    super.attach(owner);
    _open.addListener(markNeedsLayout);
  }

  @override
  void detach() {
    _open.removeListener(markNeedsLayout);
    super.detach();
  }

  @override
  void setupParentData(RenderBox child) {
    if (child.parentData is! _ComposerRowsParentData) child.parentData = _ComposerRowsParentData();
  }

  double _restWidth(double width, double leading, double trailing) =>
      math.max(0.0, width - (leading > 0 ? leading + _gap : 0) - _gap - trailing);

  double _textWidth(double width, double leading, double trailing) {
    final rest = _restWidth(width, leading, trailing);
    return math.max(0.0, ui.lerpDouble(rest, width - 2 * _inset, _open.value)!);
  }

  Size _measure(BoxConstraints constraints, ChildLayouter layoutChild) {
    final [text, leading, trailing] = getChildrenAsList();
    final width = constraints.maxWidth;
    final loose = BoxConstraints(maxWidth: width);
    final lead = layoutChild(leading, loose);
    final trail = layoutChild(trailing, loose);
    final field = layoutChild(text, BoxConstraints.tightFor(width: _textWidth(width, lead.width, trail.width)));
    final keys = math.max(lead.height, trail.height);
    final height = ui.lerpDouble(math.max(field.height, keys), field.height + _rows + keys, _open.value)!;
    return constraints.constrain(Size(width, height));
  }

  @override
  Size computeDryLayout(covariant BoxConstraints constraints) =>
      _measure(constraints, ChildLayoutHelper.dryLayoutChild);

  @override
  void performLayout() {
    size = _measure(constraints, ChildLayoutHelper.layoutChild);
    final [text, leading, trailing] = getChildrenAsList();
    onRestWidthChanged?.call(_restWidth(size.width, leading.size.width, trailing.size.width));
    final t = _open.value;
    void place(RenderBox child, double x, double y) =>
        (child.parentData! as _ComposerRowsParentData).offset = Offset(x, y);
    final restX = leading.size.width > 0 ? leading.size.width + _gap : 0.0;
    final keys = math.max(leading.size.height, trailing.size.height);
    final restTop = math.max(0.0, math.max(text.size.height, keys) - text.size.height);
    place(text, ui.lerpDouble(restX, _inset, t)!, ui.lerpDouble(restTop, 0, t)!);
    // On one centre line, whatever their heights.
    double centred(RenderBox child) => size.height - keys + (keys - child.size.height) / 2;
    place(leading, 0, centred(leading));
    place(trailing, size.width - trailing.size.width, centred(trailing));
  }

  @override
  void paint(PaintingContext context, Offset offset) => defaultPaint(context, offset);

  @override
  bool hitTestChildren(BoxHitTestResult result, {required Offset position}) =>
      defaultHitTestChildren(result, position: position);
}

/// 圓鍵:↑ 傳送(實心主色)。禁用時是 onSurface 12% 的底。
class _SendButton extends StatefulWidget {
  const _SendButton({required this.enabled, required this.onTap});

  final bool enabled;
  final VoidCallback onTap;

  @override
  State<_SendButton> createState() => _SendButtonState();
}

class _SendButtonState extends State<_SendButton> {
  bool _pressed = false;

  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    final fluid = AppMotion.fluid(context);
    final enabled = widget.enabled;
    final bg = enabled ? colors.primary : colors.onSurface.withValues(alpha: 0.12);
    final fg = enabled ? colors.onPrimary : colors.onSurface.withValues(alpha: 0.38);
    return Semantics(
      button: true,
      enabled: enabled,
      label: '送出',
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTap: enabled ? widget.onTap : null,
        onTapDown: enabled ? (_) => setState(() => _pressed = true) : null,
        onTapUp: enabled ? (_) => setState(() => _pressed = false) : null,
        onTapCancel: () => setState(() => _pressed = false),
        child: AnimatedScale(
          scale: _pressed ? 0.9 : 1,
          duration: fluid && !_pressed ? AppMotion.thumbCurve.duration : AppMotion.of(context, AppMotion.press),
          curve: fluid && !_pressed ? AppMotion.thumbCurve : AppMotion.std,
          child: AnimatedContainer(
            duration: AppMotion.of(context, AppMotion.quick),
            width: _keySize,
            height: _keySize,
            decoration: BoxDecoration(color: bg, shape: BoxShape.circle),
            child: Icon(AppIcons.send, size: 20, color: fg),
          ),
        ),
      ),
    );
  }
}
