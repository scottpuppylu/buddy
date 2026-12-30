"""顯卡自動讓路（line_gpu_guard）＋三段模式（line_gpu_flag）＋讓出時的善後。

全部用假探針（假 PDH／NVML／全螢幕／行程清單），不碰真的顯卡、不開子程序、不連本機語音。
旗標檔、強制可用旗標、狀態檔都指到系統暫存區的暫存資料夾（做完整個刪掉）；真的 %TEMP% 檔只檢查「測試前後一樣」。
預設關時偵測到遊戲也不動；打開才自動讓出；手動按鈕不受影響。
"""
import asyncio
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import line_context  # noqa: E402
import line_gpu_flag as G  # noqa: E402
import line_gpu_guard as GG  # noqa: E402

TEMP = Path(os.environ.get("TEMP") or tempfile.gettempdir())
REAL = [TEMP / G.NAME, TEMP / G.FREE_NAME, TEMP / G.STATE_NAME]  # 只看，不動
ME = 100
GAME = "game-win64-shipping.exe"


class FakeProbes:
    """假探針：每個值可以隨時改；記下每個量法被叫了幾次。"""

    def __init__(self):
        self.gpu_v = {"util": {}, "mem": {}}
        self.nv_v = {"free_mb": 6000, "total_mb": 8192}
        self.fg_v = {"fullscreen": False, "fg_pid": 0}
        self.procs_v = {ME: (1, "python.exe"), 101: (ME, "python.exe"), 200: (1, "dwm.exe"),
                        300: (1, "somegame.exe"), 400: (1, GAME)}
        self.procs_v.pop(400)
        self.games_v = set()
        self.calls = {"gpu": 0, "nvml": 0, "foreground": 0, "processes": 0, "windows_games": 0}
        self.closed = False

    def gpu(self):
        self.calls["gpu"] += 1
        return self.gpu_v

    def nvml(self):
        self.calls["nvml"] += 1
        return self.nv_v

    def foreground(self):
        self.calls["foreground"] += 1
        return self.fg_v

    def processes(self):
        self.calls["processes"] += 1
        return self.procs_v

    def windows_games(self, now=None):
        self.calls["windows_games"] += 1
        return self.games_v

    def close(self):
        self.closed = True

    def game_on(self, pct=60.0, mb=3000):
        self.gpu_v = {"util": {300: pct}, "mem": {300: mb}}

    def idle(self):
        self.gpu_v = {"util": {300: 1.0}, "mem": {300: 200}}


def cfg(**over):
    out = GG.defaults()
    out.update(over)
    return out


class Isolated(unittest.TestCase):
    def setUp(self):
        self.real_before = [p.exists() for p in REAL]
        self.tmp = tempfile.TemporaryDirectory(prefix="d2gpu_")
        self.dir = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {G.ENV: str(self.dir / G.NAME), G.FREE_ENV: "", G.STATE_ENV: ""})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.check_real)
        self.log = self.dir / "gpu_guard.log"
        self.probes = FakeProbes()
        self.guard = GG.Guard(self.probes, log_path=self.log, self_pid=ME)

    def check_real(self):
        self.assertEqual([p.exists() for p in REAL], self.real_before, "真的 %TEMP% 旗標／狀態檔被動到了")

    def log_text(self):
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


# ---------- 預設關 ----------

class DefaultOff(Isolated):
    def test_default_switch_is_off(self):
        self.assertFalse(GG.defaults()["gpu_auto"])
        self.assertFalse(GG.SWITCHES["gpu_auto"][1])
        self.assertFalse(GG.defaults()["gpu_dry_run"])
        self.assertFalse(GG.defaults()["gpu_windows_games"])

    def test_default_off_detected_game_does_nothing(self):
        self.probes.game_on()
        self.probes.fg_v = {"fullscreen": True, "fg_pid": 300}
        for t in range(0, 120, 5):
            state = self.guard.tick(cfg(), now=1000 + t)
        self.assertFalse(state["yield"])
        self.assertFalse(state["auto_on"])
        self.assertFalse(G.gaming())
        self.assertFalse(G.gaming(kind="quiet"))
        self.assertEqual(G.label(), "顯卡：可用")
        self.assertEqual(sum(self.probes.calls.values()), 0)  # 關著完全不量
        self.assertEqual(self.log_text(), "")

    def test_turned_on_then_auto_yields(self):
        self.probes.game_on()
        self.assertFalse(self.guard.tick(cfg())["yield"])
        state = self.guard.tick(cfg(gpu_auto=True))  # 狀態檔要是新的（用真的時間）
        self.assertTrue(state["yield"])  # 顯存那一條：一成立就讓出
        self.assertTrue(G.gaming())
        self.assertTrue(G.gaming(kind="quiet"))
        self.assertEqual(G.label(), "顯卡：偵測到在玩（自動讓出）")
        self.assertIn(" enter reasons=vram:pid300", self.log_text())

    def test_turning_off_while_yielded_gives_back(self):
        self.probes.game_on()
        self.guard.tick(cfg(gpu_auto=True))
        self.assertTrue(G.gaming())
        state = self.guard.tick(cfg())
        self.assertFalse(state["yield"])
        self.assertFalse(G.gaming())
        self.assertIn(" exit reasons=auto-off", self.log_text())

    def test_manual_button_not_affected_by_switch(self):
        for auto in (False, True):
            G.set_mode("yield", source="test")
            self.guard.tick(cfg(gpu_auto=auto), now=1000)
            self.assertTrue(G.gaming(), auto)
            self.assertTrue(G.gaming(kind="quiet"), auto)
            self.assertTrue(G.defer_batch(), auto)
            self.assertEqual(G.label(), G.LABEL_GAMING)
            G.set_mode("auto")
            self.assertFalse(G.gaming(), auto)

    def test_manual_yield_logged_once_when_auto_off(self):
        G.set_mode("yield")
        self.probes.game_on()
        asyncio.run(GG.loop(lambda: cfg(), probes=self.probes, log_path=self.log, sleep=_nosleep, rounds=3))
        self.assertEqual(self.log_text().count("yield mode=yield"), 1)  # 只在「剛變成讓出」那一次
        self.assertEqual(self.probes.calls["gpu"], 0)
        self.assertTrue(self.probes.closed)

    def test_auto_off_loop_never_yields(self):
        self.probes.game_on()
        asyncio.run(GG.loop(lambda: cfg(), probes=self.probes, log_path=self.log, sleep=_nosleep, rounds=3))
        self.assertNotIn("yield mode=", self.log_text())
        self.assertFalse(G.gaming())


async def _nosleep(_seconds):
    return None


# ---------- 判斷：進得快、出得慢 ----------

class Decide(Isolated):
    def test_3d_needs_hold_then_cooldown(self):
        on = cfg(gpu_auto=True)
        self.probes.gpu_v = {"util": {300: 50.0}, "mem": {300: 100}}
        self.assertFalse(self.guard.tick(on, now=1000)["yield"])
        self.assertFalse(self.guard.tick(on, now=1005)["yield"])
        state = self.guard.tick(on, now=1010)  # 持續 10 秒
        self.assertTrue(state["yield"])
        self.assertEqual(state["reasons"], ["3d:pid300"])
        self.probes.idle()
        self.assertTrue(self.guard.tick(on, now=1015)["yield"])
        self.assertTrue(self.guard.tick(on, now=1010 + 299)["yield"])  # 冷卻 5 分鐘還沒到
        state = self.guard.tick(on, now=1010 + 300)
        self.assertFalse(state["yield"])
        text = self.log_text()
        self.assertEqual(text.count(" enter "), 1)
        self.assertEqual(text.count(" exit "), 1)

    def test_short_spike_is_ignored(self):
        on = cfg(gpu_auto=True)
        self.probes.gpu_v = {"util": {300: 90.0}, "mem": {}}
        self.guard.tick(on, now=1000)
        self.probes.idle()
        self.guard.tick(on, now=1005)
        self.probes.gpu_v = {"util": {300: 90.0}, "mem": {}}
        self.assertFalse(self.guard.tick(on, now=1010)["yield"])  # 中間斷掉，重新計時

    def test_busy_again_resets_cooldown(self):
        on = cfg(gpu_auto=True, gpu_cooldown_min=1)
        self.probes.game_on()
        self.guard.tick(on, now=1000)
        self.probes.idle()
        self.guard.tick(on, now=1050)
        self.probes.game_on()
        self.guard.tick(on, now=1055)  # 回到遊戲
        self.probes.idle()
        self.assertTrue(self.guard.tick(on, now=1100)["yield"])
        self.assertFalse(self.guard.tick(on, now=1115)["yield"])

    def test_unmeasurable_counts_as_busy(self):
        self.probes.gpu_v = None
        self.probes.nv_v = None
        state = self.guard.tick(cfg(gpu_auto=True), now=1000)
        self.assertTrue(state["yield"])
        self.assertEqual(state["reasons"], ["unknown"])

    def test_one_probe_missing_is_not_unknown(self):
        self.probes.gpu_v = None
        state = self.guard.tick(cfg(gpu_auto=True), now=1000)
        self.assertFalse(state["yield"])

    def test_excludes_self_children_and_ignore_list(self):
        self.probes.gpu_v = {"util": {ME: 95.0, 101: 95.0, 200: 95.0}, "mem": {101: 3500, 200: 2500}}
        self.probes.nv_v = {"free_mb": 900, "total_mb": 8192}  # 自己占的 3500 加回去就夠
        self.probes.fg_v = {"fullscreen": True, "fg_pid": 101}
        on = cfg(gpu_auto=True)
        for t in (1000, 1005, 1010, 1015):
            state = self.guard.tick(on, now=t)
        self.assertFalse(state["yield"], state["reasons"])
        self.assertEqual(state["numbers"]["free_mb"], 4400)
        self.probes.fg_v = {"fullscreen": True, "fg_pid": 200}  # dwm 在忽略名單
        self.assertFalse(self.guard.tick(on, now=1020)["yield"])

    def test_low_free_vram_yields(self):
        self.probes.nv_v = {"free_mb": 1000, "total_mb": 8192}
        state = self.guard.tick(cfg(gpu_auto=True), now=1000)
        self.assertEqual(state["reasons"], ["free"])

    def test_fullscreen_switch(self):
        self.probes.fg_v = {"fullscreen": True, "fg_pid": 300}
        self.assertEqual(self.guard.tick(cfg(gpu_auto=True), now=1000)["reasons"], ["fullscreen:pid300"])
        guard = GG.Guard(self.probes, self_pid=ME)
        before = self.probes.calls["foreground"]
        self.assertFalse(guard.tick(cfg(gpu_auto=True, gpu_fullscreen=False), now=1000)["yield"])
        self.assertEqual(self.probes.calls["foreground"], before)

    def test_game_list_and_windows_games(self):
        self.probes.procs_v[400] = (1, GAME)
        self.assertEqual(self.guard.tick(cfg(gpu_auto=True, gpu_game_list=[GAME]), now=1000)["reasons"], ["list:pid400"])
        self.assertEqual(self.probes.calls["windows_games"], 0)  # 預設不讀 Windows 遊戲清單
        guard = GG.Guard(self.probes, self_pid=ME)
        self.probes.games_v = {"somegame.exe"}
        state = guard.tick(cfg(gpu_auto=True, gpu_game_list=[], gpu_windows_games=True), now=1000)
        self.assertEqual(state["reasons"], ["list:pid300"])

    def test_dry_run_logs_but_does_not_switch(self):
        self.probes.game_on()
        state = self.guard.tick(cfg(gpu_auto=True, gpu_dry_run=True), now=1000)
        self.assertTrue(state["auto_yield"])
        self.assertFalse(state["yield"])
        self.assertFalse(G.gaming())
        self.assertEqual(G.label(), "顯卡：可用")
        self.assertIn("dry_run=1", self.log_text())
        self.assertIn("只記錄", GG.auto_text(cfg(gpu_auto=True), state))

    def test_log_has_no_program_names(self):
        self.probes.procs_v[400] = (1, GAME)
        self.probes.game_on()
        self.probes.fg_v = {"fullscreen": True, "fg_pid": 300}
        self.guard.tick(cfg(gpu_auto=True), now=1000)
        text = self.log_text() + G.state_path().read_text(encoding="utf-8")
        self.assertNotIn(".exe", text)
        self.assertIn("pid300", text)

    def test_quiet_follows_its_switch(self):
        self.probes.game_on()
        state = self.guard.tick(cfg(gpu_auto=True, gpu_auto_quiet=False))
        self.assertTrue(state["yield"])
        self.assertTrue(G.gaming())
        self.assertFalse(G.gaming(kind="quiet"))


# ---------- 三段模式＋狀態檔 ----------

class Modes(Isolated):
    def test_forced_free_beats_auto_detection(self):
        self.probes.game_on()
        self.guard.tick(cfg(gpu_auto=True), now=None)
        self.assertTrue(G.gaming())
        G.set_mode("free")
        self.assertFalse(G.gaming())
        self.assertFalse(G.gaming(kind="quiet"))
        self.assertFalse(G.defer_batch())
        self.assertEqual(G.label(), G.LABEL_FORCED_FREE)

    def test_yield_beats_free(self):
        (self.dir / G.FREE_NAME).write_text("free", encoding="utf-8")
        (self.dir / G.NAME).write_text("gaming", encoding="utf-8")
        self.assertEqual(G.mode(), "yield")
        self.assertTrue(G.gaming())

    def test_state_file_lives_in_temp(self):
        self.assertEqual(G.state_path(), self.dir / G.STATE_NAME)
        with mock.patch.dict(os.environ, {G.ENV: "", "TEMP": str(self.dir)}):
            self.assertEqual(G.state_path(), self.dir / "buddy_gpu_auto.json")
            self.assertEqual(G.free_path(), self.dir / "buddy_gpu_free.flag")
        with mock.patch.dict(os.environ, {G.STATE_ENV: str(self.dir / "x.json")}):
            self.assertEqual(G.state_path(), self.dir / "x.json")

    def test_stale_or_broken_state_is_ignored(self):
        self.probes.game_on()
        self.guard.tick(cfg(gpu_auto=True), now=1000)  # ts 很舊
        self.assertIsNone(G.auto_state())
        self.assertFalse(G.gaming())
        G.state_path().write_text("{not json", encoding="utf-8")
        self.assertFalse(G.gaming())
        self.assertFalse(G.write_state({"bad": object()}))

    def test_fresh_state_is_used(self):
        self.probes.game_on()
        self.guard.tick(cfg(gpu_auto=True), now=None)
        self.assertTrue(G.auto_state()["yield"])
        self.assertTrue(G.gaming())

    def test_gates_follow_settings(self):
        self.probes.game_on()
        self.guard.tick(cfg(gpu_auto=True, gpu_defer_batch=False), now=None)
        self.assertTrue(G.gaming())
        self.assertFalse(G.defer_batch())
        self.guard.tick(cfg(gpu_auto=True), now=None)
        self.assertTrue(G.defer_batch())

    def test_said_mentions_auto_when_on(self):
        self.guard.tick(cfg(gpu_auto=True), now=None)
        self.assertIn("自動讓路開著", G.said(G.set_mode("auto")))
        self.guard.tick(cfg(), now=None)
        self.assertNotIn("自動讓路開著", G.said(G.set_mode("auto")))


# ---------- 背景迴圈 ----------

class Loop(Isolated):
    def test_loop_auto_yield_logged_once_then_back(self):
        on = cfg(gpu_auto=True, gpu_cooldown_min=1)
        self.probes.game_on()
        asyncio.run(GG.loop(lambda: on, probes=self.probes, log_path=self.log, sleep=_nosleep, rounds=3))
        self.assertEqual(self.log_text().count("yield mode=auto"), 1)
        G.set_mode("free")  # 強制可用：新的一輪不再讓出
        asyncio.run(GG.loop(lambda: on, probes=self.probes, log_path=self.log, sleep=_nosleep, rounds=1))
        self.assertEqual(self.log_text().count("yield mode="), 1)

    def test_loop_survives_bad_settings(self):
        def broken():
            raise RuntimeError("db locked")
        asyncio.run(GG.loop(broken, probes=self.probes, log_path=self.log, sleep=_nosleep, rounds=2))
        self.assertFalse(G.gaming())

    def test_defer_hooks(self):
        fake = types.SimpleNamespace(_units=[1], embedder=mock.Mock(), defer_batch=lambda: True)
        fake.embedder.available.return_value = True
        self.assertEqual(line_context.LineContext.backfill_unit_vectors(fake), 0)
        fake.embedder.embed.assert_not_called()


# ---------- 設定（存在主人名下） ----------

class Settings(Isolated):
    def setUp(self):
        super().setUp()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)

    def test_defaults_without_owner(self):
        self.assertEqual(GG.settings(None, None), GG.defaults())
        self.assertEqual(GG.settings(self.db, "u1")["gpu_game_list"], GG.split_words(GG.WORDS["gpu_game_list"][1]))

    def test_set_and_read_back(self):
        self.assertIn("打開", GG.set_option(self.db, "u1", "gpu_auto", True))
        self.assertIn("存好了", GG.set_option(self.db, "u1", "gpu_poll_s", "10"))
        self.assertIn("2～30", GG.set_option(self.db, "u1", "gpu_poll_s", "99"))
        self.assertIn("2 個", GG.set_option(self.db, "u1", "gpu_game_list", "A.exe，b.exe\n"))
        got = GG.settings(self.db, "u1")
        self.assertTrue(got["gpu_auto"])
        self.assertEqual(got["gpu_poll_s"], 10)
        self.assertEqual(got["gpu_game_list"], ["a.exe", "b.exe"])
        GG.set_option(self.db, "u1", "gpu_game_list", "default")
        self.assertEqual(GG.settings(self.db, "u1")["gpu_game_list"], GG.split_words(GG.WORDS["gpu_game_list"][1]))
        self.assertIn("關掉", GG.set_option(self.db, "u1", "gpu_auto", False))
        self.assertFalse(GG.settings(self.db, "u1")["gpu_auto"])
        self.assertIn("不認得", GG.set_option(self.db, "u1", "nope", 1))

    def test_panel_state_shape(self):
        st = GG.panel_state(self.db, "u1")
        self.assertEqual(st["mode"], "auto")
        self.assertFalse(st["auto_on"])
        self.assertIn("預設", st["auto_text"])
        self.assertEqual([k for k, _l, _on in st["switches"]][0], "gpu_auto")
        self.assertEqual(len(st["switches"]) + len(st["numbers"]) + len(st["words"]), len(GG.OPS))
        self.assertEqual([m for m, _l in st["modes"]], list(G.MODES))

    def test_panel_ops(self):
        import line_web_panel as W
        poked = []

        async def changed():
            poked.append(1)
            return True
        said = asyncio.run(W.act(self.db, None, "u1", {"op": "gpu_auto", "value": True}, {"gpu_changed": changed}))
        self.assertIn("打開", said)
        self.assertEqual(poked, [1])
        asyncio.run(W.act(self.db, None, "u1", {"op": "gpu_3d_pct", "value": "30"}, {}))
        self.assertEqual(GG.settings(self.db, "u1")["gpu_3d_pct"], 30)


if __name__ == "__main__":
    unittest.main()
