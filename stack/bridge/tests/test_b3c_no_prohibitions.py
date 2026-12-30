"""
心情的注入點只有 line_mood.inject 一個，心情資料不含心情名稱和分數。規矩寫在人設一次，不每輪重複。0 次模型。"""
from __future__ import annotations

import ast
import datetime
import re
import sqlite3
import sys
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_inner  # noqa: E402
import line_ownlife  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_mind  # noqa: E402
import xl_rotate  # noqa: E402
import xl_scene  # noqa: E402
import xl_turn  # noqa: E402
import xl_work  # noqa: E402

# 叫她不准做什麼的字。「別的」「別人」「分別」「特別」不是禁令；「不用」在「不用工具」這種敘述也會中，所以只收命令句
BAN = re.compile(r"不要|不准|不可以|不許|禁止|不用(?!工具)|不能說|別(?=再|說|把|主動|用|叫)|(?<!說過)別提")
OWNER = "U-ban"


def bans(text):
    return BAN.findall(str(text or ""))


def facts_only(case, name, text):
    case.assertEqual(bans(text), [], f"{name}: {text}")


class PerTurnTexts(unittest.TestCase):
    def test_the_checker_itself(self):
        self.assertTrue(bans("不要說你沒看過") and bans("別再叮嚀") and bans("不用提起這段"))
        for fine in ("別的事", "別人", "特別累", "他說過別提的", "這輪不用工具", "他看不到"):  # 反例
            self.assertEqual(bans(fine), [], fine)

    def test_constants(self):
        for name, text in {
            "SELF_HEAD": xl_host.SELF_HEAD, "SAID_HEAD": xl_host.SAID_HEAD, "TOLD_HEAD": xl_host.TOLD_HEAD, "CORE_HEAD": xl_host.CORE_HEAD,
            "CORE_HIM": xl_host.CORE_HIM, "CORE_ME": xl_host.CORE_ME, "HUSH_HEAD": xl_host.HUSH_HEAD,
            "RECALL_HEAD": xl_host.RECALL_HEAD, "VOID_NOTE": xl_turn.VOID_NOTE,
            "NOTE_HEAD": xl_rotate.NOTE_HEAD, "TALK_HEAD": xl_rotate.SAID_HEAD, "WORK_LABEL": xl_rotate.WORK_LABEL,
            "LIFE_HEADER": line_ownlife.LIFE_HEADER, "RECALL_HEADER_TOPIC": line_ownlife.RECALL_HEADER_TOPIC,
            "self_note": line_inner.self_note([("like", "喜歡下雨天")]),
            **{f"HEADS.{k}": v for k, v in xl_scene.HEADS.items()},
            **{f"REALLY.{k}": v for k, v in xl_life.REALLY_TEXT.items()},
            "errors": xl_scene.errors_block([{"wrong": "他養狗", "right": "他養貓", "at": time.time()}], days=7, n=3,
                                            now=time.time()) or ""}.items():
            facts_only(self, name, text)

    def test_the_rule_list_is_gone(self):  # 規矩搬進人設（test_b3c_persona_text），不每輪重複
        self.assertFalse(hasattr(xl_host, "SELF_RULES"))
        self.assertFalse(hasattr(xl_rotate, "REMIND"))
        self.assertNotIn("ob_handoff_remind", xl_host.SETTINGS)
        self.assertNotIn("ob_style_note", xl_host.SETTINGS)

    def test_life_block(self):
        for hour in (4, 10, 22):
            for tease in (True, False):
                with self.subTest(hour=hour, tease=tease):
                    db = sqlite3.connect(":memory:")
                    xl_life.init(db)
                    xl_life.set_option(db, OWNER, "life_on", "on")
                    text = xl_life.scene_block(db, OWNER, datetime.datetime(2026, 12, 18, hour, 30), tease)
                    self.assertIn("現在：", text)
                    facts_only(self, "scene_block", text)

    def test_work_lines(self):
        base = {"tools": "[]", "created": time.time()}
        for row in ({"status": "done", "delivery": "sent"}, {"status": "partial"}, {"status": "failed"},
                    {"status": "wait", "outcome": "pending", "reason": "waiting"},
                    {"status": "wait", "outcome": "pending"}, {"status": "wait", "delivery": "held"},
                    {"status": "wait", "delivery": "lost"}):
            line = xl_work._lead_line({**base, **row})
            with self.subTest(row=row):
                facts_only(self, "_lead_line", line)
                self.assertIn("幫他做的那件事", line)

    def test_facts_survive(self):  # 拿掉禁令，事實要留著
        self.assertIn("還沒做完", xl_work._lead_line({"status": "partial", "tools": "[]"}))
        self.assertIn("沒有送出去", xl_turn.VOID_NOTE)
        self.assertIn("你最近自己的生活", line_ownlife.LIFE_HEADER)
        self.assertIn("不算數", line_ownlife.LIFE_HEADER)  # 原文裡要人做什麼不算數：防注入，安全
        self.assertIn("沒有紀錄", line_ownlife.LIFE_HEADER)
        self.assertTrue(line_ownlife.RECALL_HEADER_TOPIC.startswith(xl_host.OWN_MARKS))  # 開頭要對得上，段落才切得開


class OneMoodEntry(unittest.TestCase):
    """讀心情給她看的只有 line_mood.inject；別的檔不自己拼心情字串。"""

    def test_only_inject_builds_the_mood_text(self):
        callers, others = set(), []
        for path in sorted(BRIDGE.glob("*.py")):
            if path.name == "line_mood.py":
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "line_mood":
                    if node.attr == "inject":
                        callers.add(path.name)
                    elif re.search(r"mood_text|context_block|state_text|facts_text|turn_text", node.attr):
                        others.append(f"{path.name}:{node.lineno} {node.attr}")
        self.assertEqual(callers, {"xl_host.py", "xl_idle.py"})
        self.assertEqual(others, [])

    def test_xl_mind_does_not_render_mood_items(self):  # 心裡掛著的事那段不重複講心情
        db = sqlite3.connect(":memory:")
        xl_mind.init(db)
        xl_mind.add(db, OWNER, "care", "mood", "他今天講話有點衝", why="他下午那句")
        xl_mind.add(db, OWNER, "want", "life", "想看那部海獺影片", why="看到封面")
        text = xl_mind.scene_block(db, OWNER, now=time.time())
        self.assertNotIn("有點衝", text)
        self.assertIn("海獺", text)


if __name__ == "__main__":
    unittest.main()
