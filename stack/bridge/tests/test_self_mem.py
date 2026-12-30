"""使用者的輪次，新會話（或換代後）第一輪帶核心層（核心原文，從封存庫唯讀讀）
＋「關於我自己」（說過的全部、這 7 天的生活、主動傳給他的）。第二輪不重帶、換代後再帶、不給別人、壞掉不擋、超長會截。

一律假大腦、:memory: sqlite（另有一個系統暫存區的沙盒，測完就刪），不打 API、不讀金鑰。
"""
from __future__ import annotations

import datetime
import os
import sqlite3
import tempfile
import time
import types
import unittest
from unittest import mock

from test_audit1_work import CHAT, OWNER, Clock, FixedBrain  # noqa: E402  # 會把 bridge 加進 sys.path

import her_name  # noqa: E402
import line_deliver  # noqa: E402
import line_inner  # noqa: E402
import line_layered  # noqa: E402
import line_ownlife  # noqa: E402
import line_spend  # noqa: E402
import recall_fake  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_rotate  # noqa: E402
import xl_shared  # noqa: E402
import xl_sqlite  # noqa: E402

CORE_TEXT = "## 關於你（固定資料與界線）\n- 使用者養了一隻叫豆豆的柴犬\n\n## 約定與偏好\n- 使用者週末早上不想被吵醒"
FAIL = {"ok": False, "error": "x", "usage": {}}


def make_archive(conn, text=CORE_TEXT):
    """假的封存庫：只有 line_layered.active 讀的那張表（mode=layered、l2_active=1）。"""
    conn.execute("CREATE TABLE IF NOT EXISTS core_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, mode TEXT, "
                 "chars INTEGER, ids TEXT, text TEXT, digest TEXT, active INTEGER, source_digests TEXT, "
                 "line_sources TEXT, rolled_back INTEGER, l2_active INTEGER, l2_cfg TEXT, l2_hub TEXT, l2_tokens INTEGER)")
    conn.execute("INSERT INTO core_versions (ts, mode, chars, ids, text, digest, active, source_digests, line_sources, "
                 "rolled_back, l2_active, l2_cfg, l2_hub, l2_tokens) VALUES (1, 'layered', ?, '[]', ?, 'd', 0, '{}', "
                 "'[]', 0, 1, 'c', '[]', 100)", (len(text), text))
    conn.commit()
    return conn


def said(db, kind, text, at, sender=OWNER):
    line_inner.init(db)
    with db:
        db.execute("INSERT INTO inner_self (channel, sender, kind, text, status, at, last_at) "
                   "VALUES (?, ?, ?, ?, 'active', ?, ?)", (line_inner.CHANNEL, sender, kind, text, at, at))


def reached(db, text, at, channel="line", sender=OWNER):
    db.execute("CREATE TABLE IF NOT EXISTS reachout_log (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, "
               "sender TEXT NOT NULL, at REAL NOT NULL, text TEXT NOT NULL DEFAULT '')")
    db.execute("INSERT INTO reachout_log (channel, sender, at, text) VALUES (?, ?, ?, ?)", (channel, sender, at, text))
    db.commit()


def noted(db, at, note, topic="拉坯手法", title="拉坯力道從哪來"):
    line_ownlife.init(db)
    with db:
        db.execute("INSERT INTO ownlife_notes (day, url, title, source, excerpt, note, topic, side, liked, at) "
                   "VALUES (?, 'https://example.com/a', ?, 'web', '摘錄', ?, ?, 'her', 1, ?)",
                   (line_spend.day_key(datetime.datetime.fromtimestamp(at)), title, note, topic, at))


class Base(unittest.TestCase):
    settings = None

    def setUp(self):
        for patcher in (mock.patch.object(line_ownlife, "ENABLED", True),
                        mock.patch.object(line_deliver, "STANDBY_ON", lambda sender: False)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db = xl_sqlite.connect(":memory:")
        self.archive = make_archive(xl_sqlite.connect(":memory:"))
        self.clock = Clock()
        self.now = self.clock()
        self.brain = FixedBrain(CHAT, CHAT, CHAT, CHAT, CHAT)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], clock=self.clock, settings=self.settings)
        self.host.busy_delay = 0.01
        self.host.life_owner = OWNER
        self.host.archive = self.archive
        self.host.recall_think = recall_fake.remembers  # 她先想的那一次（假的）：有共同的詞就想起來
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")
        said(self.db, "promise", her_name.HER + "答應週末陪他看陶藝展", self.now - 86400)
        said(self.db, "like", her_name.HER + "喜歡吃鹹酥雞", self.now - 5 * 86400)
        said(self.db, "view", her_name.HER + "覺得下雨天適合看書", self.now - 9 * 86400)
        reached(self.db, "三天前傳的早安文", self.now - 3 * 86400)
        reached(self.db, "兩小時前傳的Polars文章", self.now - 2 * 3600)
        reached(self.db, "十天前傳的舊訊息", self.now - 10 * 86400)
        noted(self.db, self.now - 2 * 86400, "拉坯時重心穩定比手臂力量重要")

    def tearDown(self):
        self.host.stop()
        self.db.close()
        self.archive.close()

    def say(self, text, sender=OWNER, mid="1"):
        self.host.receive({"channel": "discord", "chat": "room-1", "sender": sender, "message_id": mid, "text": text})
        self.assertTrue(self.host.process_one())
        return self.brain.prompts[-1]


class FirstTurn(Base):
    def test_first_turn_brings_core_and_self(self):
        prompt = self.say("你還記得我家狗叫什麼嗎")
        self.assertTrue(prompt.startswith(xl_host.CORE_HEAD))  # 背景放最前面
        self.assertTrue(prompt.rstrip().endswith("你還記得我家狗叫什麼嗎"))
        self.assertIn(xl_host.CORE_HIM + "\n" + CORE_TEXT, prompt)  # 核心原文不改
        self.assertIn(xl_host.CORE_ME, prompt)
        self.assertIn("・答應過：我答應週末陪他看陶藝展", prompt)
        self.assertIn("・喜歡：我喜歡吃鹹酥雞", prompt)
        self.assertIn("・看法：我覺得下雨天適合看書", prompt)  # 全部 active，不只跟這句相關的
        self.assertIn("拉坯時重心穩定比手臂力量重要", prompt)  # 這 7 天的生活
        self.assertIn("這 7 天我主動傳給他 2 則", prompt)  # 十天前的不算
        self.assertIn("我傳給他：三天前傳的早安文", prompt)
        self.assertNotIn("十天前傳的舊訊息", prompt)
        self.assertEqual(prompt.count("兩小時前傳的Polars文章"), 1)  # 一天內的只在【剛說過】，不重複

    def test_lead_is_first_person(self):
        lead = xl_host._core_lead(self.host, {"text": "嗨"}, self.now)
        body = lead.replace(CORE_TEXT, "")
        for word in ("系統", her_name.HER, "她"):
            self.assertNotIn(word, body)
        self.assertIn("我", body)

    def test_second_turn_not_repeated(self):
        self.say("嗨")
        prompt = self.say("你在幹嘛", mid="2")
        self.assertNotIn(xl_host.CORE_HEAD, prompt)
        self.assertNotIn("豆豆", prompt)

    def test_rotation_brings_it_again(self):
        self.say("嗨")
        self.say("在嗎", mid="2")
        self.host.rotate()  # 和 /new 一樣：下一句換代（【延續】便條同一個時機）
        prompt = self.say("我回來了", mid="3")
        self.assertIn(xl_host.CORE_HEAD, prompt)
        self.assertIn("豆豆", prompt)
        self.assertNotIn(xl_host.CORE_HEAD, self.say("然後呢", mid="4"))

    def test_failed_turn_brings_it_next_turn(self):
        self.brain.results = [FAIL, CHAT, CHAT]
        self.assertIn(xl_host.CORE_HEAD, self.say("嗨"))
        self.assertIn(xl_host.CORE_HEAD, self.say("嗨嗨", mid="2"))  # 上一輪大腦失敗，這一代還沒真的帶到
        self.assertNotIn(xl_host.CORE_HEAD, self.say("再一句", mid="3"))

    def test_not_for_other_people(self):
        prompt = self.say("你記得我嗎", sender="U_someone_else", mid="9")
        self.assertNotIn(xl_host.CORE_HEAD, prompt)
        self.assertNotIn("豆豆", prompt)
        self.assertNotIn("鹹酥雞", prompt)
        self.assertIn(xl_host.CORE_HEAD, self.say("嗨"))  # 使用者的會話還是第一輪，照帶

    def test_switch_off(self):
        self.assertEqual(xl_host.set_option(self.db, self.host.sender, "ob_core_lead", "off"),
                         "新會話第一輪帶「我記得的他」和「關於我自己」：off。")
        self.assertNotIn(xl_host.CORE_HEAD, self.say("嗨"))

    def test_test_turns_untouched(self):
        item = {"request_id": "xlh-test-1", "channel": "discord", "chat": "room-1", "sender": OWNER,
                "author": "owner", "text": "測試"}
        self.host.think(item, test=True)
        self.assertNotIn(xl_host.CORE_HEAD, self.brain.prompts[-1])
        self.assertIn(xl_host.CORE_HEAD, self.say("嗨"))  # 測試輪不算帶過


class Broken(Base):
    def test_archive_broken_keeps_self(self):
        with mock.patch.object(line_layered, "active", side_effect=RuntimeError("x")):
            prompt = self.say("嗨")
        self.assertNotIn("豆豆", prompt)
        self.assertIn(xl_host.CORE_ME, prompt)
        self.assertTrue(prompt.rstrip().endswith("嗨"))

    def test_everything_broken_chat_goes_on(self):
        with mock.patch.object(line_layered, "active", side_effect=RuntimeError("x")), \
                mock.patch.object(line_inner, "facts", side_effect=RuntimeError("y")), \
                mock.patch.object(line_ownlife, "life_digest", side_effect=RuntimeError("z")), \
                mock.patch.object(xl_host, "_core_reach", side_effect=RuntimeError("w")):
            prompt = self.say("嗨")
        self.assertNotIn(xl_host.CORE_HEAD, prompt)
        self.assertTrue(prompt.rstrip().endswith("嗨"))

    def test_settings_broken_returns_empty(self):
        with mock.patch.object(self.host, "cfg", side_effect=RuntimeError("x")):
            self.assertEqual(xl_host._core_lead(self.host, {"text": "嗨"}), "")
        self.assertEqual(xl_host._core_lead(types.SimpleNamespace(db=None), {"text": "嗨"}), "")

    def test_no_data_no_lead(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        host = types.SimpleNamespace(db=db, life_owner=OWNER, sender=OWNER, archive=None, _settings_override={},
                                     cfg=lambda name: "on")
        self.assertEqual(xl_host._core_lead(host, {"text": "嗨"}), "")  # :memory: 主庫沒有旁邊的封存庫


class Trim(Base):
    settings = {"ob_core_chars": "4000"}

    def test_old_self_items_dropped_first(self):
        for i in range(60):
            said(self.db, "fact", f"{her_name.HER}第{i:02d}件關於自己的事" + "很長" * 50, self.now - (100 - i) * 3600)
        lead = xl_host._core_lead(self.host, {"text": "嗨"}, self.now)
        self.assertLessEqual(len(lead), 4000)
        self.assertIn(CORE_TEXT, lead)  # 核心不砍
        self.assertIn("我第59件", lead)  # 最新的留著
        self.assertNotIn("我第00件", lead)  # 最舊的先砍
        self.assertIn("答應過：我答應週末陪他看陶藝展", lead)

    def test_huge_core_is_clipped(self):
        self.archive.execute("UPDATE core_versions SET l2_active=0")
        make_archive(self.archive, "## 關於你（固定資料與界線）\n" + "- 使用者的事" * 2000 + "\n- 最後一行")
        lead = xl_host._core_lead(self.host, {"text": "嗨"}, self.now)
        self.assertLessEqual(len(lead), 4000)
        self.assertIn("…（中間省略）…", lead)
        self.assertIn("最後一行", lead)  # 保留頭尾
        self.assertNotIn("鹹酥雞", lead)  # 她自己的先砍完才截核心


class ArchivePath(unittest.TestCase):
    """正式環境：主 DB（runtime/phone/line.sqlite3）旁邊的 line_archive.sqlite3，唯讀打開。"""

    def test_sibling_archive_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            arch_path = os.path.join(tmp, xl_shared.ARCHIVE_NAME)
            arch = make_archive(sqlite3.connect(arch_path))
            arch.close()
            before = os.path.getmtime(arch_path)
            db = xl_sqlite.connect(os.path.join(tmp, "line.sqlite3"))
            host = xl_host.Host(FixedBrain(CHAT), db=db, owner_ids=[OWNER], clock=Clock())
            try:
                with mock.patch.dict(os.environ, {"LINE_ARCHIVE": ""}):
                    self.assertEqual(xl_host._archive_source(host), xl_host.Path(arch_path))
                    self.assertEqual(xl_host._core_memory(host), CORE_TEXT)
                    host.receive({"channel": "discord", "chat": "c", "sender": OWNER, "message_id": "1", "text": "嗨"})
                    self.assertTrue(host.process_one())
                    self.assertIn("豆豆", host.brain.prompts[-1])
            finally:
                host.stop()
                db.close()
            self.assertEqual(os.path.getmtime(arch_path), before)

    def test_env_override_and_missing_file(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        host = types.SimpleNamespace(db=db, archive=None)
        with mock.patch.dict(os.environ, {"LINE_ARCHIVE": os.path.join(tempfile.gettempdir(), "no-such-xl.sqlite3")}):
            self.assertEqual(xl_host._core_memory(host), "")  # 沒這個檔：不建、回空字串
            self.assertFalse(os.path.exists(os.path.join(tempfile.gettempdir(), "no-such-xl.sqlite3")))


class SettingsTable(unittest.TestCase):
    def test_switch_listed_default_on(self):
        label, choices, default = xl_host.SETTINGS["ob_core_lead"]
        self.assertEqual((choices, default), (("off", "on"), "on"))
        self.assertIn("預設開", xl_host.HINTS["ob_core_lead"])
        self.assertNotIn("ob_core_lead", xl_host.SWITCHES)  # 照一般選項畫（off／on），既有開關清單不動

    def test_rotation_first_turn(self):
        rot = xl_rotate.Rotation(None, clock=time.time, cfg=lambda name: None, prefix=lambda: "p")
        self.assertTrue(rot.first_turn("b"))
        rot.session("b")
        self.assertTrue(rot.first_turn("b"))
        rot.record("b", "嗨", {"ok": True, "text": "嗨"})
        self.assertFalse(rot.first_turn("b"))
        rot.request("b")
        rot.session("b")
        self.assertTrue(rot.first_turn("b"))  # 換代後這一代又是第一輪


def write_live(archive, memories):
    """召回讀封存庫裡的即時表 xl_memory_live（bridge 的 line_memory_live 同步進來的）。"""
    import line_memory_live  # noqa: PLC0415
    line_memory_live.init(archive)
    line_memory_live.sync(archive, memories, now=1)


class Recall(Base):
    """每輪照他這句撈相關記憶，她自己的和他的分開放。"""

    def setUp(self):
        super().setUp()
        self.memories = [
            {"id": "h1", "path": "line/preferences", "content": "使用者最喜歡的工坊是青瓷坊", "updated_at": 5},
            {"id": "s1", "path": "line/self", "content": "【我自己的事】2026-12-01 我在Threads看了〈青瓷坊釉色分析〉，我的筆記：中心釉色很穩",
             "updated_at": 6},
            {"id": "s2", "path": "line/self", "content": "【我自己的事】2026-11-20 我答應過他：一起去看青瓷坊的展覽", "updated_at": 3},
            {"id": "s3", "path": "line/self",
             "content": "【我自己的事】2026-11-20 我以前我答應過他：一起去看青瓷坊的展覽（後來改口了，現在不算）", "updated_at": 4},
            {"id": "x1", "path": "line/shared", "content": "使用者上週去海邊烤肉", "updated_at": 7},
        ]
        write_live(self.archive, self.memories)

    def test_her_own_and_his_kept_apart(self):
        prompt = self.say("青瓷坊今天會開窯嗎")
        self.assertIn(xl_host.RECALL_HEAD, prompt)
        me = prompt.index(xl_host.RECALL_ME)
        him = prompt.index(xl_host.RECALL_HIM)
        self.assertLess(me, prompt.index("中心釉色很穩"))
        self.assertLess(him, prompt.index("使用者最喜歡的工坊是青瓷坊"))
        self.assertLess(prompt.index("中心釉色很穩"), him)  # 她的在「我自己的事」底下，不混進他的
        self.assertNotIn("【我自己的事】", prompt.split(xl_host.RECALL_HEAD, 1)[1].split("\n\n", 1)[0])
        self.assertNotIn("海邊烤肉", prompt.split(xl_host.RECALL_HEAD, 1)[1])  # 不相關的不算這句想起的
        self.assertTrue(prompt.rstrip().endswith("青瓷坊今天會開窯嗎"))

    def test_changed_mind_only_latest(self):
        prompt = self.say("你答應過要陪我去看青瓷坊的展覽嗎")
        self.assertIn("後來改口了", prompt)
        self.assertNotIn("・2026-11-20 我答應過他：一起去看青瓷坊的展覽\n", prompt + "\n")

    def test_same_session_not_repeated(self):
        self.say("青瓷坊今天會開窯嗎", mid="1")
        prompt = self.say("青瓷坊釉色怎麼樣", mid="2")
        self.assertNotIn("使用者最喜歡的工坊是青瓷坊", prompt)

    def test_off_missing_and_broken(self):
        with mock.patch.object(self.host, "cfg", lambda key: "off" if key == "ob_recall" else xl_host.Host.cfg(self.host, key)):
            self.assertEqual(xl_host._recall_lead(self.host, "青瓷坊今天會開窯嗎"), ("", []))
        write_live(self.archive, [])  # 記憶庫裡都不在了（只標 gone_at）
        self.assertEqual(xl_host._recall_lead(self.host, "青瓷坊今天會開窯嗎"), ("", []))
        write_live(self.archive, self.memories)
        with mock.patch.object(xl_host, "_recall_pool", side_effect=RuntimeError("x")):
            self.assertEqual(xl_host._recall_lead(self.host, "青瓷坊今天會開窯嗎"), ("", []))

    def test_not_for_others(self):
        prompt = self.say("青瓷坊今天會開窯嗎", sender="U_someone_else")
        self.assertNotIn(xl_host.RECALL_HEAD, prompt)

    def test_wrong_marked_says_so(self):
        """標成錯的照樣想得起來，附一句「記錯了」，由她判斷。"""
        self.archive.execute("CREATE TABLE memory_validity (version INTEGER PRIMARY KEY, memory_id TEXT, content TEXT, reason TEXT, "
                             "superseded_by INTEGER, invalid_at INTEGER)")
        self.archive.execute("INSERT INTO memory_validity (memory_id, reason, invalid_at) VALUES ('h1', 'wrong:him', 1)")
        self.archive.commit()
        text, ids = xl_host._recall_lead(self.host, "青瓷坊今天會開窯嗎")
        self.assertIn("h1", ids)
        self.assertEqual(text.count("（後來查過，這條記錯了）"), 1)
        self.assertIn("s1", ids)

    def test_budget(self):
        write_live(self.archive, [{"id": f"m{i}", "path": "line/shared", "content": "青瓷坊" + "很長的內容" * 60,
                                   "updated_at": i} for i in range(10)])
        text, ids = xl_host._recall_lead(self.host, "青瓷坊今天會開窯嗎")
        self.assertLessEqual(len(text), xl_host.RECALL_CHARS)
        self.assertTrue(ids)

if __name__ == "__main__":
    unittest.main()
