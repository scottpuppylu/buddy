// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/lib/ui/chat/render/markdown_body.dart
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: one finished message at a time: no streaming, maths, dsh-ui views, theme packs or own list layout; pictures are never fetched; strings and comments in Traditional Chinese.
import 'package:flutter/material.dart';
import 'package:gpt_markdown/gpt_markdown.dart';
import 'package:url_launcher/url_launcher.dart';

import '../common/edge_fade.dart';
import '../link/acts.dart';
import '../theme/palette.dart';
import '../theme/theme.dart';
import 'code_block.dart';
import 'table_syntax.dart';

/// TA的 Markdown（標題、清單、表格、程式碼、連結）。
/// 訊息裡的圖片網址不會去抓，只顯示那張圖的說明，點了才用瀏覽器開。
class MarkdownBody extends StatelessWidget {
  const MarkdownBody({super.key, required this.text, required this.style});

  final String text;
  final TextStyle style;

  /// 只開網頁和電子郵件。文字是模型寫的，`tel:`、`intent:` 或別的 App 的連結不能從這裡啟動。
  @visibleForTesting
  static Uri? linkToOpen(String url) {
    final uri = Uri.tryParse(url.trim());
    if (uri == null) return null;
    return switch (uri.scheme.toLowerCase()) {
      'http' || 'https' when uri.host.isNotEmpty => uri,
      'mailto' => uri,
      _ => null,
    };
  }

  static void _open(BuildContext context, String url) {
    final uri = linkToOpen(url);
    if (uri == null) return;
    HisActs.maybeOf(context)?.did('link', name: uri.host);
    launchUrl(uri, mode: LaunchMode.externalApplication);
  }

  static GptMarkdownThemeData _theme(BuildContext context) {
    final theme = Theme.of(context);
    final colors = theme.colorScheme;
    final dsh = DshColors.of(context);
    final tones = NeutralTones.current(context);
    final dark = theme.brightness == Brightness.dark;
    TextStyle heading(double size, {double height = 1.45}) => TextStyle(
      fontSize: size,
      fontWeight: FontWeight.w600,
      height: height,
      color: colors.onSurface,
      leadingDistribution: TextLeadingDistribution.even,
    );
    return GptMarkdownThemeData(
      brightness: theme.brightness,
      h1: heading(20, height: 1.4),
      h2: heading(18, height: 1.4),
      h3: heading(16.5),
      h4: heading(16),
      h5: heading(15),
      h6: heading(15),
      hrLineThickness: 0.5,
      hrLineColor: colors.outlineVariant,
      hrLinePadding: const EdgeInsets.symmetric(vertical: 12),
      linkColor: colors.primary,
      linkHoverColor: colors.primary,
      autoAddDividerLineAfterH1: false,
      inlineCode: InlineCodeStyle(
        fontFamily: AppType.monoFamily,
        fontFamilyFallback: AppType.monoFallback,
        fontSizeFactor: 0.875,
        color: dark ? tones.paper : tones.ink,
        backgroundColor: dark ? tones.codeWellDark : tones.codeWell,
        borderColor: dark ? tones.codeWellBorderDark : tones.codeWellBorder,
        borderWidth: 0.5,
        borderRadius: const Radius.circular(AppShape.xs),
        padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
      ),
      styleSheet: GptMarkdownStyleSheet(
        blockQuote: BlockQuoteStyle(
          barWidth: 3,
          barColor: colors.outlineVariant,
          barRadius: const Radius.circular(2),
          textStyle: TextStyle(color: colors.onSurfaceVariant),
        ),
        list: ListStyle(
          bulletColor: colors.onSurfaceVariant,
          bulletSize: 5,
          markerTextStyle: TextStyle(color: colors.onSurfaceVariant),
        ),
        highlight: HighlightStyle(backgroundColor: dsh.warningContainer, color: dsh.onWarningContainer),
        link: LinkStyle(
          color: colors.primary,
          hoverColor: colors.primary,
          decoration: TextDecoration.underline,
          decorationThickness: 0.6,
        ),
        hr: HrStyle(thickness: 0.5, color: colors.outlineVariant),
        // 方角：表頭和隔行的底色是矩形，套圓角會在四角露出方塊（gpt_markdown 1.4）。
        table: TableStyle(
          borderColor: colors.onSurface.withValues(alpha: dark ? 0.18 : 0.14),
          borderWidth: 0.5,
          borderRadius: Radius.zero,
          headerBackground: dark ? tones.codeWellHeaderDark : tones.codeWellHeader,
          rowStripeColor: colors.onSurface.withValues(alpha: dark ? 0.06 : 0.05),
          cellPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
          columnWidth: const _CappedIntrinsicColumnWidth(260),
          overflow: TableOverflow.scroll,
        ),
      ),
    );
  }

  /// `- [ ]`／`- [x]`：只能看的方框。套件預設用 Material 的 [Checkbox]，在聊天列表裡會報錯。
  static Widget _checkbox(BuildContext context, bool checked, Widget content, CheckboxStyle style) {
    final colors = Theme.of(context).colorScheme;
    return Row(
      mainAxisSize: MainAxisSize.min,
      textBaseline: TextBaseline.alphabetic,
      crossAxisAlignment: CrossAxisAlignment.baseline,
      children: [
        Text.rich(
          WidgetSpan(
            alignment: PlaceholderAlignment.middle,
            child: Padding(
              padding: const EdgeInsetsDirectional.only(end: 4),
              child: Icon(
                checked ? AppIcons.checkboxOn : AppIcons.checkboxOff,
                size: 18,
                color: checked ? colors.primary : colors.onSurfaceVariant,
              ),
            ),
          ),
        ),
        Flexible(child: content),
      ],
    );
  }

  @override
  Widget build(BuildContext context) => GptMarkdownTheme(
    gptThemeData: _theme(context),
    child: ScrollConfiguration(
      behavior: const EdgeFadeScrollBehavior(),
      child: GptMarkdown(
        prepareTables(text),
        style: style,
        followLinkColor: false,
        onLinkTap: (url, title) => _open(context, url),
        codeBuilder: (context, name, code, closed) =>
            CodeBlock(code: code, language: name.trim().split(RegExp(r'\s+')).first),
        checkboxBuilder: _checkbox,
        imageBuilder: (context, url, width, height) => _PictureLink(url: url),
      ),
    ),
  );
}

/// 訊息裡的外部圖片：不抓，給一個可以用瀏覽器開的連結。
class _PictureLink extends StatelessWidget {
  const _PictureLink({required this.url});

  final String url;

  @override
  Widget build(BuildContext context) {
    final uri = MarkdownBody.linkToOpen(url);
    final colors = Theme.of(context).colorScheme;
    return InkWell(
      onTap: uri == null ? null : () => MarkdownBody._open(context, url),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 4),
        child: Text(
          uri == null ? '（一張圖片）' : '（圖片：${uri.host}）',
          style: TextStyle(fontSize: 14, color: uri == null ? colors.onSurfaceVariant : colors.primary),
        ),
      ),
    );
  }
}

/// 欄寬跟著內容，單欄有上限，長文字在欄內換行。
class _CappedIntrinsicColumnWidth extends TableColumnWidth {
  const _CappedIntrinsicColumnWidth(this.limit);

  final double limit;

  double _widest(Iterable<RenderBox> cells, double Function(RenderBox) measure) {
    var widest = 0.0;
    for (final cell in cells) {
      final width = measure(cell);
      if (width >= limit) return limit;
      if (width > widest) widest = width;
    }
    return widest;
  }

  @override
  double minIntrinsicWidth(Iterable<RenderBox> cells, double containerWidth) =>
      _widest(cells, (cell) => cell.getMinIntrinsicWidth(double.infinity));

  @override
  double maxIntrinsicWidth(Iterable<RenderBox> cells, double containerWidth) =>
      _widest(cells, (cell) => cell.getMaxIntrinsicWidth(double.infinity));
}
