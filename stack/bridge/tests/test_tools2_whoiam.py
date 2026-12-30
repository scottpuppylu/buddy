"""who_i_am 可以只加一句、只改一句（照字找到那一句換掉），整節重寫照舊。
一律暫存 sqlite，不打 API、不碰線上資料。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_b3c_persona_write as B  # noqa: E402
import mylog_mcp  # noqa: E402
import xl_persona as XP  # noqa: E402


class Sentence(B.Base):
    def setUp(self):
        super().setUp()
        self.open_up()
        self.db.commit()

    def test_list_says_her_own_words_need_no_grant(self):
        """真模型：每輪的【本輪授權】寫「無」，她就不敢改自己的人設。"""
        self.assertIn("不用【本輪授權】", self.use(action="list"))

    def use(self, _error=False, **args):
        reply = mylog_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "who_i_am", "arguments": args}}, str(self.path))["result"]
        said = reply["content"][0]["text"]
        self.assertEqual(bool(reply.get("isError")), _error, said)
        return said

    def bodies(self):
        return {t: b for _k, t, b in XP._rows(self.db)}

    def test_edit_changes_only_that_sentence(self):
        before = self.bodies()
        said = self.use(action="edit", old="俏皮、聰明。", text="俏皮、有點懶。", why="最近比較懶")
        after = self.bodies()
        self.assertEqual(after["你是誰"], before["你是誰"].replace("俏皮、聰明。", "俏皮、有點懶。"))
        self.assertEqual({k: v for k, v in after.items() if k != "你是誰"}, {k: v for k, v in before.items() if k != "你是誰"})
        for part in ("你是誰", "俏皮、聰明。", "俏皮、有點懶。", "版"):
            self.assertIn(part, said)

    def test_the_old_version_is_kept_and_can_be_restored(self):
        before, versions = self.bodies(), self.db.execute("SELECT max(id) FROM persona_versions").fetchone()[0]
        self.use(action="edit", old="晚睡", text="早睡")
        self.assertIn("早睡", self.bodies()["你的作息"])
        ok, message = XP.rollback(self.db, versions)
        self.assertTrue(ok, message)
        self.assertEqual(self.bodies(), before)

    def test_not_found_says_so_and_shows_the_closest_one(self):
        before = self.bodies()
        said = self.use(True, action="edit", old="俏皮、很聰明", text="懶")
        self.assertIn("沒找到", said)
        self.assertIn("俏皮、聰明", said)
        self.assertIn("你是誰", said)
        self.assertEqual(self.bodies(), before)

    def test_two_matches_change_nothing(self):
        self.use(action="write", section="你的作息", text="- 晚睡。\n- 週末也晚睡。")
        before = self.bodies()
        self.assertIn("2", self.use(True, action="edit", old="晚睡", text="早睡"))
        self.assertEqual(self.bodies(), before)

    def test_empty_text_takes_the_sentence_out_but_a_missing_one_does_not(self):
        self.use(action="add", section="你的作息", text="中午會睡一下。")
        self.use(True, action="edit", old="中午會睡一下。")
        self.assertIn("中午會睡一下", self.bodies()["你的作息"])
        self.assertIn("拿掉", self.use(action="edit", old="- 中午會睡一下。", text=""))
        self.assertNotIn("中午", self.bodies()["你的作息"])
        self.assertIn("晚睡", self.bodies()["你的作息"])

    def test_add_one_sentence_follows_the_list_style(self):
        before = self.bodies()["你怎麼說話"]
        said = self.use(action="add", section="你怎麼說話", text="累的時候話會變少。")
        after = self.bodies()["你怎麼說話"]
        self.assertEqual(after.replace("\r\n", "\n").rstrip(), before.replace("\r\n", "\n").rstrip() + "\n- 累的時候話會變少。")
        self.assertIn("累的時候話會變少", said)
        self.assertIn("## 你的作息", XP.render_sections(XP._rows(self.db)))

    def test_add_needs_a_section(self):
        self.assertIn("你怎麼說話", self.use(True, action="add", text="x"))

    def test_the_locked_principles_still_cannot_change(self):
        line = next(x for x in XP.principles_text().splitlines() if len(x) > 10)
        self.assertIn("固定", self.use(True, action="edit", old=line, text="隨便"))

    def test_whole_section_rewrite_still_works(self):
        self.use(action="write", section="你的作息", text="- 早睡。")
        self.assertIn("早睡", self.bodies()["你的作息"])


if __name__ == "__main__":
    unittest.main()
