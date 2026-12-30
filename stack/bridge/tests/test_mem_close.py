"""整體檢查。
log 和每晚紀錄都不印他的原話；出處表壞掉，記憶照樣帶、回覆不中斷；
改口、整理合併、每晚整理各跑一次，記憶版本和原始對話筆數只增不減。"""
import asyncio
import logging
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
for extra in (BRIDGE, BRIDGE / "tests"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

import her_name  # noqa: E402
import line_context as LC  # noqa: E402
import line_nightly as N  # noqa: E402
from test_mem_nightly import NOW, FakeWeb, Settings, memory  # noqa: E402

SECRET = "ZQXJ秘密句7731"


class Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.ctx.start_sync = lambda webui: None
        self.addCleanup(self.ctx.db.close)
        base = NOW - 2 * 86400
        with self.ctx.db:
            self.ctx.db.executemany("INSERT INTO archive VALUES (?, ?, ?, ?, ?)", [
                ("u1", "c", "user", f"我跟你說 {SECRET}，我住台中", base),
                ("a1", "c", "assistant", "好喔", base + 5),
                ("u2", "c", "user", "我搬到台北了", base + 60)])

    def counts(self):
        db = self.ctx.db
        return tuple(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("memory_validity", "archive"))


class CloseOut(Base):
    def test_ac10_no_user_words_in_logs(self):
        root, catch = logging.getLogger(), Collect()
        saved = root.level
        root.addHandler(catch)
        root.setLevel(logging.DEBUG)
        try:
            home = memory("home", f"他住台中（{SECRET}）")
            self.ctx.log_memory_event("add", "home", None, home["content"], evidence={"evidence": SECRET},
                                      now=home["created_at"])
            web = FakeWeb([home, memory("dup", f"他住台中（{SECRET}）")],
                          {f"你幫{her_name.HER}檢查長期記憶": '{"pairs":[{"a":1,"b":2,"why":"重複"}]}'})
            asyncio.run(self.ctx.build(web, f"你記得 {SECRET} 嗎", []))
            asyncio.run(N.run(self.ctx, web, NOW))
        finally:
            root.removeHandler(catch)
            root.setLevel(saved)
        self.assertTrue(catch.lines)  # 真的有 log，不是沒輸出
        self.assertFalse([line for line in catch.lines if SECRET in line])
        report = self.ctx.db.execute("SELECT report FROM nightly_runs").fetchone()[0]
        self.assertNotIn(SECRET, report)

    def test_ac12_broken_source_table_does_not_stop_reply(self):
        class Web:
            async def call(self, method, path, **kwargs):
                return [memory("cat", "他養了一隻叫麻糬的橘貓")]

        with self.ctx.db:
            self.ctx.db.execute("DROP TABLE memory_source")
        core, _, _ = asyncio.run(self.ctx.build(Web(), "今天好累", []))
        self.assertIn("麻糬", core)  # 記憶照樣帶
        self.assertNotIn("[記得清]", core)  # 讀不到出處就不標，不亂標
        self.assertNotIn("記得多清楚", core)  # 沒有標註就不帶說明

    def test_ac17_counts_only_grow(self):
        mems = [memory("a", "他週末常去爬山"), memory("b", "他假日喜歡爬山"), memory("c", "他對花生過敏", days_ago=9),
                memory("d", "他對花生過敏！", days_ago=2)]
        self.ctx.mark_unsourced(mems)
        steps = [self.counts()]
        self.ctx.log_memory_event("update", "a", "他週末常去爬山", "他現在週末改去游泳",
                                  evidence={"evidence": "我最近改游泳了"})  # 改口
        steps.append(self.counts())
        self.ctx._log_pool(mems[1], "delete", None, by=mems[0])  # 整理合併
        steps.append(self.counts())
        web = FakeWeb(mems)
        with Settings(DUP_MERGE="on"):
            asyncio.run(N.run(self.ctx, web, NOW))  # 每晚整理（含自動合併一字不差的重複）
        steps.append(self.counts())
        for before, after in zip(steps, steps[1:]):
            self.assertGreaterEqual(after[0], before[0])
            self.assertGreaterEqual(after[1], before[1])
        kept = {r[0] for r in self.ctx.db.execute("SELECT content FROM memory_validity")}
        self.assertTrue({"他週末常去爬山", "他假日喜歡爬山", "他對花生過敏！"} <= kept)  # 舊版原文都還在


if __name__ == "__main__":
    unittest.main()
