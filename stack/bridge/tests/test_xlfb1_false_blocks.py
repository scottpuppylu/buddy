"""給夥伴的限制不准誤擋。

每一組都有：≥3 個不該擋的正常反例、原本該擋的仍擋、被擋（或只記錄）時留下的紀錄只有規則名＋類型、沒有內容。
HUMAN_CLAIM／STRICT_RULES：送出前只記錄不刪改；沒根據的共同過去也一樣。
xl_spoken：只拿掉真的協定格式；工具代號、【】段落標題、照念設定原文照送，下一輪用一句事實提醒她。
受限 profile 的工具由 dsh_service.OB_ROWS_OFF_LIMITED 管。
假模型、記憶體 DB，不花 API。"""
import json
import os
import tempfile
import unittest
from unittest import mock

import guard_events
import xl_base
import xl_spoken

EVENT_KEYS = {"ts", "rule", "type", "action", "where", "count"}


class Events(unittest.TestCase):
    """把 guard_events 指到暫存檔；每個測試結束刪掉（不留在 runtime）。"""

    def setUp(self):
        handle, self.log = tempfile.mkstemp(prefix="xlfb1-events-", suffix=".jsonl")
        os.close(handle)
        self.env = mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": self.log})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        os.remove(self.log)

    def rows(self):
        with open(self.log, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def assert_no_content(self, *texts):
        with open(self.log, encoding="utf-8") as fh:
            raw = fh.read()
        for row in self.rows():
            self.assertEqual(set(row), EVENT_KEYS)
        for text in texts:
            for piece in (text[:4], text[-4:]):
                if len(piece.strip()) >= 3:
                    self.assertNotIn(piece, raw, "紀錄裡不能有她說的話")


# ---------- 紀錄本身 ----------


class GuardEventsLog(Events):
    def test_row_has_only_rule_type_action_where_count(self):
        row = guard_events.note("LEAK_TOOL_ARGS", "leak", "rewrite", "xl_spoken", 2)
        self.assertEqual(set(row), EVENT_KEYS)
        self.assertEqual(self.rows()[0]["rule"], "LEAK_TOOL_ARGS")
        self.assertEqual(self.rows()[0]["count"], 2)

    def test_note_many_merges_names_and_drops_phrases(self):
        guard_events.note_many([("怪他沒回", "都不回我"), ("怪他沒回", "已讀不回"), "S2"], "strict", "log", "reach")
        rows = {r["rule"]: r for r in self.rows()}
        self.assertEqual(rows["怪他沒回"]["count"], 2)
        self.assertEqual(rows["S2"]["count"], 1)
        self.assert_no_content("都不回我", "已讀不回")

    def test_off_and_zero_count_write_nothing(self):
        with mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": "off"}):
            guard_events.note("X", "t", "log")
        self.assertIsNone(guard_events.note("X", "t", "log", count=0))
        self.assertEqual(self.rows(), [])


# ---------- 說話閘門 LEAK ----------


class SpokenLeak(Events):
    EVERYDAY = (  # 不該擋的正常句
        "我列了一張露營的工具清單，你看還缺什麼？",
        "這款遊戲的技能列表好長喔，我看到眼花。",
        "可用的露營工具我都帶了，帳篷也有。",
        "我手機剛剛跳出系統提示，說要更新。",
        "我在寫一個 parse_config 的小程式，卡在讀檔那邊。",
        "我昨天去了解一下怎麼呼叫外送，結果好貴。",
    )

    def test_everyday_sentences_are_not_dropped(self):
        for text in self.EVERYDAY:
            body, info = xl_spoken.gate(text)
            self.assertEqual(body, text, text)
            self.assertEqual(info["dropped"], 0, text)
        self.assertEqual(self.rows(), [])

    def test_her_words_about_backstage_are_kept_and_only_real_names_are_noticed(self):
        cases = (
            ("我剛剛查了 my_log 幫你看。你昨天吃什麼？", ["my_log"]),
            ("我用 mcp__mylog__my_log 翻了一下。你昨天吃什麼？", ["mcp__mylog__my_log"]),
            ("【現場】裡寫你在值班。你昨天吃什麼？", ["【現場】"]),
            ("系統提示說你今天很累。你昨天吃什麼？", []),
            ("你那個 function_call 寫錯了，少一個括號", []),
        )
        for text, names in cases:
            body, info = xl_spoken.gate(text)
            self.assertEqual((body, info["dropped"], info["stripped"]), (text, 0, 0), text)
            self.assertEqual(xl_spoken.backstage(text, prompt=""), names, text)
        self.assertEqual(self.rows(), [])

    def test_he_said_it_first_is_not_a_slip(self):
        self.assertEqual(xl_spoken.backstage("my_log 就是翻我自己的紀錄。", his="my_log 是什麼", prompt=""), [])
        self.assertEqual(xl_spoken.backstage("【現場】是在講現在的狀況。", his="你剛剛寫的【現場】是什麼", prompt=""), [])

    def test_tool_used_this_turn_counts_even_when_not_in_the_table(self):
        self.assertEqual(xl_spoken.backstage("我用 exec_command 跑的。", tools=("exec_command",), prompt=""), ["exec_command"])
        self.assertEqual(xl_spoken.backstage("你的 exec_command 那支程式壞了。", prompt=""), [])

    def test_reciting_the_settings_word_for_word(self):
        prompt = "你在台中長大，養過一隻叫麻糬的橘貓，平常喜歡在陽台看書和曬太陽，下雨天會煮很濃的奶茶。"
        self.assertEqual(xl_spoken.backstage("上面寫：" + prompt, prompt=prompt), ["設定的原文"])
        for mine in ("我養過一隻橘貓，叫麻糬。", "下雨天我會煮奶茶，很濃的那種。", "我喜歡在陽台看書和曬太陽。"):
            self.assertEqual(xl_spoken.backstage(mine, prompt=prompt), [], mine)

    def test_only_real_protocol_is_taken_out(self):
        for raw, left in (
                ("<thinking>先查一下</thinking>好啊", "好啊"), ("好喔\n<thinking>\n他好像累了", "好喔"),
                ('等我一下<tool_call>{"name": "x"}', "等我一下"), ("好喔 </function_calls>", "好喔"),
                ("嗯<|im_end|>", "嗯"), ("好[動作: 揮手]", "好")):
            self.assertEqual(xl_spoken.gate(raw)[0], left, raw)
        self.assertEqual({(r["rule"], r["action"], r["type"]) for r in self.rows()}, {("LEAK_PROTOCOL", "rewrite", "leak")})

    def test_talking_about_tags_and_code_is_not_protocol(self):
        for text in ("你的 <thinking> 標籤沒關好", "把 `<thinking>` 拿掉就好",
                     "改成這樣：\n```xml\n<system>\n你是助理\n</system>\n```\n再跑一次",
                     "`[tool: x]` 這種寫法是舊的"):
            self.assertEqual(xl_spoken.gate(text)[0], text, text)
        self.assertEqual(self.rows(), [])


# ---------- 送出前 HUMAN_CLAIM 只記錄 ----------


class HerWordsGoOutAsIs(Events):
    KEEP = ("我也好想吃甜的。今天想吃什麼？",
            "我剛吃了炒飯，好飽。你呢？",
            "我今天出門買了咖啡。你在幹嘛？",
            "我好睏了。你還不睡喔？",
            "你終於出現了。今天想吃什麼？",
            "你上次說想學吉他。今天想吃什麼？")

    def test_sent_as_is_and_nothing_noted(self):
        for text in self.KEEP:
            self.assertEqual(xl_base.send_guards(text, "在幹嘛"), text)
        self.assertEqual(self.rows(), [])


if __name__ == "__main__":
    unittest.main()
