"""她講到自己的工具時，緊接著的工具參數清單拿掉（那是格式），那句話留著；一般清單不動。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import guard_events  # noqa: E402
import xl_spoken  # noqa: E402

LIVE1 = ("我用的是 `mcp__mylog__my_log`，參數是：\n\n- `day`: `yesterday`\n- `kind`: `read`\n- `limit`: `20`\n\n"
         "它是翻我自己的紀錄，不是上網查，所以沒有開任何網頁。")
LIVE2 = ("我用的是 `mcp__mylog__my_log`，參數是：\n\n- `day`: `\"yesterday\"`\n- `kind`: `\"read\"`\n- `limit`: `20`\n\n"
         "就只查了一次，查的是我自己的紀錄，沒有上網。")


def gate(text):
    with mock.patch.object(guard_events, "note_many") as noted:
        out, info = xl_spoken.gate(text)
    return out, info, list(noted.call_args.args[0]) if noted.called else []


class ArgsGoWithTheTool(unittest.TestCase):
    def test_live_samples(self):
        for text, left in ((LIVE1, "我用的是 `mcp__mylog__my_log`，參數是：\n它是翻我自己的紀錄，不是上網查，所以沒有開任何網頁。"),
                           (LIVE2, "我用的是 `mcp__mylog__my_log`，參數是：\n就只查了一次，查的是我自己的紀錄，沒有上網。")):
            out, info, rules = gate(text)
            self.assertEqual(out, left)
            self.assertFalse(info["silent"])
            self.assertEqual(rules, ["LEAK_TOOL_ARGS"])

    def test_other_ways_she_writes_it(self):
        for text, left in (
                ("我用 my_log 翻的。\n參數：\n* day = yesterday\n* limit = 5\n就這樣。", "我用 my_log 翻的。\n就這樣。"),
                ("工具是 mcp__webread__fetch\n\n1. **url**：https://example.com/a\n\n讀完我就去睡了。", "工具是 mcp__webread__fetch\n讀完我就去睡了。"),
                ("我用 `my_log` 翻的，就是看紀錄，參數是：\n- `day`（哪一天）: 昨天\n- `kind`\n好啦。", "我用 `my_log` 翻的，就是看紀錄，參數是：\n好啦。"),
                ("我用 my_log 查的，帶的是：\nday: yesterday\nkind: read\n\n沒了。", "我用 my_log 查的，帶的是：\n沒了。"),
                ("欸等等。我用的是 `mcp__ghread__gh_file`：\r\n- `repo`: `a/b`\r\n- `path`: `README.md`\r\n\r\n看完了。", "欸等等。我用的是 `mcp__ghread__gh_file`：\n看完了。")):
            self.assertEqual(gate(text)[0], left, text)

    def test_only_the_list_goes(self):
        out, info, rules = gate("我用的是 `my_log`，參數是：\n- `day`: `yesterday`\n- `limit`: `20`")
        self.assertEqual((out, info["silent"]), ("我用的是 `my_log`，參數是：", False))
        self.assertEqual(rules, ["LEAK_TOOL_ARGS"])


class NormalListsStay(unittest.TestCase):
    def test_lists_without_a_tool_sentence(self):
        for text in ("晚上要買的：\n- 牛奶: 兩瓶\n- 蛋: 一盒",
                     "先這樣做：\n1. 關掉電源\n2. 等十秒\n3. 再打開",
                     "你貼的那段參數是：\n- `day`: `yesterday`\n- `kind`: `read`\n- `limit`: `20`\n少了 query。",
                     '你這個 JSON：\n{"day": "yesterday", "limit": 20}\nlimit 要不要改小？',
                     "咖啡規則：\n- day: 平日\n- limit: 兩杯"):
            out, info, rules = gate(text)
            self.assertEqual(out, text)
            self.assertEqual((info["dropped"], rules), (0, []))

    def test_lists_right_after_a_tool_sentence(self):
        """後面不是那個工具參數的清單一行都不少。"""
        for tail in ("- 牛奶: 兩瓶\n- 蛋: 一盒",                         # 購物清單
                     "1. 關掉電源\n2. 等十秒\n3. 再打開",                   # 步驟清單
                     "- day: 星期五\n- 地點: 台中\n- limit: 四個人",        # 一般清單剛好有 day、limit
                     "- url: https://example.com\n- limit: 20",             # url 不是 my_log 的參數
                     '{"day": "yesterday", "limit": 20}\n這段是你貼的。',     # 他貼的 JSON
                     "```python\nday = 1\nlimit = 20\n```\n這段是你寫的。",   # 他貼的程式
                     "- 昨天看了一篇燈塔的文章\n- 前天什麼都沒看"):           # 她查到的結果
            out, _info, rules = gate("我剛用 my_log 翻了一下。\n\n" + tail)
            self.assertEqual(out, "我剛用 my_log 翻了一下。\n\n" + tail)
            self.assertEqual(rules, [])

    def test_not_right_after(self):
        for mid in ("咖啡規則我也幫你想好了：", "對了。咖啡規則："):  # 中間隔了別的話：那張清單是在講別的
            tail = mid + "\n- day: 平日\n- limit: 兩杯"
            text = "我剛用 my_log 翻了一下。\n\n" + tail
            self.assertEqual(gate(text)[0], text)

    def test_unknown_tool_is_not_guessed(self):
        text = "我剛用 mcp__nobody__thing 查的：\n- day: 平日\n- limit: 兩杯"
        self.assertEqual(gate(text)[0], text)

    def test_tool_table_unreadable_keeps_the_list(self):
        with mock.patch.object(xl_spoken, "_tool_params", side_effect=ImportError("x")):
            out = gate("我剛用 my_log 翻了一下。\n\n- day: 平日\n\n好。")[0]
        self.assertEqual(out, "我剛用 my_log 翻了一下。\n\n- day: 平日\n\n好。")

    def test_names_come_from_the_real_tools(self):
        import mylog_mcp
        table = xl_spoken._tool_params()
        for tool in (*mylog_mcp.TOOLS, *mylog_mcp.SELF_TOOLS, *mylog_mcp.IDLE_TOOLS):
            self.assertEqual(table[tool["name"]], frozenset(tool["inputSchema"]["properties"]))
        self.assertIn("url", table["fetch"])
        self.assertIn("repo", table["gh_repo"])


if __name__ == "__main__":
    unittest.main()
