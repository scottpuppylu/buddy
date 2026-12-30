"""

「他回了沒」要看全部入口（line_heartbeat 主動找人改看 last_heard.last_any）。這裡只做兩件事：
1. 拿掉修正（last_any 退回只看 jobs）時，test_g3a2_host_back 的回歸測試要變紅 —— 證明那組測試真的在守。
2. 「他最後一次傳」的查法只能出現在下表這幾處；新增一處（例如邀約帳自己寫 SQL）測試就紅，
   要先決定它該用 last_any（全部入口）還是只看手機通道，再登記進 READ_POINTS。

讀取點表（決定寫在 READ_POINTS 的值）。
"""
import ast
import re
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]

# (檔名, 函式) → 決定。查法 = 對 jobs 表取 received_at 的最大值／最近幾筆，或封存裡他最後一句。
READ_POINTS = {
    ("last_heard.py", "from_jobs"): "共用：LINE＋Discord（jobs）。last_any 和桌寵（app.pet_runtime）都走這裡",
    ("last_heard.py", "from_archive"): "共用：封存（網頁、桌寵）。只給 last_any 用",
    ("line_control_status.py", "light_line"): "保留：設定頁「LINE 收發」燈號顯示該通道多久前收過訊息，是通道健康，不是他回了沒",
    ("discord_outbox.py", "_spoke_after"): "保留：Discord 暫存答案要等他在 Discord 說話才補送，本來就只看該通道",
    ("reply_pacing.py", "previous_at"): "保留：同一聊天室回覆節奏（前一句離這則幾秒），只看該通道",
    ("reply_pacing.py", "quote_features"): "保留：同一聊天室引用回覆的特徵，只看該通道",
}
# 呼叫端：誰在用「他最後一次傳」
# 心跳寫手、舊主動找你（due／write）已刪；桌寵改呼叫 last_heard.from_jobs（不再兩份 SQL）
CALLERS = {
    ("app.py", "pet_runtime"): "last_heard.from_jobs",  # 桌寵「剛用手機傳」（PetRuntime.last_line）
    ("xl_idle.py", "his_doing"): "last_heard.last_any",  # 閒時事實：他多久沒出現
    ("xl_idle.py", "settle_invites"): "last_heard.last_any",  # 邀約帳：他之後有沒有回
    ("xl_idle.py", "_new_lines"): "last_heard.last_any",  # 醒來：上次之後他有沒有跟她說過話
}

QUERY = re.compile(r"max\(\s*received_at\s*\)\s+from\s+jobs|select\s+received_at\s+from\s+jobs"
                   r"|max\(\s*a\.ts\s*\)\s+from\s+archive", re.IGNORECASE)
CALL = re.compile(r"\b(last_heard\.last_any|last_heard\.from_jobs|line_heartbeat\.last_from_him|"
                  r"line_reachout\.last_from_him)\s*\(")


def _sources():
    for path in sorted(BRIDGE.glob("*.py")):
        yield path, path.read_text(encoding="utf-8")


def _owner(tree, line):
    best = None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.lineno <= line <= node.end_lineno:
            if best is None or node.lineno > best.lineno:
                best = node
    return best.name if best else "<module>"


def _find(pattern):
    found = {}
    for path, text in _sources():
        if not pattern.search(text):
            continue
        tree = ast.parse(text)
        for number, line in enumerate(text.splitlines(), 1):
            for match in pattern.finditer(line):
                found.setdefault((path.name, _owner(tree, number)), set()).add(match.group(0))
    return found


class ReadPointGrepTests(unittest.TestCase):
    def test_only_listed_places_query_his_last_message(self):
        found = set(_find(QUERY))
        self.assertEqual(found, set(READ_POINTS),
                         "「他最後一次傳」多了或少了讀取點：先決定用 last_any 還是只看手機，再登記 READ_POINTS")

    def test_callers_listed(self):
        found = {key: sorted(calls)[0].rstrip("( ").strip() for key, calls in _find(CALL).items()}
        found.pop(("last_heard.py", "last_any"), None)  # last_any 自己呼叫 from_jobs
        self.assertEqual(found, CALLERS)

    def test_heartbeat_and_reachout_use_all_entries(self):
        """閒時會話（取代心跳／主動找你）的「多久沒傳」「他回了沒」只能看 last_any（全部入口）。"""
        for key, call in CALLERS.items():
            if key[0] == "xl_idle.py":
                self.assertEqual(call, "last_heard.last_any", key)


class E0FixIsGuardedTests(unittest.TestCase):
    """把修正拿掉（last_any 只看 jobs），test_g3a2_host_back 的 LastHeardTests 一定要有測試變紅。"""

    def _run(self):
        import test_g3a2_host_back as g3a2  # noqa: PLC0415
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(g3a2.LastHeardTests)
        result = unittest.TestResult()
        suite.run(result)
        return result

    def test_g3a2_tests_pass_with_fix(self):
        result = self._run()
        self.assertTrue(result.wasSuccessful(), [str(f[0]) for f in result.failures + result.errors])

    def test_g3a2_tests_go_red_without_fix(self):
        import last_heard  # noqa: PLC0415

        def jobs_only(db, sender, now=None):  # 修正前的樣子：只看 LINE／Discord
            return last_heard.from_jobs(db, sender)

        with mock.patch.object(last_heard, "last_any", jobs_only):
            result = self._run()
        broken = [str(item[0]) for item in result.failures + result.errors]
        self.assertGreaterEqual(len(broken), 3, broken)
        # 心跳那條（web_message_counts_as_chatting_for_heartbeat）隨心跳寫手刪掉；桌寵訊息算他說話這條還在
        self.assertTrue(any("pet_message_counts" in name for name in broken), broken)


if __name__ == "__main__":
    unittest.main()
