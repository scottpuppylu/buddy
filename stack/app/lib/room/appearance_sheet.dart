// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/companion/companion_appearance_sheet.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: no talk styles, mood scenes or 'follow the app' colour (the colour is the whole App's); a plain sheet of this App; words in Traditional Chinese.
import 'dart:async';

import 'package:flutter/material.dart';

import '../common/brief_notice.dart';
import '../common/expand_reveal.dart';
import '../common/feel.dart';
import '../common/pressable.dart';
import '../link/acts.dart';
import '../theme/accent.dart';
import '../theme/theme.dart';
import 'appearance.dart';
import 'backdrop.dart';
import 'hue_slider.dart';
import 'island.dart';
import 'room_prefs.dart';
import 'segmented_pill.dart';

/// 房間的樣子：背景、主色、明暗。一邊改，後面的房間就跟著變。
/// 從 Navigator 那層打開：從房間裡開會把當下的主題凍住，換明暗時面板自己不變。
Future<void> showCompanionAppearanceSheet(
  BuildContext context,
  RoomPrefs room, {
  required HisActs acts,
  required String name,
}) =>
    showModalBottomSheet<void>(
      context: Navigator.of(context).context,
      isScrollControlled: true,
      showDragHandle: true,
      useSafeArea: true,
      builder: (_) => _CompanionAppearanceSheet(room: room, acts: acts, name: name),
    );

class _CompanionAppearanceSheet extends StatefulWidget {
  const _CompanionAppearanceSheet({required this.room, required this.acts, required this.name});

  final RoomPrefs room;
  final HisActs acts;
  final String name;

  @override
  State<_CompanionAppearanceSheet> createState() => _CompanionAppearanceSheetState();
}

class _CompanionAppearanceSheetState extends State<_CompanionAppearanceSheet> {
  static const _cantOpen = '這張照片打不開，換一張試試';

  bool _pickingImage = false;

  RoomPrefs get _room => widget.room;
  CompanionAppearance get _look => _room.appearance;
  set _look(CompanionAppearance next) => _room.appearance = next;

  Future<void> _pickImage() async {
    if (_pickingImage) return;
    setState(() => _pickingImage = true);
    try {
      final ok = await _room.pickImage();
      if (!mounted || ok == null) return;
      ok ? Feel.tap() : showBriefNotice(context, _cantOpen);
    } on Object {
      if (mounted) showBriefNotice(context, _cantOpen);
    } finally {
      if (mounted) setState(() => _pickingImage = false);
    }
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(listenable: _room, builder: (context, _) => _sheet(context));

  Widget _sheet(BuildContext context) {
    final appearance = _look;
    final previewTheme = companionRoomTheme(appearance, MediaQuery.platformBrightnessOf(context));
    final isDefault = appearance == const CompanionAppearance();
    final fixed = switch (appearance.backdrop) {
      CompanionBackdropKind.water => '海底一直是深色',
      CompanionBackdropKind.island => '鯨嶼的明暗跟著時候：清晨是亮的，落日和深夜是暗的',
      _ => null,
    };

    return SafeArea(
      top: false,
      child: ConstrainedBox(
        constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * 0.86),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Padding(
              padding: const EdgeInsets.fromLTRB(20, 0, 12, 6),
              child: Row(
                children: [
                  Expanded(child: Text('房間的樣子', style: Theme.of(context).textTheme.titleMedium)),
                  if (!isDefault)
                    TextButton(
                      onPressed: _pickingImage
                          ? null
                          : () {
                              Feel.tap();
                              _room.dropImage();
                              _room.dropIsland();
                              _look = const CompanionAppearance();
                            },
                      child: const Text('還原'),
                    ),
                ],
              ),
            ),
            Flexible(
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(20, 2, 20, 20),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    // ── Live room miniature preview ──────────────────────────────
                    Theme(
                      data: previewTheme,
                      child: _RoomPreviewCard(
                        appearance: appearance,
                        name: widget.name,
                      ),
                    ),
                    const SizedBox(height: 18),

                    // ── Room backdrop ────────────────────────────────────────────
                    _SectionHeading('背景'),
                    const SizedBox(height: 8),
                    _BackdropKindRow(
                      appearance: appearance,
                      onPick: (kind) {
                        Feel.tap();
                        if (kind == CompanionBackdropKind.image && !appearance.hasImage) {
                          unawaited(_pickImage());
                        } else {
                          _look = appearance.copyWith(backdrop: kind);
                        }
                      },
                    ),
                    ExpandReveal(
                      open: appearance.backdrop == CompanionBackdropKind.image,
                      child: Padding(
                        padding: const EdgeInsets.only(top: 12),
                        child: _CustomImageControls(
                          appearance: appearance,
                          picking: _pickingImage,
                          onPick: _pickImage,
                          onClear: () {
                            Feel.tap();
                            _room.dropImage();
                          },
                          onBlurChanged: (v) => _look = appearance.copyWith(imageBlur: v),
                          onDimChanged: (v) => _look = appearance.copyWith(imageDim: v),
                        ),
                      ),
                    ),
                    ExpandReveal(
                      open: appearance.backdrop == CompanionBackdropKind.island,
                      child: Padding(
                        padding: const EdgeInsets.only(top: 12),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: [
                            SegmentedPill<IslandMood>(
                              segments: [for (final mood in IslandMood.values) PillSegment(mood, mood.label)],
                              selected: appearance.islandMood,
                              onChanged: (mood) => _look = appearance.copyWith(islandMood: mood),
                            ),
                            const SizedBox(height: 8),
                            FilledButton.tonalIcon(
                              icon: const Icon(AppIcons.fullscreen, size: 18),
                              label: const Text('打開鯨嶼轉一轉'),
                              onPressed: feelTap(() => unawaited(openIsland(context, _room, widget.acts))),
                            ),
                          ],
                        ),
                      ),
                    ),
                    const SizedBox(height: 20),

                    // ── Accent color ─────────────────────────────────────────────
                    _SectionHeading('主色'),
                    const SizedBox(height: 10),
                    _AccentPaletteStrip(
                      appearance: appearance,
                      onSelect: (choice) {
                        Feel.tap();
                        _look = appearance.copyWith(accent: choice);
                      },
                    ),
                    ExpandReveal(
                      open: appearance.accent == CompanionAccentChoice.custom,
                      child: Padding(
                        padding: const EdgeInsets.only(top: 12),
                        child: GlassSurface(
                          tier: GlassTier.card,
                          borderRadius: AppShape.radiusMd,
                          padding: const EdgeInsets.fromLTRB(14, 10, 14, 10),
                          child: HueSlider(
                            hue: appearance.customHue,
                            brightness: previewTheme.brightness,
                            onChanged: (hue) => _look = appearance.copyWith(customHue: hue),
                          ),
                        ),
                      ),
                    ),
                    const SizedBox(height: 20),

                    // ── Brightness ───────────────────────────────────────────────
                    _SectionHeading('明暗'),
                    const SizedBox(height: 8),
                    SegmentedPill<CompanionBrightness>(
                      key: const ValueKey('companion-brightness-pill'),
                      segments: [
                        PillSegment(CompanionBrightness.dark, '深色'),
                        PillSegment(CompanionBrightness.light, '淺色'),
                        PillSegment(CompanionBrightness.system, '跟著手機'),
                      ],
                      selected: appearance.brightness,
                      onChanged: fixed != null
                          ? null
                          : (value) => _look = appearance.copyWith(brightness: value),
                    ),
                    if (fixed != null)
                      Padding(
                        padding: const EdgeInsets.fromLTRB(4, 8, 4, 0),
                        child: Text(
                          fixed,
                          style: Theme.of(context).textTheme.labelSmall
                              ?.copyWith(color: DshColors.of(context).textTertiary),
                        ),
                      ),
                  ],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _SectionHeading extends StatelessWidget {
  const _SectionHeading(this.label);

  final String label;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(left: 4),
    child: Text(label, style: Theme.of(context).textTheme.titleSmall),
  );
}

/// The room in small: its backdrop, and a few words as they are set in it.
class _RoomPreviewCard extends StatelessWidget {
  const _RoomPreviewCard({required this.appearance, required this.name});

  final CompanionAppearance appearance;
  final String name;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    Widget line(String text, {required bool mine}) => Align(
      alignment: mine ? Alignment.centerRight : Alignment.centerLeft,
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 8),
        decoration: ShapeDecoration(
          color: mine
              ? scheme.primary.withValues(alpha: 0.9)
              : scheme.surfaceContainerHighest.withValues(alpha: 0.86),
          shape: RoundedSuperellipseBorder(borderRadius: AppShape.radiusMd),
        ),
        child: Text(
          text,
          style: theme.textTheme.bodyMedium?.copyWith(color: mine ? scheme.onPrimary : scheme.onSurface),
        ),
      ),
    );
    return ExcludeSemantics(
      child: IgnorePointer(
        child: ClipRSuperellipse(
          borderRadius: AppShape.radiusLg,
          child: SizedBox(
            height: 168,
            child: CompanionBackdropSwatch(
              appearance: appearance,
              child: MediaQuery.withClampedTextScaling(
                maxScaleFactor: 1,
                child: Padding(
                  padding: const EdgeInsets.fromLTRB(16, 12, 16, 16),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Center(
                        child: Text(name, style: theme.textTheme.labelLarge?.copyWith(fontWeight: FontWeight.w600)),
                      ),
                      const Spacer(),
                      line('房間換成這樣', mine: true),
                      const SizedBox(height: 8),
                      line('這是TA說話的樣子', mine: false),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _BackdropKindRow extends StatelessWidget {
  const _BackdropKindRow({required this.appearance, required this.onPick});

  final CompanionAppearance appearance;
  final ValueChanged<CompanionBackdropKind> onPick;

  @override
  Widget build(BuildContext context) {
    final items = [
      (CompanionBackdropKind.theme, AppIcons.generating, '漸層'),
      (CompanionBackdropKind.water, AppIcons.companionInvite, '海底'),
      (CompanionBackdropKind.island, AppIcons.whaleIsland, '鯨嶼'),
      (CompanionBackdropKind.image, AppIcons.image, '自己的照片'),
    ];
    return Row(
      children: [
        for (final (i, (kind, icon, label)) in items.indexed) ...[
          if (i > 0) const SizedBox(width: 8),
          Expanded(
            child: _BackdropKindCard(
              kind: kind,
              icon: icon,
              label: label,
              appearance: appearance,
              selected: appearance.backdrop == kind,
              onTap: () => onPick(kind),
            ),
          ),
        ],
      ],
    );
  }
}

class _BackdropKindCard extends StatelessWidget {
  const _BackdropKindCard({
    required this.kind,
    required this.icon,
    required this.label,
    required this.appearance,
    required this.selected,
    required this.onTap,
  });

  final CompanionBackdropKind kind;
  final IconData icon;
  final String label;
  final CompanionAppearance appearance;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final preview = appearance.copyWith(backdrop: kind);
    final duration = AppMotion.of(context, AppMotion.quick);

    return Pressable(
      onTap: onTap,
      semanticLabel: label,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          AnimatedContainer(
            duration: duration,
            height: 54,
            decoration: ShapeDecoration(
              shape: RoundedSuperellipseBorder(
                borderRadius: AppShape.radiusMd,
                side: BorderSide(
                  color: selected ? scheme.primary : scheme.outlineVariant.withValues(alpha: 0.55),
                  width: selected ? 1.8 : 0.6,
                ),
              ),
            ),
            padding: const EdgeInsets.all(2),
            child: ClipRSuperellipse(
              borderRadius: BorderRadius.circular(AppShape.md - 2),
              child: CompanionBackdropSwatch(
                appearance: preview,
                child: Center(
                  child: Container(
                    width: 26,
                    height: 26,
                    decoration: BoxDecoration(color: Colors.black.withValues(alpha: 0.24), shape: BoxShape.circle),
                    child: Icon(icon, size: 14, color: Colors.white.withValues(alpha: 0.92)),
                  ),
                ),
              ),
            ),
          ),
          const SizedBox(height: 6),
          FittedBox(
            fit: BoxFit.scaleDown,
            child: AnimatedDefaultTextStyle(
              duration: duration,
              style: theme.textTheme.labelSmall!.copyWith(
                color: selected ? scheme.primary : DshColors.of(context).textTertiary,
                fontWeight: selected ? FontWeight.w600 : FontWeight.w500,
              ),
              child: Text(label, maxLines: 1),
            ),
          ),
        ],
      ),
    );
  }
}

class _CustomImageControls extends StatelessWidget {
  const _CustomImageControls({
    required this.appearance,
    required this.picking,
    required this.onPick,
    required this.onClear,
    required this.onBlurChanged,
    required this.onDimChanged,
  });

  final CompanionAppearance appearance;
  final bool picking;
  final VoidCallback onPick;
  final VoidCallback onClear;
  final ValueChanged<double> onBlurChanged;
  final ValueChanged<double> onDimChanged;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = DshColors.of(context);
    final hasImage = appearance.hasImage;

    return GlassSurface(
      tier: GlassTier.card,
      borderRadius: AppShape.radiusMd,
      padding: const EdgeInsets.fromLTRB(14, 12, 14, 10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Expanded(
                child: FilledButton.tonalIcon(
                  onPressed: picking ? null : onPick,
                  icon: Icon(AppIcons.gallery, size: 17),
                  label: Text(hasImage ? '換一張' : '選一張照片'),
                  style: FilledButton.styleFrom(
                    shape: const StadiumBorder(),
                    minimumSize: const Size(0, 40),
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  ),
                ),
              ),
              if (hasImage) ...[
                const SizedBox(width: 8),
                OutlinedButton(
                  onPressed: picking ? null : onClear,
                  style: OutlinedButton.styleFrom(
                    shape: const StadiumBorder(),
                    minimumSize: const Size(0, 40),
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                    foregroundColor: colors.danger,
                    side: BorderSide(color: colors.danger.withValues(alpha: 0.4)),
                  ),
                  child: Text('拿掉'),
                ),
              ],
            ],
          ),
          if (hasImage) ...[
            const SizedBox(height: 12),
            _SliderRow(
              label: '模糊',
              valueText: '${appearance.imageBlur.round()}',
              value: appearance.imageBlur,
              min: 0,
              max: 24,
              onChanged: onBlurChanged,
            ),
            const SizedBox(height: 4),
            _SliderRow(
              label: '壓暗',
              valueText: '${(appearance.imageDim * 100).round()}%',
              value: appearance.imageDim,
              min: 0,
              max: 0.68,
              onChanged: onDimChanged,
            ),
          ],
          if (!hasImage)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text('照片只留在這支手機裡', style: theme.textTheme.labelSmall?.copyWith(color: colors.textTertiary)),
            ),
        ],
      ),
    );
  }
}

class _SliderRow extends StatelessWidget {
  const _SliderRow({
    required this.label,
    required this.valueText,
    required this.value,
    required this.min,
    required this.max,
    required this.onChanged,
  });

  final String label;
  final String valueText;
  final double value;
  final double min;
  final double max;
  final ValueChanged<double> onChanged;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final colors = DshColors.of(context);
    return Row(
      children: [
        SizedBox(
          width: 68,
          child: Text(label, style: theme.textTheme.labelMedium?.copyWith(color: theme.colorScheme.onSurfaceVariant)),
        ),
        Expanded(
          child: SliderTheme(
            data: SliderTheme.of(context).copyWith(
              trackHeight: 3,
              thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 7),
              overlayShape: const RoundSliderOverlayShape(overlayRadius: 15),
            ),
            child: Slider(value: value.clamp(min, max), min: min, max: max, onChanged: onChanged),
          ),
        ),
        SizedBox(
          width: 36,
          child: FittedBox(
            fit: BoxFit.scaleDown,
            alignment: Alignment.centerRight,
            child: Text(valueText, style: theme.textTheme.labelSmall?.copyWith(color: colors.textTertiary)),
          ),
        ),
      ],
    );
  }
}

class _AccentPaletteStrip extends StatelessWidget {
  const _AccentPaletteStrip({required this.appearance, required this.onSelect});

  final CompanionAppearance appearance;
  final ValueChanged<CompanionAccentChoice> onSelect;

  @override
  Widget build(BuildContext context) {
    final brightness = Theme.of(context).brightness;
    final choices = <(CompanionAccentChoice, String, Color?, bool)>[
      (CompanionAccentChoice.mist, '霧藍', AppAccent.mist.seedFor(brightness), false),
      (CompanionAccentChoice.daiqing, '黛青', AppAccent.daiqing.seedFor(brightness), false),
      (CompanionAccentChoice.dusk, '暮紫', AppAccent.dusk.seedFor(brightness), false),
      (CompanionAccentChoice.turquoise, '松石', AppAccent.turquoise.seedFor(brightness), false),
      (CompanionAccentChoice.amber, '琥珀', AppAccent.amber.seedFor(brightness), false),
      (CompanionAccentChoice.graphite, '石墨', AppAccent.graphite.seedFor(brightness), false),
      (CompanionAccentChoice.custom, '自己調', null, true),
    ];

    Widget rowOf(List<(CompanionAccentChoice, String, Color?, bool)> row) => Row(
      children: [
        for (final (choice, label, color, rainbow) in row)
          Expanded(
            child: _AccentDotChoice(
              label: label,
              color: rainbow
                  ? AppAccent.guardedSeed(AppAccent.hueColor(appearance.customHue % 360), brightness)
                  : color!,
              rainbow: rainbow,
              selected: appearance.accent == choice,
              onTap: () => onSelect(choice),
            ),
          ),
      ],
    );

    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [rowOf(choices.sublist(0, 4)), const SizedBox(height: 12), rowOf(choices.sublist(4))],
    );
  }
}

class _AccentDotChoice extends StatelessWidget {
  const _AccentDotChoice({
    required this.label,
    required this.color,
    required this.rainbow,
    required this.selected,
    required this.onTap,
  });

  final String label;
  final Color color;
  final bool rainbow;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final scheme = theme.colorScheme;
    final duration = AppMotion.of(context, AppMotion.quick);
    final onDot = ThemeData.estimateBrightnessForColor(color) == Brightness.dark ? Colors.white : Colors.black87;

    return Pressable(
      onTap: onTap,
      semanticLabel: label,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          AnimatedContainer(
            duration: duration,
            width: 38,
            height: 38,
            padding: const EdgeInsets.all(3),
            decoration: BoxDecoration(
              shape: BoxShape.circle,
              border: Border.all(
                color: selected ? scheme.primary : scheme.outlineVariant.withValues(alpha: 0.45),
                width: selected ? 1.8 : 0.7,
              ),
            ),
            child: DecoratedBox(
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: rainbow ? null : color,
                gradient: rainbow
                    ? const SweepGradient(
                        colors: [
                          Color(0xFFE07A7A),
                          Color(0xFFE5B96F),
                          Color(0xFF75BA96),
                          Color(0xFF6BA6D9),
                          Color(0xFFA788D6),
                          Color(0xFFE07A7A),
                        ],
                      )
                    : null,
              ),
              child: AnimatedSwitcher(
                duration: duration,
                child: selected
                    ? Icon(AppIcons.selected, key: const ValueKey('on'), size: 15, color: onDot)
                    : const SizedBox.shrink(key: ValueKey('off')),
              ),
            ),
          ),
          const SizedBox(height: 5),
          Text(
            label,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            textAlign: TextAlign.center,
            style: theme.textTheme.labelSmall?.copyWith(
              fontSize: 11,
              color: selected ? scheme.primary : DshColors.of(context).textTertiary,
              fontWeight: selected ? FontWeight.w600 : FontWeight.w500,
            ),
          ),
        ],
      ),
    );
  }
}
