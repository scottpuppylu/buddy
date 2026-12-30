"""bridge 找記憶的向量向 xl-host 要。不載模型：xl-host 是本機隨機埠的真 HTTP 伺服器加假模型。
原本和搜尋虛擬機的測試放同一支；虛擬機拿掉後單獨放這裡；換成一個模型後照新的寫。"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import httpx  # noqa: E402

import line_context  # noqa: E402
import line_embed  # noqa: E402
import line_embed_remote  # noqa: E402
import xl_host  # noqa: E402
import xl_recall_sem  # noqa: E402


class FakeModel:
    """假模型：向量由字數決定。"""

    def __init__(self):
        self.calls, self.up = [], True

    def available(self):
        return self.up

    def embed(self, texts, kind="passage"):
        self.calls.append((list(texts), kind))
        return [[float(len(t)), 1.0] for t in texts] if self.up else None


class SharedModel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ram09_")
        self.addCleanup(tmp.cleanup)
        self.token = Path(tmp.name) / "token.txt"
        self.token.write_text("t" * 40, encoding="utf-8")
        self.model, self.now = FakeModel(), 1000.0
        self.host = mock.Mock(recall_sem=xl_recall_sem.Semantic(self.model))
        self.server = xl_host.make_server(self.host, "t" * 40, 0)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        saved = dict(line_embed.TROUBLE)
        line_embed.TROUBLE.clear()
        self.addCleanup(lambda: (line_embed.TROUBLE.clear(), line_embed.TROUBLE.update(saved)))

    def client(self, port=None):
        return line_embed_remote.RemoteEmbedder(port=port or self.server.server_address[1], token_path=self.token,
                                                clock=lambda: self.now)

    def test_vectors_come_from_the_host_in_order(self):
        texts = ["一" * n for n in range(1, 71)]
        out = self.client().embed(texts, "passage")
        self.assertEqual([v[0] for v in out], [float(n) for n in range(1, 71)])
        self.assertLessEqual(max(len(t) for t, _k in self.model.calls), xl_recall_sem.WARM_BATCH)  # 讓路給她回話那輪
        self.assertEqual({k for _t, k in self.model.calls}, {"passage"})

    def test_down_falls_back_then_recovers_by_itself(self):
        self.server.shutdown()
        self.server.server_close()
        client = self.client()
        with self.assertLogs("line_embed_remote", "WARNING") as logs:
            self.assertIsNone(client.embed(["不能印出來的話"], "query"))
        self.assertNotIn("不能印出來的話", "".join(logs.output))
        self.assertFalse(client.available())
        self.assertTrue(line_embed.health(self.now))
        again = xl_host.make_server(self.host, "t" * 40, 0)
        threading.Thread(target=again.serve_forever, daemon=True).start()
        self.addCleanup(again.server_close)
        self.addCleanup(again.shutdown)
        client._port = again.server_address[1]
        self.now += line_embed_remote.PAUSE + 1
        self.assertEqual(client.embed(["ab"], "query"), [[2.0, 1.0]])
        self.assertEqual(line_embed.health(self.now), {})

    def test_model_down_is_told_and_retried(self):
        self.model.up = False
        client = self.client()
        with self.assertLogs("line_embed_remote", "WARNING"):
            self.assertIsNone(client.embed(["x"], "query"))
        self.assertIn(line_embed.SPACE, line_embed.health(self.now))
        self.model.up = True
        self.now += line_embed_remote.PAUSE + 1
        self.assertEqual(client.embed(["x"], "query"), [[1.0, 1.0]])
        self.assertEqual(line_embed.health(self.now), {})

    def test_host_logs_no_words_even_when_the_model_breaks(self):
        self.host.recall_sem.vectors = mock.Mock(side_effect=ValueError("秘密文字"))
        with self.assertLogs(level=logging.DEBUG) as logs:
            self.assertIsNone(self.client().embed(["秘密文字"], "query"))
        self.assertNotIn("秘密文字", "".join(logs.output))

    def test_host_refuses_without_the_token_or_with_bad_input(self):
        url = f"http://127.0.0.1:{self.server.server_address[1]}/embed"
        good = {"Authorization": "Bearer " + "t" * 40}
        self.assertEqual(httpx.post(url, json={"texts": ["x"], "kind": "query"}).status_code, 401)
        for body in ({"texts": "x", "kind": "query"}, {"texts": ["x"], "kind": "z"}, {"texts": ["x"] * 65, "kind": "query"}):
            self.assertEqual(httpx.post(url, json=body, headers=good).status_code, 400, body)

    def test_bridge_context_never_starts_its_own_model(self):
        with tempfile.TemporaryDirectory(prefix="ram09_") as tmp, \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("loaded a model")), \
                mock.patch.object(xl_host, "TOKEN_PATH", Path(tmp) / "missing.txt"):
            ctx = line_context.LineContext(os.path.join(tmp, "a.sqlite3"), embedder=True)
            try:
                with self.assertLogs("line_embed_remote", "WARNING"):
                    self.assertIsNone(ctx.embedder.embed(["x"], "query"))
                self.assertIsInstance(ctx.embedder, line_embed_remote.RemoteEmbedder)
            finally:
                ctx.db.close()


if __name__ == "__main__":
    unittest.main()
