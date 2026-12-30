"""語意模型等待秒數做成設定頁一列（memreuse_n_embed_timeout），開模型的等待不受影響（那個照 START_SECONDS）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import line_embed  # noqa: E402
import line_memreuse as MR  # noqa: E402
import settings_doc_rows  # noqa: E402


class EmbedTimeout(unittest.TestCase):
    def setUp(self):
        old_numbers, old_timeout = dict(MR._numbers), line_embed.TIMEOUT
        self.addCleanup(lambda: (MR._numbers.clear(), MR._numbers.update(old_numbers),
                                 setattr(line_embed, "TIMEOUT", old_timeout)))

    def test_knob_and_doc_row(self):
        label, default, low, high = MR.NUMBERS["embed_timeout"]
        self.assertEqual((default, low, high), (20, 5, 120))
        row = settings_doc_rows.ROWS["memreuse_n_embed_timeout"]
        self.assertEqual(row[2], "20")
        self.assertLessEqual(len(row[4]), 120)

    def test_set_option_applies_to_line_embed(self):
        import line_inner
        saved = line_inner.set_setting
        line_inner.set_setting = lambda *a, **k: None
        try:
            msg = MR.set_option(None, "u", "n_embed_timeout", "45")
            self.assertIn("45", msg)
            self.assertEqual(line_embed.TIMEOUT, 45)
            self.assertIn("5～120", MR.set_option(None, "u", "n_embed_timeout", "500"))
            self.assertEqual(line_embed.TIMEOUT, 45)
        finally:
            line_inner.set_setting = saved

    def test_apply_reads_setting(self):
        import line_inner
        saved = line_inner.setting
        line_inner.setting = lambda db, sender, key, default: "60" if key == "mr_n_embed_timeout" else default
        try:
            MR.apply(None, "u")
        finally:
            line_inner.setting = saved
        self.assertEqual(line_embed.TIMEOUT, 60)

    def test_timeout_used_for_each_batch_not_for_starting(self):
        emb, waits = line_embed.Embedder(), []

        def http(method, path, _body, timeout):
            waits.append((path, timeout))
            return 500, {}
        emb._http = http
        line_embed.TIMEOUT = 33
        with self.assertRaises(RuntimeError):
            emb._post(["x"])
        self.assertEqual(waits, [("/v1/embeddings", 33)])
        self.assertGreater(line_embed.START_SECONDS, 33)


if __name__ == "__main__":
    unittest.main()
