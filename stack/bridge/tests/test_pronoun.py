"""夥伴可以是她、他、TA：畫面、通知、選單、提示詞跟著換；他說的話、記憶、夥伴寫的字一個字都不動；沒設定時什麼都不變。
整套的那幾題在暫存裡做一份剛下載的樣子（同 test_first_setup），開乾淨的子行程跑。假模型、不連網。"""
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from test_first_setup import PICKS, Pieces, tree
from test_her_name import BRIDGE, OVERLAY, RUN, STACK, child_env

import first_setup
import her_name
import her_word
import xl_persona

NAME = "小雨"
SAID = "她說她家的貓不理妳，他也是"            # 他說的、記著的、夥伴寫的：這一句到哪裡都要原樣
ABOUT = "我是女生，在念書；她是我室友"
# 接在 RUN 開好 bridge 之後：第一次設定頁、聊天頁、通知
PAGES = r'''
            import first_setup, line_care, web_chat
            said, base = sys.argv[3], {"x-panel-key": key, "origin": "http://testserver"}
            db.execute("INSERT INTO inner_self (channel, sender, kind, text, at, status) VALUES ('line', ?, 'like', ?, ?, 'active')", (OWNER, said, time.time()))
            db.commit()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url="http://testserver", headers=base) as c:
                for path in ("/first", "/talk"): shown[path] = (await c.get(path)).text
                assert (await c.post("/talk/api/send", json={"id": "11111111-aaaa", "text": said})).json()
                await web_chat.RUN["live"].tell(OWNER, said, how=web_chat.FIRST)
                await web_chat.RUN["live"].tell(OWNER, line_care.HEALTH_HINT[line_care.BRAIN], how=web_chat.NOTE)
                shown["聊天頁的內容"] = (await c.post("/talk/api/open", json={})).text
                shown["第一次設定頁的內容"] = (await c.post("/first/api/state", json={})).text
                shown["/panel/api/state"] = (await c.get("/panel/api/state")).text
                shown["設定說明表對不上的"] = json.dumps(settings_doc.check(json.loads(shown["/panel/api/state"])), ensure_ascii=False)
'''
OWNER = "INSERT INTO owners"              # 開好就有主人了，換成這一個
MARK = '            shown["手機的設定頁"]'


def run(word):
    with tempfile.TemporaryDirectory(prefix="pronoun_", ignore_cleanup_errors=True) as folder:
        root, env = tree(folder), child_env(folder)
        env.pop("HER_WORD", None)
        options = root / "runtime" / "dsh-onebrain" / "options.json"
        options.parent.mkdir(parents=True)
        options.write_text(json.dumps({"her_name": NAME, "about_you": ABOUT, **({"her_word": word} if word else {})}, ensure_ascii=False), encoding="utf-8")
        done = subprocess.run([sys.executable, "-X", "utf8", "-c", RUN.replace(MARK, PAGES + MARK, 1).replace(OWNER, "INSERT OR REPLACE" + OWNER[6:]), str(root / "stack" / "bridge"), folder, SAID],
                              capture_output=True, text=True, encoding="utf-8", timeout=300, env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode:
            raise AssertionError(done.stderr[-4000:])
        return json.loads(done.stdout.splitlines()[-1])


class Shown(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert RUN.count(MARK) == RUN.count(OWNER) == 1
        with ThreadPoolExecutor(2) as pool:
            cls.got = dict(zip(("他", "TA"), pool.map(run, ("他", ""))))      # 沒選過＝TA

    def test_nothing_on_screen_still_says_the_old_word(self):
        for word, got in self.got.items():
            self.assertEqual((got["bad"], got["shown"]["設定說明表對不上的"]), ({}, "[]"))
            for where, text in got["shown"].items():
                for mine in (SAID, ABOUT, HIS_LINE, *CHOICE):
                    text = text.replace(mine, "")
                left = [text[max(0, hit.start() - 20):hit.end() + 20] for hit in re.finditer("[她妳]|{they}", text)]
                if where == "/first":                                          # 這一頁邊選邊換，字裡就是 {they}
                    left = [one for one in left if "{they}" not in one]
                self.assertEqual(left, [], f"{word}／{where}")

    def test_what_people_wrote_is_untouched(self):
        for word, got in self.got.items():
            items = json.loads(got["shown"]["聊天頁的內容"])["items"]
            self.assertEqual([row["text"] for row in items if row["text"] == SAID], [SAID] * 2, word)
            self.assertIn(SAID, [row["text"] for row in json.loads(got["shown"]["/panel/api/state"])["inner"]["self_facts"]], word)
            self.assertEqual(json.loads(got["shown"]["第一次設定頁的內容"])["about"], ABOUT, word)
            self.assertIn(NAME + " 妳喜歡什麼", got["shown"]["聊天：假模型收到的"], word)
            self.assertIn(ABOUT, got["shown"]["人設（xl_persona）"], word)
            self.assertIn(ABOUT, got["shown"]["系統提示：聊天"], word)

    def test_the_word_is_really_there(self):
        for word, got in self.got.items():
            for where in ("/talk", "/panel", "/panel/diary", "/panel/api/state", "聊天頁的內容", "選單和說明", "手機的設定頁"):
                self.assertIn(word, got["shown"][where], f"{word}／{where}")
            self.assertIn(f"{word}現在回不了話", got["shown"]["聊天頁的內容"])
        self.assertIn("成年男生。", self.got["他"]["shown"]["她說過的"])
        self.assertIn("成年人。", self.got["TA"]["shown"]["她說過的"])

    def test_no_module_kept_the_old_word(self):
        """匯入得了的每一支程式：剩下的只有拿去比對的規則和字元表。"""
        for word, got in self.got.items():
            left = [f"{name}: {text[:90]}" for name, words in got["code"].items() if name not in her_word.SKIP for text in words if CHOICE[0] not in text
                    if re.search("[她妳]", text) and not her_word.RULE.search(text) and text.partition(": ")[2] not in ("她", "妳")]
            self.assertEqual(left, [], word)

    def test_two_people_are_not_both_called_he(self):
        text = self.got["他"]["shown"]["她說過的"]                              # 「他」是使用者：夥伴用名字
        self.assertIn(f"單純附和他剛說的喜好（他說喜歡什麼、{NAME}就跟著說也喜歡）", text)
        self.assertNotIn("關於他自己", text)

    def test_the_pages_still_run(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("沒有 node")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "page.js"
            for where in ("/first", "/talk", "/panel"):
                path.write_text(re.findall(r"<script>(.*?)</script>", self.got["他"]["shown"][where], re.S)[-1], encoding="utf-8")
                done = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self.assertEqual(done.returncode, 0, f"{where} {done.stderr[:400]}")


HIS_LINE = NAME + " 妳喜歡什麼"
CHOICE = ("她／他／TA", '"她"')                # 選稱呼的那一格本來就要列出「她」


def sources():
    out = set(her_word.SKIP)
    return [path for path in sorted(BRIDGE.glob("*.py")) if path.stem not in out]


EARLY = r"""
import importlib, json, sys, types
sys.path.insert(0, sys.argv[1])
class Fake(types.ModuleType):
    __path__ = []
    def __getattr__(self, key):
        if key.startswith("__"): raise AttributeError(key)
        return type(key, (Exception,), {})
class Finder:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] == "deepseek_harness": return importlib.machinery.ModuleSpec(name, self)
    def create_module(self, spec): return Fake(spec.name)
    def exec_module(self, module): pass
import importlib.machinery
sys.meta_path.append(Finder())
importlib.import_module(sys.argv[2])
print(json.dumps([name for name, one in list(sys.modules.items()) if str(getattr(one, "__file__", "")).startswith(sys.argv[1])
                  and type(getattr(one, "__loader__", None)).__name__ != "Words"]))
"""


class Starting(unittest.TestCase):
    """直接啟動的那幾支：比 her_word 早載入的（連它自己）換不到，裡面不能有寫死的「她」。"""

    def test_nothing_is_loaded_too_early(self):
        def early(name):
            done = subprocess.run([sys.executable, "-X", "utf8", "-c", EARLY, str(self.root / "stack" / "bridge"), name], capture_output=True, text=True,
                                  encoding="utf-8", timeout=120, env=self.env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            return json.loads(done.stdout.splitlines()[-1])
        with tempfile.TemporaryDirectory(prefix="pronoun_", ignore_cleanup_errors=True) as folder:
            self.root, self.env = tree(folder), child_env(folder)
            self.env.pop("HER_WORD", None)
            entries = ("app", "xl_host", "dsh_service", "first_setup", "social_feed", "line_nightly", "mylog_mcp", "webread_mcp")
            with ThreadPoolExecutor(2) as pool:
                got = dict(zip(entries, pool.map(early, entries)))
        for entry, names in got.items():
            self.assertIn(entry, names)                                        # 這個檢查真的看得到沒換的
            for name in names:
                if name in her_word.SKIP or (entry, name) in OWN_COMMAND:
                    continue
                left = [text for text in loose(ast.parse((BRIDGE / f"{name}.py").read_text(encoding="utf-8")))]
                self.assertEqual(left, [], f"{entry} 啟動時 {name} 太早載入")


# 直接啟動時這些字只在命令列說明裡，使用者看不到，不用換；被別支載入時照樣會換
OWN_COMMAND = {("mylog_mcp", "mylog_mcp"), ("line_nightly", "line_nightly"), ("xl_host", "xl_host"), ("social_feed", "social_feed")}


def loose(tree_):
    """沒有包 say() 的「她」（說明字串、比對規則不算）。"""
    skip = set()
    for node in ast.walk(tree_):
        if isinstance(node, ast.Call) and (getattr(node.func, "id", "") == "say" or isinstance(node.func, ast.Attribute) and getattr(node.func.value, "id", "") == "re"):
            skip |= {id(one) for one in ast.walk(node)}
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body and isinstance(node.body[0], ast.Expr):
            skip.add(id(node.body[0].value))
    return [node.value for node in ast.walk(tree_) if isinstance(node, ast.Constant) and isinstance(node.value, str)
            and re.search("[她妳]", node.value) and id(node) not in skip]


class Words(unittest.TestCase):
    """換字的規則，不用開程式。"""

    def say(self, word, text, screen=False):
        with mock.patch.dict(her_word.NOW, {"word": word}):
            return her_word.say(text, screen)

    def test_rules_stay_and_sentences_change(self):
        """每一支程式的每一段字：放進 re.*()、set() 的不能換，其他的一定要換。"""
        wrong, rules, words = [], 0, 0
        for path in sources():
            tree_ = ast.parse(path.read_text(encoding="utf-8"))
            compared, skip = set(), set()
            for node in ast.walk(tree_):
                if isinstance(node, ast.Call):
                    func = node.func
                    if isinstance(func, ast.Attribute) and getattr(func.value, "id", "") == "re" or getattr(func, "id", "") in ("set", "frozenset"):
                        compared |= {id(one) for one in ast.walk(node)}
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body and isinstance(node.body[0], ast.Expr):
                    skip.add(id(node.body[0].value))
            for node in ast.walk(tree_):
                if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search("[她妳]", node.value)) or id(node) in skip:
                    continue
                left = re.search("[她妳]", self.say("TA", node.value, path.stem in her_word.SCREENS)) is not None
                rule = id(node) in compared or node.value in ("她", "妳") or bool(her_word.RULE.search(node.value)) and path.stem in RULE_FILES
                rules, words = rules + rule, words + (not rule)
                if left != rule:
                    wrong.append(f"{path.name}:{node.lineno} {node.value[:80]}")
        self.assertEqual(wrong, [])
        self.assertGreater(rules, 20)
        self.assertGreater(words, 500)

    def test_who_is_who(self):
        for word, text, screen, want in (
                ("TA", "她在想", False, "TA在想"), ("他", "她在想", False, "他在想"), ("她", "她在想，他在等", True, "她在想，他在等"),
                ("他", "他傳圖，由她決定", False, f"他傳圖，由{her_name.HER}決定"), ("他", "他傳圖，由她決定", True, "你傳圖，由他決定"),
                ("TA", "他傳圖，由她決定", True, "你傳圖，由TA決定"), ("他", "問{her}，他說她忙", False, "問{her}，他說{her}忙"),
                ("TA", "其他人、吉他、他們、維他命", True, "其他人、吉他、他們、維他命"), ("TA", "擔心他=东张西望", True, "擔心他=东张西望"),
                ("TA", "便條寫「他講完了，是妳沒接到」", True, "便條寫「他講完了，是你沒接到」"), ("他", "她人設某一節", True, "他的人設某一節"),
                ("TA", "[她他妳你]", False, "[她他妳你]"), ("TA", "她", False, "她"), ("TA", "妳", False, "妳")):
            self.assertEqual(self.say(word, text, screen), want, (word, text, screen))

    def test_only_the_public_version_can_choose(self):
        if (STACK / "personas").is_dir():
            self.skipTest("這一份的人設還是範本")
        self.assertEqual((her_name.OPEN, her_name.THEY, her_word.NOW["word"]), (False, "她", "她"))
        self.assertFalse(any(getattr(one, "__name__", "") == "Finder" and one.__module__ == "her_word" for one in sys.meta_path))
        with mock.patch.dict(os.environ, {"HER_WORD": "他"}):
            self.assertEqual(her_name.word({"her_word": "他"}), "她")
        self.assertEqual((her_name.own_note(), her_name.about()), ("", ""))
        import line_control_page, settings_doc  # noqa: PLC0415, E401
        self.assertNotIn("herword", line_control_page.PAGE)
        self.assertNotIn("her_word", settings_doc.ROWS)

    def test_templates_have_no_gender(self):
        for path in (*PICKS.glob("*.md"), *(OVERLAY if OVERLAY.is_dir() else STACK).glob("persona*.md")):
            self.assertNotRegex(path.read_text(encoding="utf-8"), "她|妳|女|男|姊|姐|妹|哥|弟|公主|王子|小姐|先生|帥|美女|少年", path.name)


# 比對規則是拼起來的（不在 re.*() 裡面）、或整串當字元表用的那幾支
RULE_FILES = ("line_guard", "line_topics", "line_memcheck", "line_when", "line_memreuse", "xl_aitone", "web_boost", "line_inner")


class Choosing(Pieces):
    """第一次設定頁存稱呼和「關於你」。借 Pieces 的暫存。"""

    def setUp(self):
        super().setUp()
        for patch in (mock.patch.object(her_name, "OPEN", True), mock.patch.dict(os.environ, {"HER_WORD": ""})):
            patch.start()
            self.addCleanup(patch.stop)

    def saved(self):
        return json.loads((self.root / "options.json").read_text(encoding="utf-8"))

    def test_saved_and_shown_again(self):
        self.assertEqual((first_setup.state(self.db)["word"], first_setup.state(self.db)["words"]), ("TA", ["她", "他", "TA"]))
        first_setup.STATE["began"] = first_setup._filled(self.db)  # noqa: SLF001
        for word in her_name.WORDS:
            now = self.save(word=word, about=ABOUT)["state"]
            self.assertEqual((now["word"], now["about"], self.saved()["her_word"], self.saved()["about_you"]), (word, ABOUT, word, ABOUT))
        self.assertTrue(now["restart"])
        self.assertEqual(self.save()["state"]["about"], ABOUT)                     # 舊的頁面沒送這兩格：不動
        self.assertEqual(self.save(about="")["state"]["about"], "")

    def test_bad_words_save_nothing(self):
        for bad in ({"word": "它"}, {"word": "<b>"}, {"about": "長" * 201}):
            self.assertIn("還沒有存", self.save(**bad)["say"])
            self.assertFalse((self.root / "options.json").exists(), bad)
        self.assertIn("沒有改", her_name.set_word("它"))
        self.assertTrue(self.save(about="長" * 200)["saved"])

    def test_the_settings_page_can_change_it(self):
        self.save(word="TA")
        self.assertIn("他", her_name.set_word("他"))
        self.assertEqual((her_name.word(), her_name.word_state()["value"], self.saved()["her_name"]), ("他", "他", NAME))

    def test_what_he_wrote_about_himself_reaches_her_as_his_words(self):
        self.assertEqual(her_name.own_note(), "")
        self.save(about=ABOUT)
        self.assertEqual(her_name.own_note(), f"## 他在設定頁填的\n\n- 他這樣介紹自己（他自己寫的，原文）：{ABOUT}")
        self.assertIn(her_name.own_note(), xl_persona.card_text(self.root / "none.md"))
        self.assertIn(ABOUT, xl_persona.system_prefix())
        with mock.patch.object(her_name, "THEY", "他"):
            self.save(word="他", about="")
            self.assertEqual(her_name.own_note(), "## 他在設定頁填的\n\n- 提到你的時候，他選的字是「他」。")


for _name in [name for name in dir(Pieces) if name.startswith("test_")]:     # Pieces 自己的題目不重跑
    setattr(Choosing, _name, None)
del Pieces


if __name__ == "__main__":
    unittest.main()
