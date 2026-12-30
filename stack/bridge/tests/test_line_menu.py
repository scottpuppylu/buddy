"""LINE rich menu 與選單卡片的單元測試。

執行（在 repo 根）：

    python -I -m unittest discover -s stack/bridge/tests -p test_line_menu.py

只用標準庫；Pillow 只用來額外檢查預覽圖可以開啟（沒有 Pillow 時跳過）。
"""

import json
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
REPO = BRIDGE.parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import her_name  # noqa: E402
import line_menu  # noqa: E402
import ob_brain  # noqa: E402


def postbacks(node, found=None):
    """遞迴收集 Flex／quickReply 內所有 postback action。"""
    if found is None:
        found = []
    if isinstance(node, dict):
        if node.get("type") == "postback" or node.get("type") == "action":
            action = node.get("action", node) if node.get("type") == "action" else node
            if isinstance(action, dict) and action.get("type") == "postback":
                found.append(action)
        for value in node.values():
            postbacks(value, found)
    elif isinstance(node, list):
        for value in node:
            postbacks(value, found)
    return found


class MenuCardTest(unittest.TestCase):
    def commands_in(self, card):
        return {action["data"].removeprefix(line_menu.POSTBACK_PREFIX)
                for action in postbacks(card)}

    def test_main_menu_has_every_feature(self):
        card = line_menu.main_menu_card()
        commands = self.commands_in(card)
        for _, command in line_menu.MENU_ACTIONS:
            self.assertIn(command, commands)
        for command in ("/ui remind", "/ui alert", "/ui morning", "/ui notify", "/ui voice",
                        line_menu.MEMORY_PANEL, line_menu.DEEP_PANEL, line_menu.MODELS_PANEL,
                        line_menu.DSH_PANEL, line_menu.TASK_PANEL,
                        line_menu.HELP_PANEL):
            self.assertIn(command, commands)
        for command in commands:
            self.assertIsNotNone(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command), command)
        self.assertTrue(card["altText"])
        self.assertIsInstance(json.dumps(card, ensure_ascii=False), str)

    def test_dsh_card_says_she_chats_and_only_computer_work_goes_to_dsh(self):
        for enabled in (True, False):
            dumped = json.dumps(line_menu.dsh_card(True, enabled, None, "deepseek-flash"), ensure_ascii=False)
            self.assertIn(her_name.HER + "照常聊天", dumped)
            self.assertNotIn("一般訊息會交給", dumped)

    def test_dsh_card_has_task_button(self):
        card = line_menu.dsh_card(True, True, "line-abc", "deepseek-flash")
        commands = self.commands_in(card)
        self.assertIn(line_menu.TASK_PANEL, commands)
        dumped = json.dumps(card, ensure_ascii=False)
        self.assertIn("交辦工作", dumped)
        self.assertNotIn("新工作階段", dumped)
        self.assertNotIn("/dsh new", dumped)


    def test_help_text_mentions_actions(self):
        text = line_menu.help_text()
        self.assertIn("交辦工作", text)
        self.assertIn("不用打指令", text)
        for label in ("她的大腦", "思考程度", "記憶", "工作模式", "說明"):
            self.assertIn(label, text)
        for gone in ("電腦控制", "新工作階段", "忘記記憶"):
            self.assertNotIn(gone, text)


class PostbackPromptTest(unittest.TestCase):
    def test_accepts_known_commands(self):
        for command in line_menu.PANEL_COMMANDS + line_menu.CONTROL_COMMANDS:
            self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command), command)

    def test_accepts_commands_with_argument(self):
        for command in ("/model gpt-x", "/models 2", "/memory 咖啡", "/memory search 茶",
                        "/reasoning high gpt-x", "/task"):
            self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command), command)

    def test_rejects_unknown_or_unprefixed(self):
        self.assertIsNone(line_menu.postback_prompt("/delete everything"))
        self.assertIsNone(line_menu.postback_prompt("buddy:/nope"))
        self.assertIsNone(line_menu.postback_prompt("hello"))
        self.assertIsNone(line_menu.postback_prompt(""))
        self.assertIsNone(line_menu.postback_prompt(None))
        self.assertIsNone(line_menu.postback_prompt("buddy:"))

    def test_legacy_slash_commands_still_exist(self):
        self.assertEqual(line_menu.DSH_PANEL, "/dsh")
        self.assertEqual(line_menu.MEMORY_PANEL, "/memory")
        self.assertEqual(line_menu.REASONING_PANEL, "/reasoning")
        for name in ("brain_card", "memory_card", "dsh_card"):
            self.assertTrue(callable(getattr(line_menu, name)))
        # 電腦控制、新工作階段、忘記記憶都從 LINE 使用者面移除。
        for gone in ("PC_PANEL", "PC_COMMANDS", "PC_ON", "PC_OFF", "DSH_NEW", "pc_card"):
            self.assertFalse(hasattr(line_menu, gone), gone)

    def test_memory_card_has_content_buttons(self):
        card = line_menu.memory_card(3, 1, 1, 1, ["[abc] 喜歡無糖綠茶"])
        commands = {action["data"].removeprefix(line_menu.POSTBACK_PREFIX) for action in postbacks(card)}
        for command in ("/memory search", "/memory remember"):
            self.assertIn(command, commands)
        self.assertNotIn("/memory forget", commands)
        footer = card["contents"]["footer"]["contents"]
        self.assertEqual(len(footer), 2)
        self.assertEqual(sum(len(row["contents"]) for row in footer), 4)


class AppWhitelistTest(unittest.TestCase):
    def test_app_dispatches_menu_commands(self):
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        for name in ("MENU_PANEL", "MORE_PANEL", "HELP_PANEL", "main_menu_card", "line_panels.handle",
                     "help_text"):
            self.assertIn(name, source)

    def test_app_uses_pending_functions_from_line_menu(self):
        # pending 純函式在 line_menu，app.py 不得 import 已刪除的 input_flow。
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        for name in ("line_menu.set_pending", "line_menu.pop_pending", "line_menu.clear_pending",
                     "line_menu.TASK_PANEL", "line_menu.pending_prompt"):
            self.assertIn(name, source)
        self.assertNotIn("import input_flow", source)

    def test_app_has_no_pc_or_host_entry(self):
        # LINE 不再有獨立的電腦控制入口，也不從 LINE 走 Open WebUI 的 host（PC 終端）路徑。
        # 目的只對準「把對話交給 Open WebUI 的 PC 終端」：舊碼是 webui.answer(..., host=, allow_host=)
        # 和 webui.host_terminal／host_online。大腦 xl_channel.HttpHost 的參數名也叫 host，那不是 PC 入口，不擋。
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        for gone in ("pc_card", "PCControlClosed", "pc_is_enabled", "pc_allowed",
                     "apply_pc_switch", "host_online", "stop_host_chat", "allow_host",
                     "host_terminal"):
            self.assertNotIn(gone, source, gone)
        self.assertEqual(webui_host_calls(source), [])
        commands = (BRIDGE / "xl_commands.py").read_text(encoding="utf-8")
        self.assertIn("line_menu.peek_pending", commands)  # 等下一句改由收發站看

    def test_host_entry_check_targets_only_webui_pc_terminal(self):
        # 不誤擋反例：大腦的 host 參數、別的物件的 host=、字串裡的字都不算 PC 入口。
        allowed = (
            "runtime = pet_runtime(db, webui, ch, host=xl_channel.HttpHost(http))",
            "def pet_runtime(db, webui, channel, host=None): pass",
            "server = uvicorn.Config(app, host='127.0.0.1', port=18791)",
            "text = await xl_pet.ask(host, sender, situation, menu=True)",
            "note = 'webui.answer(host=True) 已移除'",
        )
        for code in allowed:
            self.assertEqual(webui_host_calls(code), [], code)
        # 真的要擋的：把對話交給 Open WebUI 的 PC 終端。
        blocked = (
            "answer = await webui.answer(cid, t, p, False, save, model=m, host=host)",
            "await self.webui.answer(None, t, p, False, save, model=m, allow_host=ok)",
        )
        for code in blocked:
            self.assertTrue(webui_host_calls(code), code)

    def test_prompts_do_not_require_slash(self):
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn("不用打指令", source)
        for stale in ("請輸入內容：/memory remember", "用法：/memory forget",
                      "傳 /memory 看最近的記憶", "請輸入內容：要搜尋的關鍵字"):
            self.assertNotIn(stale, source)

    def test_app_still_imports_its_companions(self):
        # 確認 app.py 原本的合作模組都還在。
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        for module in ("import line_context", "import line_menu", "from dsh import", "from xl_base import"):
            self.assertIn(module, source)


def webui_host_calls(source):
    """找出呼叫 Open WebUI（webui.xxx(...) 或 self.webui.xxx(...)）時帶 host=／allow_host= 的行號。"""
    import ast
    hits = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        base = node.func.value
        name = base.id if isinstance(base, ast.Name) else base.attr if isinstance(base, ast.Attribute) else ""
        if name == "webui" and any(k.arg in ("host", "allow_host") for k in node.keywords):
            hits.append(node.lineno)
    return hits


class TextCleanupTest(unittest.TestCase):
    """按鈕流程看得到的文案不得教使用者打 slash。"""

    def test_memory_card_does_not_teach_slash(self):
        card = line_menu.memory_card(3, 1, 1, 1, ["[abc12345] 喜歡無糖綠茶"])
        body = json.dumps(card["contents"]["body"], ensure_ascii=False)
        self.assertNotIn("/memory", body)
        self.assertNotIn("/memory", card["altText"])
        self.assertIn("按下後直接輸入內容", body)
        dumped = body + card["altText"] + json.dumps(card, ensure_ascii=False)
        for label in ("搜尋記憶", "記住內容"):
            self.assertIn(label, dumped)
        self.assertNotIn("忘記記憶", dumped)
        self.assertNotIn("/memory forget", dumped)


class PendingFlowTest(unittest.TestCase):
    """內容型按鈕的一次性 pending（純函式、記憶體、TTL 300 秒）。"""

    def setUp(self):
        line_menu.reset_pending()

    def tearDown(self):
        line_menu.reset_pending()

    def test_one_shot(self):
        line_menu.set_pending("line", "u1", "remember")
        self.assertEqual(line_menu.pop_pending("line", "u1"), "remember")
        self.assertIsNone(line_menu.pop_pending("line", "u1"))

    def test_ttl_expiry(self):
        ttl = line_menu.PENDING_TTL
        self.assertEqual(ttl, 300.0)
        line_menu.set_pending("line", "u1", "search", now=1000.0, ttl=ttl)
        self.assertIsNone(line_menu.pop_pending("line", "u1", now=1000.0 + ttl))
        line_menu.set_pending("line", "u1", "search", now=1000.0, ttl=ttl)
        self.assertEqual(line_menu.pop_pending("line", "u1", now=1000.0 + ttl - 0.1), "search")

    def test_keys_are_isolated(self):
        line_menu.set_pending("line", "alice", "search")
        line_menu.set_pending("line", "bob", "task")
        line_menu.set_pending("other", "alice", "remember")
        self.assertEqual(line_menu.pop_pending("line", "alice"), "search")
        self.assertEqual(line_menu.pop_pending("line", "bob"), "task")
        self.assertEqual(line_menu.pop_pending("other", "alice"), "remember")
        self.assertIsNone(line_menu.pop_pending("line", "carol"))

    def test_clear_discards_pending(self):
        line_menu.set_pending("line", "u1", "remember")
        line_menu.clear_pending("line", "u1")
        self.assertIsNone(line_menu.pop_pending("line", "u1"))

    def test_unknown_action_is_rejected(self):
        with self.assertRaises(ValueError):
            line_menu.set_pending("line", "u1", "delete_everything")

    def test_aliases_and_prompts_do_not_ask_for_slash(self):
        for word, action in (("remember", "remember"), ("記住", "remember"),
                             ("search", "search"), ("搜尋", "search")):
            self.assertEqual(line_menu.pending_action(word), action)
        self.assertIsNone(line_menu.pending_action("nope"))
        for gone in ("forget", "忘記", "刪除"):
            self.assertIsNone(line_menu.pending_action(gone), gone)
        self.assertEqual(line_menu.pending_prompt("task"),
                         "請直接輸入要交辦的內容；要動電腦的，先開工作模式。")
        for action in line_menu.PENDING_ACTIONS:
            prompt = line_menu.pending_prompt(action)
            self.assertIn("直接輸入", prompt)
            self.assertNotIn("/", prompt, prompt)
        self.assertIn(line_menu.TASK_PANEL, line_menu.PANEL_COMMANDS)

def card_texts(node, found=None):
    """遞迴收集 Flex 卡片內所有 text 字串（不含 postback data）。"""
    if found is None:
        found = []
    if isinstance(node, dict):
        text = node.get("text")
        if isinstance(text, str):
            found.append(text)
        for value in node.values():
            card_texts(value, found)
    elif isinstance(node, list):
        for value in node:
            card_texts(value, found)
    return found


class DshSwitchCardTest(unittest.TestCase):
    """LINE 端 DSH 模型與努力切換卡片。"""

    def commands_in(self, card):
        return {action["data"].removeprefix(line_menu.POSTBACK_PREFIX)
                for action in postbacks(card)}

    def test_switch_panels_are_whitelisted_with_arguments(self):
        for command in line_menu.DSH_SWITCH_PANELS:
            self.assertIn(command, line_menu.PANEL_COMMANDS)
            self.assertIn(command, line_menu.DSH_COMMANDS)
            self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command),
                             command)
        for command in ("/dsh-model deepseek-v4-pro", "/dsh-effort low", "/dsh-effort max"):
            self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command),
                             command)
        # 原本四個 DSH 指令保留，再加上兩個切換 panel。
        self.assertEqual(len(line_menu.DSH_COMMANDS), 6)
        for legacy in ("/dsh", "/dsh on", "/dsh off", "/dsh reload"):
            self.assertIn(legacy, line_menu.DSH_COMMANDS)
        self.assertNotIn("/dsh new", line_menu.DSH_COMMANDS)

    def test_brain_cards_list_models_and_efforts_and_mark_the_current_ones(self):
        state = ob_brain.panel_state({"anthropic": True, "deepseek": False})
        card = line_menu.brain_card(state)
        commands = self.commands_in(card)
        for model in ob_brain.MODELS:
            self.assertIn(f"/model {model}", commands)
        for effort in ("low", "medium", "high"):
            self.assertIn(f"/reasoning {effort}", commands)
        for gone in ("off", "xhigh", "max"):  # Claude 的力道是低、中、高三種，不列「關」
            self.assertNotIn(f"/reasoning {gone}", commands)
        marked = [action["label"] for action in postbacks(card) if action["label"].startswith("✓")]
        self.assertEqual(marked, ["✓ Claude Haiku 5.5", "✓ 思考高"])
        texts = " ".join(card_texts(card))
        self.assertIn("Haiku 的 17 倍", texts)
        self.assertIn("要先存金鑰", texts)
        self.assertNotIn("sonnet-5-5", json.dumps(card))
        for command in commands:
            self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command), command)

    def test_brain_card_shows_what_happened(self):
        state = ob_brain.panel_state()
        state["problem"] = "換成 X 沒有成功"
        texts = card_texts(line_menu.brain_card(state, "她的大腦：改好了"))
        self.assertIn("換成 X 沒有成功", texts)
        self.assertIn("她的大腦：改好了", texts)
        self.assertNotIn("要先存金鑰", " ".join(texts))  # 讀不到金鑰狀態不當成沒有

    def test_deep_research_is_last_on_the_menu(self):
        self.assertEqual(line_menu.MENU_ACTIONS[-1][1], line_menu.DEEP_PANEL)
        self.assertNotIn("深度研究", line_menu.main_menu_card()["altText"])

    def test_dsh_card_shows_her_model(self):
        card = line_menu.dsh_card(True, True, "line-abc", ob_brain.line())
        commands = self.commands_in(card)
        for command in ("/models", line_menu.DSH_PANEL, line_menu.TASK_PANEL):
            self.assertIn(command, commands)
        self.assertIn("Claude Haiku 5.5（思考程度高）", " ".join(card_texts(card)))
        offline = " ".join(card_texts(line_menu.dsh_card(False, True, None, "x", error="RuntimeError: boom")))
        self.assertIn("離線", offline)
        self.assertIn("boom", offline)

    def test_cards_avoid_slash_guidance_and_serialize(self):
        for card in (line_menu.dsh_card(True, False, None, "deepseek-flash"),
                     line_menu.brain_card(ob_brain.panel_state())):
            self.assertIsInstance(json.dumps(card, ensure_ascii=False), str)
            self.assertNotIn("/", card["altText"])
            visible = " ".join(card_texts(card))
            for slash in ("/dsh-model", "/dsh-effort", "/models", "/model", "/task"):
                self.assertNotIn(slash, visible)


if __name__ == "__main__":
    unittest.main()
