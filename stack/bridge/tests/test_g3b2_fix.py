"""規則修正：
- 晚回時間閘門、後台割席句／便條
- reply_pacing 的常數進設定（預設＝原值；看字詞的兩個已退役）
- search_inner_hybrid 預設維持 0、新路徑照使用者存的值；【剛說過】上限跟著 history_tokens
- DSH session-log 兩種關法都在
假資料、不打 API、不碰線上 DB。"""
import os
import sqlite3
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BRIDGE))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import line_memcheck  # noqa: E402
import line_style  # noqa: E402
import reply_pacing  # noqa: E402
from mood_fixtures import memdb  # noqa: E402


class B8Pacing(unittest.TestCase):
    def tearDown(self):
        reply_pacing.tune(None, None)  # 放回預設

    def test_tuning_constants_default_to_original(self):
        self.assertEqual(len(reply_pacing.TUNING), 9)
        values = reply_pacing.tune(None, None)
        self.assertEqual(values["MAX_CHARS"], 1600)
        self.assertEqual(values["POLL"], 0.25)
        self.assertEqual(values["FLOOR_CAP"], 15.0)
        self.assertEqual(reply_pacing.PROFILES, reply_pacing.BASE_PROFILES)
        for name, (label, choices, default, attr, cast) in reply_pacing.TUNING.items():
            self.assertIn(default, choices, name)
            self.assertTrue(reply_pacing.TUNING_HINTS.get(name), name)
            self.assertIn(name, reply_pacing.SETTINGS)

    def test_settings_apply(self):
        db = sqlite3.connect(":memory:")
        reply_pacing.set_option(db, "u", "pace_wait_scale", "1.5")
        reply_pacing.set_option(db, "u", "pace_max_chars", "800")
        values = reply_pacing.tune(db, "u")
        self.assertEqual(values["MAX_CHARS"], 800)
        key = next(iter(reply_pacing.BASE_PROFILES))
        self.assertAlmostEqual(reply_pacing.PROFILES[key][0], round(reply_pacing.BASE_PROFILES[key][0] * 1.5, 3))
        db.close()

    def test_panels_and_doc(self):
        import settings_doc_rows
        for name in reply_pacing.TUNING:
            self.assertIn(f"rp_{name}", settings_doc_rows.ROWS, name)
        control = (BRIDGE / "line_control_page.py").read_text(encoding="utf-8")
        self.assertIn('more("rp_tune"', control)  # LINE 控制頁
        self.assertEqual(reply_pacing.panel_state(None, None)["tuning"], list(reply_pacing.TUNING))
        notices = (BRIDGE.parent / "third_party" / "NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("reply_pacing", notices)

    def test_notices_say_what_was_taken_from_maibot_ki047(self):
        """reply_pacing 用了 MaiBot 的說法（SHORT_STYLES）和引用機率公式，NOTICES 不能再寫「只拿數字」。
        現在說法那部分刪了（不再隨機下「這次回短」的指示），NOTICES 也只留還在用的。"""
        notices = (BRIDGE.parent / "third_party" / "NOTICES.md").read_text(encoding="utf-8")
        self.assertNotIn("Only numbers are taken, no code", notices)
        row = next(line for line in notices.splitlines() if line.startswith("| MaiBot"))
        for used in ("formula", "coefficients", "GPL-3.0"):
            self.assertIn(used, row)
        self.assertNotIn("SHORT_STYLES", row)
        self.assertFalse(hasattr(reply_pacing, "SHORT_STYLES"))


class G2cRisks(unittest.TestCase):
    def test_inner_hybrid_follows_owner_setting_on_new_path(self):
        # 使用者存的值由 apply_guards 讀回，新路徑（xl_finish 每輪叫 apply_guards）和舊路徑拿到同一個值。
        self.assertEqual(line_memcheck.NUMBERS["search_inner_hybrid"][1], 1)
        db = memdb()
        try:
            line_memcheck.set_option(db, "u", "search_inner_hybrid", "0")
            line_memcheck._numbers.clear()
            line_style.apply_guards(db, "u")
            self.assertEqual(line_memcheck.number("search_inner_hybrid"), 0)
        finally:
            line_memcheck.apply(sqlite3.connect(":memory:"), "u-default")
        self.assertEqual(line_memcheck.number("search_inner_hybrid"), 1)


class B18PastDetail(unittest.TestCase):
    """細節比對誤傷換說法。目標：說錯的照抓、換說法不動。
    現在只記錄（past_detail＝log），抓到也一個字都不改。"""

    def verdict(self, memory, reply, turn="嗯"):
        import line_guard as G  # noqa: PLC0415
        saved = G.PAST_DETAIL
        G.PAST_DETAIL = "log"
        try:
            ev = G._Evidence([memory, turn])
            return G._verdict(reply, ev), G._detail_problem(reply, ev.grams(), ev.texts)
        finally:
            G.PAST_DETAIL = saved

    def test_wrong_details_still_caught(self):
        for memory, reply, kind in (
                ("他說下個月要去大阪玩五天", "你上次說下個月要去京都玩五天。", "said"),
                ("他說他在台中的公司上班", "你之前說你在台南的公司上班。", "said"),
                ("他說週末要跟同事去墾丁衝浪", "你上次說週末要跟同事去墾丁浮潛。", "said"),
                ("他說他最喜歡的電影是《全面啟動》", "你之前說你最喜歡的電影是星際效應。", "said"),
                ("他說他一天喝兩杯咖啡", "你上次說你一天喝4杯咖啡。", "number"),
                ("他說他每個月房租是12000元", "你之前說房租每個月1萬5。", "number"),
                ("他說他明天要去簡報", "你之前說你明天不去簡報。", "said")):
            self.assertEqual(self.verdict(memory, reply), ("ok", kind), reply)

    def test_paraphrase_left_alone(self):
        for memory, reply in (
                ("他說想開始學吉他", "你之前說想開始練吉他。"),
                ("他養了兩隻貓", "你之前說家裡有2隻貓。"),
                ("他之前說每天要跑步5公里", "你之前說每天都跑五公里。"),
                ("他說他每個月房租是12000元", "你之前說房租一個月1萬2。"),
                ("他說12月20日要去考多益", "你之前說20號要考多益。"),
                ("他說他最喜歡的電影是《全面啟動》", "你之前說你超愛全面啟動那部。"),
                ("他說他一天喝兩杯咖啡", "你上次說你一天喝2杯咖啡。")):
            self.assertEqual(self.verdict(memory, reply), ("ok", None), reply)

    def test_memory_frame_and_date_not_evidence(self):
        memory = "## 約定與背景\n- 他的狗叫麻糬，今年3歲（1/5） [只記得有這回事]"
        self.assertEqual(self.verdict(memory, "你之前說麻糬今年5歲。")[1], "number")  # 日期的 5 不能當成歲數
        self.assertEqual(self.verdict(memory, "你之前說麻糬今年3歲。"), ("ok", None))
        memory = "- 他說他每個月房租是12000元（1/5） [只記得有這回事]"
        self.assertEqual(self.verdict(memory, "你之前說房租一個月1萬2。"), ("ok", None))

    def test_cn_values_need_a_measure_word(self):
        import line_guard as G  # noqa: PLC0415
        self.assertEqual(G._cn_values("一天喝兩杯，七點起床"), {1.0, 2.0, 7.0})
        self.assertEqual(G._cn_values("（週五）一起去"), set())

class B20SessionLogOff(unittest.TestCase):
    """session-log 在她的大腦裡是關的。"""

    def test_brain_patch_turns_it_off(self):
        source = (BRIDGE / "dsh_service.py").read_text(encoding="utf-8")
        self.assertIn('{"id": "session-log-deepseek", "disabled": True, "config": {"enabled": False}}', source)


if __name__ == "__main__":
    unittest.main()
