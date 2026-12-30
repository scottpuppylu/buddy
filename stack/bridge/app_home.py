"""手機 App 看得到她和這台電腦的那一面——她現在的樣子、控制台、狀態卡、電腦和桌寵卡。

只有銜接，沒有另做一份功能：
- 她在做什麼＝Discord 狀態欄那一句，沒在做什麼就空著；心情＝她自己記下的那個（line_mood.pet_view，和桌寵的臉同一份）。
- 狀態卡＝ui_discord.status_embed（同一份白名單欄位，不放心情原因、她主動傳的原句）。
- 顯卡＝line_gpu_flag；桌寵、在不在電腦前＝設定頁同一個 line_web_panel.pet_act。
- 開始看電腦只能在電腦上按：手機掉了，別人也不能從外面打開。手機只能關。
"""
import asyncio
import time
import unicodedata

import app_cards
import app_stage
import line_control_status
import line_gpu_flag
import line_menu
import line_mood
import line_pet
import line_pet_presence
import line_schedule
import line_web_panel
import ui_discord
import xl_idle
import xl_petstate

THINKING, WORKING = "正在想怎麼回你", "正在做你交代的事"
PET = {"on": ("pet_start", None), "off": ("pet_stop", None)}


class Home:
    """hooks：owner()、pet()、status_view(owner)、gpu_changed()、working()；沒給的那一塊就不顯示。"""

    def __init__(self, db, hooks, *, typing=lambda: False, working=lambda: False, clock=time.time,
                 pages=lambda: False):
        self.db, self.hooks, self.typing, self.working, self.clock, self.pages = db, hooks, typing, working, clock, pages

    def _pet(self):
        return self.hooks["pet"]() if "pet" in self.hooks else None

    # --- 她現在的樣子 ---
    def her(self):
        owner, now = self.hooks["owner"]() or "", self.clock()
        out = {"state": "idle", "mood": self._mood(owner, now),
               "doing": xl_idle.current_doing(self.db)["text"], "text": self._line(),
               "face": app_stage.face(self.db, owner, now)}
        turn = xl_petstate.read(self.db, now)[0]  # 這一輪在想還是在做事（和桌寵同一份；從 Discord 說的也算）
        if self.working() or turn == "working" or self.hooks.get("working", bool)():
            out.update(state="working", text=WORKING)
        elif self.typing() or turn == "thinking":
            out.update(state="thinking", text=THINKING)
        elif xl_idle.asleep(self.db, owner, now):
            out["state"] = "asleep"
        return out

    def _line(self):
        """她名字下面那行：在玩遊戲就說顯卡讓給你了，不然是她正在做的事；沒在做什麼就空著，不放系統的字。"""
        gpu = line_gpu_flag.label()
        return gpu if gpu in (line_gpu_flag.LABEL_GAMING, line_gpu_flag.LABEL_AUTO_GAMING) else xl_idle.presence_text(self.db)

    def _mood(self, owner, now):
        """她自己記下的心情，「😊 心情不錯」；沒記就空著（幾件還沒收尾是設定頁首頁看的）。"""
        look = line_control_status.MOOD_LOOK.get(line_mood.pet_view(self.db, owner, now).get("category"))
        return " ".join(look) if look else ""

    # --- 卡片 ---
    async def view(self, name):
        """電腦端直接組的卡；其他回 None（照指令那條路拿）。"""
        if name == "console":
            return app_cards.console(line_gpu_flag.label(), pages=self.pages())
        if name == "menu":
            return app_cards.menu(line_menu.main_menu_card())
        if name == "status" and "status_view" in self.hooks:
            return app_cards.status(ui_discord.status_embed(await self.hooks["status_view"](self.hooks["owner"]())))
        if name == "computer":
            return await self._computer()
        return None

    async def _computer(self):
        owner, pet = self.hooks["owner"]() or "", self._pet()
        on = await asyncio.to_thread(line_pet.running)
        using = line_pet_presence.setting(self.db, owner, "using") != "off"
        lines = [f"{name}：{text}" for name, text in line_control_status.facts(self.db, owner, {"pet": pet}, self.clock())[:2]]
        return app_cards.computer(on, using, lines, manual=pet is not None)

    def _remind(self, what, rid, words):
        """改提醒：真的改的是她的工具在用的那一支（line_schedule.remind_tool），這裡只換成給他看的話。"""
        owner = self.hooks["owner"]() or ""
        old, note = line_schedule.waiting_one(self.db, owner, rid), ""
        if old and what != "edit":
            words = unicodedata.normalize("NFKC", words).strip() if what == "when" else words
            if what == "when" and line_schedule._tool_when({"when": words}, None)[1]:
                note = f"看不懂「{words[:30]}」，沒有改。寫成 2026-12-26 08:00 這樣。"
            else:
                _said, wrong = line_schedule.remind_tool(self.db, owner, {"action": "change", "id": rid, what: words})
                was = old["text"] if what == "text" else line_schedule.fmt_when(old["due"])
                note = f"改好了，原本是「{was}」。" if not wrong else "這個時間已經過了，沒有改。" if what == "when" else "沒有改成。"
        return app_cards.edit_reminder(line_schedule.waiting_one(self.db, owner, rid), note)

    # --- 直接做的按鈕 ---
    async def direct(self, do):
        """回一句結果，或要換上去的那張卡。看不懂的回空字串（xl_app 會說沒做成）。"""
        if do.startswith(app_cards.REMIND):
            return self._remind(*(do[len(app_cards.REMIND):].split("-", 2) + [""])[:3])
        if do in ui_discord.GPU_MODES:
            said = line_gpu_flag.said(await asyncio.to_thread(line_gpu_flag.set_mode, ui_discord.GPU_MODES[do], source="app"))
            if "gpu_changed" in self.hooks:  # Discord 狀態欄也跟著換
                await self.hooks["gpu_changed"]()
            return said
        kind, _, value = do.removeprefix(app_cards.DIRECT).partition("-")
        if kind == "pet" and value in PET:
            op, value = PET[value]
        elif kind == "at" and value in line_web_panel.PET_MANUAL:
            op = "pet_manual"
        elif do == app_cards.USING_OFF:
            op, value = "pet_s_using", "off"
        else:
            return ""
        return await line_web_panel.pet_act(self.db, self.hooks["owner"](), op, value, {"pet": self._pet})
