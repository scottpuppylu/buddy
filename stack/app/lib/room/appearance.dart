// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/companion/companion_appearance.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: no mood scenes, no talk style; colour and light are the whole App's, so they start as the App's own; kept by room_prefs.dart instead of a provider; the whale island is one of the backdrops.
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../theme/accent.dart';

/// Light/dark preference.
enum CompanionBrightness { dark, light, system }

enum CompanionAccentChoice { mist, daiqing, dusk, turquoise, amber, graphite, custom }

/// Backdrop style behind her.
enum CompanionBackdropKind { theme, water, image, island }

/// 鯨嶼上是什麼時候。名稱和 `assets/island/index.html` 的一樣。
enum IslandMood {
  morning('清晨'),
  sunset('落日'),
  night('深夜');

  const IslandMood(this.label);

  final String label;
}

@immutable
class CompanionAppearance {
  const CompanionAppearance({
    this.brightness = CompanionBrightness.system,
    this.accent = CompanionAccentChoice.mist,
    this.customHue = 225,
    this.backdrop = CompanionBackdropKind.theme,
    this.imagePath,
    this.imageBlur = 6.0,
    this.imageDim = 0.28,
    this.islandMood = IslandMood.sunset,
    this.islandShots = const {},
  });

  factory CompanionAppearance.fromJson(Map<String, Object?> json) {
    T pick<T extends Enum>(List<T> values, Object? raw, T fallback) {
      if (raw is String) {
        for (final value in values) {
          if (value.name == raw) return value;
        }
      }
      return fallback;
    }

    final rawHue = json['customHue'];
    final rawBlur = json['imageBlur'];
    final rawDim = json['imageDim'];
    final rawImage = json['imagePath'];
    return CompanionAppearance(
      brightness: pick(CompanionBrightness.values, json['brightness'], CompanionBrightness.system),
      accent: pick(CompanionAccentChoice.values, json['accent'], CompanionAccentChoice.mist),
      customHue: rawHue is num ? rawHue.toDouble().clamp(0.0, 360.0) : 225,
      backdrop: pick(CompanionBackdropKind.values, json['backdrop'], CompanionBackdropKind.theme),
      imagePath: rawImage is String && rawImage.isNotEmpty ? rawImage : null,
      imageBlur: rawBlur is num ? rawBlur.toDouble().clamp(0.0, 24.0) : 6.0,
      imageDim: rawDim is num ? rawDim.toDouble().clamp(0.0, 0.68) : 0.28,
      islandMood: pick(IslandMood.values, json['islandMood'], IslandMood.sunset),
      islandShots: {
        if (json['islandShots'] case final Map<String, Object?> shots)
          for (final mood in IslandMood.values)
            if (shots[mood.name] case final String path when path.isNotEmpty) mood: path,
      },
    );
  }

  final CompanionBrightness brightness;
  final CompanionAccentChoice accent;

  /// Custom OKLCH hue in degrees [0, 360) when [accent] is [CompanionAccentChoice.custom].
  final double customHue;
  final CompanionBackdropKind backdrop;

  /// Absolute path to the app-owned copy of the user's chosen backdrop image.
  final String? imagePath;

  /// Gaussian blur sigma applied to the custom image backdrop [0, 24].
  final double imageBlur;

  /// Scrim opacity layered over the custom image backdrop [0, 0.68].
  final double imageDim;

  final IslandMood islandMood;

  /// 他把鯨嶼轉到的那一面，每個時候一張去背的圖。沒轉過是空的，用 App 帶的。
  final Map<IslandMood, String> islandShots;

  /// True when the Flutter layer draws the backdrop behind a transparent stage WebView.
  bool get usesCustomStageBackdrop => backdrop != CompanionBackdropKind.water;

  /// True when the custom image mode has a usable file path configured.
  bool get hasImage => imagePath != null && imagePath!.isNotEmpty;

  /// 房間現在是什麼樣子，告訴TA用的一句。
  String get label => switch (backdrop) {
    CompanionBackdropKind.water => '海底',
    CompanionBackdropKind.image => '他自己的照片',
    CompanionBackdropKind.island => '鯨嶼的${islandMood.label}',
    CompanionBackdropKind.theme => '${switch (accent) {
      CompanionAccentChoice.mist => '霧藍',
      CompanionAccentChoice.daiqing => '黛青',
      CompanionAccentChoice.dusk => '暮紫',
      CompanionAccentChoice.turquoise => '松石',
      CompanionAccentChoice.amber => '琥珀',
      CompanionAccentChoice.graphite => '石墨',
      CompanionAccentChoice.custom => '他調的顏色',
    }}漸層${switch (brightness) {
      CompanionBrightness.dark => '，深色',
      CompanionBrightness.light => '，淺色',
      CompanionBrightness.system => '',
    }}',
  };

  /// Resolves the effective [Brightness] given the device's [platformBrightness].
  /// The classic underwater scene stays dark so the water and sunlight stay legible.
  Brightness resolveBrightness(Brightness platformBrightness) {
    if (backdrop == CompanionBackdropKind.water) return Brightness.dark;
    if (backdrop == CompanionBackdropKind.island) {
      return islandMood == IslandMood.morning ? Brightness.light : Brightness.dark;
    }
    return switch (brightness) {
      CompanionBrightness.dark => Brightness.dark,
      CompanionBrightness.light => Brightness.light,
      CompanionBrightness.system => platformBrightness,
    };
  }

  AppAccent resolveAccent() => switch (accent) {
    CompanionAccentChoice.mist => AppAccent.mist,
    CompanionAccentChoice.daiqing => AppAccent.daiqing,
    CompanionAccentChoice.dusk => AppAccent.dusk,
    CompanionAccentChoice.turquoise => AppAccent.turquoise,
    CompanionAccentChoice.amber => AppAccent.amber,
    CompanionAccentChoice.graphite => AppAccent.graphite,
    CompanionAccentChoice.custom => AppAccent.derive(AppAccent.hueColor(customHue % 360)),
  };

  ThemeMode get themeMode => switch (brightness) {
    CompanionBrightness.dark => ThemeMode.dark,
    CompanionBrightness.light => ThemeMode.light,
    CompanionBrightness.system => ThemeMode.system,
  };

  CompanionAppearance copyWith({
    CompanionBrightness? brightness,
    CompanionAccentChoice? accent,
    double? customHue,
    CompanionBackdropKind? backdrop,
    String? imagePath,
    bool clearImage = false,
    double? imageBlur,
    double? imageDim,
    IslandMood? islandMood,
    Map<IslandMood, String>? islandShots,
  }) => CompanionAppearance(
    brightness: brightness ?? this.brightness,
    accent: accent ?? this.accent,
    customHue: customHue ?? this.customHue,
    backdrop: backdrop ?? this.backdrop,
    imagePath: clearImage ? null : (imagePath ?? this.imagePath),
    imageBlur: imageBlur ?? this.imageBlur,
    imageDim: imageDim ?? this.imageDim,
    islandMood: islandMood ?? this.islandMood,
    islandShots: islandShots ?? this.islandShots,
  );

  Map<String, Object?> toJson() => {
    'brightness': brightness.name,
    'accent': accent.name,
    'customHue': customHue,
    'backdrop': backdrop.name,
    if (imagePath != null) 'imagePath': imagePath,
    'imageBlur': imageBlur,
    'imageDim': imageDim,
    'islandMood': islandMood.name,
    if (islandShots.isNotEmpty) 'islandShots': {for (final MapEntry(:key, :value) in islandShots.entries) key.name: value},
  };

  @override
  bool operator ==(Object other) =>
      other is CompanionAppearance &&
      other.brightness == brightness &&
      other.accent == accent &&
      other.customHue == customHue &&
      other.backdrop == backdrop &&
      other.imagePath == imagePath &&
      other.imageBlur == imageBlur &&
      other.imageDim == imageDim &&
      other.islandMood == islandMood &&
      mapEquals(other.islandShots, islandShots);

  @override
  int get hashCode => Object.hash(
    brightness,
    accent,
    customHue,
    backdrop,
    imagePath,
    imageBlur,
    imageDim,
    islandMood,
    Object.hashAllUnordered(islandShots.values),
  );
}
