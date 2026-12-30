"""她的名字是設定：下載的人取別的名字，提示詞、畫面、選單、比對都用那個名字；沒改名時一個字都不變。
換名字的部分在暫存裡做一份剛下載的樣子（人設是範本），開一個乾淨的子行程跑。假模型、不連網。"""
import asyncio
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock


import her_name
import xl_persona

BRIDGE = Path(__file__).resolve().parents[1]
STACK = BRIDGE.parent
FORMER = ("小星", "阿星")  # 現在的名字和舊名：換了名字就不該再出現
OVERLAY = STACK / "tools" / "public" / "overlay" / "stack"
PLAIN, ODD = "小雨", "A+米&\"B'"  # 普通的；會弄壞正則、網頁、連結的


def public_tree(folder, name):
    """剛下載的樣子：人設用範本（格子不先填，看程式會不會填）。"""
    root = Path(folder) / "tree"
    bridge = root / "stack" / "bridge"
    bridge.mkdir(parents=True)
    out = set()
    for path in BRIDGE.iterdir():
        if path.is_file() and path.stem not in out:
            shutil.copyfile(path, bridge / path.name)
    for path in (*STACK.glob("persona*.md"), *(OVERLAY.glob("persona*.md") if OVERLAY.is_dir() else ())):
        (root / "stack" / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    tools = STACK / "core-rs" / "crates" / "ghread" / "tools.json"
    if tools.is_file():
        (root / "stack" / "core-rs" / "crates" / "ghread").mkdir(parents=True)
        shutil.copyfile(tools, root / "stack" / "core-rs" / "crates" / "ghread" / "tools.json")
    options = root / "runtime" / "dsh-onebrain" / "options.json"
    options.parent.mkdir(parents=True)
    options.write_text(json.dumps({"her_name": name}, ensure_ascii=False), encoding="utf-8")
    return root


def child_env(folder):
    drop = ("DSH_LINE_OB_OPTIONS", "DSH_LINE_OB_ROOT", "XL_SHOT_DB")
    env = {key: value for key, value in os.environ.items() if key not in drop}
    here = Path(folder)
    return env | {
        "GUARD_EVENTS_LOG": "off", "PYTHONDONTWRITEBYTECODE": "1", "DB_PATH": str(here / "bridge.sqlite3"), "LINE_MEDIA_DIR": str(here / "media"),
        "LINE_MEMORY_BACKUPS": str(here / "backups"), "LINE_BACKUP_MIRROR": str(here / "mirror"),
        "LINE_SEMANTIC": "0", "LINE_VOICE": "0", "LINE_PET": "0", "LINE_GPU_GUARD": "0",
        "LINE_EVALS": "0", "LINE_OWNLIFE": "0", "LINE_SOCIAL_FEED": "0", "DISCORD_ENABLED": "1", "DISCORD_TOKEN": "", "DSH_URL": "",
        "LINE_TOKEN": "", "LINE_SECRET": "", "LINE_OWNER": "", "IG_TOKEN": "", "IG_APP_SECRET": "", "XL_DEFAULT_MODEL": "",
        "BUDDY_PET_PRESENCE_LOG": "off"}


RUN = r"""
import asyncio, dataclasses, importlib, json, os, re, sqlite3, sys, time, types
from pathlib import Path
from unittest import mock
sys.path.insert(0, sys.argv[1])
work = sys.argv[2]
class Fake(types.ModuleType):          # 引擎在另一個 venv；這裡只要 dsh_service 組提示詞的那一段
    __path__ = []
    def __getattr__(self, key):
        if key.startswith("__"): raise AttributeError(key)
        return type(key, (Exception,), {})
class Finder:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in ("deepseek_harness", "deepseek_harness_runtime"):
            return importlib.machinery.ModuleSpec(name, self)
    def create_module(self, spec): return Fake(spec.name)
    def exec_module(self, module): pass
import importlib.machinery
sys.meta_path.append(Finder())
import httpx
import her_name
from her_name import HER
shown = {}

# 1. 每一支匯入得了的模組寫在外面的字：提示詞、工具說明、選單、頁面
def texts(value, depth=0):
    if isinstance(value, str): yield value
    elif isinstance(value, re.Pattern): yield value.pattern if isinstance(value.pattern, str) else ""
    elif depth > 6: return
    elif isinstance(value, dict):
        for key, item in value.items(): yield from texts(key, depth + 1); yield from texts(item, depth + 1)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value: yield from texts(item, depth + 1)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        for item in vars(value).values(): yield from texts(item, depth + 1)
    elif isinstance(value, types.FunctionType):
        yield from texts([value.__defaults__, value.__kwdefaults__, value.__code__.co_consts], depth + 1)
    elif isinstance(value, types.CodeType): yield from texts(value.co_consts, depth + 1)
    elif isinstance(value, type) and value.__module__ in mods: yield from texts([v for k, v in vars(value).items() if k != "__doc__"], depth + 1)
mods = {path.stem for path in Path(sys.argv[1]).glob("*.py")}
bad = {}
for name in sorted(mods):
    try: importlib.import_module(name)
    except BaseException as exc: bad[name] = f"{type(exc).__name__}: {exc}"[:200]
def codes(name):   # 函式裡的字也看（docstring 是第一個常數，不會送出去，拿掉）
    for key, value in vars(sys.modules[name]).items():
        if key == "__doc__" or getattr(value, "__module__", name) not in (name, None): continue
        docs = {getattr(value, "__doc__", None)} | ({getattr(v, "__doc__", None) for v in vars(value).values()} if isinstance(value, type) else set())
        yield from (f"{key}: {text}" for text in texts(value) if text not in docs)
code = {name: list(codes(name)) for name in sorted(mods - set(bad))}

import app, app_crypto, app_gateway, app_pages, dsh_service, her_now, line_context, line_inner, line_memcheck, line_memory, line_menu, line_panels, line_reachout
import line_voice, line_web_panel, mylog_mcp, settings_doc, web_boost, xl_channel, xl_finish, xl_front, xl_host, xl_mind, xl_persona, xl_sort, discord_routes, xl_commands
OWNER, CHAT = "U-owner", "111111111111111111"
sent = []
async def send(job, text, actions=(), files=(), edit=None, humane=None):
    sent.append(text)
    return app.transport.Delivered(job["reply"], ["900000000000000001"])

async def go():
    with mock.patch.object(app, "setup_logging"):
        async with app.app.router.lifespan_context(app.app):
            db, state = app.app.state.db, app.app.state
            db.execute("INSERT INTO owners VALUES ('line', ?)", (OWNER,))
            line_inner.init(db)
            line_inner.set_setting(db, OWNER, "selfmem", "on")
            db.execute("INSERT INTO inner_self (channel, sender, kind, text, at, status) VALUES ('line', ?, 'like', ?, ?, 'active')", (OWNER, HER + "喜歡下雨天", time.time()))
            db.commit()
            key = line_web_panel.key_for(db, OWNER)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="http://testserver") as c:
                for path in ("/panel", "/panel/diary", "/panel/api/state", "/panel/api/status", "/health"):
                    answer = await c.get(path, headers={"x-panel-key": key})
                    assert answer.status_code == 200, path
                    shown[path] = answer.text
            shown["手機的設定頁"] = app_pages.panel() + app_pages.diary()
            shown["選單和說明"] = json.dumps([line_menu.main_menu_card(), line_menu.help_text(), discord_routes.help_text(), line_menu.PANEL_COMMANDS,
                *(getattr(line_panels, name)(db, "line", OWNER) for name in ("remind_card", "alert_card", "morning_card", "voice_card", "notify_card")),
                line_voice.command(db, "line", OWNER, "/語音"), app.PAIR_CARD if hasattr(app, "PAIR_CARD") else discord_routes.PAIR_CARD], ensure_ascii=False, default=str)
            brain = xl_host.EchoBrain(fn=lambda turn: "好喔")
            host = xl_host.Host(brain, db=db, owner_ids=[OWNER])
            channel = app.Channel("discord", "", "token", OWNER, "")
            talk = xl_channel.XlChannel(db, xl_channel.LocalHost(host), send=send, hold=lambda *a: None, fast=app.is_fast, owner=lambda: OWNER, scene=True, inbox=os.path.join(work, "inbox"))
            now = time.time()
            app.enqueue(db, channel, [("m1", OWNER, HER + " 妳喜歡什麼", CHAT, int(now * 1000))], now, route=talk.route)
            await talk.forward({"event_id": "m1", "sender": OWNER, "prompt": HER + " 妳喜歡什麼", "reply": CHAT, "received_at": now})
            while host.process_one(): pass
            while await talk.pump_once(0): pass
            host.stop()
            shown["聊天：假模型收到的"] = "\n\n".join(str(call.get("prompt")) for call in brain.calls)
            shown["她喜歡的（現在的我）"] = json.dumps(her_now.sayings(db, OWNER), ensure_ascii=False)
asyncio.run(go())

# 2. 固定前綴：真的組一次
spec = dsh_service.ProfileSpec(name="main")
for name, row in {"聊天": dataclasses.replace(spec, persona=dsh_service.OB_TALK_PERSONA), "預設": spec, "沒有人設時": dataclasses.replace(spec, persona=())}.items():
    shown["系統提示：" + name] = "\n".join(text for _order, text in dsh_service.PersonaPlugin().sections(row, Path(work)))
shown["人設（xl_persona）"] = xl_persona.system_prefix()
# 3. 送給模型的整份提示詞
shown["整理：靜下來那一次"] = xl_sort.SYSTEM
shown["記憶：整理、抽取、合併、核心"] = "\n\n=====\n\n".join((line_memory.review_prompt(), line_memory.EXTRACT_PROMPT, line_context.CONSOLIDATE_PROMPT, line_context.RATE_PROMPT, line_context.CORE_HEADER))
shown["她說過的"] = line_inner.UPDATE_PROMPT.format(facts="", talk="")
shown["工具說明"] = json.dumps([mylog_mcp.INSTRUCTIONS, mylog_mcp.TOOLS], ensure_ascii=False)
gate = app_gateway.HER_HTML

link = app_crypto.pair_link(b"k" * 32, "YWJj", ["https://a.trycloudflare.com"])
said = [HER + "喜歡下雨天", "她叫" + HER, "跟" + HER + "說好了"]
acts = {
    "link": app_crypto.parse_pair_link(link)["name"],
    "called": bool(web_boost.ADDRESSING.fullmatch(HER)), "query": web_boost.FILLER.sub("", HER + "，幫我查台北天氣"),
    "prefix": xl_finish.strip_name_prefix(HER + "：好喔")[0], "clean": line_reachout.clean_chat(HER + "：早安"),
    "me": [her_name.as_me(text) for text in said], "words": [xl_front.words(text) for text in said],
    "blank": line_memcheck.blank(HER + "說："), "human": bool(line_inner.HUMAN.search(HER + "昨天去過海邊")),
    "bigrams": sorted(line_inner._bigrams(HER + "喜歡貓")), "him": xl_mind._with_him(HER + "答應他的", ""), "names": list(xl_finish.persona_names()),
    "title": [bool(re.search("<title>" + re.escape(gate) + "控制面板</title>", shown["/panel"]))],
}
print(json.dumps({"her": HER, "old": list(her_name.OLD), "shown": shown, "code": code, "bad": bad, "acts": acts, "sent": sent}, ensure_ascii=False))
"""


def run(folder, name):
    root = public_tree(folder, name)
    done = subprocess.run([sys.executable, "-X", "utf8", "-c", RUN, str(root / "stack" / "bridge"), str(folder)], capture_output=True, text=True,
                          encoding="utf-8", timeout=240, env=child_env(folder), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise AssertionError(done.stderr[-4000:])
    return json.loads(done.stdout.splitlines()[-1])


class AnotherName:
    """換了名字之後。底下兩個名字各跑一次。"""
    NAME = ""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="hername_", ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.got = run(folder.name, cls.NAME)
        cls.acts, cls.shown = cls.got["acts"], cls.got["shown"]

    def test_the_new_name_is_used_and_the_old_one_is_gone(self):
        self.assertEqual((self.got["her"], self.got["old"], self.got["bad"]), (self.NAME, [], {}))
        for where, text in self.shown.items():
            for old in (*FORMER, "{her}", "{alias}", her_name.HOLE):
                self.assertNotIn(old, text, where)
        for where in ("/panel/api/state", "選單和說明", "系統提示：聊天", "系統提示：預設", "系統提示：沒有人設時", "人設（xl_persona）", "整理：靜下來那一次",
                      "記憶：整理、抽取、合併、核心", "她說過的", "工具說明", "聊天：假模型收到的"):
            text = self.shown[where]
            self.assertIn(json.dumps(self.NAME, ensure_ascii=False)[1:-1] if text[:1] in "{[" else self.NAME, text, where)

    def test_no_module_has_the_old_name_in_its_words(self):
        left = [f"{name}: {text[:80]}" for name, words in self.got["code"].items() for text in words if any(old in text for old in FORMER)]
        self.assertEqual(left, [])

    def test_the_pages_still_work(self):
        self.assertEqual(self.acts["title"], [True])
        node = shutil.which("node")
        if not node:
            self.skipTest("沒有 node")
        with tempfile.TemporaryDirectory() as folder:
            for where in ("/panel", "/panel/diary"):
                for index, script in enumerate(re.findall(r"<script>(.*?)</script>", self.shown[where], re.S)):
                    path = Path(folder) / f"{index}.js"
                    path.write_text(script, encoding="utf-8")
                    done = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    self.assertEqual(done.returncode, 0, f"{where} {done.stderr[:400]}")

    def test_called_by_the_new_name(self):
        acts, name = self.acts, self.NAME
        self.assertEqual((acts["link"], acts["called"], acts["query"], acts["prefix"], acts["clean"]), (name, True, "台北天氣", "好喔", "早安"))
        self.assertEqual(self.got["sent"], ["好喔"])
        self.assertEqual(acts["me"], ["我喜歡下雨天", "她叫" + name, "跟" + name + "說好了"])
        self.assertEqual(acts["words"], ["我喜歡下雨天", "她叫" + name, "跟我說好了"])
        self.assertEqual((acts["blank"], acts["human"], acts["bigrams"], acts["names"]), (True, True, sorted(["喜歡", "歡貓"]), [name]))
        self.assertTrue(acts["him"].startswith(name))


class PlainName(AnotherName, unittest.TestCase):
    NAME = PLAIN


class OddName(AnotherName, unittest.TestCase):
    NAME = ODD


class TheName(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="hername_", ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "stack" / "bridge").mkdir(parents=True)

    def persona(self, text):
        (self.root / "stack" / "persona.md").write_text(text, encoding="utf-8")

    def fresh(self, **options):
        """用這一份人設和設定重新讀一次（名字只在啟動時讀）。"""
        path = self.root / "options.json"
        path.write_text(json.dumps(options, ensure_ascii=False), encoding="utf-8")
        copy = self.root / "stack" / "bridge" / "her_name.py"
        shutil.copyfile(BRIDGE / "her_name.py", copy)
        patch = mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(path)})
        where = mock.patch.object(xl_persona, "PERSONA", self.root / "stack" / "persona.md")
        for each in (patch, where):
            each.start()
            self.addCleanup(each.stop)
        spec = importlib.util.spec_from_file_location("her_name_fresh", copy)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_nothing_changes_until_someone_renames(self):
        persona = (STACK / "persona.md").read_text(encoding="utf-8")
        if her_name.HOLE in persona:
            self.skipTest("這一份的人設還是範本")
        self.persona(persona)
        got = self.fresh()
        self.assertEqual((got.HER, got.OLD, got.SELVES), (FORMER[0], (FORMER[1],), (FORMER[0],)))
        self.assertEqual((got.AKA, got.OLD_NOTE), (f"（舊名{FORMER[1]}）", f"舊紀錄裡的「{FORMER[1]}」就是{FORMER[0]}。"))
        self.assertEqual(got.in_file(persona), persona)
        self.assertEqual((got.NAME_RE, got.CALL_RE), (FORMER[0], f"(?:{FORMER[0]}|{FORMER[1]})"))

    def test_where_the_name_comes_from(self):
        self.assertEqual(self.fresh().HER, her_name.NEUTRAL)              # 連人設都沒有
        self.persona("# 夥伴的人設\n\n## 你是誰\n\n你叫〔夥伴的名字〕。\n")
        self.assertEqual(self.fresh().HER, her_name.NEUTRAL)              # 範本沒填
        self.persona("你叫小雨，是一位夥伴。\n\n## 其他\n你叫小風。\n")
        self.assertEqual(self.fresh().HER, "小雨")
        self.assertEqual(self.fresh(her_name="小晴").HER, "小晴")
        self.persona("# 夥伴的人設\n\n## 你是誰\n\n你叫小霧。你是阿明的夥伴。\n\n## 個性\n\n你叫不醒。\n")  # 自己把範本填好
        self.assertEqual(self.fresh().written(), ("小霧",))
        self.persona("你叫小雨，是一位夥伴。\n\n## 其他\n你叫小風。\n")
        for bad in ("", "  ", "小\n雨", 5, None, "米", "{her}"):           # 檔案被改壞：照人設的
            self.assertEqual(self.fresh(her_name=bad).HER, "小雨", repr(bad))

    def test_what_can_be_a_name(self):
        for name in ("小雨", "A+米", "Jack Smith", "A&B", "O'Neil", "\"雨\"", "小雨★", "C++", "3.14", "雨・雨", "x" * 12):
            self.assertEqual(her_name.problem(name), "", name)
        for name in ("", " ", "米", "x" * 13, "小\n雨", "小\r雨", "小\x00雨", "小\u200b雨", " 小雨", "<b>", "{user}", "@everyone", "#設定", "「小雨」", "小雨：", "++"):
            self.assertTrue(her_name.problem(name), repr(name))

    def test_rename_keeps_the_old_name_known(self):
        self.persona("你叫小雨，是一位夥伴。你以前叫「雨雨」，現在一律自稱小雨。\n\n## 個性\n小雨很慢熟。\n")
        got = self.fresh(other="1")
        self.assertIn("沒有改", got.set_name("小\n晴"))
        self.assertIn("重開她的服務後生效", got.set_name(" 小晴 "))
        self.assertEqual((got.panel_state()["value"], got.panel_state()["now"], got.panel_state()["waiting"]), ("小晴", "小雨", True))
        saved = json.loads((self.root / "options.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, {"other": "1", "her_name": "小晴", "her_old_names": ["小雨"]})
        got = self.fresh(**saved)
        self.assertEqual((got.HER, got.SELVES, got.OLD), ("小晴", ("小晴", "小雨"), ("小雨", "雨雨")))
        self.assertEqual(got.OLD_NOTE, "舊紀錄裡的「小雨」「雨雨」就是小晴。")
        self.assertEqual([got.as_me(t) for t in ("小雨喜歡貓", "小晴喜歡貓", "雨雨喜歡貓", "跟小雨說")], ["我喜歡貓", "我喜歡貓", "雨雨喜歡貓", "跟小雨說"])
        self.assertEqual(got.in_file("你叫小雨"), "你叫小晴")
        self.assertIn("重開", got.set_name("小雨"))                         # 改回去：現在這個變成舊名
        self.assertEqual(json.loads((self.root / "options.json").read_text(encoding="utf-8"))["her_old_names"], ["小晴"])

    def test_a_name_that_is_also_a_word(self):
        """名字剛好是常用詞會認錯，這裡寫明會怎樣；一個字的名字不收，所以「米飯」不會變成「我飯」。"""
        self.assertTrue(her_name.problem("米"))
        got = self.fresh(her_name="今天")
        self.assertEqual(got.as_me("今天喜歡下雨天"), "我喜歡下雨天")
        self.assertEqual(got.as_me("今天天氣好"), "我天氣好")  # 會認錯；只影響記憶條目的第一個詞，不改存著的原文
        got = self.fresh(her_name="A+米")
        self.assertEqual([got.as_me(t) for t in ("A+米喜歡貓", "AAA米喜歡貓", "A米喜歡貓")], ["我喜歡貓", "AAA米喜歡貓", "A米喜歡貓"])

    def test_page_and_link_take_any_allowed_name(self):
        got = self.fresh(her_name=ODD)
        page = got.page('<title>{her}</title><script>const a="{her}",b={her:1};</script><p>{her}</p>')
        self.assertEqual(page, '<title>A+米&amp;&quot;B&#x27;</title><script>const a="A+米&\\"B\\u0027",b={her:1};</script><p>A+米&amp;&quot;B&#x27;</p>')
        import app_crypto  # noqa: PLC0415
        for name in ("小雨", ODD, "a b%", "C++"):
            link = app_crypto.pair_link(b"k" * 32, "YWJj", ["https://a.trycloudflare.com"], name)
            self.assertEqual(app_crypto.parse_pair_link(link)["name"], name)
        self.assertIn(f"&n={urllib.parse.quote(FORMER[0])}&", app_crypto.pair_link(b"k" * 32, "YWJj", ["https://a.trycloudflare.com"], FORMER[0]))

    def test_words_from_a_module_that_cannot_ask_for_the_name(self):
        """ob_options 只用標準庫，字裡留空格，設定頁那邊填。"""
        import line_web_panel  # noqa: PLC0415
        import ob_options  # noqa: PLC0415
        with mock.patch.object(ob_options, "_write", side_effect=AssertionError("相對路徑不該存")):
            said = asyncio.run(line_web_panel.act(None, None, "U-owner", {"op": "ob_workdir", "value": "work"}, {}))
        self.assertIn(her_name.HER + "）", said)
        self.assertNotIn("{her}", said)
        with mock.patch.object(ob_options, "workdir_value", return_value="work"):
            self.assertIn(her_name.HER + "）", line_web_panel._ob_state(None, "U-owner")["workdir"]["problem"])

    def test_notes_carry_no_fixed_name_or_folder(self):
        for name in ("persona-dsh-addendum.md", "persona-dsh-chat.md", "persona-idle-addendum.md"):
            raw = (STACK / name).read_text(encoding="utf-8")
            sent = her_name.in_file(raw)
            self.assertNotIn(FORMER[0], raw, name)
            self.assertNotRegex(raw, r"[A-Z]:\\", name)  # 專案放在哪裡由程式填
            self.assertIn("{root}", raw, name)
            self.assertNotRegex(sent, r"\{(her|root)\}", name)
            self.assertIn(str(her_name.ROOT / "runtime"), sent, name)

    def test_settings_row(self):
        import line_control_page  # noqa: PLC0415
        import settings_doc  # noqa: PLC0415
        _category, name, default, _range, text = settings_doc.ROWS["her_name"]
        self.assertEqual((name, default), (her_name.LABEL, her_name.HOME or her_name.NEUTRAL))
        self.assertLessEqual(len(text), 120)
        self.assertIn('save("her_name","her_name_in")', line_control_page.PAGE)


if __name__ == "__main__":
    unittest.main()
