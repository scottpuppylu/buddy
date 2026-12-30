"""筆記變待辦、比兩份稿、收據變試算表。"""
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path
from unittest import mock

import xl_host
import xl_skills
from tests import test_xlwork1

SKILLS = Path(__file__).resolve().parents[2] / "dsh-skills"


def load(name, file):
    spec = importlib.util.spec_from_file_location(f"b5_{file}", SKILLS / name / f"{file}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compare, sheet = load("compare-drafts", "compare"), load("receipts-to-sheet", "sheet")


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="b5s-")) / "有 空格"
        self.dir.mkdir()
        self.addCleanup(shutil.rmtree, self.dir.parent, ignore_errors=True)

    def put(self, name, text):
        path = self.dir / name
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    def run_it(self, name, file, *args):
        """照做事說明寫的那樣跑。"""
        ran = subprocess.run([sys.executable, "-I", "-B", str(SKILLS / name / f"{file}.py"), *map(str, args)], capture_output=True,
                             text=True, encoding="utf-8", timeout=60, cwd=self.dir, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(ran.stderr, "")
        return ran.returncode, ran.stdout


class Compare(Folder):
    def test_every_place_with_its_line_and_words(self):
        old = self.put("舊.txt", "標題\n甲方應於三天內付款。\n這行會刪掉\n結尾\n")
        new = self.put("新.txt", "標題\r\n甲方應於五天內付款。\r\n結尾\r\n多一行\r\n")
        code, out = self.run_it("compare-drafts", "compare", old, new)
        self.assertEqual(code, 0)
        self.assertIn("共 2 處不一樣（改 1 處、加 1 處）。", out)
        self.assertIn("1. 改　舊稿第 2～3 行 → 新稿第 2 行", out)
        self.assertIn("舊：甲方應於［三］天內付款。［⏎這行會刪掉］", out)
        self.assertIn("新：甲方應於［五］天內付款。", out)
        self.assertIn("2. 加　舊稿第 4 行之後 → 新稿第 4 行\n   多了：多一行", out)

    def test_same_and_only_spaces(self):
        a, b, c = self.put("a.md", "一\n二\n"), self.put("b.md", "一\r\n二\r\n"), self.put("c.md", "一 \n\n二\n")
        self.assertIn("完全一樣", self.run_it("compare-drafts", "compare", a, b)[1])
        self.assertIn("字都一樣，只有", self.run_it("compare-drafts", "compare", a, c)[1])

    def test_long_ones_are_paged_not_dropped(self):
        old = [f"第 {n} 行原本的字" if n % 2 else "一樣" + str(n) for n in range(120)]
        new = [f"第 {n} 行換過的字" if n % 2 else "一樣" + str(n) for n in range(120)]
        out = compare.report("a", "b", old, new)
        self.assertIn("共 60 處", out)
        self.assertIn("還有 20 處沒印，加 --from 41", out)
        rest = compare.report("a", "b", old, new, 41)
        self.assertTrue("41. 改" in rest and "60. 改" in rest and "沒印" not in rest)

    def test_word_file_and_what_it_cannot_read(self):
        def docx(name, *paras):
            body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paras)
            with zipfile.ZipFile(self.dir / name, "w") as box:
                box.writestr("word/document.xml", f'<w:document xmlns:w="{compare.W[1:-1]}"><w:body>{body}</w:body></w:document>')
            return self.dir / name
        code, out = self.run_it("compare-drafts", "compare", docx("a.docx", "一", "租金兩萬"), docx("b.docx", "一", "租金三萬"))
        self.assertEqual((code, "租金［三］萬" in out), (0, True))
        code, out = self.run_it("compare-drafts", "compare", self.put("a.pdf", b"%PDF\xff\xfe\x00"), self.put("b.txt", "x"))
        self.assertEqual((code, "沒有比成：a.pdf 不是 UTF-8 純文字" in out), (1, True))
        self.assertEqual(self.run_it("compare-drafts", "compare", "沒有.txt", "b.txt")[0], 1)


class Receipts(Folder):
    def make(self, *entries, out="成品.xlsx"):
        self.put("收據.json", json.dumps(entries, ensure_ascii=False))
        return self.run_it("receipts-to-sheet", "sheet", "收據.json", out)

    def photo(self, name="a.jpg"):
        self.put(name, b"\xff\xd8 not a photo")
        return name

    def test_only_checked_amounts_are_added(self):
        for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg"):
            self.photo(name)
        code, out = self.make(
            {"file": "a.jpg", "date": ["2026/12/3", "2026年12月3日"], "item": "午餐", "amount": ["NT$1,350", "1350元"], "currency": "TWD"},
            {"file": "b.jpg", "date": ["115/12/4", "115/12/4"], "item": "=1+1", "amount": ["$0.10", "$0.10"], "currency": "TWD"},
            {"file": "c.jpg", "date": ["2026/12/5", "2026/12/5"], "item": "計程車", "amount": ["NT$350", "NT$850"]},
            {"file": "d.jpg", "date": ["", ""], "item": "", "amount": ["NT$0.20", "NT$0.20"]})
        self.assertEqual(code, 0, out)
        table = sheet.read(self.dir / "成品.xlsx")
        self.assertEqual(table[1][:4], ["2026-12-03", "午餐", Decimal(1350), "TWD"])
        self.assertEqual((table[2][:3], table[2][5]), (["2026-12-04", "=1+1", Decimal("0.10")], "原件沒寫幣別，照她填的"))
        self.assertEqual(table[3][2], "未核對：兩次看的不一樣（NT$350／NT$850）")
        self.assertEqual(table[4][0], "未核對：看不清楚")
        self.assertEqual(table[-2][:4], ["合計", "只算金額核對過的 3 張", Decimal("1350.30"), "TWD"])
        self.assertEqual(table[-1][:2], ["沒算進合計", "1 張金額未核對（第 3 張）"])
        self.assertIn("沒算進合計｜1 張金額未核對（第 3 張）", out)

    def test_one_look_is_not_enough_for_a_photo(self):
        self.photo()
        self.make({"file": "a.jpg", "date": "2026/12/3", "item": "x", "amount": ["NT$350"]})
        row = sheet.read(self.dir / "成品.xlsx")[1]
        self.assertEqual((row[0], row[2]), ("未核對：只看過一次", "未核對：只看過一次"))

    def test_text_receipts_are_checked_against_the_file(self):
        self.put("a.txt", "日期：2026-12-03\n總計 NT$1,350\n")
        self.make({"file": "a.txt", "date": "2026-12-03", "item": "書", "amount": "NT$1,350"},
                  {"file": "a.txt", "date": "2026-12-04", "item": "書", "amount": "350", "currency": "TWD"},
                  {"file": "沒有.txt", "date": "2026-12-03", "item": "書", "amount": "NT$9"})
        table = sheet.read(self.dir / "成品.xlsx")
        self.assertEqual((table[1][0], table[1][2]), ("2026-12-03", Decimal(1350)))
        self.assertEqual((table[2][0], table[2][2]), ("未核對：原件裡找不到這幾個字",) * 2)
        self.assertEqual(table[3][2], "未核對：找不到原件")

    def test_dates_and_money_it_reads(self):
        self.assertEqual([sheet.day(text) for text in ("2026/12/03", "民國115年12月3日", "115.12.3", "2026-12-03 18:20")], ["2026-12-03"] * 4)
        self.assertEqual([sheet.day(text) for text in ("26/12/3", "2026/2/30", "12/3", "115年11-12月", "")], [None] * 5)
        self.assertEqual([sheet.money(text, "TWD") for text in ("1,350", "$1350", "350元整")],
                         [(Decimal(1350), "TWD", True), (Decimal(1350), "TWD", True), (Decimal(350), "TWD", True)])
        self.assertEqual(sheet.money("US$12.50", "TWD"), (Decimal("12.50"), "USD", False))
        self.assertEqual([sheet.money(text, "TWD") for text in ("1,35", "約350", "350 或 400", "NT$5 USD", "")], [None] * 5)
        self.assertIsNone(sheet.money("350"))

    def test_same_one_twice_is_pointed_out_and_nothing_is_overwritten(self):
        self.photo()
        one = {"file": "a.jpg", "date": ["2026/12/3"] * 2, "item": "午餐", "amount": ["NT$100"] * 2}
        dollars = {**one, "amount": ["US$3"] * 2}
        self.assertEqual(self.make(one, one, dollars)[0], 0)
        table = sheet.read(self.dir / "成品.xlsx")
        self.assertIn("和第 1 張的", table[2][5])
        self.assertEqual([row[2:4] for row in table if row[0] == "合計"], [[Decimal(200), "TWD"], [Decimal(3), "USD"]])
        before = (self.dir / "成品.xlsx").read_bytes()
        code, out = self.make(one)
        self.assertEqual((code, "已經有了" in out), (1, True))
        self.assertEqual((self.dir / "成品.xlsx").read_bytes(), before)
        self.assertEqual(self.make(out="x.txt")[0], 1)


class AlwaysAtHand(unittest.TestCase):
    """不看他用了哪些字，每個會話開頭列一次有哪些做法、檔案在哪；要不要用由她決定。"""
    setUp, tearDown, make, say = (getattr(test_xlwork1.HostFlow, name) for name in ("setUp", "tearDown", "make", "say"))
    NEEDS_IT = ("這兩份合約差在哪", "這疊發票幫我算總共多少", "把會議筆記整理成待辦",      # 舊字詞表抓得到的
                "幫我看新合約有沒有偷改條款", "這些單子加一加花了多少", "開會講了一堆，我接下來要幹嘛",  # 抓不到的
                "昨天那個 PR 合了沒", "那個開源專案最近有更新嗎", "git 狀態乾淨嗎")
    JUST_TALK = ("我的履歷改了，好緊張", "這份工作跟之前那份文件工作差別好大", "媽叫我把發票整理一下，好煩",  # 以前會多帶
                 "GitHub 首頁好醜", "他對感情不敢 commit 啦", "四月 April 要去日本", "這些菜跟昨天有什麼不一樣")

    def listed(self, prompt):
        return [name for name in (*xl_skills.WORK, xl_skills.GITHUB) if f"`{SKILLS}`" in prompt and f"  - {name}：" in prompt]

    def test_same_for_every_sentence_and_only_once(self):
        self.make()
        for n, text in enumerate((*self.NEEDS_IT, *self.JUST_TALK)):
            self.host.rotation.request(xl_host.MAIN_SESSION)
            self.say(f"a{n}", text)
            self.assertEqual(len(self.listed(self.brain.prompts[-1])), 4, text)
            self.say(f"b{n}", text)
            self.assertNotIn(xl_skills.HEAD, self.brain.prompts[-1], text)  # 同一個會話不重複

    def test_said_again_after_the_talk_was_condensed(self):
        self.make({"ok": True, "text": "好", "tools_called": [], "usage": {}},
                  {"ok": True, "text": "好", "tools_called": [], "usage": {}, "compaction": {"n": 1}},
                  {"ok": True, "text": "好", "tools_called": [], "usage": {}})
        for n in "123":
            self.say(n, "嗨")
        self.assertEqual([xl_skills.HEAD in prompt for prompt in self.brain.prompts], [True, False, True])

    def test_settings_choose_what_is_listed(self):
        self.make(ob_work_skills="off")
        self.say("1", "這兩版合約差在哪")
        self.assertEqual(self.listed(self.brain.prompts[0]), [xl_skills.GITHUB])
        xl_host.set_option(self.db, self.host.sender, "ob_github_skill", "off")
        self.host.rotation.request(xl_host.MAIN_SESSION)
        self.say("2", "看 commit 紀錄")
        self.assertNotIn(xl_skills.HEAD, self.brain.prompts[1])

    def test_paths_in_the_list_are_real(self):
        self.make()
        note = xl_skills.skills_note(self.host)
        self.assertIn(f"{{PY}} 是 `{xl_skills.python_exe()}`", note)
        self.assertLess(len(note), 600)
        for name in self.listed(note):
            self.assertTrue((SKILLS / name / "SKILL.md").is_file())
        with mock.patch.object(xl_skills, "ROOT", SKILLS / "沒有這裡"):
            self.assertEqual(xl_skills.skills_note(self.host), "")

    def test_deep_research_is_mentioned_when_it_is_off_too(self):
        """他要深入研究、那個開關卻關著：她要知道有這個東西，不是自己查完就算了。"""
        self.make()
        self.db.execute("CREATE TABLE IF NOT EXISTS owners (channel TEXT PRIMARY KEY, sender TEXT NOT NULL)")
        self.db.execute("CREATE TABLE research_preferences (channel TEXT NOT NULL, sender TEXT NOT NULL, enabled INTEGER NOT NULL, "
                        "PRIMARY KEY (channel, sender))")
        self.db.execute("INSERT OR REPLACE INTO owners VALUES ('line', 'U1')")
        self.assertEqual(xl_skills.deep_note(self.host), xl_skills.DEEP_OFF)
        self.db.execute("INSERT INTO research_preferences VALUES ('line', 'U1', 0)")
        self.assertEqual(xl_skills.deep_note(self.host), xl_skills.DEEP_OFF)
        self.db.execute("UPDATE research_preferences SET enabled=1")
        self.assertEqual(xl_skills.deep_note(self.host), xl_skills.DEEP)

    def test_the_python_that_prints(self):
        """xl-host 是 pythonw 開的；那支跑起來沒有輸出，她會以為沒跑成。"""
        self.make()
        with tempfile.TemporaryDirectory() as tmp:
            quiet = Path(tmp) / "pythonw.exe"
            with mock.patch.object(sys, "executable", str(quiet)):
                self.assertEqual(xl_skills.python_exe(), str(quiet))      # 旁邊沒有就照舊
                (Path(tmp) / "python.exe").touch()
                self.assertIn(str(Path(tmp) / "python.exe"), xl_skills.skills_note(self.host))


class Written(unittest.TestCase):
    def test_the_folder_line(self):
        line = "【回傳檔案】D:/她的/buddy-outbox/ab12cd34\n只收這些副檔名：.md"
        self.assertEqual(xl_skills.folder_of(line), ("D:\\她的\\buddy-outbox", "ab12cd34", "只收這些副檔名：.md"))
        self.assertEqual(xl_skills.folder_of(""), ("", "", ""))

    def test_names_and_no_rule_voice(self):
        for name in xl_skills.WORK:
            text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
            self.assertTrue(text.startswith(f"---\nname: {name}\ndescription: "), name)
            note = text.split("\n---\n")[-1].strip()
            self.assertTrue(note.startswith("【工具】") and len(note) < 1100, name)
            for word in ("不准", "禁止", "必須", "務必", "嚴禁", "不得", "一律", "妳"):
                self.assertNotIn(word, note + xl_skills.row(name), name)
        self.assertEqual(xl_skills.row("沒有這個"), "")
