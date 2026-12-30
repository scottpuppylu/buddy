// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/companion/companion_backdrop.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: the four mood scenes and the subpage veil left out; the theme comes from this App's own builder; the appearance holds the accent for the whole App; the whale island and its sky.
import 'dart:io';
import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/material.dart';

import '../theme/accent.dart';
import '../theme/palette.dart';
import '../theme/theme.dart';
import 'appearance.dart';
import 'island.dart';

/// Cached companion themes keyed by visual parameters so 30fps reply streaming
/// never forces ThemeData churn down the subtree.
final _roomThemes = <(AppAccent, Brightness, bool), ThemeData>{};

/// The room's theme: the app's own for the same light and colour, its surfaces turned to float over her.
ThemeData companionRoomTheme(CompanionAppearance appearance, Brightness platformBrightness) {
  final accent = appearance.resolveAccent();
  final brightness = appearance.resolveBrightness(platformBrightness);
  final water = appearance.backdrop == CompanionBackdropKind.water;
  final key = (accent, brightness, water);
  if (_roomThemes.length > 16) _roomThemes.clear();
  return _roomThemes.putIfAbsent(key, () {
    final base = buildAppTheme(brightness, accent: accent);
    return base.copyWith(
      extensions: [
        for (final extension in base.extensions.values)
          if (extension is DshSurfaces)
            companionRoomSurfaces(extension, brightness: brightness, water: water)
          else
            extension,
      ],
    );
  });
}

/// Nothing in her room is outlined: what floats is told by its shade and the soft shadow under it.
const _none = Color(0x00000000);

/// The room's colour as deep water has it: its hue, held back, as light as asked. What stands
/// in the night is mixed towards it, or it would be grey.
Color companionNight(Color accent, double lightness) {
  final hue = HSLColor.fromColor(accent);
  return hue.withSaturation(math.min(hue.saturation, 0.46)).withLightness(lightness).toColor();
}

/// Refines [base] surfaces for floating controls, cards, and subpages inside
/// her room. Honors both dark and light modes and adapts cleanly to any accent.
DshSurfaces companionRoomSurfaces(
  DshSurfaces base, {
  required Brightness brightness,
  bool water = false,
}) {
  final dark = brightness == Brightness.dark;
  const white = Color(0xFFFFFFFF);
  if (water) {
    // Refined deep midnight sea: desaturated and calm compared to the legacy blue.
    const deepTop = Color(0xFF0E253C);
    const deepBottom = Color(0xFF06111F);
    const smokeSea = Color(0xFF102840);
    const sheetSea = Color(0xFF0A1B2E);
    return base.copyWith(
      backdropTop: deepTop,
      backdropBottom: deepBottom,
      glowPrimary: const Color(0x303690C8),
      glowSecondary: const Color(0x203CA39A),
      chrome: base.chrome.copyWith(
        fill: smokeSea.withValues(alpha: 0.68),
        fallbackFill: smokeSea.withValues(alpha: 0.94),
        hairline: _none,
        rim: _none,
        blurSigma: 20,
        saturation: 1.25,
        shadows: const [
          BoxShadow(color: Color(0x33000814), blurRadius: 24, offset: Offset(0, 8)),
          BoxShadow(color: Color(0x1E000814), blurRadius: 4, offset: Offset(0, 1)),
        ],
      ),
      sheet: base.sheet.copyWith(
        fill: sheetSea.withValues(alpha: 0.88),
        fallbackFill: sheetSea,
        hairline: _none,
        rim: _none,
        blurSigma: 26,
        saturation: 1.25,
      ),
      card: base.card.copyWith(
        fill: white.withValues(alpha: 0.065),
        fallbackFill: const Color(0xFF10243A),
        hairline: _none,
        rim: _none,
      ),
      pill: base.pill.copyWith(
        fill: white.withValues(alpha: 0.08),
        fallbackFill: const Color(0xFF142B43),
        hairline: _none,
        rim: _none,
      ),
    );
  }

  final n = NeutralTones.forAccent(base.accent);
  if (dark) {
    final smoke = Color.lerp(n.smoke, companionNight(base.accent.seedDark, 0.23), 0.7)!;
    return base.copyWith(
      backdropTop: Color.lerp(base.backdropTop, companionNight(base.accent.seedDark, 0.17), 0.7),
      backdropBottom:
          Color.lerp(base.backdropBottom, companionNight(base.accent.seedDark, 0.1), 0.7),
      chrome: base.chrome.copyWith(
        fill: smoke.withValues(alpha: 0.68),
        fallbackFill: smoke.withValues(alpha: 0.94),
        hairline: _none,
        rim: _none,
        blurSigma: 20,
        saturation: 1.25,
        shadows: [
          BoxShadow(color: Colors.black.withValues(alpha: 0.34), blurRadius: 24, offset: const Offset(0, 8)),
          BoxShadow(color: Colors.black.withValues(alpha: 0.18), blurRadius: 4, offset: const Offset(0, 1)),
        ],
      ),
      sheet: base.sheet.copyWith(
        fill: n.sheetDark.withValues(alpha: 0.88),
        fallbackFill: n.sheetDark,
        hairline: _none,
        rim: _none,
        blurSigma: 26,
      ),
      card: base.card.copyWith(
        fill: white.withValues(alpha: 0.065),
        fallbackFill: Color.lerp(n.nightTop, white, 0.08)!,
        hairline: _none,
        rim: _none,
      ),
      pill: base.pill.copyWith(
        fill: white.withValues(alpha: 0.08),
        fallbackFill: Color.lerp(n.nightTop, white, 0.10)!,
        hairline: _none,
        rim: _none,
      ),
    );
  }

  final ink = n.shadowInk;
  return base.copyWith(
    chrome: base.chrome.copyWith(
      fill: white.withValues(alpha: 0.76),
      fallbackFill: n.mistLowest.withValues(alpha: 0.96),
      hairline: _none,
      rim: _none,
      blurSigma: 20,
      saturation: 1.32,
      shadows: [
        BoxShadow(color: ink.withValues(alpha: 0.09), blurRadius: 24, offset: const Offset(0, 8)),
        BoxShadow(color: ink.withValues(alpha: 0.05), blurRadius: 4, offset: const Offset(0, 1)),
      ],
    ),
    sheet: base.sheet.copyWith(
      fill: n.mistLow.withValues(alpha: 0.88),
      fallbackFill: n.mistLow,
      hairline: _none,
      rim: _none,
    ),
    card: base.card.copyWith(
      fill: white.withValues(alpha: 0.72),
      fallbackFill: white.withValues(alpha: 0.86),
      hairline: _none,
      rim: _none,
    ),
    pill: base.pill.copyWith(
      fill: white.withValues(alpha: 0.66),
      fallbackFill: white.withValues(alpha: 0.82),
      hairline: _none,
      rim: _none,
    ),
  );
}

/// High-legibility glass for floating dialogue cards, composer, and invitation
/// cards over the live stage or custom wallpaper.
GlassStyle companionCardGlass(BuildContext context) {
  final theme = Theme.of(context);
  final surfaces = DshSurfaces.of(context);
  final dark = theme.brightness == Brightness.dark;
  final sheet = surfaces.glass(GlassTier.sheet);
  if (dark) {
    // Lighter than the water it floats on, or the night swallows it.
    final base = Color.lerp(
      Color.lerp(surfaces.backdropBottom, surfaces.chrome.fallbackFill, 0.6)!,
      companionNight(theme.colorScheme.primary, 0.27),
      0.5,
    )!;
    return sheet.copyWith(
      fill: base.withValues(alpha: 0.78),
      fallbackFill: base.withValues(alpha: 0.95),
      hairline: _none,
      rim: _none,
      blurSigma: 24,
      saturation: 1.3,
      shadows: [
        BoxShadow(color: Colors.black.withValues(alpha: 0.32), blurRadius: 28, offset: const Offset(0, 10)),
        BoxShadow(color: Colors.black.withValues(alpha: 0.18), blurRadius: 5, offset: const Offset(0, 2)),
      ],
    );
  }
  return sheet.copyWith(
    fill: Colors.white.withValues(alpha: 0.82),
    fallbackFill: Colors.white.withValues(alpha: 0.96),
    hairline: _none,
    rim: _none,
    blurSigma: 24,
    saturation: 1.35,
    shadows: [
      BoxShadow(color: theme.colorScheme.shadow.withValues(alpha: 0.10), blurRadius: 24, offset: const Offset(0, 8)),
      BoxShadow(color: theme.colorScheme.shadow.withValues(alpha: 0.05), blurRadius: 4, offset: const Offset(0, 1)),
    ],
  );
}

/// Palette definition for each curated atmosphere backdrop.
class _ScenePalette {
  const _ScenePalette({
    required this.top,
    required this.mid,
    required this.bottom,
    required this.glowA,
    required this.glowB,
    required this.glowC,
    required this.mote,
    this.centerA = const Alignment(0.72, -0.78),
    this.centerB = const Alignment(-0.78, 0.58),
    this.centerC = const Alignment(0.10, -0.18),
  });

  final Color top;
  final Color mid;
  final Color bottom;
  final Color glowA;
  final Color glowB;
  final Color glowC;
  final Color mote;
  final Alignment centerA;
  final Alignment centerB;
  final Alignment centerC;

  static _ScenePalette lerp(_ScenePalette a, _ScenePalette b, double t) => _ScenePalette(
    top: Color.lerp(a.top, b.top, t)!,
    mid: Color.lerp(a.mid, b.mid, t)!,
    bottom: Color.lerp(a.bottom, b.bottom, t)!,
    glowA: Color.lerp(a.glowA, b.glowA, t)!,
    glowB: Color.lerp(a.glowB, b.glowB, t)!,
    glowC: Color.lerp(a.glowC, b.glowC, t)!,
    mote: Color.lerp(a.mote, b.mote, t)!,
    centerA: Alignment.lerp(a.centerA, b.centerA, t)!,
    centerB: Alignment.lerp(a.centerB, b.centerB, t)!,
    centerC: Alignment.lerp(a.centerC, b.centerC, t)!,
  );

  @override
  bool operator ==(Object other) =>
      other is _ScenePalette &&
      other.top == top &&
      other.mid == mid &&
      other.bottom == bottom &&
      other.glowA == glowA &&
      other.glowB == glowB &&
      other.glowC == glowC &&
      other.mote == mote &&
      other.centerA == centerA &&
      other.centerB == centerB &&
      other.centerC == centerC;

  @override
  int get hashCode => Object.hash(top, mid, bottom, glowA, glowB, glowC, mote, centerA, centerB, centerC);
}

/// 鯨嶼的天空：顏色照它自己那一頁的（cream_studio 的 bgMorning／bgSunset／bgNight）。
const _islandSky = {
  IslandMood.morning: _ScenePalette(
    top: Color(0xFFB0CDE6),
    mid: Color(0xFFE4F0FA),
    bottom: Color(0xFFC3D9EC),
    glowA: Color(0x66FFFFFF),
    glowB: Color(0x33FFE9C7),
    glowC: Color(0x22FFFFFF),
    mote: Color(0x33FFFFFF),
  ),
  IslandMood.sunset: _ScenePalette(
    top: Color(0xFF231428),
    mid: Color(0xFF4A2A3E),
    bottom: Color(0xFF160B18),
    glowA: Color(0x40F0A072),
    glowB: Color(0x26C76B8A),
    glowC: Color(0x1FF7C68A),
    mote: Color(0x2EFFE3C2),
  ),
  IslandMood.night: _ScenePalette(
    top: Color(0xFF0D152A),
    mid: Color(0xFF1D2B4C),
    bottom: Color(0xFF070B17),
    glowA: Color(0x334B74C4),
    glowB: Color(0x1F6A5BB0),
    glowC: Color(0x1F8FB4F0),
    mote: Color(0x3DDDE8FF),
  ),
};

_ScenePalette _paletteFor({
  required CompanionAppearance appearance,
  required DshSurfaces surfaces,
  required Brightness brightness,
}) {
  final dark = brightness == Brightness.dark;
  if (appearance.backdrop == CompanionBackdropKind.water) {
    return const _ScenePalette(
      top: Color(0xFF153B5E),
      mid: Color(0xFF0C223B),
      bottom: Color(0xFF06111F),
      glowA: Color(0x524BB2DE),
      glowB: Color(0x363BB5A5),
      glowC: Color(0x2282D2F5),
      mote: Color(0x30C8EDFF),
      centerA: Alignment(0.0, -0.92),
      centerB: Alignment(-0.75, 0.65),
      centerC: Alignment(0.55, -0.25),
    );
  }

  if (appearance.backdrop == CompanionBackdropKind.island) return _islandSky[appearance.islandMood]!;

  // Ambient glow derived cleanly from the active OKLCH theme accent.
  final top = surfaces.backdropTop;
  final bottom = surfaces.backdropBottom;
  final mid = Color.lerp(top, bottom, 0.48)!;
  final accentColor = dark ? surfaces.accent.seedDark : surfaces.accent.seed;
  return _ScenePalette(
    top: top,
    mid: mid,
    bottom: bottom,
    glowA: surfaces.glowPrimary.withValues(alpha: dark ? 0.34 : 0.48),
    glowB: surfaces.glowSecondary.withValues(alpha: dark ? 0.28 : 0.42),
    glowC: accentColor.withValues(alpha: dark ? 0.14 : 0.16),
    mote: (dark ? Colors.white : accentColor).withValues(alpha: dark ? 0.18 : 0.12),
  );
}

/// Renders the customizable backdrop of her room behind the Live2D stage,
/// welcome screen, and subpages. Smoothly animates between palettes.
class CompanionRoomBackdrop extends StatelessWidget {
  const CompanionRoomBackdrop({super.key, required this.appearance, this.child});

  final CompanionAppearance appearance;
  final Widget? child;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final surfaces = DshSurfaces.of(context);
    final brightness = theme.brightness;
    final dark = brightness == Brightness.dark;
    final palette = _paletteFor(appearance: appearance, surfaces: surfaces, brightness: brightness);
    final hasImage = appearance.backdrop == CompanionBackdropKind.image && appearance.hasImage;
    final imageFile = hasImage ? File(appearance.imagePath!) : null;
    final duration = AppMotion.of(context, AppMotion.emphasized);

    return Stack(
      fit: StackFit.expand,
      children: [
        RepaintBoundary(
          child: TweenAnimationBuilder<_ScenePalette>(
            tween: _ScenePaletteTween(end: palette),
            duration: duration,
            curve: AppMotion.std,
            builder: (context, current, _) => CustomPaint(
              painter: _AtmospherePainter(palette: current, dark: dark),
              size: Size.infinite,
            ),
          ),
        ),
        if (imageFile != null)
          Positioned.fill(
            child: _BackdropImageLayer(
              file: imageFile,
              blur: appearance.imageBlur,
              dim: appearance.imageDim,
              dark: dark,
              scrimTint: dark ? surfaces.backdropBottom : surfaces.backdropTop,
            ),
          ),
        if (appearance.backdrop == CompanionBackdropKind.island) IslandPicture(appearance: appearance),
        ?child,
      ],
    );
  }
}

class _BackdropImageLayer extends StatelessWidget {
  const _BackdropImageLayer({
    required this.file,
    required this.blur,
    required this.dim,
    required this.dark,
    required this.scrimTint,
  });

  final File file;
  final double blur;
  final double dim;
  final bool dark;
  final Color scrimTint;

  @override
  Widget build(BuildContext context) {
    final decodeWidth = (MediaQuery.sizeOf(context).width * MediaQuery.devicePixelRatioOf(context)).round().clamp(
      360,
      1600,
    );
    final applyBlur = blur > 0.2;
    return RepaintBoundary(
      child: Image.file(
        file,
        fit: BoxFit.cover,
        cacheWidth: decodeWidth,
        gaplessPlayback: true,
        filterQuality: FilterQuality.medium,
        frameBuilder: (context, child, frame, wasSynchronouslyLoaded) {
          if (frame == null && !wasSynchronouslyLoaded) return const SizedBox.shrink();
          Widget photo = child;
          if (applyBlur) {
            photo = ImageFiltered(
              imageFilter: ui.ImageFilter.blur(sigmaX: blur, sigmaY: blur, tileMode: TileMode.clamp),
              child: Transform.scale(scale: 1.06, child: photo),
            );
          }
          return ClipRect(
            child: Stack(
              fit: StackFit.expand,
              children: [
                photo,
                // Gentle top/bottom readability vignette combined with user scrim.
                DecoratedBox(
                  decoration: BoxDecoration(
                    gradient: LinearGradient(
                      begin: Alignment.topCenter,
                      end: Alignment.bottomCenter,
                      colors: [
                        scrimTint.withValues(alpha: (dim + (dark ? 0.14 : 0.08)).clamp(0.0, 0.86)),
                        scrimTint.withValues(alpha: dim.clamp(0.0, 0.80)),
                        scrimTint.withValues(alpha: (dim + (dark ? 0.22 : 0.12)).clamp(0.0, 0.90)),
                      ],
                      stops: const [0.0, 0.48, 1.0],
                    ),
                  ),
                ),
              ],
            ),
          );
        },
        errorBuilder: (_, _, _) => const SizedBox.shrink(),
      ),
    );
  }
}

class _ScenePaletteTween extends Tween<_ScenePalette> {
  _ScenePaletteTween({required super.end});

  @override
  _ScenePalette lerp(double t) => _ScenePalette.lerp(begin ?? end!, end!, t);
}

/// Paints layered atmosphere gradients, soft light halos, and subtle ambient
/// stardust motes (static coordinates, zero animation overhead).
class _AtmospherePainter extends CustomPainter {
  const _AtmospherePainter({required this.palette, required this.dark});

  final _ScenePalette palette;
  final bool dark;

  // Deterministic softly scattered light specks (normalized x, y, radius, alpha).
  static const _motes = [
    (0.14, 0.16, 1.4, 0.45),
    (0.32, 0.11, 0.9, 0.35),
    (0.76, 0.14, 1.6, 0.50),
    (0.86, 0.27, 1.1, 0.40),
    (0.22, 0.36, 1.0, 0.32),
    (0.62, 0.31, 1.8, 0.38),
    (0.46, 0.22, 0.8, 0.30),
    (0.11, 0.58, 1.3, 0.35),
    (0.84, 0.52, 1.2, 0.42),
    (0.71, 0.68, 0.9, 0.28),
    (0.28, 0.72, 1.5, 0.34),
    (0.54, 0.47, 1.0, 0.26),
  ];

  @override
  void paint(Canvas canvas, Size size) {
    if (size.isEmpty) return;
    final rect = Offset.zero & size;
    final longest = math.max(size.width, size.height);

    // Base multi-stop depth gradient.
    canvas.drawRect(
      rect,
      Paint()
        ..shader = LinearGradient(
          begin: Alignment.topCenter,
          end: Alignment.bottomCenter,
          colors: [palette.top, palette.mid, palette.bottom],
          stops: const [0.0, 0.46, 1.0],
        ).createShader(rect),
    );

    void orb(Alignment at, double radius, Color color) {
      if (color.a == 0) return;
      final center = at.alongSize(size);
      final bounds = Rect.fromCircle(center: center, radius: radius);
      canvas.drawRect(
        rect,
        Paint()
          ..shader = RadialGradient(
            colors: [
              color,
              color.withValues(alpha: color.a * 0.35),
              color.withValues(alpha: 0),
            ],
            stops: const [0.0, 0.52, 1.0],
          ).createShader(bounds),
      );
    }

    orb(palette.centerA, longest * 0.68, palette.glowA);
    orb(palette.centerB, longest * 0.62, palette.glowB);
    orb(palette.centerC, longest * 0.44, palette.glowC);

    // Delicate ambient light specks that give the glass behind them subtle depth.
    if (palette.mote.a > 0) {
      final paint = Paint()..style = PaintingStyle.fill;
      for (final (nx, ny, r, a) in _motes) {
        paint.color = palette.mote.withValues(alpha: (palette.mote.a * a).clamp(0.0, 1.0));
        canvas.drawCircle(Offset(size.width * nx, size.height * ny), r, paint);
      }
    }

    // Soft framing vignette at the top and bottom edges for chrome contrast.
    if (dark) {
      canvas.drawRect(
        rect,
        Paint()
          ..shader = const LinearGradient(
            begin: Alignment.topCenter,
            end: Alignment.bottomCenter,
            colors: [Color(0x2A000000), Color(0x00000000), Color(0x38000000)],
            stops: [0.0, 0.48, 1.0],
          ).createShader(rect),
      );
    }
  }

  @override
  bool shouldRepaint(_AtmospherePainter old) => old.palette != palette || old.dark != dark;
}

/// Compact swatch preview of a [CompanionAppearance] backdrop (used in the
/// appearance picker's scene cards and live room thumbnail).
class CompanionBackdropSwatch extends StatelessWidget {
  const CompanionBackdropSwatch({super.key, required this.appearance, this.child});

  final CompanionAppearance appearance;
  final Widget? child;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final surfaces = DshSurfaces.of(context);
    final palette = _paletteFor(appearance: appearance, surfaces: surfaces, brightness: theme.brightness);
    final hasImage = appearance.backdrop == CompanionBackdropKind.image && appearance.hasImage;
    final file = hasImage ? File(appearance.imagePath!) : null;

    return Stack(
      fit: StackFit.expand,
      children: [
        CustomPaint(
          painter: _AtmospherePainter(palette: palette, dark: theme.brightness == Brightness.dark),
        ),
        if (file != null)
          _BackdropImageLayer(
            file: file,
            blur: appearance.imageBlur * 0.4,
            dim: appearance.imageDim,
            dark: theme.brightness == Brightness.dark,
            scrimTint: theme.brightness == Brightness.dark ? surfaces.backdropBottom : surfaces.backdropTop,
          ),
        if (appearance.backdrop == CompanionBackdropKind.island) IslandPicture(appearance: appearance),
        ?child,
      ],
    );
  }
}
