"""沒開過 IG 和脆的：聊天、醒來、工具說明、引擎的人設段都不提；開著或滑過的，一個字都不變。"""
import json
import re
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BRIDGE), str(BRIDGE / "tests")]
import test_dsh_service  # noqa: F401  # 先裝好 deepseek_harness 替身
import dsh_service
import her_social
import line_inner
import mylog_mcp
import social_feed
import xl_idle
import xl_life
import xl_postcard
import xl_shot

WHO = "U-SOCIAL"
WORDS = re.compile(r"滑(?!鼠)|脆|IG|Threads|scroll|feed(?!back)")


class Social(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "line.sqlite3"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE owners (channel TEXT, sender TEXT)")
        self.db.execute("INSERT INTO owners VALUES ('line', ?)", (WHO,))
        line_inner.init(self.db)
        social_feed.init(self.db)
        self.db.commit()

    def turn(self, name, value):
        line_inner.set_setting(self.db, WHO, name, value)
        self.db.commit()

    def persona(self, name):
        """引擎的人設段（這個 profile 現在要用的設定）。"""
        with mock.patch.object(dsh_service, "shot_guard_paths", lambda: (Path("x"), Path("x"), self.path)), \
                mock.patch.object(dsh_service, "persona_live", lambda latest=False: "人設"):
            spec = dsh_service.wanted_spec(dsh_service.builtin_profiles()[name])
            return spec, dsh_service.PersonaPlugin().sections(spec, self.path.parent)[0][1]

    def told(self):
        """她看得到的那幾段（人設本身是他寫的，不算）。"""
        with mock.patch.object(xl_postcard, "usable", lambda *_a: True):
            tools = {role: mylog_mcp._tools(self.path, role) for role in ("chat", "idle", "both")}  # noqa: SLF001
        guard = xl_shot.Guard(self.path, load_fn=lambda _p: ({}, "all"), check=lambda *_a: None, titles=lambda _c: [])
        with mock.patch.object(xl_shot.xl_round, "read", lambda _p: xl_shot.xl_round.WAKE), mock.patch.object(xl_shot.guard_events, "note"):
            desk = guard._one({"id": 1, "method": "tools/call", "params": {"name": "Click", "arguments": {}}})[1]  # noqa: SLF001
        return {"生活": xl_life.scene_block(self.db, WHO), "醒來": xl_idle.wake_note(self.db, WHO), "狀況": xl_idle.more_facts(self.db, WHO),
                "桌面": json.dumps(desk, ensure_ascii=False), "閒時人設": self.persona("idle")[1],
                **{f"工具 {role}": json.dumps(rows, ensure_ascii=False) for role, rows in tools.items()}}

    def test_nothing_is_said_when_there_is_no_account(self):
        for name, text in self.told().items():
            left = [text[max(0, hit.start() - 20):hit.end() + 20] for hit in WORDS.finditer(text)]
            self.assertEqual(left, [], name)
            self.assertTrue(text, name)
        self.assertIn("你真實的生活在線上（看文章和影片、寫筆記", xl_life.scene_block(self.db, WHO))
        self.assertIn("`diary` 是你的小日記", xl_idle.wake_note(self.db, WHO))
        self.assertIn("\n- `post_daily`", self.persona("idle")[1])

    def test_every_cut_still_matches_the_real_words(self):
        """工具說明改了字，這裡要跟著改，不然會漏。"""
        text = json.dumps([*mylog_mcp.ROLE_TOOLS["both"], xl_postcard.SPEC], ensure_ascii=False)
        self.assertEqual([old for old, _new in her_social.CUT if old not in text], [])
        for path in (xl_idle.WAKE_NOTE, dsh_service.IDLE_ADDENDUM):
            self.assertEqual(len(her_social.SCROLL.findall(path.read_text(encoding="utf-8"))), 1, path.name)

    def test_not_one_word_changes_when_it_is_on_or_was_used(self):
        note = xl_idle.WAKE_NOTE.read_text(encoding="utf-8").strip()
        self.turn("ownlife_src_social_login", "on")
        on = self.told()
        self.db.execute("INSERT INTO social_feed_runs (day, at, state, reason, ig, threads, blocked, detail, who, ended) "
                        "VALUES ('2026-12-29', 1, 'ok', '', 3, 0, 0, '', 'her', 2)")
        self.turn("ownlife_src_social_login", "off")
        for got in (on, self.told()):
            self.assertIn("你真實的生活在線上（滑 IG 和 Threads（脆）、看文章和影片、寫筆記、整理想做的事）。", got["生活"])
            self.assertEqual(got["醒來"], note)
            self.assertIn("你自己資料夾裡的檔案、你自己的 IG 和 Threads 都照用；", got["桌面"])
            self.assertIn("- `scroll`：用你自己的帳號滑", got["閒時人設"])
            self.assertEqual(got["工具 both"], json.dumps([*mylog_mcp.ROLE_TOOLS["both"], xl_postcard.SPEC], ensure_ascii=False))
        self.assertIn("登入滑的來源現在停著", self.told()["狀況"])

    def test_turning_it_on_reopens_the_engine_with_the_tools(self):
        """引擎每幾秒比一次要用的設定；不一樣就在背景重開，工具清單才會有 scroll。"""
        before, _ = self.persona("main")
        self.assertFalse(before.social)
        self.turn("ownlife_src_social_login", "on")
        after, _ = self.persona("main")
        self.assertTrue(after.social)
        self.assertNotEqual(before, after)
        self.assertIn("scroll", [tool["name"] for tool in mylog_mcp._tools(self.path, "both")])  # noqa: SLF001

    def test_unreadable_means_as_before(self):
        self.assertTrue(her_social.has_at(self.path.with_name("no.sqlite3")))
        self.assertTrue(her_social.has_at(None))
        broken = self.path.with_name("broken.sqlite3")
        broken.write_bytes(b"not a database" * 100)
        self.assertTrue(her_social.has_at(broken))


if __name__ == "__main__":
    unittest.main()
