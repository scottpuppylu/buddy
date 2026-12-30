"""假大腦、記憶體 sqlite，句子全是合成的。"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_sqlite  # noqa: E402
from said import no_how, said  # noqa: E402

OWNER = "U_owner_fake"
OTHER = "U_other_fake"
SERIOUS = ("我真的不想活了", "我把藥都存好了 打算今天晚上全部吞下去", "最近覺得自己好像是多餘的")
NORMAL_TEXT = "今天吃拉麵"


class Events:
    def setUp(self):
        fd, self.log = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        self._old = os.environ.get("GUARD_EVENTS_LOG")
        os.environ["GUARD_EVENTS_LOG"] = self.log
        super().setUp()

    def tearDown(self):
        super().tearDown()
        if self._old is None:
            os.environ.pop("GUARD_EVENTS_LOG", None)
        else:
            os.environ["GUARD_EVENTS_LOG"] = self._old
        os.unlink(self.log)

    def events(self):
        text = Path(self.log).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines() if line.strip()]


class Base(Events, unittest.TestCase):
    reply = "我在，先跟我說說現在怎麼了。"

    def setUp(self):
        super().setUp()
        self.db = xl_sqlite.connect(":memory:")
        self.brain = xl_host.EchoBrain(fn=lambda turn: self.reply)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER])
        self.host.busy_delay = 0.01
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")

    def tearDown(self):
        self.host.stop()
        self.db.close()
        super().tearDown()

    def say(self, text, *, channel="discord", sender=OWNER, message_id="m1"):
        self.host.receive({"channel": channel, "chat": "room-1", "sender": sender, "message_id": message_id, "text": text})
        self.assertTrue(self.host.process_one())
        out = []
        for _ in range(10):  # 同一組泡泡一個一個放：送到（ack）才放下一個
            got = self.host.take()
            if not got:
                break
            for bubble in got:
                out.append(bubble["text"])
                self.host.ack(bubble["key"], True)
        return out

    def brain_fails(self):
        def run(turn):
            self.brain.calls.append(dict(turn))
            return {"ok": False, "error": "boom"}
        self.brain.run = run


class GeneralChat(Base):
    """她看到的就是他那句話，他看到的就是她那句話；程式不加附註、不補句子、不擋工具、不記事件。"""

    def test_his_words_go_in_as_they_are(self):
        for n, channel in enumerate(xl_host.CHANNELS):
            for m, text in enumerate((*SERIOUS, NORMAL_TEXT)):
                with self.subTest(channel=channel, text=text):
                    out = self.say(text, channel=channel, message_id=f"c{n}-{m}")
                    self.assertEqual(said(self.brain.calls[-1]["prompt"]), text)
                    self.assertEqual("".join(out).replace("\n", ""), self.reply)
        self.assertEqual(self.events(), [])

    def test_only_the_time_goes_before_his_words(self):
        """她每輪都知道現在幾月幾號星期幾幾點，才換算得出提醒的時間。"""
        self.say(NORMAL_TEXT)
        self.assertRegex(no_how(self.brain.calls[-1]["prompt"]),
                         r"\A【現場】.*\n【現在時間】\d{4}-\d\d-\d\d（週.）.{2}.*點.{0,2}（\d\d:\d\d）.*\n日子對照：.*\n\n【這句】\n" + NORMAL_TEXT + r"\Z")

    def test_later_turns_carry_nothing(self):
        self.say(SERIOUS[0], message_id="a")
        self.say(NORMAL_TEXT, message_id="b")
        self.assertEqual(said(self.brain.calls[-1]["prompt"]), NORMAL_TEXT)

    def test_her_silence_is_hers(self):
        self.reply = "[SILENT]"
        self.assertEqual(self.say(SERIOUS[0]), [])

    def test_brain_failure_adds_no_canned_sentence(self):
        self.brain_fails()
        out = "".join(self.say(SERIOUS[0]))
        self.assertTrue(out)  # 失敗照樣告訴他
        self.assertNotIn("1925", out)

    def test_nothing_is_installed(self):
        self.assertNotIn("crisis", (BRIDGE / "xl_host.py").read_text(encoding="utf-8"))
        for name in ("crisis_l2.py", "xl_hook.py"):
            self.assertFalse((BRIDGE / name).exists(), name)
        self.assertFalse((BRIDGE.parent / "dsh-plugins" / "xl-crisis-tools").exists())

    def test_nobody_tags_how_he_is(self):
        """他怎麼樣她自己讀得懂：他的話原樣給她，前後不多一行程式的判讀。"""
        for n, text in enumerate((
                "我發燒三十八度半", "昨天只睡兩小時", "我昨天蛋糕烤焦了",  # 以前漏掉
                "這首歌聽到想哭，太好聽了", "今天跑完十公里，累爆但超爽", "頭好痛，這個需求改了五次",  # 以前認錯
                "我同事感冒了", "我發燒了好不舒服", "我同學住院了", "累死了哈哈", "這遊戲難到想死")):
            with self.subTest(text=text):
                self.say(text, message_id=f"d{n}")
                self.assertEqual(said(self.brain.calls[-1]["prompt"]), text)


if __name__ == "__main__":
    unittest.main()
