"""
- Discord：/memory manage → 下拉選一條 → 修改／失效（修改、失效、丟掉、還原先問一次），待確認記下／丟掉，最近變更還原；
  刪除 14 天後會清原文（line_nightly.purge_trash），Discord 不開，打 /memory del 只給失效；
  真的做走 line_web_panel.act（app.discord_memory），這裡用假的 hooks 驗、不連 Open WebUI、不叫模型。
- 桌寵：右鍵「記憶管理」開設定窗口的「🧠 記憶」頁（tab=mem）。
- 有下拉選單時說明文字不再列同一批（ui_discord.without_select_rows）。"""
import asyncio
import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discord_routes as R  # noqa: E402
import her_name  # noqa: E402
import line_menu  # noqa: E402
import line_pet_worker as W  # noqa: E402
import transport  # noqa: E402
import ui_discord  # noqa: E402

SEVEN = {"memory_del", "memory_edit", "memory_invalid", "memory_undo", "memory_held_keep", "memory_held_drop",
         "remember"}
ITEM = {"id": "abcd1234-0000-4000-8000-000000000001", "text": "我不吃香菜", "kind": "健康", "since": "12/01"}
OTHER = {"id": "ffff9999-0000-4000-8000-000000000002", "text": "喜歡拉麵", "kind": "喜好", "since": "11/30"}
HELD = {"id": 7, "text": "下週要去高雄", "reason": "像是新的計畫", "at": "12/05", "quote": "我下週要去高雄"}
EVENTS = [{"id": 3, "undo": True, "label": "刪除", "text": "喜歡壽司", "when": "12/04"},
          {"id": 4, "undo": False, "label": "新增", "text": "已經還原過", "when": "12/03"}]
DATA = {"items": [ITEM, OTHER], "held": [HELD], "events": EVENTS}


def plan(argument, data=DATA):
    step = R.memory_step(argument)
    return R.memory_plan(step, data)


def commands(card):
    text, buttons = transport.card_parts(card)
    return text, [b.value for b in buttons if b.kind == "command"]


class SevenOps(unittest.TestCase):
    def test_same_seven_ops_everywhere(self):
        self.assertEqual(set(R.MEMORY_OPS.values()) | {"remember", "memory_del"}, SEVEN)  # Discord 不開 memory_del
        web = (BRIDGE / "line_web_panel.py").read_text(encoding="utf-8")
        control = (BRIDGE / "line_control_page.py").read_text(encoding="utf-8")
        for op in SEVEN:
            self.assertIn(f'op == "{op}"', web, op)  # act 真的會做
            self.assertIn(f'act("{op}"' if op != "remember" else 'save("remember","remember"', control, op)

    def test_confirm_text_same_as_web(self):
        page = (BRIDGE / "line_control_page.py").read_text(encoding="utf-8").replace("{her}", her_name.HER)
        for sub in ("invalid", "undo"):
            self.assertIn(R.MEMORY_ASK[sub], page, sub)


class Step(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(R.memory_step("invalid abcd1234 ok"),
                         {"sub": "invalid", "ident": "abcd1234", "rest": "ok", "ok": True})
        self.assertEqual(R.memory_step("edit abcd1234 我對花生過敏")["rest"], "我對花生過敏")
        self.assertEqual(R.memory_step("管理")["sub"], "manage")
        self.assertEqual(R.memory_step("忘記")["sub"], "manage")
        for other in ("", "remember 我不吃香菜", "蝦子", "search 拉麵"):  # 交回原本的 /memory 卡
            self.assertIsNone(R.memory_step(other), other)


class Plan(unittest.TestCase):
    def test_manage_lists_rows_as_select(self):
        kind, card = plan("manage")
        self.assertEqual(kind, "show")
        picks = [command for _, command, _ in ui_discord.select_items(card)]
        self.assertEqual(picks, ["/memory pick abcd1234", "/memory pick ffff9999"])
        text, buttons = commands(card)
        self.assertIn("共 2 條", text)
        self.assertEqual(buttons[-3:], ["/memory held", "/memory changes", "/memory remember"])
        # 有 select 時說明文字不再列同一批記憶
        bare, _ = transport.card_parts(ui_discord.without_select_rows(card))
        self.assertNotIn("我不吃香菜", bare)
        self.assertIn("我不吃香菜", text)

    def test_manage_caps_rows(self):
        many = [{"id": f"{i:08d}-x", "text": f"第 {i} 條"} for i in range(40)]
        _, card = plan("manage", {"items": many})
        self.assertEqual(len(ui_discord.select_items(card)), R.MEMORY_ROWS)

    def test_pick_offers_three_actions(self):
        _, card = plan("pick abcd1234")
        text, buttons = commands(card)
        self.assertIn("我不吃香菜", text)
        self.assertEqual(buttons, ["/memory edit abcd1234", "/memory invalid abcd1234", R.MEMORY_HOME])

    def test_invalid_asks_first(self):
        for sub, op in (("invalid", "memory_invalid"),):
            kind, card = plan(f"{sub} abcd1234")
            self.assertEqual(kind, "show")
            text, buttons = commands(card)
            self.assertIn(R.MEMORY_ASK[sub], text)
            self.assertEqual(buttons, [f"/memory {sub} abcd1234 ok", "/memory pick abcd1234"])
            self.assertEqual(plan(f"{sub} abcd1234 ok"), ("do", op, ITEM["id"]))

    def test_edit(self):
        kind, card = plan("edit abcd1234")
        self.assertEqual(kind, "show")
        self.assertIn("/memory edit abcd1234 ", commands(card)[0])
        self.assertEqual(plan("edit abcd1234 ok 我對花生過敏"),
                         ("do", "memory_edit", {"id": ITEM["id"], "text": "我對花生過敏"}))

    def test_held_keep_drop(self):
        _, card = plan("held")
        self.assertEqual([c for _, c, _ in ui_discord.select_items(card)], ["/memory hpick 7"])
        _, card = plan("hpick 7")
        text, buttons = commands(card)
        self.assertIn("我下週要去高雄", text)
        self.assertEqual(buttons[:2], ["/memory keep 7", "/memory drop 7"])
        self.assertEqual(plan("keep 7"), ("do", "memory_held_keep", 7))  # 記下不用問
        self.assertEqual(plan("drop 7")[0], "show")  # 丟掉先問
        self.assertEqual(plan("drop 7 ok"), ("do", "memory_held_drop", 7))

    def test_changes_and_undo(self):
        _, card = plan("changes")
        self.assertEqual([c for _, c, _ in ui_discord.select_items(card)], ["/memory undo 3"])  # 不能還原的不列
        kind, card = plan("undo 3")
        self.assertEqual(kind, "show")
        self.assertIn(R.MEMORY_ASK["undo"], commands(card)[0])
        self.assertEqual(plan("undo 3 ok"), ("do", "memory_undo", 3))
        self.assertEqual(plan("undo 4 ok")[0], "show")  # 不能還原的那筆不做

    def test_missing_or_ambiguous_does_nothing(self):
        twins = {"items": [{"id": "abcd0001", "text": "a"}, {"id": "abcd0002", "text": "b"}]}
        for argument, data in (("invalid zzzz ok", DATA), ("invalid abcd ok", twins), ("keep 99", DATA), ("undo 99 ok", DATA),
                               ("pick", DATA)):
            self.assertEqual(plan(argument, data)[0], "show", argument)

    def test_all_commands_are_postbacks_discord_accepts(self):
        for argument in ("manage", "pick abcd1234", "del abcd1234", "edit abcd1234 我對花生過敏", "held", "hpick 7", "drop 7", "changes", "undo 3"):
            _, card = plan(argument)
            for command in commands(card)[1] + [c for _, c, _ in ui_discord.select_items(card)]:
                self.assertEqual(line_menu.postback_prompt(line_menu.POSTBACK_PREFIX + command), command)


class EntryAndDone(unittest.TestCase):
    def test_entry_adds_manage_button_without_touching_original(self):
        card = {"type": "flex", "altText": "記憶", "contents": {"type": "bubble", "footer": {
            "type": "box", "layout": "vertical", "contents": [
                {"type": "button", "action": line_menu.postback("🧠 記住", "/memory remember")}]}}}
        before = copy.deepcopy(card)
        out = R.memory_entry(card)
        self.assertEqual(card, before)
        self.assertEqual(commands(out)[1], ["/memory remember", R.MEMORY_HOME])
        self.assertEqual(R.memory_entry("純文字"), "純文字")

    def test_done(self):
        text, buttons = commands(R.memory_done("已刪除。"))
        self.assertIn("已刪除。", text)
        self.assertEqual(buttons, [R.MEMORY_HOME])
        self.assertIn("做好了", commands(R.memory_done(None))[0])


class AppWiring(unittest.TestCase):
    """app.discord_memory：做的動作交給 line_web_panel.act（和網頁同一份），不叫模型。"""

    @classmethod
    def setUpClass(cls):
        import app  # noqa: PLC0415
        cls.app = app

    def run_memory(self, argument):
        app = self.app
        acted = []

        async def events():
            return EVENTS

        async def state(webui):
            return {"items": [ITEM, OTHER], "held": [HELD], "held_expired": []}

        async def act(db, webui, sender, body, hooks):
            acted.append(body)
            return "已刪除。"

        webui = object()  # 沒有 call／answer：叫到模型會直接壞
        with mock.patch.object(app, "panel_hooks", return_value={"memory_events": events}), \
                mock.patch("line_memview.state", state), mock.patch.object(app.line_web_panel, "act", act):
            out = asyncio.run(app.discord_memory(None, webui, "U_fake", argument))
        return out, acted

    def test_invalid_goes_through_web_panel_act(self):
        out, acted = self.run_memory("invalid abcd1234 ok")
        self.assertEqual(acted, [{"op": "memory_invalid", "value": ITEM["id"]}])
        self.assertIn("已刪除。", commands(out)[0])  # 假 act 的回覆

    def test_ask_step_does_not_act(self):
        out, acted = self.run_memory("invalid abcd1234")
        self.assertEqual(acted, [])
        self.assertIn(R.MEMORY_ASK["invalid"], commands(out)[0])

    def test_delete_never_acts_on_discord(self):
        for argument in ("del abcd1234", "del abcd1234 ok"):
            out, acted = self.run_memory(argument)
            self.assertEqual(acted, [], argument)
            self.assertIn("/memory invalid abcd1234", commands(out)[1])

    def test_not_a_panel_step_falls_back(self):
        self.assertEqual(self.run_memory("remember 我不吃香菜"), (None, []))

    def test_discord_app_and_the_page_use_it(self):
        source = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn('if channel.name in ("discord", "app", "web"):', source)
        self.assertIn("discord_routes.memory_entry(answer)", source)


class SelectRowsLabel(unittest.TestCase):
    def test_row_without_text_uses_action_label(self):
        card = {"type": "flex", "contents": {"type": "bubble", "body": {"type": "box", "contents": [
            {"type": "box", "action": line_menu.postback("模型甲", "/model a"), "contents": []}]}}}
        self.assertEqual(ui_discord.select_items(card), [("模型甲", "/model a", False)])


class PetMemoryTab(unittest.TestCase):
    def test_right_click_opens_memory_tab(self):
        import test_pet_n1conf as N  # noqa: PLC0415
        self.assertIn(W.MEMORY_TAB, W.TOOLS)
        self.assertIn(W.PANEL, W.TOOLS)
        rt, _, _, opened = N.runtime()
        self.assertEqual(N.run(rt.on_tool(W.MEMORY_TAB)), W.MEMORY_TAB)
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].endswith("&tab=mem"))
        N.run(rt.on_tool(W.PANEL))
        self.assertTrue(opened[1].endswith("&tab=pet"))  # 原本的入口不變

    def test_control_page_opens_hash_tab(self):
        control = (BRIDGE / "line_control_page.py").read_text(encoding="utf-8")
        self.assertIn('["mem","🧠 記憶"]', control)
        self.assertIn('get("tab");if(t)TAB=t', control)


if __name__ == "__main__":
    unittest.main()
