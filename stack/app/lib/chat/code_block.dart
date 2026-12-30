// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT
// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/chat/render/code_block.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: fewer languages; no diff rows, line numbers, previews, theme packs, wallpapers or streaming; strings and comments in Traditional Chinese.
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:re_highlight/languages/bash.dart';
import 'package:re_highlight/languages/cpp.dart';
import 'package:re_highlight/languages/csharp.dart';
import 'package:re_highlight/languages/css.dart';
import 'package:re_highlight/languages/dart.dart';
import 'package:re_highlight/languages/diff.dart';
import 'package:re_highlight/languages/dos.dart';
import 'package:re_highlight/languages/ini.dart';
import 'package:re_highlight/languages/java.dart';
import 'package:re_highlight/languages/javascript.dart';
import 'package:re_highlight/languages/json.dart';
import 'package:re_highlight/languages/kotlin.dart';
import 'package:re_highlight/languages/lua.dart';
import 'package:re_highlight/languages/markdown.dart';
import 'package:re_highlight/languages/powershell.dart';
import 'package:re_highlight/languages/python.dart';
import 'package:re_highlight/languages/rust.dart';
import 'package:re_highlight/languages/sql.dart';
import 'package:re_highlight/languages/typescript.dart';
import 'package:re_highlight/languages/xml.dart';
import 'package:re_highlight/languages/yaml.dart';
import 'package:re_highlight/re_highlight.dart';

import '../common/edge_fade.dart';
import '../common/feel.dart';
import '../common/smooth_size.dart';
import '../theme/highlight_theme.dart';
import '../theme/palette.dart';
import '../theme/theme.dart';

/// 超過這個長度不上色，只用等寬字，免得大段輸出卡住。
const _kHighlightMaxChars = 20000;

final Highlight _hl = Highlight()
  ..registerLanguages({
    'bash': langBash,
    'cpp': langCpp,
    'csharp': langCsharp,
    'css': langCss,
    'dart': langDart,
    'diff': langDiff,
    'dos': langDos,
    'ini': langIni,
    'java': langJava,
    'javascript': langJavascript,
    'json': langJson,
    'kotlin': langKotlin,
    'lua': langLua,
    'markdown': langMarkdown,
    'powershell': langPowershell,
    'python': langPython,
    'rust': langRust,
    'sql': langSql,
    'typescript': langTypescript,
    'xml': langXml,
    'yaml': langYaml,
  });

const _aliases = <String, String>{
  'js': 'javascript',
  'jsx': 'javascript',
  'mjs': 'javascript',
  'cjs': 'javascript',
  'node': 'javascript',
  'ts': 'typescript',
  'tsx': 'typescript',
  'py': 'python',
  'sh': 'bash',
  'zsh': 'bash',
  'fish': 'bash',
  'yml': 'yaml',
  'toml': 'ini',
  'html': 'xml',
  'htm': 'xml',
  'svg': 'xml',
  'c++': 'cpp',
  'cc': 'cpp',
  'cxx': 'cpp',
  'hpp': 'cpp',
  'rs': 'rust',
  'kt': 'kotlin',
  'kts': 'kotlin',
  'md': 'markdown',
  'patch': 'diff',
  'cs': 'csharp',
  'c#': 'csharp',
  'ps1': 'powershell',
  'pwsh': 'powershell',
  'ps': 'powershell',
  'bat': 'dos',
  'cmd': 'dos',
  'batch': 'dos',
  'jsonc': 'json',
  'json5': 'json',
  'conf': 'ini',
  'cfg': 'ini',
  'jsonl': 'json',
  'psql': 'sql',
  'mysql': 'sql',
  'postgresql': 'sql',
  'sqlite': 'sql',
  'c': 'cpp',
  'h': 'cpp',
  'shell': 'bash',
  'console': 'bash',
};

final Set<String> _registeredLanguages = _hl.listLanguages().toSet();
final _topLevel = RegExp(r'^[A-Za-z0-9_]');

String? _normalizeLanguage(String? language) {
  if (language == null) return null;
  final lower = language.trim().toLowerCase();
  if (lower.isEmpty) return null;
  final resolved = _aliases[lower] ?? lower;
  return _registeredLanguages.contains(resolved) ? resolved : null;
}

/// 上色成 TextSpan；不認得的語言是純文字。
TextSpan highlightCode(String code, String? language, Brightness brightness, NeutralTones tones, TextStyle style) {
  final lang = _normalizeLanguage(language);
  if (lang == null) return TextSpan(text: code, style: style);
  return TextSpan(
    style: style,
    children: [for (final chunk in codeChunks(code)) _highlightChunk(chunk, lang, brightness, tones, style)],
  );
}

TextSpan _highlightChunk(String code, String language, Brightness brightness, NeutralTones tones, TextStyle style) {
  final plain = TextSpan(text: code, style: style);
  if (code.length > _kHighlightMaxChars) return plain;
  try {
    final renderer = TextSpanRenderer(style, highlightTheme(brightness, tones));
    _hl.highlight(code: code, language: language).render(renderer);
    return renderer.span ?? plain;
  } catch (_) {
    return plain;
  }
}

/// 把長程式碼切成能各自上色的塊，拼起來和原文一字不差。
///
/// 不超過 200 行是一塊。更長的從上一刀起滿 200 行後，切在「空行
/// 之後頂格的一行」前面（多半是下一個宣告），區塊註解和多行字串裡不切；
/// 滿 400 行還沒找到就硬切。
@visibleForTesting
List<String> codeChunks(String code) {
  var startOfLine = 0;
  for (var line = 0; line < 200; line++) {
    final end = code.indexOf('\n', startOfLine);
    if (end < 0 || end + 1 == code.length) return [code];
    startOfLine = end + 1;
  }
  final lines = <String>[];
  for (var at = 0; at < code.length;) {
    final end = code.indexOf('\n', at);
    final next = end < 0 ? code.length : end + 1;
    lines.add(code.substring(at, next));
    at = next;
  }
  final chunks = <String>[];
  var start = 0;
  var comments = 0;
  String? quote;
  for (var line = 0; line < lines.length; line++) {
    final text = lines[line];
    final count = line - start;
    if (count >= 400 ||
        (count >= 200 &&
            comments == 0 &&
            quote == null &&
            lines[line - 1].trim().isEmpty &&
            _topLevel.hasMatch(text))) {
      chunks.add(lines.sublist(start, line).join());
      start = line;
    }
    // 粗扫一遍这一行,记下块注释和字符串有没有跨到下一行。
    for (var i = 0; i < text.length;) {
      final open = quote;
      if (comments > 0) {
        if (text.startsWith('/*', i)) {
          comments++;
          i += 2;
        } else if (text.startsWith('*/', i)) {
          comments--;
          i += 2;
        } else {
          i++;
        }
      } else if (open != null) {
        if (text[i] == r'\') {
          i += 2;
        } else if (text.startsWith(open, i)) {
          quote = null;
          i += open.length;
        } else {
          i++;
        }
      } else if (text.startsWith('//', i) || text[i] == '#') {
        break;
      } else if (text.startsWith('/*', i)) {
        comments++;
        i += 2;
      } else if ('"\'`'.contains(text[i])) {
        final mark = text[i];
        quote = text.startsWith(mark * 3, i) ? mark * 3 : mark;
        i += quote.length;
      } else {
        i++;
      }
    }
    // 單引號、雙引號的字串不跨行（撇號、Rust 的生命週期也別把後面全吞了）。
    if (quote == '"' || quote == "'") quote = null;
  }
  chunks.add(lines.sublist(start).join());
  return chunks;
}

/// 程式碼：標題條（語言名、自動換行、複製）加可以橫滑的上色程式碼。
class CodeBlock extends StatefulWidget {
  const CodeBlock({super.key, required this.code, this.language});

  final String code;
  final String? language;

  @override
  State<CodeBlock> createState() => _CodeBlockState();
}

class _CodeBlockState extends State<CodeBlock> {
  TextSpan? _span;
  Object? _spanFor;

  /// 複製成功後圖示原地閃成勾再退回。
  bool _copied = false;

  /// 長行折回顯示，不橫滑。
  bool _wrap = false;
  Timer? _copiedReset;

  @override
  void dispose() {
    _copiedReset?.cancel();
    super.dispose();
  }

  String get _code => widget.code.endsWith('\n') ? widget.code.substring(0, widget.code.length - 1) : widget.code;

  void _copy() {
    Clipboard.setData(ClipboardData(text: _code));
    Feel.tap();
    setState(() => _copied = true);
    _copiedReset?.cancel();
    _copiedReset = Timer(const Duration(milliseconds: 1200), () {
      if (mounted) setState(() => _copied = false);
    });
  }

  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    final brightness = Theme.of(context).brightness;
    final dark = brightness == Brightness.dark;
    final tones = NeutralTones.current(context);
    final style = AppType.mono(color: dark ? tones.paper : tones.ink);
    final code = _code;
    final look = (code, widget.language, brightness, tones, style);
    if (_spanFor != look) {
      _span = highlightCode(code, widget.language, brightness, tones, style);
      _spanFor = look;
    }
    Widget body = Padding(padding: const EdgeInsets.fromLTRB(16, 12, 16, 12), child: Text.rich(_span!));
    if (!_wrap) {
      body = HorizontalEdgeFade(
        child: SingleChildScrollView(scrollDirection: Axis.horizontal, child: body),
      );
    }
    final label = widget.language?.trim() ?? '';
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: DecoratedBox(
        decoration: ShapeDecoration(
          color: dark ? tones.codeWellDark : tones.codeWell,
          shape: RoundedSuperellipseBorder(
            borderRadius: AppShape.radiusMd,
            side: BorderSide(color: dark ? tones.codeWellBorderDark : tones.codeWellBorder, width: 0.5),
          ),
        ),
        child: ClipRSuperellipse(
          borderRadius: AppShape.radiusMd,
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            mainAxisSize: MainAxisSize.min,
            children: [
              ColoredBox(
                color: dark ? tones.codeWellHeaderDark : tones.codeWellHeader,
                child: SizedBox(
                  height: math.max(36, _headerButtonHeight(context) + 8),
                  child: Row(
                    children: [
                      const SizedBox(width: 16),
                      Expanded(
                        child: Text(
                          label.isEmpty ? '文字' : label,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: AppType.monoLabel(color: colors.onSurfaceVariant),
                        ),
                      ),
                      _HeaderButton(
                        icon: AppIcons.wrapLines,
                        tooltip: _wrap ? '不換行' : '自動換行',
                        selected: _wrap,
                        onTap: () {
                          Feel.tap();
                          setState(() => _wrap = !_wrap);
                        },
                      ),
                      _CopyButton(copied: _copied, onTap: _copy),
                      const SizedBox(width: 8),
                    ],
                  ),
                ),
              ),
              body,
            ],
          ),
        ),
      ),
    );
  }
}

/// 標題條上帶字的按鈕高 28，字放大時跟著長，字不被切。
double _headerButtonHeight(BuildContext context) => math.max(28, MediaQuery.textScalerOf(context).scale(12) * 1.35 + 8);

/// 標題條上只有圖示的小按鈕（「自動換行」）：28 的方形。
class _HeaderButton extends StatelessWidget {
  const _HeaderButton({required this.icon, required this.onTap, required this.tooltip, required this.selected});

  final IconData icon;
  final String tooltip;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final colors = Theme.of(context).colorScheme;
    return Semantics(
      button: true,
      toggled: selected,
      label: tooltip,
      excludeSemantics: true,
      onTap: onTap,
      child: Tooltip(
        message: tooltip,
        child: InkWell(
          onTap: onTap,
          customBorder: const StadiumBorder(),
          child: SizedBox.square(
            dimension: 28,
            child: Icon(icon, size: 16, color: selected ? colors.primary : colors.onSurfaceVariant),
          ),
        ),
      ),
    );
  }
}

/// 標題條上的「複製」→「已複製」，圖示和文字一起淡變。
class _CopyButton extends StatelessWidget {
  const _CopyButton({required this.copied, required this.onTap});

  final bool copied;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final color = copied ? theme.colorScheme.primary : theme.colorScheme.onSurfaceVariant;
    return Semantics(
      button: true,
      label: copied ? '已複製' : '複製',
      excludeSemantics: true,
      onTap: onTap,
      child: Tooltip(
        message: copied ? '已複製' : '複製',
        child: InkWell(
          onTap: onTap,
          customBorder: const StadiumBorder(),
          child: SizedBox(
            height: _headerButtonHeight(context),
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 8),
              child: SmoothSize(
                duration: AppMotion.of(context, AppMotion.quick),
                curve: AppMotion.std,
                alignment: AlignmentDirectional.centerEnd,
                child: AnimatedSwitcher(
                  duration: AppMotion.of(context, AppMotion.quick),
                  child: Row(
                    key: ValueKey(copied),
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(copied ? AppIcons.done : AppIcons.copy, size: 14, color: color),
                      const SizedBox(width: 4),
                      Text(
                        copied ? '已複製' : '複製',
                        style: theme.textTheme.labelSmall?.copyWith(color: color, fontSize: 12),
                      ),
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
