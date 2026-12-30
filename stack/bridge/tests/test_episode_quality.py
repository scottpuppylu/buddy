"""情節小卡帶進對話時怎麼截。全部假資料、暫存資料庫，不打 API。

存檔的那行是完整的；帶進對話時才照設定（episode_chars）在句子結尾截，字面比對看完整的卡。

"""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
TESTS = Path(__file__).resolve().parent
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

import line_episodes as EP  # noqa: E402
import line_memreuse as MR  # noqa: E402
import settings_doc_rows  # noqa: E402
from test_g2b_memory import Base, old_card  # noqa: E402

RELATION = "【你沒參與，是他後來跟你說的】"


class Truncation(Base):
    def test_injection_clipped_at_sentence_end_by_setting(self):
        ctx = self.make_ctx()
        text = "- 2026-11-15：爬象山" + RELATION + "——" + "他去爬象山看夕陽，腳很痠。" * 40 + "最後在山頂吃了鳳梨酥。"
        old_card(ctx.db, "2026-11-15", text, ["m1"])
        self.assertEqual(MR.number("episode_chars"), MR.NUMBERS["episode_chars"][1])
        hit = EP.relevant(ctx, "還記得那天爬象山嗎")
        self.assertEqual(len(hit), 1)
        self.assertLessEqual(len(hit[0]), MR.number("episode_chars"))
        self.assertTrue(hit[0].endswith("。…"), hit[0][-5:])  # 在句子結尾截，不截半句
        self.assertIn(RELATION, hit[0])  # 關係那段在前面，不會被截掉
        MR._numbers["episode_chars"] = 150
        self.assertLessEqual(len(EP.relevant(ctx, "還記得那天爬象山嗎")[0]), 150)
        # 字面比對看完整的卡：只寫在被截掉那段的詞也對得到
        self.assertTrue(EP.relevant(ctx, "還記得那天在山頂吃鳳梨酥嗎"))
        self.assertEqual(EP.cards(ctx.db)[0][2], text)

    def test_clip_sentence(self):
        self.assertEqual(EP.clip_sentence("他去爬山。", 20), "他去爬山。")
        self.assertTrue(EP.clip_sentence("沿路看到很多東西。" * 20, 50).endswith("。…"))
        self.assertTrue(EP.clip_sentence("沿路看到很多東西，" * 20, 50).endswith("東西…"))
        self.assertLessEqual(len(EP.clip_sentence("字" * 200, 50)), 50)

    def test_episode_chars_setting_in_both_panels_doc(self):
        label, default, lo, hi = MR.NUMBERS["episode_chars"]
        self.assertTrue(lo <= default <= hi)
        row = settings_doc_rows.ROWS["memreuse_n_episode_chars"]
        self.assertEqual(row[2], str(default))
        self.assertEqual(row[3], f"{lo}～{hi}")


if __name__ == "__main__":
    unittest.main()
