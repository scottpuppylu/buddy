"""DSH 深查引擎：交卷 JSON → 引文核對 → 綜整；設定頁選項；失敗照實說。不連網、不打模型。"""
import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import httpx

import deep_dsh
import deep_verify
import line_care
from test_research import FakeWebUI

PAGE = "主計總處新聞稿：115年10月消費者物價指數(CPI)年增率為2.33%，主因外食費與房租上漲。"
REPORT = {"answer_outline": "CPI 年增 2.33%", "claims": [
    {"id": "c1", "text": "10 月 CPI 年增 2.33%", "confidence": "high",
     "sources": [{"url": "https://stat.gov.tw/a", "quote": "消費者物價指數(CPI)年增率為2.33%", "published": "2026-11-05"}]},
    {"id": "c2", "text": "CPI 年增 3%", "sources": [{"url": "https://stat.gov.tw/a", "quote": "年增率為3%左右的說法很多"}]},
], "gaps": ["沒找到各縣市的數字"]}


def dsh_transport(replies, seen):
    def handler(request):
        if request.url.path == "/health":
            return httpx.Response(200, json={"ok": True, "service": "dsh-deep", "mode": "read-only", "ready": True, "busy": False})
        body = json.loads(request.content)
        seen.append(body)
        reply = replies.pop(0)
        if isinstance(reply, dict):  # 服務端 TaskGuard 停下任務（finishReason=limit）
            return httpx.Response(500, json={"ok": False, **reply, "sessionId": body["session_id"]})
        return httpx.Response(200, json={"ok": True, "text": reply, "sessionId": body["session_id"]})
    return httpx.MockTransport(handler)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        deep_verify.cache_file(self.tmp.name, "https://stat.gov.tw/a").write_text(
            json.dumps({"url": "https://stat.gov.tw/a", "text": PAGE}, ensure_ascii=False), encoding="utf-8")
        self.patches = [mock.patch.object(deep_dsh, "CACHE", Path(self.tmp.name)),
                        mock.patch.object(deep_verify, "fetch_page", side_effect=AssertionError("no network"))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def go(self, replies, **kwargs):
        seen = []

        async def main():
            async with httpx.AsyncClient(transport=dsh_transport(replies, seen)) as http:
                return await deep_dsh.run(FakeWebUI(), http, "deepseek-flash", "台灣 CPI 最新是多少",
                                          now=datetime(2026, 11, 16, 17, 0), **kwargs)
        return asyncio.run(main()), seen

    def test_keeps_verified_claims_and_passes_budget(self):
        (report, stats), seen = self.go([json.dumps(REPORT, ensure_ascii=False)], max_seconds=300, max_tools=20)
        self.assertEqual((stats["claims"], stats["kept"], stats["status"]), (2, 1, "ok"))
        self.assertEqual((seen[0]["max_seconds"], seen[0]["max_tools"]), (300, 20))
        self.assertIn("2026-11-16", seen[0]["prompt"])
        self.assertIn("結論先行", report)
        note = deep_dsh.footnote(stats)
        self.assertIn("留下 1 條", note)
        self.assertIn("丟掉 1 條", note)

    def test_asks_once_more_when_not_json(self):
        (_, stats), seen = self.go(["我查完了，結論是 2.33%", json.dumps(REPORT, ensure_ascii=False)])
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[1]["session_id"], seen[0]["session_id"])  # 同一個 session 補交
        self.assertEqual(stats["kept"], 1)

    def test_hands_in_after_tool_limit(self):
        limit = {"error": "工具呼叫超過 40 次", "finishReason": "limit"}
        (_, stats), seen = self.go([limit, json.dumps(REPORT, ensure_ascii=False)], max_tools=40)
        self.assertIn("最多 40 次", seen[0]["prompt"])  # 預算寫進提示
        self.assertIn("大約 28 次", seen[0]["prompt"])
        self.assertEqual(seen[1]["session_id"], seen[0]["session_id"])
        self.assertEqual(seen[1]["max_tools"], 1)
        self.assertIn("工具預算用完了", seen[1]["prompt"])
        self.assertEqual(stats["kept"], 1)
        self.assertIn("提前收尾", deep_dsh.footnote(stats))

    def test_goes_to_her_own_brain_and_keeps_the_spend_rule(self):
        """同一個大腦的 deep profile；上一個模型的帳戶到上限時一樣不准退回去。"""
        for back in ({}, {"brain_back": False}):
            with mock.patch.object(deep_dsh, "brain_fields", return_value=back) as asked:
                _, seen = self.go([json.dumps(REPORT, ensure_ascii=False)])
            asked.assert_called_with("deep")
            self.assertEqual((seen[0]["profile"], seen[0].get("brain_back")), ("deep", back.get("brain_back")))

    def test_other_dsh_errors_are_not_retried(self):
        with self.assertRaises(deep_dsh.DshError):
            self.go([{"error": "連不上模型"}])

    def test_nothing_verified_raises(self):
        bad = {"claims": [{"text": "亂講", "sources": [{"url": "https://stat.gov.tw/a", "quote": "網頁上沒有的一句話喔喔喔"}]}]}
        with self.assertRaises(RuntimeError):
            self.go([json.dumps(bad, ensure_ascii=False)])


class SettingsTests(unittest.TestCase):
    def test_defaults_and_changes(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        line_care.init(db)
        self.assertEqual(deep_dsh.settings(db), deep_dsh.DEFAULTS)
        deep_dsh.panel_act(db, "seconds", "300")
        for gone, value in (("engine", "dsh"), ("fallback", False)):  # 只剩 DSH 一條路，沒有引擎可選
            self.assertEqual(deep_dsh.panel_act(db, gone, value), "這個設定我不認得。")
        self.assertEqual(deep_dsh.panel_act(db, "tools", "9999"), "這個設定我不認得。")
        cfg = deep_dsh.settings(db)
        self.assertEqual((cfg["seconds"], cfg["tools"]), (300, 40))


class UnavailableTests(unittest.TestCase):
    def test_unavailable_dsh_says_so(self):
        import app
        web = FakeWebUI()
        web.http = None
        with mock.patch.object(deep_dsh, "available", return_value=False):
            async def go():
                return await app.answer_research(web, "deepseek-flash", "題目", None, dict(deep_dsh.DEFAULTS))
            answer = asyncio.run(go())
        self.assertIn("沒開或正在忙", answer)


if __name__ == "__main__":
    unittest.main()
