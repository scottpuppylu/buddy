"""記憶的日期：每條標記下／最後更新日、整理時對話帶時間、每輪附現在時間。不連模型。"""
import sys
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_memory  # noqa: E402

THIS_YEAR = time.localtime().tm_year
SAID = time.mktime((THIS_YEAR, 10, 21, 21, 0, 0, 0, 0, -1))
LATER = time.mktime((THIS_YEAR, 11, 11, 21, 0, 0, 0, 0, -1))


class MemoryDateTests(unittest.TestCase):
    def test_lines_use_the_latest_update_day(self):
        episode = {"content": "媽媽出院了", "created_at": SAID, "updated_at": LATER}
        self.assertEqual(LC.LineContext._memory_line(episode, "episode"), f"- {THIS_YEAR}-11-11：媽媽出院了")
        pref = {"content": "他現在會吃香菜", "created_at": SAID, "updated_at": LATER}
        self.assertEqual(LC.LineContext._memory_line(pref, "preference"), "- 他現在會吃香菜（11/11）")
        old = {"content": "他以前住嘉義", "created_at": SAID - 400 * 86400}
        self.assertIn(f"（{THIS_YEAR - 1}/", LC.LineContext._memory_line(old, "agreement"))
        self.assertEqual(LC.LineContext._memory_line({"content": "名字", "created_at": SAID}, "profile"), "- 名字")
        self.assertIn("以日期新的為準", LC.CORE_HEADER)

    def test_review_transcript_carries_time(self):
        rows = line_memory.transcript([{"role": "user", "content": "我媽下禮拜三看牙", "timestamp": int(SAID)},
                                       {"role": "assistant", "content": "抱抱", "timestamp": int(SAID * 1000)},
                                       {"role": "user", "content": "沒時間"}])
        self.assertTrue(rows[0]["time"].startswith(f"{THIS_YEAR}-10-21 21:00"))
        self.assertEqual(rows[0]["time"], rows[1]["time"])  # 毫秒也認得
        self.assertNotIn("time", rows[2])
        self.assertIn("下週三＝", line_memory.MEMORY_RULES)

    def test_saved_memories_carry_their_date_for_updates(self):
        self.assertEqual(line_memory.memory_date({"created_at": SAID, "updated_at": LATER}), f"{THIS_YEAR}-11-11")
        self.assertEqual(line_memory.memory_date({"created_at": int(SAID * 1000)}), f"{THIS_YEAR}-10-21")
        self.assertEqual(line_memory.memory_date({}), "")
        seen = []

        class Web:
            async def call(self, method, path, json=None, **_):
                seen.append(json)
                return {"choices": [{"message": {"content": '{"memories": []}'}}]}

        import asyncio
        existing = [{"id": "m1", "content": "11/04 說要去大阪玩", "path": "line/agreements", "created_at": SAID}]
        asyncio.run(line_memory.review(Web(), "deepseek-flash", [
            {"role": "user", "content": "我們改去大阪以外的京都", "timestamp": int(LATER)}], "", existing,
            summarise=False))
        import json
        payload = json.loads(seen[0]["messages"][1]["content"])
        self.assertEqual(payload["saved_memories"][0]["date"], f"{THIS_YEAR}-10-21")
        self.assertIn("不能把原本的日期換成今天", line_memory.MEMORY_RULES)

    def test_update_that_drops_most_details_becomes_a_new_memory(self):
        self.assertLess(line_memory.keeps("使用者養的柴犬叫麻糬", "11/14 麻糬去打預防針，超勇敢"), 0.5)
        self.assertGreaterEqual(line_memory.keeps("媽媽 10/21 說要拔智齒",
                                                  "媽媽 10/21 說要拔智齒，11/11 已拔完在家休息"), 0.9)
        import asyncio
        import json as js
        reply = js.dumps({"memories": [
            {"type": "shared", "content": "11/14 麻糬去打預防針，超勇敢", "evidence": "麻糬今天去打預防針",
             "replace_id": "m1"},
            {"type": "context", "content": "媽媽 10/21 說要拔智齒，11/11 已拔完在家休息", "evidence": "我媽出院了",
             "replace_id": "m2"}]}, ensure_ascii=False)

        class Web:
            async def call(self, method, path, json=None, **_):
                return {"choices": [{"message": {"content": reply}}]}

        existing = [{"id": "m1", "content": "使用者養的柴犬叫麻糬", "path": "line/shared"},
                    {"id": "m2", "content": "媽媽 10/21 說要拔智齒", "path": "line/agreements"}]
        _, memories = asyncio.run(line_memory.review(Web(), "deepseek-flash", [
            {"role": "user", "content": "麻糬今天去打預防針，還有我媽出院了"}], "", existing, summarise=False))
        self.assertNotIn("replace_id", memories[0])  # 狗那條留著，打預防針另外存
        self.assertEqual(memories[1]["replace_id"], "m2")  # 媽媽那條照常更新

    def test_now_note(self):
        note = LC.now_note(LATER)
        self.assertIn(f"{THIS_YEAR}-11-11", note)
        self.assertIn("21:00", note)
        self.assertIn("哪個先", note)  # 先後題要比對日期，不能含糊帶過


if __name__ == "__main__":
    unittest.main()
