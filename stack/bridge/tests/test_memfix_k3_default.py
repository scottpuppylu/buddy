"""core_mode 預設改 layered。layered 模式下的補測。

以前會這樣（不能再發生）：
- 夜間 L2 換版前沒有刷新出處程度：bridge 剛重啟（_levels 是 None）時整份 L2 沒有 [大概記得] 這類標註；
  上一輪對話之後才記下的記憶被當成「沒有出處」標 [只記得有這回事]，而且這一版整天不換。
照舊的：
- 原本是 all、影子已經建過 L2 版本的資料庫切到 layered：第一輪核心區不是空的、照用影子那版（不重建），
  白天新記的走 delta。
- 白天重啟 bridge（補跑時段外）：layered 不存規則版核心（skipped:layered），L2 換版（0 次 LLM）照跑。
- 沒有原話的舊記憶（l2_unsourced，預設開）：開著進 L2、標 [只記得有這回事]、不回填出處；關掉跟之前一樣排除；
  切換開關當天就重組一版（指紋含開關）；400 條假記憶加一批沒出處的，L2 仍 ≤ 1500 tokens。
- 設定頁：分層模式下夜間整理那行不再顯示 all 的「核心區 N 版」，也不給「核心區退回上一版」。
只用假資料，資料庫放系統暫存區。
"""
import asyncio
import sys
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_layered  # noqa: E402
import line_memory  # noqa: E402
import line_nightly  # noqa: E402
import test_memfix_k1 as K1  # noqa: E402
from test_memfix_k2 import NOW, Base, _src, at, frozen, mem, seed, synthetic  # noqa: E402


def _body(core):
    for head in (LC.CORE_HEADER, LC.CERTAINTY_NOTE):
        core = core.removeprefix(head)
    return core


class LayeredNightLevels(Base):
    def setUp(self):
        super().setUp()
        LC.CORE_MODE = "layered"

    def test_night_l2_after_restart_has_certainty_tags(self):
        memories = seed(self.ctx)
        # v1：只有系統摘要、沒有原話（出處程度 1）→ 要標 [大概記得]
        with self.ctx.db:
            line_facts.track(self.ctx.db, "add", "v1", None, "他喜歡爬山",
                             source={"evidence": None, "said_at": at(2026, 3, 3), "msg_id": None,
                                     "speaker": "summary", "channel": "line"},
                             label="review", now=at(2026, 3, 3))
            self.ctx.db.execute("INSERT OR REPLACE INTO mem_importance VALUES ('v1', 3)")
        memories = memories + [mem("v1", "他喜歡爬山", "line/preferences", at(2026, 3, 3))]
        self.assertIsNone(self.ctx._levels)  # bridge 剛重啟，夜間整理比第一輪對話先跑
        night = at(2026, 11, 29, 3)
        with frozen(night):
            rep = asyncio.run(line_layered.nightly(self.ctx, memories, night))
        self.assertTrue(rep["changed"])
        row = line_layered.active(self.ctx.db)
        # 標註只看出處（不模擬遺忘）：只剩摘要的 v1 標 [大概記得]；
        # 有原話的那條 a1（記了很久）不會因為久就被標；跟白天第一輪對話建的版本一樣
        self.assertIn("- 他喜歡爬山（3/3） [大概記得]", row["text"])
        self.assertIn("- 他不想被問薪水，聊到錢要點到為止（4/2）\n", row["text"] + "\n")
        self.assertNotIn("點到為止（4/2） [", row["text"])

    def test_night_l2_uses_levels_newer_than_last_turn(self):
        memories = seed(self.ctx)
        self.build(memories)  # 白天一輪對話：讀了一次出處程度
        with self.ctx.db:  # 那一輪之後背景整理才記下（有原話）
            line_facts.track(self.ctx.db, "add", "n1", None, "他開始學衝浪",
                             source=_src("n1", "他開始學衝浪", NOW + 600), label="review", now=NOW + 600)
        memories2 = memories + [mem("n1", "他開始學衝浪", "line/preferences", NOW + 600)]
        night = at(2026, 11, 29, 3)
        with frozen(night):
            asyncio.run(line_layered.nightly(self.ctx, memories2, night))
        row = line_layered.active(self.ctx.db)
        line = next(ln for ln in row["text"].splitlines() if "衝浪" in ln)
        self.assertEqual(line, "- 他開始學衝浪（11/28）")  # 有原話、剛記的：不標「只記得有這回事」


class SwitchFromAll(Base):
    def test_first_layered_turn_uses_shadow_version_and_delta(self):
        LC.CORE_MODE = "all"
        memories = seed(self.ctx)
        self.build(memories)  # all 模式：影子建了一版 L2
        night = at(2026, 11, 29, 3)
        with frozen(night):  # all 模式的夜間整理也換影子那版
            asyncio.run(line_layered.nightly(self.ctx, memories, night))
        shadow_v = line_layered.active(self.ctx.db)
        self.assertIsNotNone(shadow_v)
        day = at(2026, 11, 29, 14)
        with self.ctx.db:  # 白天新記一條
            line_facts.track(self.ctx.db, "add", "n1", None, "他開始學衝浪",
                             source=_src("n1", "他開始學衝浪", day - 600), label="review", now=day - 600)
        memories2 = memories + [mem("n1", "他開始學衝浪", "line/preferences", day - 600)]
        LC.CORE_MODE = "layered"  # 設定頁切成分層
        core, tech, _rel = self.build(memories2, now=day)
        body = _body(core)
        self.assertTrue(body.strip())
        self.assertTrue(core.startswith(LC.CORE_HEADER + LC.CERTAINTY_NOTE))
        self.assertEqual(line_layered.active(self.ctx.db)["id"], shadow_v["id"])  # 切換當天不重建
        self.assertEqual(body, shadow_v["text"])
        for text in ("他叫阿明", "台中", "花店店長", "不想被問薪水", "無糖綠茶", "藍色和綠色", "不吃香菜"):
            self.assertIn(text, body)
        self.assertNotIn("衝浪", body)
        self.assertIn(LC.DELTA_HEADER + "- 他開始學衝浪", tech)  # 白天新記的走 delta
        self.assertIn("n1", self.ctx._l2_ids)
        view = "\n".join(t for _, t in self.ctx.last_injected["parts"])
        self.assertIn("他開始學衝浪", view)


class DaytimeRestartLayered(K1.Base):
    def test_daytime_restart_layered_skips_rules_core_but_versions_l2(self):
        self.addCleanup(setattr, LC, "CORE_MODE", LC.CORE_MODE)
        LC.CORE_MODE = "layered"
        self.add_day(1)
        web = K1.FakeLLM()
        self.ctx.db.execute("INSERT INTO nightly_runs VALUES ('2026-11-18', 0, '{}')")  # 清晨跑過了：白天只是重啟
        with K1.numbers(k_window_end=10, night_llm_calls=30, night_tokens=150000):
            report = self.nightly(web, now=K1.AFTERNOON)
        self.assertEqual(web.llm, [])
        self.assertEqual(report["core_version"], "skipped:layered")
        self.assertIsInstance(report["l2_version"], dict)
        self.assertIsInstance(report["l2_version"]["version"], int)
        self.assertEqual(self.ctx._meta("nightly_day"), time.strftime("%Y-%m-%d", time.localtime(K1.AFTERNOON)))


class UnsourcedInL2(Base):
    """以前存的、網頁上直接改的沒有原話，裡面有重要的身分和偏好，layered 也要常駐。"""

    def setUp(self):
        super().setUp()
        LC.CORE_MODE = "layered"

    def ids_of(self, row):
        import json
        return {i for e in json.loads(row["line_sources"]) for i in e["ids"]}

    def test_on_unsourced_in_l2_with_bare_tag(self):
        self.assertTrue(line_layered.on("l2_unsourced"))  # 預設開
        memories = seed(self.ctx)
        core, _tech, _rel = self.build(memories)
        self.assertEqual(line_facts.source_levels(self.ctx.db).get("u1"), 0)  # 網頁讀回、帳本沒出處
        row = line_layered.active(self.ctx.db)
        line = next(ln for ln in row["text"].splitlines() if "彈吉他" in ln)
        self.assertTrue(line.endswith(LC.TAGS["bare"]), line)
        self.assertIn(line, core)
        self.assertIn("u1", self.ids_of(row))
        self.assertIsNone(line_facts.evidence_of(self.ctx.db, "u1"))  # 不回填、不猜出處
        for bad in ("s0", "x1", "g1", "t1"):  # 被取代的舊值、已過、帳本已刪、技術照舊排除
            self.assertNotIn(bad, self.ids_of(row))
        for text in ("他住在台北", "高雄簡報", "小白", "docker"):
            self.assertNotIn(text, row["text"])

    def test_off_keeps_unsourced_out(self):
        line_layered._on["l2_unsourced"] = False
        memories = seed(self.ctx)
        self.build(memories)
        row = line_layered.active(self.ctx.db)
        self.assertNotIn("u1", self.ids_of(row))
        self.assertNotIn("彈吉他", row["text"])
        _pool, notes = line_layered.eligible(self.ctx, memories)
        self.assertEqual(notes["unsourced"], 1)

    def test_switch_change_rebuilds_same_day(self):
        memories = seed(self.ctx)
        self.build(memories)
        first = line_layered.active(self.ctx.db)
        self.assertIn("u1", self.ids_of(first))
        db = self.ctx.db
        self.assertIn("關掉", line_layered.set_option(db, "u-test", "sw_l2_unsourced", "off"))
        self.build(memories, now=NOW + 600)  # 同一天白天
        off = line_layered.active(db)
        self.assertNotEqual(off["id"], first["id"])
        self.assertNotIn("u1", self.ids_of(off))
        line_layered.set_option(db, "u-test", "sw_l2_unsourced", "on")
        self.build(memories, now=NOW + 1200)
        back = line_layered.active(db)
        self.assertNotEqual(back["id"], off["id"])
        self.assertIn("u1", self.ids_of(back))

    def test_400_memories_and_unsourced_under_budget(self):
        memories = seed(self.ctx) + synthetic(self.ctx, 400, at(2025, 12, 1), at(2026, 11, 27))
        legacy = [mem(f"old{i:03d}", f"他以前說過喜歡{i}號口味的冰淇淋", "line/preferences", at(2025, 1, 1) + i * 3600)
                  for i in range(60)]  # 以前存的，沒有出處
        legacy.append(mem("old_name", "他養的狗叫麻糬", "profile/basic", at(2025, 1, 1)))
        line_facts.mark_unsourced(self.ctx.db, legacy, now=at(2025, 1, 2))
        core, _tech, _rel = self.build(memories + legacy)
        body = _body(core)
        self.assertTrue(body.strip())
        self.assertLessEqual(line_memory.estimate_tokens(body), 1500)
        row = line_layered.active(self.ctx.db)
        self.assertLessEqual(line_memory.estimate_tokens(row["text"]), 1500)
        self.assertIn("他養的狗叫麻糬", row["text"])  # 沒出處的身分資料跟其他人一起排「關於你」
        import json
        slots = [e["ids"] for e in json.loads(row["line_sources"]) if e["section"] == line_layered.SECTION_SLOTS]
        self.assertEqual(slots, [["s1"], ["j1"]])  # 現在的狀態不被擠掉

    def test_unsourced_preference_competes_in_stable_section(self):
        """沒出處的穩定度算說過一次：約 110 條時，舊的偏好、約定排得進「約定與偏好」。"""
        memories = seed(self.ctx) + synthetic(self.ctx, 95, at(2025, 12, 1), at(2026, 11, 27))
        legacy = [mem("old_tok", "他喜歡把書照顏色排", "line/preferences", at(2025, 1, 1)),
                  mem("old_file", "他要我報天氣時先說溫度", "line/agreements", at(2025, 1, 1) + 60)]
        line_facts.mark_unsourced(self.ctx.db, legacy, now=at(2025, 1, 2))
        self.build(memories + legacy)
        import json
        row = line_layered.active(self.ctx.db)
        stable = [e for e in json.loads(row["line_sources"]) if e["section"] == line_layered.SECTION_STABLE]
        for mid, text in (("old_tok", "他喜歡把書照顏色排"), ("old_file", "他要我報天氣時先說溫度")):
            entry = next((e for e in stable if e["ids"] == [mid]), None)
            self.assertIsNotNone(entry, mid)
            self.assertTrue(entry["text"].startswith("- " + text) and entry["text"].endswith(LC.TAGS["bare"]), entry)
            self.assertIsNone(line_facts.evidence_of(self.ctx.db, mid))
        self.assertLessEqual(line_memory.estimate_tokens(row["text"]), 1500)


class NightlyPanelLayered(Base):
    def test_panel_hides_all_versions_in_layered(self):
        memories = seed(self.ctx)
        LC.CORE_MODE = "all"
        self.build(memories)
        self.assertFalse(line_nightly.panel_state(self.ctx)["layered"])
        LC.CORE_MODE = "layered"
        self.assertTrue(line_nightly.panel_state(self.ctx)["layered"])

    def test_panel_js_branches(self):
        import line_control_page
        src = line_control_page.PAGE
        self.assertIn("分層模式不用這個，請用 L2 卡片的退回", src)
        self.assertIn("!S.nightly.layered&&S.nightly.versions>1", src)
        self.assertIn("沒有原話的舊記憶看上面那個開關", src)
        self.assertNotIn("沒有出處、已經過了日期", src)


if __name__ == "__main__":
    unittest.main()
