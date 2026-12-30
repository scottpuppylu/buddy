"""大腦回覆開頭自己加的「名字：」（名字從人設檔讀、不寫死）。

全部在記憶體、假大腦、暫存人設檔；不打模型、不碰線上 DB。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_finish  # noqa: E402

FAKE_PERSONA = ("星星的角色設定\n\n你叫星星，是一位住在望遠鏡裡的 AI 嚮導。你以前叫「小月」，使用者把你改名了；現在一律自稱星星。\n\n"
                "## 你是誰\n\n- 你叫我起床的時候要溫柔（這行在第一個標題後面，不算名字）\n")


class PersonaNames(unittest.TestCase):
    def setUp(self):
        handle, name = tempfile.mkstemp(suffix=".md")
        os.close(handle)
        self.path = Path(name)
        self.path.write_text(FAKE_PERSONA, encoding="utf-8")
        self.addCleanup(self.path.unlink)

    def test_reads_name_and_old_name_from_persona_head(self):
        self.assertEqual(xl_finish.persona_names(self.path), ("星星", "小月"))

    def test_rereads_when_persona_changes(self):
        xl_finish.persona_names(self.path)
        self.path.write_text("你叫阿光，是成年女性。\n\n## 其他\n", encoding="utf-8")
        os.utime(self.path, ns=(1, 10 ** 18))  # 修改時間一定不一樣
        self.assertEqual(xl_finish.persona_names(self.path), ("阿光",))

    def test_missing_persona_means_no_names(self):
        self.assertEqual(xl_finish.persona_names(self.path.with_name("沒有這個檔.md")), ())
        self.assertEqual(xl_finish.strip_name_prefix("星星：嗨", names=()), ("星星：嗨", 0))

    def test_real_persona_has_a_name(self):
        names = xl_finish.persona_names()
        self.assertTrue(names)  # 正式人設檔讀得到她的名字（不寫死在程式裡）
        self.assertEqual(xl_finish.strip_name_prefix(f"{names[0]}：還沒睡喔？")[0], "還沒睡喔？")


class StripPrefix(unittest.TestCase):
    NAMES = ("星星", "小月")

    def strip(self, text):
        return xl_finish.strip_name_prefix(text, names=self.NAMES)

    def test_full_and_half_width_colons_and_spaces(self):
        self.assertEqual(self.strip("星星：還沒睡喔？"), ("還沒睡喔？", 1))
        self.assertEqual(self.strip("星星:還沒睡喔"), ("還沒睡喔", 1))
        self.assertEqual(self.strip("  星星 ：  好啦"), ("好啦", 1))
        self.assertEqual(self.strip("　星星：　好啦"), ("好啦", 1))
        self.assertEqual(self.strip("小月：舊名也清"), ("舊名也清", 1))
        self.assertEqual(self.strip("**星星**：粗體也清"), ("粗體也清", 1))
        self.assertEqual(self.strip("【星星】：括號也清"), ("括號也清", 1))

    def test_every_bubble_start(self):
        text = "星星：第一泡\n\n星星：第二泡\n星星：第三行"
        self.assertEqual(self.strip(text), ("第一泡\n\n第二泡\n第三行", 3))

    def test_leaves_middle_smiley_and_code(self):
        self.assertEqual(self.strip("我是星星：不是開頭"), ("我是星星：不是開頭", 0))
        self.assertEqual(self.strip("星星:)開心"), ("星星:)開心", 0))
        code = "看這個\n```\n星星：這是程式碼\n```"
        self.assertEqual(self.strip(code), (code, 0))
        self.assertEqual(self.strip("星星好可愛：對吧"), ("星星好可愛：對吧", 0))

    def test_finish_reply_strips_and_reports(self):
        with mock.patch.object(xl_finish, "persona_names", return_value=self.NAMES):
            done = xl_finish.finish_reply("星星：還沒睡喔？這麼晚還不睡 😏\n\n星星：你現在在幹嘛", prompt="嗨")
        self.assertEqual(done["bubbles"], ["還沒睡喔？這麼晚還不睡 😏", "你現在在幹嘛"])
        self.assertEqual(done["removed"]["name_prefix"], 2)
        with mock.patch.object(xl_finish, "persona_names", return_value=self.NAMES):
            only = xl_finish.finish_reply("星星：", prompt="嗨")
        self.assertEqual(only["bubbles"], [])
        self.assertEqual(only["refused"], "empty")

    def test_finish_reply_gated_path_too(self):
        with mock.patch.object(xl_finish, "persona_names", return_value=self.NAMES):
            done = xl_finish.finish_reply("星星：好喔", prompt="嗨", gated=True, split=False)
        self.assertEqual(done["text"], "好喔")


if __name__ == "__main__":
    unittest.main()
