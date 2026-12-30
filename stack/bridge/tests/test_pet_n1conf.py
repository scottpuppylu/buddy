"""原本 dsh-pet 右鍵「桌寵設置」頁搬進夥伴設定：設定對照、寫回 dsh-pet、右鍵開夥伴的設定窗口。"""
import asyncio
import copy
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_control_page  # noqa: E402
import line_inner  # noqa: E402
import line_pet_n1conf as C  # noqa: E402
import line_pet_presence as P  # noqa: E402
import line_pet_worker as W  # noqa: E402
import line_web_panel as panel  # noqa: E402

MAIN = {
    "pets": [{"id": "main", "name": "小星", "size": 300, "balanceEnabled": False, "whisperEnabled": False,
              "workStatusEnabled": False, "fixedEnabled": False, "display": "desktop",
              "position": {"corner": "bottom-right", "marginX": 24, "marginY": 80}}],
    "notificationsEnabled": False, "notifyWhenFocused": False, "clickSoundEnabled": True,
    "whisperImageEnabled": False, "chatImageEnabled": False, "chatAnimationEnabled": False,
    "confineToScreen": True, "trayEnabled": True, "voiceEnabled": False, "voiceName": "edge/zh-CN-XiaoyiNeural",
    "voiceVolume": 1, "voiceWhisperEnabled": False, "voiceTodoEnabled": False, "voiceNotifyEnabled": False,
    "speechProvider": "dsh", "environmentCity": "臺北",
    "physics": {"gravity": 1400, "restitution": 0.78, "groundFriction": 2.5, "ceilingBounce": True, "throwPower": 1,
                "petCollision": True, "hapticEnabled": True, "tiltGravity": True, "shakeThrow": True},
    "font": {"family": "candy", "size": 21, "followPet": True},
    "chatMemoryRounds": 10, "chatImageLimit": 20, "animationWeights": {"idle": 10, "turn": 5, "move": 5},
    "chatModel": "x", "whisperPrompt": "p", "memes": [], "animations": {},
}
OPTIONS = {name: P.SETTINGS[name][1] for name in C.FIELDS}


def run(coro):
    return asyncio.run(coro)


def database():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_inner.init(db)
    return db


class Mapping(unittest.TestCase):
    def test_every_field_has_a_setting_and_default_matches_live_values(self):
        now = C.current(MAIN, OPTIONS)
        for name in C.FIELDS:
            self.assertIn(name, P.SETTINGS)
            self.assertEqual(now[name], P.SETTINGS[name][2], name)  # 預設＝她現在的樣子，第一次不會改到

    def test_value_not_in_options_is_not_imported(self):
        main = copy.deepcopy(MAIN)
        main["pets"][0]["size"] = 320
        self.assertIsNone(C.current(main, OPTIONS)["n1_size"])

    def test_body_keeps_everything_else(self):
        out = C.body(MAIN, {"n1_size": "400", "n1_corner": "top-left", "n1_walk": "more", "n1_bounce": "0.3",
                            "n1_click_sound": "off", "n1_font": "28"})
        pet = out["pets"][0]
        self.assertEqual((pet["size"], pet["position"]["corner"], pet["position"]["marginX"]), (400, "top-left", 24))
        self.assertEqual(out["animationWeights"], {"idle": 10, "turn": 5, "move": 12})
        self.assertEqual(out["physics"]["restitution"], 0.3)
        self.assertTrue(out["physics"]["shakeThrow"])
        self.assertIs(out["clickSoundEnabled"], False)
        self.assertEqual(out["font"], {"family": "candy", "size": 28, "followPet": True})
        for key in ("voiceName", "environmentCity", "speechProvider", "chatMemoryRounds", "notificationsEnabled"):
            self.assertEqual(out[key], MAIN[key])
        for key in ("chatModel", "whisperPrompt", "memes", "animations"):  # dsh-pet PUT 白名單以外的不送
            self.assertNotIn(key, out)
        self.assertEqual(MAIN["pets"][0]["size"], 300)  # 原本那份沒被改到
        self.assertEqual(MAIN["animationWeights"]["move"], 5)

    def test_picking_pixels_drops_screen_percent(self):
        main = copy.deepcopy(MAIN)
        main["pets"][0]["sizePercent"] = 12
        self.assertNotIn("sizePercent", C.body(main, {"n1_size": "250"})["pets"][0])
        self.assertEqual(C.body(main, {"n1_corner": "top-left"})["pets"][0]["sizePercent"], 12)

    def test_changes(self):
        self.assertEqual(C.changes(MAIN, {"n1_size": "300", "n1_bounce": "0.78", "n1_ceiling": "on"}), [])
        self.assertEqual(C.changes(MAIN, {"n1_size": "350", "n1_ceiling": "off"}), ["n1_size", "n1_ceiling"])


class FakeN1:
    def __init__(self, main=None):
        self.main = copy.deepcopy(main or MAIN)
        self.saves, self.fail = [], False
        self.info = {"port": 1, "token": "t"}

    def config(self):
        return copy.deepcopy(self.main)

    def save_config(self, body):
        if self.fail:
            return False
        self.saves.append(body)
        for key, value in body.items():
            self.main[key] = value
        return True


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def runtime(main=None):
    db, clock, opened = database(), Clock(), []
    rt = W.PetRuntime(db, lambda: "owner", client=FakeN1(main), starter=lambda: None, opener=lambda: True,
                      panel_opener=opened.append, clock=clock)
    rt.on = rt.connected = True
    return rt, db, clock, opened


class Sync(unittest.TestCase):
    def settle(self, rt, clock):
        run(rt.n1_sync())  # 看到新的設定
        clock.now += W.N1_SETTLE + 0.5
        return run(rt.n1_sync())

    def test_first_connect_imports_and_writes_nothing(self):
        rt, db, clock, _ = runtime()
        self.assertEqual(self.settle(rt, clock), [])
        self.assertEqual(rt.client.saves, [])
        self.assertEqual(P.setting(db, "owner", "n1_corner"), "bottom-right")
        self.assertEqual(rt.n1_wanted("owner")["n1_size"], "300")

    def test_unmatched_live_value_is_left_alone(self):
        main = copy.deepcopy(MAIN)
        main["pets"][0]["size"] = 320
        rt, _, clock, _ = runtime(main)
        self.settle(rt, clock)
        self.assertNotIn("n1_size", rt.n1_wanted("owner"))
        self.assertEqual(rt.client.saves, [])

    def test_change_is_written_once_after_settling(self):
        rt, db, clock, _ = runtime()
        self.settle(rt, clock)
        P.set_option(db, "owner", "n1_size", "400")
        run(rt.n1_sync())
        P.set_option(db, "owner", "n1_corner", "top-left")  # 連按：還沒寫
        run(rt.n1_sync())
        self.assertEqual(rt.client.saves, [])
        clock.now += 1
        run(rt.n1_sync())
        self.assertEqual(rt.client.saves, [])
        clock.now += W.N1_SETTLE
        self.assertEqual(sorted(run(rt.n1_sync())), ["n1_corner", "n1_size"])
        self.assertEqual(len(rt.client.saves), 1)
        pet = rt.client.main["pets"][0]
        self.assertEqual((pet["size"], pet["position"]["corner"]), (400, "top-left"))
        clock.now += 10
        self.assertIsNone(run(rt.n1_sync()))  # 一樣就不再寫
        self.assertEqual(len(rt.client.saves), 1)

    def test_failed_save_retries_later(self):
        rt, db, clock, _ = runtime()
        self.settle(rt, clock)
        rt.client.fail = True
        P.set_option(db, "owner", "n1_fixed", "on")
        self.settle(rt, clock)
        self.assertEqual(rt.client.saves, [])
        rt.client.fail = False
        clock.now += 5
        self.assertIsNone(run(rt.n1_sync()))  # 還在等重試
        clock.now += W.N1_RETRY
        self.assertEqual(run(rt.n1_sync()), ["n1_fixed"])
        self.assertIs(rt.client.main["pets"][0]["fixedEnabled"], True)

    def test_reconnect_rechecks_and_restores_our_values(self):
        rt, db, clock, _ = runtime()
        self.settle(rt, clock)
        P.set_option(db, "owner", "n1_walk", "less")
        self.settle(rt, clock)
        rt.client.main["animationWeights"]["move"] = 5  # 有人在別的地方改回去了
        rt.n1["pushed"] = None  # 重新連上：設定沒動過，馬上再對一次
        self.assertEqual(run(rt.n1_sync()), ["n1_walk"])
        self.assertEqual(rt.client.main["animationWeights"]["move"], 2)

    def test_not_connected_does_nothing(self):
        rt, _, _, _ = runtime()
        rt.connected = False
        self.assertIsNone(run(rt.n1_sync()))
        self.assertFalse(rt.n1["imported"])


class Menu(unittest.TestCase):
    def test_panel_label_registered(self):
        self.assertIn(W.PANEL, W.TOOLS)
        self.assertEqual(W.PANEL, "桌寵設定")

    def test_right_click_opens_our_panel_on_pet_tab(self):
        rt, _, _, opened = runtime()
        self.assertEqual(run(rt.on_tool(W.PANEL)), W.PANEL)
        self.assertEqual(len(opened), 1)
        url = opened[0]
        self.assertTrue(url.startswith("http://127.0.0.1:18791/panel#k="))
        self.assertTrue(url.endswith("&tab=pet"))
        self.assertEqual(len(url.split("k=")[1].split("&")[0]), 48)

    def test_opens_even_in_standby_mode_without_waking(self):
        rt, _, _, opened = runtime()
        rt.standby = lambda sender: True
        run(rt.on_tool(W.PANEL))
        self.assertEqual(len(opened), 1)


class Panels(unittest.TestCase):
    def test_groups_on_both_pages(self):
        names = {name for _, group, _ in panel.PET_GROUPS for name in group}
        for name in C.FIELDS:
            self.assertIn(name, names)
        titles = [title for title, group, _ in panel.PET_GROUPS if "n1_size" in group]
        self.assertNotIn("語音", titles[0])  # 控制頁把有「語音」的分組搬去語音頁；這組要留在桌寵頁

    def test_pet_state_labels(self):
        state = run(panel.pet_state(database(), "owner", {}, {}))
        options = {o[0]: o for g in state["groups"] for o in g[1]}
        self.assertIn(["bottom-left", "左下"], options["n1_corner"][2])
        self.assertIn(["more", "多一點"], options["n1_walk"][2])
        self.assertIn(["400", "400 像素"], options["n1_size"][2])
        self.assertEqual(options["n1_size"][3], "300")

    def test_control_page_reads_tab_from_link(self):
        self.assertIn('get("tab");if(t)TAB=t', line_control_page.PAGE)


if __name__ == "__main__":
    unittest.main()
