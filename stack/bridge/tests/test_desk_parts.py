"""錄音判斷說完、播放回合、截圖 PNG、每個螢幕的隱私、OCR 整理、每天一筆、快捷鍵解析。
不錄音、不截圖、不播放、不註冊快捷鍵：全部用假的。"""
import array
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
import zlib
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_desk_audio as audio  # noqa: E402
import line_desk_hotkey as hotkey  # noqa: E402
import line_desk_screen as screen  # noqa: E402


class EndpointerTests(unittest.TestCase):
    def feed(self, gate, levels):
        for level in levels:
            why = gate.feed(level)
            if why != "wait":
                return why
        return "wait"

    def test_done_after_silence(self):
        gate = audio.Endpointer(silence_ms=1000)
        self.assertEqual(self.feed(gate, [100] * 3 + [5000] * 10 + [100] * 9), "wait")
        self.assertEqual(gate.feed(100), "done")

    def test_short_click_is_not_speech(self):
        gate = audio.Endpointer(silence_ms=700)
        self.assertEqual(self.feed(gate, [100] * 3 + [5000] + [100] * 100), "none")
        self.assertFalse(gate.speaking)

    def test_max_and_noisy_room(self):
        gate = audio.Endpointer(silence_ms=1000, max_ms=2000)
        self.assertEqual(self.feed(gate, [100] * 3 + [5000] * 30), "max")
        loud_room = audio.Endpointer()
        self.feed(loud_room, [1000] * 3)
        self.assertEqual(loud_room.threshold(), 3000)  # 底噪 ×3

    def test_rms(self):
        self.assertEqual(audio.rms(b""), 0.0)
        self.assertAlmostEqual(audio.rms(array.array("h", [1000, -1000] * 50).tobytes()), 1000.0)


class PlayerTests(unittest.TestCase):
    def temp(self):
        handle, path = tempfile.mkstemp(suffix=".wav")
        os.close(handle)
        return path

    def wait(self, player, total, *paths):
        """等播放執行緒做完：次數到了、檔案也刪了（計數在刪檔之前，所以兩個都要等）。"""
        for _ in range(500):
            if sum(player.counts.values()) >= total and not any(os.path.exists(p) for p in paths):
                return
            time.sleep(0.01)

    def test_old_turn_is_skipped_and_files_removed(self):
        commands = []

        def mci(command):
            commands.append(command.split()[0])
            return 0, "stopped"

        player = audio.Player(mci)
        player.stop(5)  # 已經到第 5 輪
        old, new = self.temp(), self.temp()
        player.play(old, 4)
        player.play(new, 5)
        self.wait(player, 2, old, new)
        player.close()
        self.assertEqual(player.counts["skipped"], 1)
        self.assertEqual(player.counts["played"], 1)
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(new))
        self.assertIn("open", commands)
        self.assertIn("close", commands)

    def test_stop_interrupts_playback(self):
        started = threading.Event()

        def mci(command):
            if command.startswith("play"):
                started.set()
            return 0, "playing"  # 永遠在播：只有 stop() 能停

        player = audio.Player(mci)
        path = self.temp()
        player.play(path, 1)
        self.assertTrue(started.wait(2))
        player.stop(2)
        for _ in range(200):
            if not os.path.exists(path):
                break
            time.sleep(0.01)
        player.close()
        self.assertFalse(os.path.exists(path))

    def test_open_error_counts(self):
        player = audio.Player(lambda command: (263, ""))
        path = self.temp()
        player.play(path, 1)
        self.wait(player, 1, path)
        player.close()
        self.assertEqual(player.counts["errors"], 1)
        self.assertFalse(os.path.exists(path))


def decode_png(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, chunks = 8, {}
    while pos < len(data):
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunks[kind] = data[pos + 8:pos + 8 + size]
        pos += 12 + size
    width, height = struct.unpack(">II", chunks[b"IHDR"][:8])
    return width, height, zlib.decompress(chunks[b"IDAT"])


MONS = [{"index": 1, "left": 0, "top": 0, "width": 2560, "height": 1440, "work": (0, 0, 2560, 1392),
         "primary": True},
        {"index": 2, "left": 2560, "top": 0, "width": 1920, "height": 1080, "work": (2560, 0, 4480, 1032),
         "primary": False}]
CFG = {"never": ["secret.exe"], "name_only": ["line.exe"], "sensitive": ["密碼", "bank"], "apps": "on",
       "titles": "off"}


class ScreenTests(unittest.TestCase):
    def test_png_is_valid_rgb(self):
        bgra = bytes([10, 20, 30, 0]) * 6  # 3x2，BGRA
        width, height, raw = decode_png(screen.png(3, 2, bgra))
        self.assertEqual((width, height), (3, 2))
        self.assertEqual(raw[0], 0)  # 每列開頭的濾波位元組
        self.assertEqual(raw[1:4], bytes([30, 20, 10]))  # 轉成 RGB

    def test_black_and_shots(self):
        self.assertTrue(screen.black(bytes(4 * 5000)))
        self.assertFalse(screen.black(bytes([0, 0, 9, 0]) * 5000))
        grab = lambda mon, side: (2, 2, bytes(16)) if mon["index"] == 1 else (2, 2, bytes([1, 2, 3, 0]) * 4)  # noqa: E731
        got = screen.shots(MONS, grab=grab)
        self.assertEqual([index for index, _ in got], [2])  # 黑畫面跳過

    def test_pick_and_fit(self):
        self.assertEqual(len(screen.pick(MONS, "all")), 2)
        self.assertEqual([m["index"] for m in screen.pick(MONS, "2")], [2])
        self.assertEqual(screen.fit(2560, 1440, 1568), (1568, 882))
        self.assertEqual(screen.fit(800, 600, 1568), (800, 600))

    def test_screen_blocked(self):
        self.assertIsNone(screen.screen_blocked(CFG, [("code.exe", "app.py")]))
        self.assertEqual(screen.screen_blocked(CFG, [("code.exe", ""), ("secret.exe", "")]), "never")
        self.assertEqual(screen.screen_blocked(CFG, [("LINE.exe", "聊天")]), "name_only")
        self.assertEqual(screen.screen_blocked(CFG, [("chrome.exe", "新分頁 - Google Chrome (Incognito)")]),
                         "incognito")
        self.assertEqual(screen.screen_blocked(CFG, [("chrome.exe", "My Bank - 登入")]), "sensitive")

    def test_windows_on_checks_five_points(self):
        points = []

        def peek(x, y):
            points.append((x, y))
            return ("code.exe", "t") if x < 2560 else ("", "")

        self.assertEqual(screen.windows_on(MONS[0], peek), [("code.exe", "t")])
        self.assertEqual(len(points), 5)
        self.assertEqual(screen.windows_on(MONS[1], peek), [])

    def test_tidy_ocr(self):
        text = "小 星 正 在 看 螢 幕\n我的密碼是 1234\n帳號 0912 345 678 已綁定\n...\n小 星 正 在 看 螢 幕"
        tidy = screen.tidy_ocr(text, CFG)
        self.assertIn("小星正在看螢幕", tidy)
        self.assertNotIn("密碼", tidy)
        self.assertNotIn("345", tidy)
        self.assertEqual(tidy.count("小星正在看螢幕"), 1)
        self.assertLessEqual(len(screen.tidy_ocr("很長的一行字" * 50, CFG, limit=20)), 21)

    def test_lines(self):
        line = screen.screen_line(CFG, 1, "code.exe", "", "def main")
        self.assertEqual(line, "螢幕1：code.exe（寫程式），畫面上有「def main」")
        self.assertEqual(screen.screen_line(CFG, 2, "", "", ""), "")
        self.assertIn("本機讀字", screen.activity_line([line, ""]))
        self.assertEqual(screen.activity_line([]), "")

    def test_ocr_png_removes_temp_files(self):
        seen = {}

        def runner(script, path):
            seen["files"] = (script, path)
            self.assertTrue(os.path.exists(path))
            return "字"

        self.assertEqual(screen.ocr_png(b"png", runner), "字")
        self.assertFalse(os.path.exists(seen["files"][0]))
        self.assertFalse(os.path.exists(seen["files"][1]))
        self.assertFalse(os.path.exists(os.path.dirname(seen["files"][1])))


class DigestTests(unittest.TestCase):
    def test_day_change_returns_finished_day(self):
        digest = screen.Digest()
        self.assertIsNone(digest.add("2026-11-20", "寫程式", 2))
        for _ in range(40):
            digest.add("2026-11-20", "寫程式", 2)
        digest.add("2026-11-20", "看影片", 30)
        digest.add("2026-11-20", None, 2)  # 隱私跳過的不記
        finished = digest.add("2026-11-21", "看網頁", 2)
        self.assertEqual(finished[0], "2026-11-20")
        text = screen.Digest.summary(*finished)
        self.assertTrue(text.startswith("11/20 他在電腦上："))
        self.assertIn("寫程式約 1 小時 22 分", text)
        self.assertIn("看影片約 30 分鐘", text)
        self.assertEqual(screen.Digest.summary("2026-11-20", {"x": 4}), "")


class HotkeyTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(hotkey.parse("Ctrl+Shift+P"), (0x2 | 0x4, ord("P")))
        self.assertEqual(hotkey.parse("alt＋F9"), (0x1, 0x78))
        self.assertEqual(hotkey.parse("Win+Space"), (0x8, 0x20))
        self.assertIsNone(hotkey.parse("P"))  # 單鍵會吃掉他打字
        self.assertIsNone(hotkey.parse("Hyper+P"))
        self.assertIsNone(hotkey.parse("Ctrl+Shift+Banana"))
        self.assertEqual(hotkey.label("ctrl+shift+p"), "Ctrl+Shift+P")

    def test_bad_combo_is_not_registered(self):
        keys = hotkey.Hotkey(lambda: None)
        self.assertFalse(keys.set("P"))
        self.assertEqual(keys.registered, "")
        self.assertEqual(keys.errors.get("bad-combo"), 1)

    def test_default_is_ctrl_alt_l(self):
        """預設 Ctrl+Alt+L：Ctrl+Shift+P 會搶走 VS Code 指令面板和瀏覽器無痕視窗。"""
        import line_pet_presence
        default = line_pet_presence.LISTS["hotkey"][1] if "hotkey" in line_pet_presence.LISTS \
            else line_pet_presence.SETTINGS["hotkey"][2]
        self.assertEqual(default, "Ctrl+Alt+L")
        self.assertEqual(hotkey.parse(default), (0x2 | 0x1, ord("L")))


if __name__ == "__main__":
    unittest.main()
