"""
1. DISOWN 割席句誤判一般聊天（交通工具、進入權限、跑步、停電開電腦、你不能用電腦、帶工具箱）；該中的照中。
2. BACKSTAGE 的「沒有…工具」一樣排除工具箱／交通工具。
3. Discord 不開刪除：memory_del 最後是 deleted:panel，14 天後 line_nightly.purge_trash 清原文；失效（invalid:panel）不清。
4. Discord 修改記憶先問一次（ok 確認）。
5.
6. 桌寵帶 tab=mem 開 /panel（line_control_page）認得「🧠 記憶」頁。"""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))

import discord_routes as R  # noqa: E402

CHAT = ("那邊晚上沒有大眾交通工具喔", "一般遊客沒有進入權限", "你可以自己去跑步啊", "停電沒辦法開電腦好慘",
        "你今天不能用電腦喔", "我沒有帶工具箱")
DISOWNS = {
    "我沒辦法直接看你的電腦耶": "沒辦法直接看你的電腦",
    "我看不到你的電腦": "看不到你的電腦",
    "你自己跑一下比較快": "你自己跑",
    "你要自己打開看看": "你要自己打開",
    "我這邊沒有工具可以看": "沒有工具",
    "我沒有權限開那個資料夾": "沒有權限",
    "抱歉，我沒辦法開電腦裡的檔案": "沒辦法開電腦",
    "我現在不能用電腦": "不能用電腦",
    "沒辦法幫你打開檔案": "沒辦法幫你打開檔案",
}


class DiscordNoDelete(unittest.TestCase):
    def test_delete_is_hard_after_14_days(self):
        import line_nightly  # noqa: PLC0415
        self.assertIn("deleted:panel", line_nightly.USER_DELETES)  # app.forget → _write(label="panel")
        self.assertNotIn("invalid:panel", line_nightly.USER_DELETES)  # 失效不清
        self.assertEqual(line_nightly.TRASH_DAYS, 14)

    def test_discord_never_offers_or_does_delete(self):
        self.assertNotIn("memory_del", R.MEMORY_OPS.values())
        items = {"items": [{"id": "abcd1234-0000", "text": "我不吃香菜"}]}
        for argument in ("del abcd1234", "del abcd1234 ok", "pick abcd1234"):
            kind, card = R.memory_plan(R.memory_step(argument), items)
            self.assertEqual(kind, "show", argument)
            self.assertNotIn("/memory del", str(card), argument)
        self.assertIn("/memory invalid abcd1234", str(R.memory_plan(R.memory_step("del abcd1234"), items)[1]))


class EditAsksFirst(unittest.TestCase):
    ITEMS = {"items": [{"id": "abcd1234-0000", "text": "我不吃香菜"}]}

    def test_edit_needs_ok(self):
        kind, card = R.memory_plan(R.memory_step("edit abcd1234 我對花生過敏"), self.ITEMS)
        self.assertEqual(kind, "show")
        self.assertIn(R.MEMORY_ASK["edit"], str(card))
        self.assertIn("/memory edit abcd1234 ok 我對花生過敏", str(card))
        self.assertEqual(R.memory_plan(R.memory_step("edit abcd1234 ok 我對花生過敏"), self.ITEMS),
                         ("do", "memory_edit", {"id": "abcd1234-0000", "text": "我對花生過敏"}))

    def test_bare_ok_is_not_new_text(self):
        self.assertEqual(R.memory_plan(R.memory_step("edit abcd1234 ok"), self.ITEMS)[0], "show")


class PetMemTab(unittest.TestCase):
    def test_panel_route_knows_mem(self):
        control = (BRIDGE / "line_control_page.py").read_text(encoding="utf-8")
        app = (BRIDGE / "app.py").read_text(encoding="utf-8")
        self.assertIn('@app.get("/panel")\nasync def panel_page():\n    return HTMLResponse(line_control_page.PAGE', app)
        self.assertIn('["mem","🧠 記憶"]', control)  # PAGES 有 mem，draw() 才不會退回 home
        self.assertIn("mem:drawMemPage", control)
        self.assertIn('new URLSearchParams(location.hash.slice(1)).get("tab");if(t)TAB=t', control)


if __name__ == "__main__":
    unittest.main()
