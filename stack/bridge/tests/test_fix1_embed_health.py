"""向量模型壞掉、退回只用關鍵字時，/health 看得到（原本只寫一行 warning，十分鐘內外面看不出來）。

假的回答，不載入模型、不開真的程序。/health 只帶模型名、錯誤類別、次數、幾秒後重試，不含任何文字。
"""

import asyncio
import json
import os
import sys
import time
import types
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_embed  # noqa: E402
from test_line_lanes import CHANNEL, make_db  # noqa: E402


NAME = line_embed.SPACE


def fake_embedder():
    """不開真的程序；reply＝(狀態碼, 內容)。"""
    emb, reply = line_embed.Embedder(), {"now": (500, {"error": {"message": "boom"}})}
    emb.available = lambda: emb.down_until <= time.time()
    emb.start = lambda: None
    emb._http = lambda *_a: reply["now"]
    return emb, reply


class EmbedTroubleVisible(unittest.TestCase):
    def setUp(self):
        self.saved = dict(line_embed.TROUBLE)
        line_embed.TROUBLE.clear()
        self.addCleanup(lambda: (line_embed.TROUBLE.clear(), line_embed.TROUBLE.update(self.saved)))

    def test_failure_is_recorded_then_cleared_on_recovery(self):
        emb, reply = fake_embedder()
        self.assertIsNone(emb.embed(["他喜歡無糖綠茶"]))
        seen = line_embed.health()
        self.assertEqual(list(seen), [NAME])
        self.assertEqual(seen[NAME]["error"], "RuntimeError")
        self.assertEqual(seen[NAME]["failures"], 1)
        self.assertGreater(seen[NAME]["retry_in_s"], line_embed.RETRY_SOON - 5)
        self.assertLessEqual(seen[NAME]["retry_in_s"], line_embed.RETRY_SOON)
        self.assertNotIn("綠茶", json.dumps(seen, ensure_ascii=False))  # 不帶文字
        self.assertNotIn("boom", json.dumps(seen))  # 錯誤訊息本身也不帶，只有類別

        emb.down_until = 0  # 重試時間到
        self.assertIsNone(emb.embed(["再一次"]))
        self.assertEqual(line_embed.health()[NAME]["failures"], 2)
        self.assertGreater(line_embed.health()[NAME]["retry_in_s"], line_embed.RETRY_AFTER - 5)  # 連續第二次才停久

        emb.down_until = 0
        good = [1.0] + [0.0] * (line_embed.DIM - 1)
        reply["now"] = (200, {"data": [{"index": 0, "embedding": good}]})
        self.assertEqual(emb.embed(["好了"]), [good])
        self.assertEqual(line_embed.health(), {})  # 恢復就拿掉

    def test_old_trouble_drops_off_after_an_hour(self):
        emb, _reply = fake_embedder()
        emb.embed(["一"])
        at = line_embed.TROUBLE[NAME]["at"]
        self.assertTrue(line_embed.health(now=at + line_embed.TROUBLE_SHOW - 1))
        self.assertEqual(line_embed.health(now=at + line_embed.TROUBLE_SHOW + 1), {})


class HealthShowsEmbedDown(unittest.TestCase):
    def setUp(self):
        self.db, self.path = make_db()
        self.addCleanup(os.unlink, self.path)
        self.addCleanup(self.db.close)
        self.saved = dict(line_embed.TROUBLE)
        self.addCleanup(lambda: (line_embed.TROUBLE.clear(), line_embed.TROUBLE.update(self.saved)))
        line_embed.TROUBLE.clear()

    def health(self):
        state = types.SimpleNamespace(workers=[], db=self.db, channels={"line": CHANNEL}, dsh=None)
        return asyncio.run(app.health(types.SimpleNamespace(app=types.SimpleNamespace(state=state))))

    def test_health_has_no_embed_field_when_fine(self):
        self.assertNotIn("embed_down", self.health())

    def test_health_reports_embed_down(self):
        now = time.time()
        line_embed.TROUBLE["gte-test"] = {"error": "TimeoutError", "at": now, "until": now + 600, "failures": 3}
        body = self.health()
        self.assertEqual(body["status"], "ok")  # 只是退回關鍵字，不是 503
        self.assertEqual(body["embed_down"]["gte-test"]["error"], "TimeoutError")
        self.assertEqual(body["embed_down"]["gte-test"]["failures"], 3)


if __name__ == "__main__":
    unittest.main()
