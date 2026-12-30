"""記一件事時附上他那時的原話、她自己說過的感覺；逐字找得到才存，找不到就不附、事情照記。全部假資料。"""
from __future__ import annotations

import sqlite3
import unittest
from unittest import mock

from sort_rows import row

import line_deliver
import xl_bond
import xl_front
import xl_sort

OWNER = "u-1"
HIS = "欸我跟你說 我報了禮拜三的陶藝課 最近每天值班 整個人快散了 想找點手可以碰的事"
MINE = "哇好耶！我聽了都替你鬆一口氣。做壞了也拍給我看"


class Quote(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        patch = mock.patch.object(line_deliver, "STANDBY_ON", lambda _s: False)
        patch.start()
        self.addCleanup(patch.stop)

    def keep(self, his=HIS, mine=MINE, **kw):
        turn = xl_sort.Turn(self.db, OWNER, his, mine, now=1.8e9)
        raw = {"rows": [row("他的事-暫時", "他報了禮拜三的陶藝課", "我報了禮拜三的陶藝課", **kw)]}
        import json  # noqa: PLC0415
        xl_sort.store(turn, xl_sort.rows_of(json.dumps(raw, ensure_ascii=False)))
        return xl_bond.rows(self.db, OWNER)[0]

    def test_real_words_are_kept_and_shown(self):
        got = self.keep(cq="最近每天值班 整個人快散了", f="我聽了都替你鬆一口氣")
        self.assertEqual((got["scene"], got["felt"]), ("最近每天值班 整個人快散了", "我聽了都替你鬆一口氣"))
        self.assertIn("（他那時說：「最近每天值班 整個人快散了」）（我那時說：「我聽了都替你鬆一口氣」）", xl_front._bond(self.db, OWNER, ())[0]["text"])

    def test_not_said_is_not_kept_but_the_fact_is(self):
        for cq, felt in (("他壓力大到想辭職", "我好擔心他"), ("最近每天值班 而且睡不飽", "替他高興"), (None, None), ("null", "null"), ("", "")):
            self.db.execute("DROP TABLE IF EXISTS xl_bond")
            got = self.keep(cq=cq, f=felt)
            self.assertEqual(got["text"], "他報了禮拜三的陶藝課")
            self.assertEqual((got["scene"], got["felt"]), (None, None), cq)

    def test_whose_words(self):
        """她說的不能當成他的情形，他說的不能當成她的感覺。"""
        got = self.keep(cq="做壞了也拍給我看", f="整個人快散了")
        self.assertEqual((got["scene"], got["felt"]), (None, None))

    def test_quoted_people_are_not_him(self):
        got = self.keep(his="> 我快累死了\n我報了禮拜三的陶藝課", cq="我快累死了")
        self.assertIsNone(got["scene"])

    def test_close_but_fine_ones_pass(self):
        """標點、空白不一樣，或中間跳過一段，照樣是他的原話。"""
        for cq in ("最近每天值班，整個人快散了", "想找點手可以碰的事。", "最近每天值班…想找點手可以碰的事"):
            self.db.execute("DROP TABLE IF EXISTS xl_bond")
            self.assertEqual(self.keep(cq=cq)["scene"], cq)

    def test_already_in_the_fact_is_not_doubled(self):
        self.assertIsNone(self.keep(cq="禮拜三的陶藝課")["scene"])

    def test_old_table_gets_the_columns(self):
        self.db.execute("CREATE TABLE xl_bond (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, zone TEXT NOT NULL, text TEXT NOT NULL, "
                        "kind TEXT NOT NULL DEFAULT '', mutual INTEGER NOT NULL DEFAULT 0, source_refs TEXT NOT NULL DEFAULT '[]', at REAL NOT NULL, "
                        "invalid_at REAL, superseded_by INTEGER, src TEXT NOT NULL DEFAULT '')")
        self.db.execute("INSERT INTO xl_bond (owner, zone, text, kind, mutual, at) VALUES (?, 'us', '一起看海', '約定', 1, 5)", (OWNER,))
        self.assertEqual(xl_bond.rows(self.db, OWNER)[0]["pact"], "open")  # 還沒加欄位也讀得到
        self.keep(cq="最近每天值班")
        self.assertEqual([r["scene"] for r in xl_bond.rows(self.db, OWNER)], ["最近每天值班", None])


if __name__ == "__main__":
    unittest.main()
