import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';

import '../chat/files.dart';
import '../chat/markdown.dart';
import '../chat/message_menu.dart';
import '../link/link.dart';
import '../theme/theme.dart';

/// 在 App 裡看文字檔。Markdown 照排版畫，其他原樣。
class TextPage extends StatefulWidget {
  const TextPage({super.key, required this.desk, required this.file, required this.path});

  final FileDesk desk;
  final ChatFile file;
  final String path;

  @override
  State<TextPage> createState() => _TextPageState();
}

class _TextPageState extends State<TextPage> {
  late final Future<String> _text = File(widget.path).readAsBytes().then((bytes) => utf8.decode(bytes, allowMalformed: true));

  String get _title => switch (widget.file.name) {
    'answer.md' => '完整的回答',
    'deep-research.md' => '完整的研究',
    final name => name,
  };

  @override
  Widget build(BuildContext context) => FutureBuilder(
    future: _text,
    builder: (context, got) {
      final text = got.data;
      return Scaffold(
        appBar: AppBar(
          title: Text(_title, maxLines: 1, overflow: TextOverflow.ellipsis),
          actions: [
            if (text != null)
              Builder(
                builder: (context) => IconButton(
                  tooltip: '複製、存檔或分享',
                  icon: const Icon(AppIcons.moreVertical),
                  onPressed: () => unawaited(
                    showMessageMenu(
                      context,
                      text: '',
                      items: [
                        MenuItem(icon: AppIcons.copy, label: '全部複製', onTap: () => copyText(context, text)),
                        MenuItem(
                          icon: AppIcons.selectText,
                          label: '選一段文字',
                          onTap: () => unawaited(widget.desk.push(SelectTextPage(text: text))),
                        ),
                        ...widget.desk.menu(context, [widget.file]),
                      ],
                    ),
                  ),
                ),
              ),
          ],
        ),
        body: SafeArea(
          top: false,
          child: switch (text) {
            final text? => Scrollbar(
              child: SingleChildScrollView(
                padding: const EdgeInsets.fromLTRB(20, 8, 20, 32),
                child: SizedBox(
                  width: double.infinity,
                  child: widget.file.isMarkdown
                      ? MarkdownBody(text: text, style: AppType.chatBody(context))
                      : SelectableText(text, style: AppType.chatBody(context)),
                ),
              ),
            ),
            null => Center(
              child: got.hasError ? const Text('這個檔案打不開') : const CircularProgressIndicator(strokeWidth: 2),
            ),
          },
        ),
      );
    },
  );
}
