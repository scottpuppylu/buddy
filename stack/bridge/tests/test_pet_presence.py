"""在不在電腦前、手動優先、勿擾到時恢復、LINE 固定說法、標題過濾、泡泡閘門、心情對照表。
全部是本機規則，不叫模型。"""
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import line_inner  # noqa: E402
import line_pet_presence as P  # noqa: E402

MIN = 60
NOW = 1_800_000_000.0


def cfg(**over):
    """預設設定（清單照 items() 的樣子：小寫、一行一個）。"""
    base = {name: spec[2] for name, spec in P.SETTINGS.items()}
    base |= {name: [x.strip().lower() for x in spec[1].splitlines() if x.strip()] for name, spec in P.LISTS.items()}
    base.update(over)
    return base


def seen(idle=0, app="code.exe", title="", locked=False, fullscreen=False):
    return {"idle": idle, "app": app, "title": title, "locked": locked, "saver": False, "fullscreen": fullscreen}


class InferTest(unittest.TestCase):
    def test_states_from_local_signals(self):
        c = cfg()
        self.assertEqual(P.infer(c, seen(idle=5), NOW), ("active", "input"))
        self.assertEqual(P.infer(c, seen(idle=5 * MIN), NOW), ("nearby", "still"))
        self.assertEqual(P.infer(c, seen(idle=16 * MIN), NOW), ("away", "idle"))
        self.assertEqual(P.infer(c, seen(locked=True), NOW), ("away", "locked"))
        self.assertEqual(P.infer(c, seen(), NOW, slept=True), ("away", "asleep"))
        self.assertEqual(P.infer(c, seen(idle=20 * MIN, fullscreen=True), NOW), ("nearby", "fullscreen"))
        self.assertEqual(P.infer(c, None, NOW), ("nearby", "unknown"))  # 讀不到＝安靜

    def test_watch_list_counts_as_nearby(self):
        self.assertEqual(P.infer(cfg(), seen(idle=40 * MIN, app="vlc.exe"), NOW), ("nearby", "watching"))

    def test_phone_line_signal(self):
        c = cfg()
        self.assertEqual(P.infer(c, seen(idle=6 * MIN), NOW, last_line=NOW - 3 * MIN), ("away", "phone"))
        self.assertEqual(P.infer(c, seen(idle=1 * MIN), NOW, last_line=NOW - 3 * MIN)[0], "active")
        self.assertEqual(P.infer(cfg(phone="off"), seen(idle=6 * MIN), NOW, last_line=NOW - 3 * MIN)[0], "nearby")


class FakeWin:
    """假的 user32／shell32：前景視窗矩形、螢幕矩形、通知狀態。"""
    def __init__(self, quns, rect, monitor=(0, 0, 1920, 1080), cls="Game"):
        self.quns, self.rect, self.monitor, self.cls = quns, rect, monitor, cls

    def SHQueryUserNotificationState(self, ref):
        ref._obj.value = self.quns
        return 0

    def GetClassNameW(self, hwnd, buf, size):
        buf.value = self.cls

    def MonitorFromWindow(self, hwnd, flag):
        return 1

    def GetWindowRect(self, hwnd, ref):
        r = ref._obj
        r.left, r.top, r.right, r.bottom = self.rect
        return 1

    def GetMonitorInfoW(self, monitor, ref):
        m = ref._obj.rcMonitor
        m.left, m.top, m.right, m.bottom = self.monitor
        return 1


class FullscreenTest(unittest.TestCase):
    def check(self, quns, rect, **kw):
        win = FakeWin(quns, rect, **kw)
        return P._fullscreen(win, win, 1)

    def test_busy_flag_alone_is_not_fullscreen(self):
        # 實機：覆蓋層程式讓 QUNS_BUSY 一直亮，前景是小視窗 → 不能算全螢幕，否則永遠判不到「不在」
        self.assertFalse(self.check(2, (100, 100, 1000, 900)))
        self.assertTrue(self.check(2, (0, 0, 1920, 1080)))  # 無邊框全螢幕遊戲／影片

    def test_d3d_and_presentation_count(self):
        self.assertTrue(self.check(3, (100, 100, 200, 200)))
        self.assertTrue(self.check(4, (100, 100, 200, 200)))

    def test_desktop_never_fullscreen(self):
        self.assertFalse(self.check(1, (0, 0, 1920, 1080), cls="WorkerW"))


class TrackerTest(unittest.TestCase):
    def test_manual_beats_inference_but_not_dnd_or_fullscreen(self):
        t, c = P.Tracker(), cfg()
        t.set_manual("away", NOW)
        self.assertEqual(t.decide(c, seen(idle=0), NOW), ("away", "manual"))
        self.assertEqual(t.decide(c, seen(idle=0, fullscreen=True), NOW), ("nearby", "fullscreen"))
        t.set_manual("here", NOW)
        self.assertEqual(t.decide(c, seen(idle=40 * MIN), NOW), ("active", "manual"))
        self.assertEqual(t.decide(c, seen(locked=True), NOW), ("away", "locked"))
        t.set_manual("dnd", NOW, 2)
        self.assertEqual(t.decide(c, seen(idle=0), NOW), ("nearby", "dnd"))

    def test_dnd_expires_back_to_auto(self):
        t, c = P.Tracker(), cfg()
        t.set_manual("dnd", NOW, 1)
        self.assertEqual(t.manual_view(NOW + 30 * MIN), {"mode": "dnd", "minutes_left": 30})
        self.assertEqual(t.decide(c, seen(idle=0), NOW + 61 * MIN), ("active", "input"))
        self.assertEqual(t.manual["mode"], "auto")

    @staticmethod
    def run_ticks(t, c, start, end, make, step=30):
        """每 step 秒跑一輪（跟真的背景工作一樣），收集全部事件。"""
        events, now = [], start
        while now <= end:
            events += t.update(c, make(now), now)
            now += step
        return events

    def test_events_sleep_wake_back_segment(self):
        t, c = P.Tracker(), cfg()
        self.assertEqual(t.update(c, seen(idle=0), NOW), [])  # nearby -> active 不算回來
        # 最後一次鍵鼠在 NOW；閒置到 15 分鐘被判定不在，離開的起點要算回 NOW
        gone = self.run_ticks(t, c, NOW + 30, NOW + 25 * MIN, lambda now: seen(idle=now - NOW))
        self.assertEqual([e[0] for e in gone], ["sleep"])
        back = t.update(c, seen(idle=0), NOW + 25 * MIN + 30)
        self.assertEqual([e[0] for e in back], ["wake", "back"])
        self.assertGreaterEqual(back[1][1], 25 * MIN)
        t.update(c, seen(idle=0, app="code.exe"), NOW + 26 * MIN)
        work = self.run_ticks(t, c, NOW + 26 * MIN + 30, NOW + 80 * MIN, lambda now: seen(idle=0, app="code.exe"))
        self.assertEqual(work, [])
        events = t.update(c, seen(idle=0, app="chrome.exe"), NOW + 80 * MIN + 30)
        self.assertEqual(events, [("segment", ("code.exe", 55, "chrome.exe"))])

    def test_computer_sleep_counts_from_last_tick(self):
        t, c = P.Tracker(), cfg()
        t.update(c, seen(idle=0), NOW)
        self.assertEqual([e[0] for e in t.update(c, seen(idle=0), NOW + 40 * MIN)], ["sleep"])  # 睡過一覺
        back = t.update(c, seen(idle=0), NOW + 40 * MIN + 30)
        self.assertEqual([e[0] for e in back], ["wake", "back"])
        self.assertGreaterEqual(back[1][1], 40 * MIN)

    def test_short_absence_is_not_back(self):
        t, c = P.Tracker(), cfg()
        t.update(c, seen(idle=0), NOW)
        locked = self.run_ticks(t, c, NOW + 30, NOW + 5 * MIN, lambda now: seen(locked=True))
        self.assertEqual([e[0] for e in locked], ["sleep"])
        self.assertEqual([e[0] for e in t.update(c, seen(idle=0), NOW + 5 * MIN + 30)], ["wake"])

    def test_manual_away_asks_once_when_input_returns(self):
        t, c = P.Tracker(), cfg()
        t.set_manual("away", NOW)
        self.assertIn(("ask_back", None), t.update(c, seen(idle=2), NOW))
        self.assertNotIn(("ask_back", None), t.update(c, seen(idle=2), NOW + 30))


class PhraseTest(unittest.TestCase):
    def test_fixed_phrases_only_whole_sentence(self):
        self.assertEqual(P.match_phrase("勿擾 2 小時"), ("dnd", 2))
        self.assertEqual(P.match_phrase("勿擾3"), ("dnd", 3))
        for said in ("我出門了", "我回來了", "我出門了，晚點聊這部電影好不好", "這兩小時別吵我"):  # 由她聽懂（工具 desk）
            self.assertIsNone(P.match_phrase(said), said)
        self.assertIsNone(P.match_phrase("勿擾 30 小時"))
        self.assertIsNone(P.match_phrase("今天好累"))


class TitleTest(unittest.TestCase):
    def test_titles_default_follows_live_and_off_blocks(self):
        # 預設改成開著；關掉就不讀標題
        self.assertEqual(P.SETTINGS["titles"][2], "on")
        self.assertFalse(P.title_allowed(cfg(titles="off"), "chrome.exe", "YouTube - 好聽的歌"))

    def test_filters(self):
        c = cfg(titles="on", never=["secret.exe"])
        self.assertTrue(P.title_allowed(c, "chrome.exe", "YouTube - 歌"))
        self.assertFalse(P.title_allowed(c, "chrome.exe", "InPrivate - 某網站"))
        self.assertFalse(P.title_allowed(c, "chrome.exe", "網路銀行 登入"))
        self.assertFalse(P.title_allowed(c, "outlook.exe", "收件匣"))  # 只給程式名
        self.assertFalse(P.title_allowed(c, "secret.exe", "anything"))

    def test_prompt_line_has_category_not_title(self):
        c = cfg(titles="on")
        line = P.prompt_line(c, "chrome.exe", "YouTube - 某首很私人的歌名")
        self.assertIn("看影片", line)
        self.assertNotIn("私人的歌名", line)
        self.assertEqual(P.prompt_line(cfg(never=["code.exe"]), "code.exe", ""), "")
        self.assertEqual(P.prompt_line(cfg(apps="off"), "code.exe", ""), "")
        self.assertIn("切到", P.prompt_line(c, "chrome.exe", "", 50, "code.exe"))


class MoodMapTest(unittest.TestCase):
    def test_map(self):
        c = cfg()
        self.assertEqual(P.mood_anim(c, "開心"), "点击回应-开心跃动")
        self.assertIsNone(P.mood_anim(c, "平靜"))  # 空白＝待機
        self.assertIsNone(P.mood_anim(c, "不存在的心情"))


class SettingsTest(unittest.TestCase):
    def test_round_trip_and_validation(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_inner.init(db)
        self.assertEqual(P.setting(db, "u", "bubble_dismiss"), "5")
        self.assertIn("已存", P.set_option(db, "u", "never", "Game.exe, chat.exe"))
        self.assertEqual(P.items(db, "u", "never"), ["game.exe", "chat.exe"])
        self.assertEqual(P.set_option(db, "u", "bubble_dismiss", "99"), "不認得這個選項。")
        self.assertIn("關", P.set_option(db, "u", "titles", "false"))
        self.assertEqual(P.setting(db, "u", "titles"), "off")
        self.assertEqual(P.set_option(db, "u", "nope", "x"), "不認得這個設定。")


if __name__ == "__main__":
    unittest.main()
