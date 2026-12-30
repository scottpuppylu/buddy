"""念之前的括號清理只拿掉舞台動作，不能刪掉真正的意思。

全部是合成句子，不連任何服務。
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import line_voice  # noqa: E402

# 括號裡有資訊（日期、星期、時間、數字、條件、否定、範圍、地點、人）：字要留著
TTS_KEEP = [
    ("展館（週一休館），週五再去。", ["週一休館", "週五再去"]),
    ("門票（不含停車）三百元。", ["不含停車", "三百元"]),
    ("咖啡廳（只收現金）在巷口。", ["只收現金"]),
    ("下週（三到五）都有空。", ["三到五"]),
    ("東西放（隔壁那家）櫃台。", ["隔壁那家"]),
    ("（如果下雨）就改室內。", ["如果下雨", "改室內"]),
    ("藥（飯後吃）別忘了。", ["飯後吃"]),
    ("找（小美）拿鑰匙。", ["小美"]),
    ("我（不笑）是認真的。", ["不笑"]),
]
# 舞台動作：整段拿掉
TTS_DROP = [
    ("好啦（笑）", "好啦", "笑"),
    ("（揮手）掰掰", "掰掰", "揮手"),
    ("嗯（嘆氣）好吧", "嗯好吧", "嘆氣"),
    ("（歪頭）真的嗎", "真的嗎", "歪頭"),
    ("（小聲）其實我知道", "其實我知道", "小聲"),
    ("*眨眼*", "", "眨眼"),
    ("（偷笑、揮手）", "", "偷笑"),
]


class TtsKeepsMeaning(unittest.TestCase):
    def test_bracketed_information_is_spoken(self):
        for text, words in TTS_KEEP:
            spoken = line_voice.prepare_for_tts(text)
            for word in words:
                self.assertIn(word, spoken, f"{text} -> {spoken}")
            self.assertNotIn("，，", spoken)
            self.assertNotRegex(spoken, r"[（）()]")

    def test_reads_naturally(self):
        self.assertEqual(line_voice.prepare_for_tts("展館（週一休館），週五再去。"), "展館，週一休館，週五再去。")
        self.assertEqual(line_voice.prepare_for_tts("門票（不含停車）三百元。"), "門票，不含停車，三百元。")

    def test_stage_actions_are_dropped(self):
        for text, expected, gone in TTS_DROP:
            spoken = line_voice.prepare_for_tts(text)
            self.assertEqual(spoken, expected, text)
            self.assertNotIn(gone, spoken)

    def test_existing_markup_cleanup_still_holds(self):
        self.assertEqual(line_voice.prepare_for_tts("溫度（約 30 度）"), "溫度（約 30 度）")
        self.assertEqual(line_voice.prepare_for_tts("（揮手）"), "")


if __name__ == "__main__":
    unittest.main()
