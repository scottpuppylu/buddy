"""

這支把程式裡每一個叫模型的地方找出來，對這張登記表：
- HERS：她本人那條路（同一份人設、記憶、會話，用她的大腦）。
- TOOL：不是用她的名義說話的工具（校對語音、把時間轉成數字）；提示裡出現她的口吻就算錯。
- PENDING：現在還在代她寫、還沒改接的，寫明哪一項、誰接。改掉就要從表上拿掉；不准往裡加新的來讓測試過。

不誤擋：只在測試時看程式碼，不影響她說話、也不看內容；固定文案、資料標題、算相似度不是叫模型，不會被算進來。
"""
import ast
import re
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

CALLS = {"ask_json", "ask_text", "ask_quick", "ask_flash", "complete"}
ENGINES = {"brain", "inner"}  # xxx.brain.run(turn)：她本人的引擎
WRAPPERS = {"xl_quick.py": {"_choice", "_quick_once", "ask_text"}}  # 共用的送出口本身
ENDPOINT = re.compile(r"api\.anthropic\.com|api\.deepseek\.com/v1|api\.openai\.com|/v1/messages")
ENDPOINT_FILES = {"xl_quick.py", "dsh_service.py"}
SDK = {"anthropic", "openai", "litellm"}
VOICE = re.compile(r"口吻|第一人稱|你(?:就)?是小星|用「我」|persona")

HERS, TOOL, PENDING = "hers", "tool", "pending"
SITES = {
    ("xl_host.py", "Host._brain_once"): (HERS, "聊天的她"),
    ("xl_host.py", "Host._call_brain"): (HERS, "聊天的她：備援、重試"),
    ("xl_host.py", "Host._wake_alone"): (HERS, "自己醒來的她（設定「醒來用自己的一段」打開時；平常走 _call_brain）"),
    ("xl_recall_think.py", "ask.once"): (HERS, "開口前先想一下記得什麼（記憶換順序同時問兩次取平均）：她的模型、同一份人設、前幾句和她的記憶；只挑哪幾條有用，寫的字不給他看也不存"),
    ("xl_base.py", "Host.call"): (TOOL, "轉送口：誰叫的看呼叫端"),
    ("app.py", "polish_transcript"): (TOOL, "語音辨識校對錯字"),
    ("line_schedule.py", "_ask_time"): (TOOL, "把「明天下午三點」轉成時間"),
    ("line_inner.py", "ask_flash"): (PENDING, "line_inner.update 的送出口，跟它一起改"),
    ("line_inner.py", "update"): (PENDING, "之後改成她本人做"),
    ("xl_mind.py", "extract_after_turn"): (PENDING, "用她的模型、她的話問她自己，但沒帶人設和會話，還不算她本人那條路"),
    ("line_memory.py", "review"): (PENDING, "之後改成她本人做"),
    ("line_context.py", "LineContext.rate_unrated"): (PENDING, "之後改成她本人做"),
    ("line_aliases.py", "nightly"): (PENDING, "之後改成她本人做"),
    ("line_nightly.py", "_compress_core_with_sources"): (PENDING, "之後改成她本人做"),
    ("line_nightly.py", "scan_contradictions.scan_chunk"): (PENDING, "之後改成她本人做"),
    ("deep_dsh.py", "run"): (PENDING, "深度研究的報告用她的口吻寫、她自己沒讀過：還沒決定"),
    ("app.py", "pet_runtime.write_lines"): (PENDING, "碰桌寵時的反應台詞代她先寫好：還沒決定"),
}


def find(source):
    """[(所在函式, 行號, 呼叫名, 參數)]：這份程式裡每一個叫模型的地方。"""
    out, tree = [], ast.parse(source)
    # 這份檔自己定義的 ask 不是叫模型（xl_want.ask 是把一件想要的事記下來）；真的叫模型的話，它裡面那一行會被找到
    own = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def walk(node, path):
        for child in ast.iter_child_nodes(node):
            here = [*path, child.name] if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) else path
            if isinstance(child, ast.Call):
                func = child.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                owner = ast.unparse(func.value).split(".")[-1] if isinstance(func, ast.Attribute) else ""
                if name in CALLS or (name == "run" and owner in ENGINES) or (name == "ask" and (owner == "line_ownlife" or not owner and "ask" not in own)):
                    out.append((".".join(here), child.lineno, name, [*child.args, *[k.value for k in child.keywords]]))
            walk(child, here)
    walk(tree, [])
    return out


def constants(source):
    """模組最外層的字串常數：{名稱: 內容}（f-string 取看得到的字）。"""
    out = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            out[node.targets[0].id] = "".join(n.value for n in ast.walk(node.value)
                                              if isinstance(n, ast.Constant) and isinstance(n.value, str))
    return out


def prompt_text(args, names):
    """送出去的提示裡看得到的字：直接寫的字串＋同一份檔的常數。"""
    parts = []
    for arg in args:
        for node in ast.walk(arg):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                parts.append(node.value)
            elif isinstance(node, ast.Name):
                parts.append(node.id + names.get(node.id, ""))
            elif isinstance(node, ast.Attribute):
                parts.append(node.attr)
    return "\n".join(parts)


def problems(file, source, sites=None):
    """這份程式有哪些叫模型的地方沒登記，或登記成工具卻用她的口吻。"""
    sites = SITES if sites is None else sites
    names, out = constants(source), []
    for where, line, name, args in find(source):
        if where.split(".")[-1] in WRAPPERS.get(file, ()):
            continue
        kind = sites.get((file, where), ("", ""))[0]
        if not kind:
            out.append(f"{file}:{line} {where} 叫了模型（{name}）但沒登記：是她自己的事就交給她本人做，不要代寫")
        elif kind == TOOL and VOICE.search(prompt_text(args, names)):
            out.append(f"{file}:{line} {where} 登記成工具，提示卻用她的口吻")
    return out


def files():
    return sorted(p for p in BRIDGE.glob("*.py"))


class EveryModelCall(unittest.TestCase):
    def test_no_unlisted_call_writes_for_her(self):
        out = []
        for path in files():
            out += problems(path.name, path.read_text(encoding="utf-8"))
        self.assertEqual(out, [])

    def test_the_list_has_no_leftovers(self):
        seen = {(p.name, where) for p in files() for where, *_ in find(p.read_text(encoding="utf-8"))}
        self.assertEqual([key for key in SITES if key not in seen], [], "改掉了就從登記表拿掉")
        for key, (kind, why) in SITES.items():
            self.assertIn(kind, (HERS, TOOL, PENDING), key)
            self.assertTrue(why, key)

    def test_nobody_opens_another_way_to_a_model(self):
        for path in files():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docs = {id(n.body[0].value) for n in ast.walk(tree)
                    if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    and n.body and isinstance(n.body[0], ast.Expr)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                    if ENDPOINT.search(node.value):
                        self.assertIn(path.name, ENDPOINT_FILES, f"{path.name}:{node.lineno}")
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    mods = {a.name.split(".")[0] for a in node.names} | {(getattr(node, "module", "") or "").split(".")[0]}
                    self.assertFalse(mods & SDK, path.name)

    def test_what_is_already_hers_stays_gone(self):
        """其他幾處 已經交給她本人：這幾份檔不准再有模型呼叫；要不要做也不准再擲骰。"""
        for name in ("line_diary.py", "line_month.py", "xl_links.py", "own_writing.py", "social_look.py", "social_feed.py",
                     "xl_life.py", "xl_interest.py", "proactive_voice.py", "xl_idle.py", "line_idle.py"):
            self.assertEqual(find((BRIDGE / name).read_text(encoding="utf-8")), [], name)
        for name in ("social_look.py", "xl_life.py", "xl_interest.py", "proactive_voice.py", "own_writing.py"):
            self.assertNotRegex((BRIDGE / name).read_text(encoding="utf-8"), r"(?m)^\s*(?:import random|from random)", name)


class TheCheckItself(unittest.TestCase):
    """會抓到的和不該抓的都試一次。"""

    def test_a_new_ghost_writer_is_caught(self):
        source = 'async def weekly(web):\n    return await xl_quick.ask_text(web, None, "用小星的口吻寫這週的日記", "", 500)\n'
        self.assertEqual(len(problems("new.py", source)), 1)
        self.assertEqual(len(problems("new.py", source, {("new.py", "weekly"): (TOOL, "寫週記")})), 1)
        by_name = 'P = "你是小星，寫一句感想"\nasync def weekly(web):\n    return await ask_json(web, None, P, {}, 500)\n'
        self.assertEqual(len(problems("new.py", by_name, {("new.py", "weekly"): (TOOL, "寫週記")})), 1)

    def test_ordinary_code_is_not_flagged(self):
        for label, source in {
            "桌寵按鈕固定文案": 'MENU = ["我去睡了", "摸摸我"]\ndef press(pet):\n    return pet.call("POST", "/bubble", {"text": MENU[0]})\n',
            "早報資料標題": 'def head(day):\n    return f"☀️ 早安，今天 {day}"\n',
            "背景算記憶相似度": 'def near(embed, a, b):\n    return embed.run(a) @ embed.run(b)\n',
            "同名但只是記一筆": 'def ask(db, what):\n    db.execute("INSERT INTO wants VALUES (?)", (what,))\ndef tool(db):\n    return ask(db, "想要新鍵盤")\n',
            "跑外部程式": 'def go():\n    return subprocess.run(["git", "status"])\n',
        }.items():
            with self.subTest(label):
                self.assertEqual(problems("new.py", source), [])

    def test_a_plain_tool_is_fine_once_listed(self):
        source = 'P = "把時間轉成 JSON"\nasync def when(web, text):\n    return await ask_json(web, None, P, {"t": text}, 100)\n'
        self.assertEqual(problems("new.py", source, {("new.py", "when"): (TOOL, "轉時間")}), [])


if __name__ == "__main__":
    unittest.main()
