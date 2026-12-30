"""第一次設定頁：空的 runtime 填完就能聊；沒填的格子不送給模型；她自己改過的不蓋；已經設定好的不會看到這一頁。
整套的那幾題在暫存裡做一份剛下載的樣子：先用命令列那支開設定頁、填好存檔，再開 bridge 用聊天頁說話。假模型、不連網、沒有 Discord。"""
import importlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from test_her_name import OVERLAY, STACK, child_env, public_tree

import first_setup
import her_name
import ob_brain
import ob_options
import xl_persona

PICKS = (OVERLAY if OVERLAY.is_dir() else STACK) / "personas"
TEMPLATE = (OVERLAY if OVERLAY.is_dir() else STACK) / "persona.md"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HAIKU, SONNET, FLASH = "claude-haiku-5-5", "claude-sonnet-5-6", "deepseek-flash"


def picked(number):
    return sorted(PICKS.glob("*.md"))[number].read_text(encoding="utf-8").partition("\n")[2].strip()


def tree(folder):
    """剛下載的樣子，runtime 是空的。"""
    root = public_tree(folder, "x")
    shutil.rmtree(root / "runtime")
    shutil.copytree(PICKS, root / "stack" / "personas")
    return root


def env_of(folder):
    return child_env(folder) | {"DISCORD_ENABLED": "0", "XL_SHOT_DB": str(Path(folder) / "bridge.sqlite3")}


CHAT = r"""
import asyncio, json, os, sys, types
from pathlib import Path
from unittest import mock
sys.path.insert(0, sys.argv[1])
class Fake(types.ModuleType):          # 引擎在另一個 venv；這裡只要 dsh_service 組提示詞的那一段
    __path__ = []
    def __getattr__(self, key):
        if key.startswith("__"): raise AttributeError(key)
        return type(key, (Exception,), {})
class Finder:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("deepseek_harness", "deepseek_harness_runtime"): return importlib.machinery.ModuleSpec(name, self)
    def create_module(self, spec): return Fake(spec.name)
    def exec_module(self, module): pass
import importlib.machinery
sys.meta_path.append(Finder())
import httpx
import app, dsh_service, first_setup, ob_brain, schedule_host, xl_after, xl_channel, xl_host, xl_persona, xl_quick
keys = json.loads(sys.argv[2])
xl_quick._KEYS.update({name: "x" if there else "" for name, there in keys.items()})
xl_channel.POLL_WAIT = 0.2
brain = xl_host.EchoBrain(fn=lambda turn: "嗨，我在。")
class Late:                            # bridge 開好資料庫之後才有的假 xl-host
    host = None
    def __getattr__(self, name):
        if self.host is None: raise xl_channel.HostDown("not yet")
        return getattr(self.host, name)
late, out = Late(), {}
def ask(c, path, body=None, origin="http://testserver"):
    return c.post(path, json=body or {}, headers={"x-panel-key": out["key"], "origin": origin})
async def go():
    with mock.patch.object(app, "setup_logging"), mock.patch.object(xl_channel, "HttpHost", lambda http=None: late):
        async with app.app.router.lifespan_context(app.app):
            db = app.app.state.db
            owner = schedule_host.owner(db)
            host = xl_host.Host(brain, db=db, owner_ids=[owner], after_answer=xl_after.Writer(db)) if "after_answer" in xl_host.Host.__init__.__code__.co_varnames else xl_host.Host(brain, db=db, owner_ids=[owner])
            late.host = xl_channel.LocalHost(host)
            out["key"] = first_setup.link(db, "", "talk").partition("#k=")[2]
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="http://testserver") as c:
                out["pages"] = {path: (await c.get(path)).status_code for path in ("/first", "/talk", "/panel")}
                out["state"] = (await ask(c, "/first/api/state")).json()
                out["panel"] = (await c.get("/panel/api/state", headers={"x-panel-key": out["key"]})).status_code
                out["sent"] = (await ask(c, "/talk/api/send", {"id": "11111111-aaaa", "text": "你好，\n第一次見面"})).json()
                for _ in range(600):
                    await asyncio.to_thread(host.process_one)
                    got = (await ask(c, "/talk/api/open")).json()
                    if any(row["role"] == "her" for row in got["items"]): break
                    await asyncio.sleep(0.05)
                out["talk"] = [[row["role"], row["text"]] for row in got["items"]]
            host.stop()
    out["prompt"] = "\n\n".join(str(call.get("prompt")) for call in brain.calls)
asyncio.run(go())
spec = dsh_service.ProfileSpec(name="main")
import dataclasses
out["system"] = {name: "\n".join(text for _o, text in dsh_service.PersonaPlugin().sections(dataclasses.replace(spec, persona=row), Path(".")))
                 for name, row in {"聊天": dsh_service.OB_TALK_PERSONA, "做事和醒來": ("persona", "user_card", "addendum")}.items()}
out["system"]["整份人設"] = xl_persona.system_prefix()
out["model"] = ob_brain.effective()[0]
out["stack"] = Path(xl_persona.PERSONA).read_text(encoding="utf-8")
print(json.dumps(out, ensure_ascii=False))
"""

# 誰、填什麼、有哪幾家的金鑰、預期用哪個模型
CASES = {
    "收藏家": ({"name": "小雨", "call": "阿明", "text": picked(0)}, ("anthropic",), HAIKU),
    "冒險派": ({"name": "A+米&\"B'", "call": "姊", "text": picked(1)}, ("deepseek",), FLASH),
    "實務派": ({"name": "阿晴", "call": "老闆", "text": picked(2), "model": SONNET}, ("anthropic", "deepseek"), SONNET),
    "創作者": ({"name": "小霧", "call": "", "text": picked(3)}, (), HAIKU),
    "自己寫": ({"name": "Momo", "call": "大寶", "text": "# 很愛睡\n喜歡{her}這種怪符號\n- 喜歡：貓、<b>粗體</b>"}, ("deepseek",), FLASH),
    "都沒填": ({"name": "", "call": "", "text": ""}, ("anthropic",), HAIKU),
}


def fill_and_chat(name):
    fields, keys, _model = CASES[name]
    with tempfile.TemporaryDirectory(prefix="first_", ignore_cleanup_errors=True) as folder:
        root, env, got = tree(folder), env_of(folder), {}
        bridge = root / "stack" / "bridge"
        with first_setup_free_port() as port:
            pass
        run = [sys.executable, "-X", "utf8", str(bridge / "first_setup.py")]
        ask = [*run, "first", "--no-browser", "--port", str(port), "--base", "http://127.0.0.1:9", "--keys", ",".join(keys)]
        got["before"] = subprocess.run([*run, "check"], env=env, creationflags=HIDDEN, timeout=60).returncode
        page = subprocess.Popen(ask, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=env, creationflags=HIDDEN)
        stop = threading.Timer(90, page.kill)
        stop.start()
        try:
            url = next(line.strip() for line in page.stdout if line.startswith("http"))
            base, _, key = url.partition("/first#k=")

            def post(path, body):
                request = urllib.request.Request(base + path, json.dumps(body).encode(), {
                    "X-Panel-Key": key, "Origin": base, "Content-Type": "application/json"})
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=20) as answer:
                    return json.loads(answer.read())
            got["first"] = post("/first/api/state", {})
            got["save"] = post("/first/api/save", fields)
            page.communicate(timeout=30)
        finally:
            stop.cancel()
            page.kill()
        got["code"] = page.returncode
        got["after"] = subprocess.run([*run, "check"], env=env, creationflags=HIDDEN, timeout=60).returncode
        got["runtime"] = sorted(str(path.relative_to(root)).replace("\\", "/") for path in (root / "runtime").rglob("*") if path.is_file())
        have = json.dumps({each: each in keys for each in ("anthropic", "deepseek")})
        done = subprocess.run([sys.executable, "-X", "utf8", "-c", CHAT, str(bridge), have], capture_output=True, text=True, encoding="utf-8",
                              timeout=240, env=env, creationflags=HIDDEN)
        if done.returncode:
            raise AssertionError(done.stderr[-4000:])
        return got | {"chat": json.loads(done.stdout.splitlines()[-1])}


def first_setup_free_port():
    import contextlib  # noqa: PLC0415
    import socket  # noqa: PLC0415

    @contextlib.contextmanager
    def free():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            yield sock.getsockname()[1]
    return free()


class FromNothingToChat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with ThreadPoolExecutor(2) as pool:
            cls.got = dict(zip(CASES, pool.map(fill_and_chat, CASES)))
        keep = os.environ.get("FIRST_SETUP_KEEP")  # 報告用：把送給假模型的字存下來看
        if keep:
            for name, got in cls.got.items():
                (Path(keep) / f"{name}.txt").write_text("\n\n".join(f"===== {k} =====\n{v}" for k, v in {
                    **got["chat"]["system"], "這一輪": got["chat"]["prompt"]}.items()), encoding="utf-8")

    def test_the_setup_page_runs_by_itself_and_saves(self):
        for name, got in self.got.items():
            with self.subTest(name):
                fields, keys, model = CASES[name]
                self.assertEqual((got["before"], got["code"], got["after"]), (1, 0, 0))
                self.assertEqual((got["first"]["done"], got["first"]["running"], got["first"]["text"], len(got["first"]["picks"])), (False, False, "", 4))
                self.assertEqual(got["first"]["keys"], {"anthropic": "anthropic" in keys, "deepseek": "deepseek" in keys})
                self.assertTrue(got["save"]["saved"])
                self.assertEqual((got["save"]["state"]["name"], got["save"]["state"]["call"], got["save"]["state"]["model"]), (fields["name"], fields["call"], model))
                self.assertEqual(sorted(path for path in got["runtime"] if "sqlite" not in path),
                                 ["runtime/dsh-onebrain/options.json", *(["runtime/persona.md"] if fields["text"] else [])])

    def test_then_she_talks_and_knows_what_was_filled(self):
        for name, got in self.got.items():
            with self.subTest(name):
                fields, _keys, model = CASES[name]
                chat = got["chat"]
                self.assertEqual((chat["pages"], chat["panel"]), ({"/first": 200, "/talk": 200, "/panel": 200}, 200))  # 沒有 Discord 也拿得到鑰匙
                self.assertEqual(chat["talk"], [["me", "你好，\n第一次見面"], ["her", "嗨，我在。"]])
                self.assertEqual((chat["model"], chat["state"]["restart"]), (model, False))
                self.assertIn("這輪從 電腦上的聊天網頁 來；在聽的是只有他。", chat["prompt"])
                for where, text in chat["system"].items():
                    self.assertIn(f"你叫{fields['name'] or '夥伴'}。", text, where)
                    self.assertEqual(f"你的夥伴要你叫他「{fields['call']}」。" in text, bool(fields["call"]), where)
                    self.assertEqual("## 你的個性" in text, bool(fields["text"]), where)
                    for line in fields["text"].replace("# ", "").replace("{her}", fields["name"]).splitlines():
                        self.assertIn(line, text, where)
                self.assertEqual(chat["stack"], TEMPLATE.read_text(encoding="utf-8"))  # stack 裡的檔沒動

    def test_no_blank_reaches_the_model(self):
        for name, got in self.got.items():
            for where, text in {**got["chat"]["system"], "這一輪": got["chat"]["prompt"]}.items():
                for hole in (her_name.BLANK, her_name.HOLE, "〔例", "〔使用者", "{her}", "{root}", "None"):
                    self.assertNotIn(hole, text, f"{name} {where}")


class Pieces(unittest.TestCase):
    """單獨的規則：讀寫都指到暫存。"""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="first_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        shutil.copytree(PICKS, self.root / "personas")
        shutil.copyfile(TEMPLATE, self.root / "persona.md")
        for patch in (mock.patch.object(xl_persona, "PICKS", self.root / "personas"), mock.patch.object(xl_persona, "PERSONA", self.root / "persona.md"),
                      mock.patch.object(xl_persona, "MINE", self.root / "runtime" / "persona.md"), mock.patch.object(her_name, "HOME", ""),
                      mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(self.root / "options.json")}),
                      mock.patch.dict(first_setup.STATE, {"keys": None, "running": True, "began": None, "saved": False})):
            patch.start()
            self.addCleanup(patch.stop)
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)

    def save(self, **body):
        return first_setup.save(self.db, {"name": "小雨", "call": "阿明", "text": "很愛睡。", **body})

    def test_what_she_changed_herself_is_not_overwritten(self):
        self.assertTrue(self.save()["saved"])
        self.assertTrue(xl_persona.seed(self.db))
        self.assertTrue(self.save(text="其實很早起。")["saved"])                     # 她沒動過：照這一頁的換
        self.assertIn("其實很早起。", xl_persona.working_text(self.db))
        row = self.db.execute("SELECT key, body FROM persona_self WHERE title='你的個性'").fetchone()
        with self.db:                                                            # 她自己改了
            self.db.execute("UPDATE persona_self SET body=?, author='buddy' WHERE key=?", (row[1] + "- 最近迷上觀星。\n", row[0]))
            xl_persona._snapshot(self.db, "edit", "buddy", "你的個性：她改的")  # noqa: SLF001
        hers = "其實很早起。\n- 最近迷上觀星。"
        self.assertEqual((first_setup.state(self.db)["text"], first_setup.state(self.db)["hers"]), (hers, True))
        self.assertTrue(self.save(name="小晴", text=hers)["saved"])                  # 只改名字：她寫的不動
        self.assertIn("最近迷上觀星", xl_persona.working_text(self.db))
        for wrong in ({}, {"replace": "abc"}):                                   # 想換掉：先說會換掉什麼，什麼都還沒存
            asked = self.save(name="別的", text="變成很安靜。", **wrong)
            self.assertEqual(asked["hers"], hers)
            self.assertNotIn("saved", asked)
            self.assertEqual(first_setup.state(self.db)["name"], "小晴")
            self.assertIn("最近迷上觀星", xl_persona.working_text(self.db))
        self.assertTrue(self.save(text="變成很安靜。", replace=asked["sha"])["saved"])
        self.assertNotIn("最近迷上觀星", xl_persona.working_text(self.db))
        self.assertIn("變成很安靜。", xl_persona.working_text(self.db))
        self.assertTrue(any("最近迷上觀星" in v["sections"] for v in xl_persona.versions(self.db)))   # 她寫的還在，可以退回
        self.assertFalse(first_setup.state(self.db)["hers"])

    def test_other_parts_someone_wrote_stay(self):
        path = xl_persona.MINE
        path.parent.mkdir()
        path.write_text("# 夥伴的人設\n\n## 你是誰\n\n你叫〔夥伴的名字〕。\n\n## 你的個性\n\n- 舊的\n\n## 家裡的事\n\n有一隻貓。\n", encoding="utf-8")
        self.assertTrue(self.save(text="新的")["saved"])
        self.assertEqual(path.read_text(encoding="utf-8"), "# 夥伴的人設\n\n## 你是誰\n\n你叫〔夥伴的名字〕。\n\n## 你的個性\n\n新的\n\n## 家裡的事\n\n有一隻貓。\n")
        path.write_text("你叫〔夥伴的名字〕。\n", encoding="utf-8")                     # 沒有這一節：補在後面
        self.assertTrue(self.save(text="新的二")["saved"])
        self.assertEqual(xl_persona.live_text(self.root / "none.sqlite3"), f"你叫{her_name.HER}。\n\n## 你的個性\n\n新的二\n")

    def test_bad_values_save_nothing(self):
        for bad in ({"name": "米"}, {"name": "<b>"}, {"call": "{x}"}, {"call": "太" * 13}, {"text": "長" * 1501}, {"model": "gpt"}):
            got = self.save(**bad)
            self.assertIn("還沒有存", got["say"], bad)
            self.assertFalse(xl_persona.MINE.exists() or (self.root / "options.json").exists(), bad)
        self.assertTrue(self.save(name="夥伴", call="姊", text="長" * 1500)["saved"])
        self.assertIn("不能空白", self.save(name="")["say"])                       # 取過名字就不能清掉
        self.assertEqual((self.save(name="夥伴", call="", text="")["saved"], her_name.call(), first_setup.personality(self.db)), (True, "", ""))

    def test_brain_follows_the_only_key(self):
        def brain(keys):
            first_setup.match_brain(keys)
            return ob_brain.effective()[0]
        self.assertEqual(brain(None), HAIKU)
        self.assertEqual(brain({"anthropic": False, "deepseek": False}), HAIKU)
        self.assertEqual(brain({"anthropic": True, "deepseek": True}), HAIKU)
        self.assertEqual(brain({"anthropic": False, "deepseek": True}), FLASH)
        self.assertEqual(brain({"anthropic": True, "deepseek": True}), FLASH)      # 後來多一把：不自己換
        self.assertEqual(brain({"anthropic": True, "deepseek": False}), HAIKU)
        ob_brain.choose(SONNET)
        self.assertEqual(brain({"anthropic": True, "deepseek": False}), SONNET)     # 同一家的不動

    def test_restart_only_when_it_matters(self):
        self.save()
        first_setup.STATE["began"] = first_setup._filled(self.db)  # noqa: SLF001
        self.assertFalse(first_setup.state(self.db)["restart"])
        self.assertTrue(self.save(call="老闆")["state"]["restart"])
        self.assertFalse(self.save()["state"]["restart"])                           # 改回來就不用

    def test_blanks(self):
        self.assertEqual(her_name.without_blanks("甲〔動作：揮手〕\r\n乙\r\n"), "甲〔動作：揮手〕\r\n乙\r\n")  # 沒有格子：一個字都不動
        self.assertEqual(her_name.without_blanks("# 頭\n\n## 甲\n\n- 〔填：a〕\n\n## 乙\n\n有字\n- 〔填：b〕\n"), "# 頭\n\n## 乙\n\n有字\n")

    def test_templates_describe_a_person_only(self):
        rows = first_setup.picks()
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertTrue(5 <= len(row["text"].splitlines()) <= 8, row["id"])
            self.assertNotRegex(row["text"], "回話|回覆|回答|說話|語氣|口吻|句|訊息|應該|不要|情人|戀|老公|老婆|男友|女友|親密", row["id"])
            self.assertNotRegex(row["text"], "[〔{#]", row["id"])

    def test_this_page_is_only_in_the_public_version(self):
        if (STACK / "personas").is_dir():
            self.skipTest("這一份的人設還是範本")
        fresh = importlib.util.spec_from_file_location("first_setup_fresh", first_setup.__file__)
        module = importlib.util.module_from_spec(fresh)
        for patch in (mock.patch.object(xl_persona, "PICKS", STACK / "personas"),):
            with patch:
                fresh.loader.exec_module(module)
                self.assertFalse(module.ON)
                self.assertEqual(xl_persona.persona_file(), xl_persona.PERSONA)
        self.assertEqual((module.main(["first"]), module.STATE["running"]), (2, False))
        module.prepare(self.db, {"anthropic": False, "deepseek": True})
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_master").fetchone())  # 沒有建主人、沒有換模型
        self.assertEqual(ob_brain.effective()[0], HAIKU)
        import app  # noqa: PLC0415
        self.assertFalse([route.path for route in app.app.routes if re.match("/(first|talk)", route.path)])


if __name__ == "__main__":
    unittest.main()
