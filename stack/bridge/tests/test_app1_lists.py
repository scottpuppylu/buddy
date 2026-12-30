"""寫死的通道名單都要認得手機 App 和電腦上的聊天頁，不然那邊的話會被當成別人的、收尾漏掉、或送到別的地方。

掃 stack/bridge 每一支 .py（不含 tests）：
- 名單（tuple／list／set／dict 的鍵、SQL 的 channel IN (...)）裡有 "discord" 的，一定也要有 "app"；
- 名單裡有 "app" 的，一定也要有 "web"；
- 拿通道名和 "discord"、"app" 比的地方，一定是下面 ONLY_DISCORD、ONLY_APP 寫過理由的。
新加的名單沒放、也沒在這裡寫理由，這個測試就會叫。
"""
import ast
import re
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
SQL_IS = re.compile(r"channel\s*(?:=|!=|<>)\s*'discord'")
SQL_IN = re.compile(r"\bIN\s*\(([^()?]*'discord'[^()?]*)\)", re.IGNORECASE)

# (檔名, 名單內容) → 為什麼不放 app
LISTS = {
    ("app.py", "discord"): "/health 的回傳欄位，不是名單",
    ("line_schedule.py", "discord"): "只送 Discord 時的去處（App 的去處另外一層）",
    ("line_idle.py", "discord"): "查不到去處時的預設；平常照設定（App、Discord）",
    ("xl_test_inbound.py", "discord,line"): "測試輪的指令列工具",
}
# (檔名, 名單內容) → 認得 app、為什麼不放 web
NO_WEB = {}
# 檔名 → 為什麼這裡只認 App
ONLY_APP = {
    "app.py": "App 自己的說明、重開補話、交給大腦（聊天頁各有自己的一行，就在旁邊）",
    "app_past.py": "收件匣的編號只有 App 有",
    "app_tasks.py": "收件匣的編號只有 App 有",
    "reply_pacing.py": "App 的按鈕編號（聊天頁的在下一行）",
    "xl_host.py": "手機房間的動作清單，只有手機會報",
}
# 檔名 → 為什麼這裡只認 Discord
ONLY_DISCORD = {
    "app.py": "Discord 才有的：bot token、頻道、#設定 的卡片、打字殘影和原生語音",
    "discord_outbox.py": "Discord 的暫存區，他在 Discord 說話才帶出",
    "line_cooldown.py": "主人是誰從配對過的 Discord 來；App 是同一個人",
    "line_schedule.py": "提醒的來源欄只分 Discord 和其他（到點照設定頁的去處送）",
    "notify_route.py": "只送 Discord 時的去處、Discord 登記了沒",
    "reply_pacing.py": "Discord 有很多頻道，要同一個頻道才併；App 只有一個",
    "schedule_host.py": "主人是誰從配對過的 Discord 來；App 是同一個人",
    "xl_host.py": "主人是誰從配對過的 Discord 來；App 是同一個人",
    "xl_test_inbound.py": "測試工具",
    "xl_work.py": "只有 Discord 會回訊息編號；App 用收件匣的 seq",
}


def names(node):
    """名單裡的字串；不是名單回 None。"""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        parts = node.elts
    elif isinstance(node, ast.Dict):
        parts = [k for k in node.keys if k is not None]
    else:
        return None
    return {p.value for p in parts if isinstance(p, ast.Constant) and isinstance(p.value, str)}


def scan():
    """(名單, 比較)：[(檔名, 行號, 名單)]、{"discord"／"app": [(檔名, 行號)]}。"""
    lists, compares = [], {"discord": [], "app": []}
    for path in sorted(BRIDGE.glob("*.py")):
        if path.name.startswith(("discord_", "ui_discord")) and path.name != "discord_outbox.py":
            continue  # 整支就是 Discord 的
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            found = names(node)
            if found and found & {"discord", "app"} and len(found) + ("discord" in found) > 1 and found <= {"discord", "line", "pet", "ig", "app", "web", "test", "both"}:
                lists.append((path.name, node.lineno, found))
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                compares["discord"] += [(path.name, node.lineno)] * len(SQL_IS.findall(node.value))
                for hit in SQL_IN.findall(node.value):
                    lists.append((path.name, node.lineno, set(re.findall(r"'([a-z]+)'", hit))))
            if isinstance(node, ast.Compare) and any(isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in node.ops):
                for side in (node.left, *node.comparators):
                    if isinstance(side, ast.Constant) and side.value in ("discord", "app"):
                        compares[side.value].append((path.name, node.lineno))
    return lists, compares


class Lists(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lists, cls.compares = scan()

    def test_every_channel_list_knows_the_app(self):
        missing = [f"{name}:{line} {sorted(found)}" for name, line, found in self.lists
                   if "app" not in found and (name, ",".join(sorted(found))) not in LISTS]
        self.assertEqual(missing, [], "這些名單沒有 app；要放進去，或在 LISTS 寫理由")

    def test_every_list_that_knows_the_app_knows_the_page(self):
        missing = [f"{name}:{line} {sorted(found)}" for name, line, found in self.lists
                   if "app" in found and "web" not in found and (name, ",".join(sorted(found))) not in NO_WEB]
        self.assertEqual(missing, [], "這些名單認得 app、沒有 web（電腦上的聊天頁）；要放進去，或在 NO_WEB 寫理由")

    def test_discord_only_places_have_a_reason(self):
        for only, reasons in (("discord", ONLY_DISCORD), ("app", ONLY_APP)):
            missing = [f"{name}:{line}" for name, line in self.compares[only] if name not in reasons]
            self.assertEqual(missing, [], f"這些地方只認 {only}；別的入口也要收，或在上面寫理由")

    def test_the_reasons_are_still_needed(self):
        seen = {(name, ",".join(sorted(found))) for name, _, found in self.lists if "app" not in found}
        self.assertEqual(sorted(set(LISTS) - seen), [], "這些例外已經不存在，拿掉")
        seen = {(name, ",".join(sorted(found))) for name, _, found in self.lists if "app" in found and "web" not in found}
        self.assertEqual(sorted(set(NO_WEB) - seen), [])
        for only, reasons in (("discord", ONLY_DISCORD), ("app", ONLY_APP)):
            self.assertEqual(sorted({name for name in reasons if (BRIDGE / name).is_file()} - {name for name, _ in self.compares[only]}), [])  # 沒裝外掛時少幾支檔

    def test_a_new_list_without_the_page_is_caught(self):
        """掃描真的看得到各種寫法（tuple、dict 的鍵、SQL）。"""
        for name in ("app.py", "transport.py", "line_control_status.py", "xl_turn.py", "reply_pacing.py", "proactive_voice.py"):
            self.assertTrue([1 for path, _, found in self.lists if path == name and {"app", "web"} <= found], name)

    def test_the_scan_sees_the_known_lists(self):
        known = {name for name, _, found in self.lists if "app" in found}
        for name in ("xl_host.py", "xl_after.py", "xl_scene.py", "xl_turn.py", "reply_pacing.py", "transport.py",
                     "line_authz.py", "last_heard.py", "line_pet_worker.py", "line_control_status.py", "app.py"):
            self.assertIn(name, known)


class Behaviour(unittest.TestCase):
    """名單放進去以後，真的照那樣走。"""

    def test_xl_host_takes_app_messages_as_his(self):
        import xl_host
        self.assertIn("app", xl_host.CHANNELS)
        self.assertEqual(xl_host.CHANNEL_MAX_CHARS["app"], xl_host.CHANNEL_MAX_CHARS["discord"])

    def test_the_app_is_never_sent_through_line(self):
        import transport
        channel = type("C", (), {"name": "app", "token": "", "owner": ""})()
        self.assertIsInstance(transport.for_channel(channel), transport.AppTransport)
        self.assertTrue(transport.caps("app").brain)
        self.assertEqual(transport.home_name("app"), "line")  # 和 Discord 同一份設定

    def test_app_has_no_webhook(self):
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn('or name != "ig":', source)  # 只剩 ig 有 webhook（外面進不來）；app、discord、line 都沒有


if __name__ == "__main__":
    unittest.main()
