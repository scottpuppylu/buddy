"""交辦工作的四種狀態（done／partial／pending／failed）、Discord 看到才算做完、大腦工作資料夾設定。

一律用固定的假大腦結果，不打 API、不啟動真的 DSH、不讀金鑰；sqlite 用 :memory:，
設定檔（options.json）和工作資料夾都放系統暫存區，測完刪掉。
"""
from __future__ import annotations

import ast
import asyncio
import os
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from test_dsh_onebrain import Base, FakeHarness  # noqa: E402  # 會把 bridge 加進 sys.path
from test_oneentry import TASK, OneEntry  # noqa: E402
from test_g3_b1_xl_channel import CHAT as CHAT_ROOM  # noqa: E402

import discord_outbox  # noqa: E402
import discord_routes  # noqa: E402
import dsh_service  # noqa: E402
import line_control_page as C  # noqa: E402
import line_outbox  # noqa: E402
import ob_options  # noqa: E402
import settings_doc_rows as R  # noqa: E402
import xl_channel  # noqa: E402
import xl_host  # noqa: E402
import xl_life  # noqa: E402
import xl_work  # noqa: E402
from tests.said import no_how  # noqa: E402
import xl_sqlite  # noqa: E402

OWNER = "U_owner_fake"
SAID_DONE = ("做好了", "做完了", "完成了")  # 不是 done 的時候她不能這樣說


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class FixedBrain:
    """照順序回固定結果（每一輪一個 dict）；記下送進來的 prompt。"""

    def __init__(self, *results):
        self.results, self.prompts = list(results), []

    def run(self, turn_):
        if xl_host.is_note_turn(turn_):  # 換代前寫便條那一輪不吃掉排好的結果
            return {"ok": True, "text": "給接手的我：他要我整理報告", "usage": {}}
        self.prompts.append(turn_["prompt"])
        return dict(self.results.pop(0) if self.results else {"ok": True, "text": "嗯嗯", "usage": {}})


DONE = {"ok": True, "text": "好了，我把報告存到桌面了。", "tools_called": ["bash", "write_file"], "usage": {}}
PARTIAL = {"ok": False, "error": "到每輪時間上限停下", "aborted": True, "error_class": "limit",
           "tools_called": ["bash", "read_file"]}
PENDING = {"ok": False, "error": "TimeoutError", "error_class": "no_answer", "tools_called": []}
FAILED = {"ok": False, "error": "quota", "error_class": "quota", "tools_called": ["web_search"]}
ACTED = {**FAILED, "tools_called": ["write_file"]}  # 動過手才出錯＝做到一半
WAITING = {"ok": True, "text": "這個要刪檔案，需要你確認後我才做。\n〔待確認動作〕刪除｜D:\\a.tmp", "tools_called": ["bash"], "usage": {}}
CHAT = {"ok": True, "text": "哈哈對啊", "tools_called": ["memory_search"], "usage": {}}


# ---------- 判斷（純函式） ----------
class ClassifyTests(unittest.TestCase):
    def test_four_statuses(self):
        self.assertEqual(xl_work.classify(DONE), ("done", ""))
        self.assertEqual(xl_work.classify(PARTIAL), ("partial", "limit"))
        self.assertEqual(xl_work.classify(PENDING), ("pending", "running"))
        self.assertEqual(xl_work.classify(FAILED), ("failed", "quota"))
        self.assertEqual(xl_work.classify(ACTED), ("partial", "quota"))
        self.assertEqual(xl_work.classify(WAITING), ("pending", "waiting"))

    def test_chat_and_memory_only_is_not_a_task(self):
        self.assertIsNone(xl_work.classify(CHAT))
        for name in ("mcp__mylog__voice_reply", "map_button"):  # 用語音說、附地圖只是說話
            self.assertIsNone(xl_work.classify({"ok": True, "text": "好", "tools_called": [name]}), name)
        said_and_done = {"ok": True, "text": "好", "tools_called": ["mcp__mylog__voice_reply", "write_file"]}
        self.assertEqual(xl_work.classify(said_and_done), ("done", ""))
        self.assertIsNone(xl_work.classify({"ok": False, "error": "x", "error_class": "quota"}))

    def test_only_an_open_list_means_waiting(self):
        self.assertEqual(xl_work.classify({**DONE, "text": "好了。需要你確認的那幾張我放最前面"}), ("done", ""))

    def test_fail_text_matches_status(self):
        for result, must in ((PARTIAL, "只做到一半"), (PENDING, "還在跑"), (FAILED, "沒做成")):
            row = xl_work.start(None, {"request_id": "r", "channel": "discord", "sender": OWNER}, result)
            text = xl_work.fail_text(row)
            self.assertIn(must, text)
            for word in SAID_DONE:
                self.assertNotIn(word, text, (row["status"], text))
        partial = xl_work.start(None, {"request_id": "r", "channel": "discord"}, PARTIAL)
        self.assertIn("跑指令", xl_work.fail_text(partial))  # 說做到哪
        self.assertIn("到每輪時間上限停下", xl_work.fail_text(partial))  # 說為什麼停
        self.assertIn("額度用完", xl_work.fail_text(xl_work.start(None, {"request_id": "r"}, FAILED)))


# ---------- Host 流程 ----------
class HostFlow(unittest.TestCase):
    def setUp(self):
        self.db = xl_sqlite.connect(":memory:")
        self.clock = Clock()

    def tearDown(self):
        self.host.stop()
        self.db.close()

    def make(self, *results):
        self.brain = FixedBrain(*results)
        self.host = xl_host.Host(self.brain, db=self.db, owner_ids=[OWNER], clock=self.clock)
        self.host.busy_delay = 0.01
        xl_life.set_option(self.db, self.host.sender, "life_on", "off")

    def say(self, message_id, text="幫我整理報告"):
        rid = self.host.receive({"channel": "discord", "chat": "room-1", "sender": OWNER,
                                 "message_id": message_id, "text": text})["request_id"]
        self.assertTrue(self.host.process_one())
        return rid

    def row(self, rid):
        return xl_work.get(self.db, rid)

    def bubbles(self):
        return self.host.take("discord")

    def send_all(self, ids=("111",), ok=True, result=None):
        texts = []
        while True:
            items = self.bubbles()
            if not items:
                return texts
            for item in items:
                texts.append(item["text"])
                if ok:
                    self.host.ack(item["key"], True, None, ids=list(ids) if ids else None)
                else:
                    self.host.ack(item["key"], False, result)
                    return texts

    def test_done_only_after_discord_gives_an_id(self):
        self.make(DONE)
        rid = self.say("1")
        self.assertEqual(self.row(rid)["status"], "pending")  # 大腦做完了，但還沒送到
        self.send_all(ids=("9001",))
        row = self.row(rid)
        self.assertEqual((row["status"], row["delivery"]), ("done", "sent"))
        self.assertEqual(row["message_ids"], ["9001"])
        self.assertEqual(row["told"], 1)  # 第一次就送到：不用再跟她說

    def test_ack_answer_carries_the_work_status(self):
        self.make(DONE)
        self.say("1")
        item = self.bubbles()[0]
        self.assertEqual(self.host.ack(item["key"], True, None, ids=["9001"])["work"], "done")
        self.host.brain = FixedBrain(FAILED)
        self.say("2")
        item = self.bubbles()[0]
        self.assertEqual(self.host.ack(item["key"], True, None, ids=["9002"])["work"], "failed")

    def test_sent_without_id_is_not_done(self):
        self.make(DONE)
        rid = self.say("1")
        self.send_all(ids=())
        self.assertEqual(self.row(rid)["status"], "pending")

    def test_discord_send_failure_is_not_done(self):
        self.make(DONE)
        rid = self.say("1")
        item = self.bubbles()[0]
        out = self.host.ack(item["key"], False, "not_sent")
        self.assertEqual(out["request_id"], rid)  # 薄轉接層拿這個當重試的 kind
        row = self.row(rid)
        self.assertEqual((row["status"], row["delivery"]), ("pending", "retrying"))
        self.assertEqual(row["told"], 0)

    def test_blocked_and_timeout_are_not_done(self):
        self.make(DONE, DONE)
        rid = self.say("1")
        self.host.ack(self.bubbles()[0]["key"], False, "refused")
        self.assertEqual((self.row(rid)["status"], self.row(rid)["delivery"]), ("pending", "lost"))
        rid2 = self.say("2")
        self.bubbles()
        self.clock.now += 61
        self.host.sweep()
        self.assertEqual((self.row(rid2)["status"], self.row(rid2)["delivery"]), ("pending", "unknown"))

    def test_partial_pending_failed_reply_and_ledger_agree(self):
        for result, status, must in ((PARTIAL, "partial", "只做到一半"), (PENDING, "pending", "還在跑"),
                                     (FAILED, "failed", "沒做成")):
            with self.subTest(status=status):
                if getattr(self, "host", None) is not None:
                    self.host.stop()
                    self.db.close()
                    self.db = xl_sqlite.connect(":memory:")
                self.make(result)
                rid = self.say("1")
                self.assertEqual(self.row(rid)["status"], status)
                texts = self.send_all(ids=("5",))
                self.assertEqual(len(texts), 1)
                self.assertIn(must, texts[0])
                for word in SAID_DONE:
                    self.assertNotIn(word, texts[0])
                self.assertEqual(self.row(rid)["status"], status)  # 送到了也不會變成 done

    def test_chat_is_not_recorded(self):
        self.make(CHAT)
        rid = self.say("1", "今天好累")
        self.assertIsNone(self.row(rid))

    def test_waiting_for_confirmation_stays_pending_even_when_seen(self):
        self.make(WAITING)
        rid = self.say("1")
        self.send_all(ids=("7",))
        self.assertEqual(self.row(rid)["status"], "pending")

    def test_retry_result_updates_status_and_she_hears_it_once(self):
        self.make(DONE, CHAT, CHAT)
        rid = self.say("1")
        self.host.ack(self.bubbles()[0]["key"], False, "not_sent")
        kind = xl_work.kind_for(rid)
        xl_work.on_retry(self.db, kind, held=True, now=self.clock())
        self.assertEqual((self.row(rid)["status"], self.row(rid)["delivery"]), ("pending", "held"))
        xl_work.on_retry(self.db, kind, sent=True, now=self.clock())
        self.assertEqual((self.row(rid)["status"], self.row(rid)["delivery"]), ("done", "sent"))
        self.say("2", "好了沒")
        self.assertIn("重送成功", self.brain.prompts[-1])  # 下一輪她知道已經送到了
        self.send_all()
        self.say("3", "嗯")
        self.assertNotIn("幫他做的那件事", self.brain.prompts[-1])  # 只說一次

    def test_lead_tells_partial_not_done(self):
        self.make(PARTIAL, CHAT, CHAT)
        self.say("1")
        self.send_all()
        # 失敗那句是系統代說的，她的會話裡沒有：下一輪帶一次，她才不會說成做好了
        self.say("2", "那個做好了嗎")
        self.assertIn("只做到一半", self.brain.prompts[-1])
        self.assertIn("還沒做完", self.brain.prompts[-1])  # 只帶事實，不帶「不要說…」
        # 電腦控制用第一人稱寫：放在【剛說過】那一段，不放在【現場】那一段，也不說「交辦／電腦那邊」
        self.assertTrue(no_how(self.brain.prompts[-1]).startswith("【剛說過】"))
        # 寫實際時間（今天 HH:MM），不寫「剛剛」
        self.assertRegex(self.brain.prompts[-1], r"你(今天 |\d\d/\d\d )\d\d:\d\d 幫他做的那件事")
        self.assertNotIn("你剛剛幫他做的那件事", self.brain.prompts[-1])
        self.assertNotIn("那件事", self.brain.prompts[-1].split("【現場】")[1].split("【延續】")[0])
        for word in ("交辦", "電腦那邊", "系統"):
            self.assertNotIn(word, self.brain.prompts[-1])
        self.send_all()
        self.assertEqual(xl_work.lead(self.db, OWNER, now=self.clock()), ("", []))  # 只說一次


class DiscordRetryTests(unittest.TestCase):
    """discord_outbox 重試：kind xlwork:<rid> 送到 → done；用完存暫存區 → 還是 pending（held）。"""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.held = []
        self.sent = []
        self.ok = True
        db = self.db

        async def send(sender, role, text, kind, buttons=()):
            self.sent.append(kind)
            return self.ok

        self.sched = types.SimpleNamespace(db=db, hold=lambda d, ch, s, t: self.held.append(t), _discord=send)
        self.rid = "xlh-discord-1"
        xl_work.start(db, {"request_id": self.rid, "channel": "discord", "sender": OWNER}, DONE)
        xl_work.on_ack(db, line_outbox.key_of(self.rid, 0), "not_sent")

    def tearDown(self):
        self.db.close()

    def test_resent_marks_done(self):
        discord_outbox.queue(self.sched, OWNER, "chat", "結果", xl_work.kind_for(self.rid), now=0)
        sent, held = asyncio.run(discord_outbox.flush(self.sched, now=10**10))
        self.assertEqual((sent, held), (1, 0))
        self.assertEqual(self.sent, [xl_work.kind_for(self.rid)])
        self.assertEqual(xl_work.get(self.db, self.rid)["status"], "done")

    def test_retries_used_up_stays_pending(self):
        self.ok = False
        discord_outbox.queue(self.sched, OWNER, "chat", "結果", xl_work.kind_for(self.rid), now=0)
        for step in range(20):
            asyncio.run(discord_outbox.flush(self.sched, now=10**10 + step * 10**6))
            if self.held:
                break
        self.assertEqual(self.held, ["結果"])
        row = xl_work.get(self.db, self.rid)
        self.assertEqual((row["status"], row["delivery"]), ("pending", "held"))

    def test_other_kinds_untouched(self):
        self.assertIsNone(xl_work.on_retry(self.db, "reachout", sent=True))
        self.assertEqual(xl_work.get(self.db, self.rid)["status"], "pending")


class ChannelPassesIds(unittest.TestCase):
    def test_http_ack_carries_ids(self):
        seen = {}

        async def call(method, path, body=None, **kw):
            seen.update(body=body)
            return {"results": [{"ok": True}]}

        host = xl_channel.HttpHost(url="http://127.0.0.1:9")
        host._call = call  # noqa: SLF001
        asyncio.run(host.ack("ob:r:0", True, None, ids=["42"]))
        self.assertEqual(seen["body"]["ids"], ["42"])
        asyncio.run(host.ack("ob:r:0", False, "not_sent"))
        self.assertNotIn("ids", seen["body"])

    def test_retry_queues_with_work_kind(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        xl_work.start(db, {"request_id": "r1", "channel": "discord", "sender": OWNER}, DONE)
        channel = types.SimpleNamespace(db=db, hold=lambda *a: None)
        with mock.patch.object(xl_channel.discord_outbox, "queue") as queue:
            xl_channel.XlChannel._retry(channel, OWNER, ["結果"], "r1")
        self.assertEqual(queue.call_args.args[-1], "xlwork:r1")
        channel.hold = None
        xl_channel.XlChannel._retry(channel, OWNER, ["結果"], "r1")
        self.assertEqual(xl_work.get(db, "r1")["delivery"], "lost")


# ---------- 工作資料夾 ----------
class WorkdirCheck(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="audit1-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.options = self.tmp / "options.json"
        patcher = mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(self.options)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def bad(self, raw):
        path, problem = ob_options.workdir_check(raw)
        self.assertIsNone(path, raw)
        self.assertTrue(problem, raw)
        return problem

    def test_rejects_private_keys_system_and_odd_paths(self):
        self.assertIn("金鑰", self.bad(str(ob_options.ROOT / "runtime")))  # 上層包含金鑰也不行
        self.assertIn("金鑰", self.bad(str(ob_options.ROOT / "runtime" / "phone" / "x")))
        self.assertIn("金鑰", self.bad(str(ob_options.ROOT / "runtime" / "phone")))
        self.assertIn("大腦", self.bad(str(ob_options.ob_root() / "main")))
        windows = os.environ.get("SystemRoot") or r"C:\Windows"
        self.assertIn("系統", self.bad(windows))
        self.assertIn("系統", self.bad(os.path.join(windows, "System32")))
        self.assertIn("整個磁碟", self.bad(Path(self.tmp.anchor)))
        self.assertIn("網路", self.bad(r"\\server\share\x"))
        self.assertIn("完整路徑", self.bad("relative\\folder"))
        self.assertIn("找不到", self.bad(str(self.tmp / "missing")))
        self.assertIn("沒有填", self.bad("  "))
        users = Path((os.environ.get("SystemDrive") or "C:") + "\\Users")
        if users.is_dir():
            # 專案自己就放在使用者資料夾底下時，先說的是「上層包含金鑰」那一句，一樣不收
            self.assertIn("金鑰" if users in ob_options.ROOT.parents else "使用者", self.bad(str(users)))

    def test_accepts_a_plain_local_folder(self):
        (self.tmp / "work").mkdir()
        path, problem = ob_options.workdir_check(str(self.tmp / "work"))
        self.assertEqual((path, problem), ((self.tmp / "work").resolve(), ""))

    def test_set_option_saves_only_good_values(self):
        self.assertIn("沒有改", ob_options.set_option(None, None, "ob_workdir", str(ob_options.ROOT / "runtime" / "secrets")))
        self.assertFalse(self.options.exists())
        (self.tmp / "work").mkdir()
        self.assertIn("下一輪生效", ob_options.set_option(None, None, "ob_workdir", str(self.tmp / "work")))
        self.assertEqual(ob_options.workdir_value(), str((self.tmp / "work").resolve()))
        self.assertIn("下一輪生效", ob_options.set_option(None, None, "ob_workdir", "workspace"))
        self.assertEqual(ob_options.workdir_resolve(), (None, ""))
        state = ob_options.panel_state(None, None)
        self.assertNotIn("ob_workdir", state["labels"])  # 開關列表只放開關
        self.assertEqual(state["workdir"]["value"], "workspace")
        self.assertTrue(state["workdir"]["effective"].endswith("workspace"))

    def test_only_standard_library(self):
        """dsh_service（另一個 venv）也 import 這支：只能用標準庫。"""
        tree = ast.parse(Path(ob_options.__file__).read_text(encoding="utf-8"))
        names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        self.assertLessEqual(names, {"__future__", "json", "ntpath", "os", "pathlib", "ctypes"})


class WorkdirInService(Base):
    """dsh_service 每輪 ensure() 讀同一個 options.json：patch 的 workspaceRoot 和 harness 的 cwd 跟著設定走。"""

    def setUp(self):
        super().setUp()
        self.options = self.tmp / "options.json"
        for patcher in (mock.patch.object(dsh_service, "OB_OPTIONS_FILE", self.options),
                        mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(self.options)})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.work = self.tmp / "mywork"
        self.work.mkdir()

    def cwd_of(self, ob, name="main"):
        runtime = ob.runtime(ob.specs[name])
        runtime.ensure()
        return Path(runtime._harness.kwargs["cwd"]), runtime.patch.read_text(encoding="utf-8")  # noqa: SLF001

    def test_default_is_her_workspace(self):
        ob = self.profiles()
        cwd, patch = self.cwd_of(ob)
        self.assertEqual(cwd, dsh_service.XL_WORKSPACE)
        self.assertEqual(cwd, dsh_service.ob_cwd(ob.specs["idle"], ob.group_dir("main")))
        self.assertNotEqual(cwd, ob.group_dir("main") / "profiles" / "main" / "workspace")
        self.assertIn(str(cwd).replace("\\", "\\\\"), patch)

    def test_setting_moves_main_and_restarts_once(self):
        ob = self.profiles()
        self.cwd_of(ob)
        ob_options.set_option(None, None, "ob_workdir", str(self.work))
        cwd, patch = self.cwd_of(ob)
        self.assertEqual(cwd, self.work.resolve())
        self.assertIn(str(self.work.resolve()).replace("\\", "\\\\"), patch)
        self.assertEqual(len([h for h in FakeHarness.instances if h.started]), 2)

    def test_bad_value_in_file_falls_back(self):
        self.options.write_text('{"ob_workdir": "%s"}' % str(self.root / "main").replace("\\", "\\\\"),
                                encoding="utf-8")
        ob = self.profiles()
        cwd, _patch = self.cwd_of(ob)
        self.assertEqual(cwd, dsh_service.XL_WORKSPACE)  # 值不對：退回她自己的工作資料夾（現在是 XL_WORKSPACE）


class PagesAndDoc(unittest.TestCase):
    def test_the_page_draw_the_folder_setting(self):
        page = C.PAGE
        self.assertIn("drawObWorkdir(O.workdir)", page)
        self.assertIn('"ob_workdir"', page)

    def test_doc_row(self):
        category, name, default, rng, text = R.ROWS["ob_workdir"]
        self.assertEqual((name, default), (ob_options.PATHS["ob_workdir"][0], "workspace"))
        self.assertIn("下一輪生效", text)


class TaskNotice(OneEntry):
    """照這件實際的狀態說，沒做成不說「做完了」。"""

    def run_task(self, result, event_id):
        self.host.brain = FixedBrain(result)
        self.say(self.modal("task", TASK), event_id)
        return self.notices

    def test_done_keeps_the_original_notice(self):
        self.assertEqual(self.run_task(DONE, "a1"), [(CHAT_ROOM, discord_routes.DSH_DONE)])

    def test_partial_failed_pending_say_what_really_happened(self):
        for i, (result, status) in enumerate(((PARTIAL, "partial"), (FAILED, "failed"), (PENDING, "pending"),
                                              (WAITING, "waiting"))):
            with self.subTest(status=status, i=i):
                self.notices.clear()
                ((_, text),) = self.run_task(result, f"b{i}")
                self.assertEqual(text, xl_work.NOTICES[status])
                self.assertNotIn("做完了", text)
        self.assertEqual(self.xl.stats["task_notice"], 4)

    def test_plain_chat_still_gets_no_notice(self):
        self.host.brain = FixedBrain(CHAT)
        self.say("今天好累", "d1")
        self.assertEqual(self.notices, [])


if __name__ == "__main__":
    unittest.main()
