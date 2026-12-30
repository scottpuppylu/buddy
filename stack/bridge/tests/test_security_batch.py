"""安全修正。全部離線。"""
import asyncio
import gzip
import io
import os
import socket
import tracemalloc
import unittest
import zlib
from unittest import mock

import httpx

import test_dsh_service  # noqa: F401  # 先裝好 deepseek_harness 替身，dsh_service 才載得進來
import dsh_service
import line_guard
import line_inner
import web_boost

PAGE = "<html><body><p>台積電股價收在 1,050 元。</p></body></html>"


def gzip_bomb(size):
    """size bytes 的 0 壓成 gzip，一塊一塊吐（不在記憶體裡放整份解壓結果）。"""
    buffer = io.BytesIO()
    zeros = b"\0" * (1 << 20)
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9) as handle:
        for _ in range(size // len(zeros)):
            handle.write(zeros)
    return buffer.getvalue()


class GzipBombTests(unittest.TestCase):
    def fetch(self, payload, encoding, chunk=64 * 1024):
        sent = []

        async def body():
            for start in range(0, len(payload), chunk):
                sent.append(chunk)
                yield payload[start:start + chunk]

        def handler(request):
            self.accept = request.headers.get("accept-encoding", "")
            headers = {"content-type": "text/html; charset=utf-8"}
            if encoding:
                headers["content-encoding"] = encoding
            return httpx.Response(200, headers=headers, content=body())

        decoded = []
        real = web_boost.read_capped

        async def spy(response, cap):
            out = await real(response, cap)
            decoded.append(None if out is None else len(out))
            return out

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                boost = web_boost.WebBoost(http, "http://search.test/search")
                with mock.patch.object(web_boost, "public_target", lambda url: True), \
                        mock.patch.object(web_boost, "read_capped", spy):
                    return await boost.fetch("https://news.example.com/a", web_boost.terms("台積電 股價"))

        result = asyncio.run(go())
        return result, decoded, sent

    def test_gzip_bomb_is_cut_at_the_cap(self):
        bomb = gzip_bomb(200 * (1 << 20))  # 200 MB 的 0，壓完約 200 KB
        self.assertLess(len(bomb), 1 << 20)
        tracemalloc.start()
        try:
            _, decoded, sent = self.fetch(bomb, "gzip")
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        # 舊寫法一塊 64 KiB 就解出 60 多 MB；現在最多是上限加一點零頭
        self.assertLess(peak, 4 * web_boost.MAX_PAGE_BYTES + 2 * len(bomb))
        self.assertEqual(len(decoded), 1)
        self.assertLessEqual(decoded[0], web_boost.MAX_PAGE_BYTES)
        self.assertLess(sum(sent), len(bomb))  # 收滿就停，沒有把整顆炸彈讀完

    def test_raw_reader_never_holds_more_than_the_cap(self):
        bomb = gzip_bomb(64 * (1 << 20))

        class Fake:
            headers = {"content-encoding": "gzip"}

            async def aiter_raw(self):
                for start in range(0, len(bomb), 64 * 1024):
                    yield bomb[start:start + 64 * 1024]

        out = asyncio.run(web_boost.read_capped(Fake(), 1000))
        self.assertEqual(len(out), 1000)

    def test_normal_gzip_page_still_decodes(self):
        (text, _), decoded, _ = self.fetch(gzip.compress(PAGE.encode("utf-8")), "gzip")
        self.assertIn("1,050", text)
        self.assertEqual(decoded, [len(PAGE.encode("utf-8"))])
        self.assertEqual(self.accept, "gzip, deflate")

    def test_deflate_both_flavours_and_plain(self):
        raw = PAGE.encode("utf-8")
        wrapped = zlib.compress(raw)
        packer = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        bare = packer.compress(raw) + packer.flush()
        for payload, encoding in ((wrapped, "deflate"), (bare, "deflate"), (raw, None), (raw, "identity")):
            (text, _), _, _ = self.fetch(payload, encoding, chunk=7)
            self.assertIn("1,050", text, encoding)

    def test_unknown_encoding_is_skipped(self):
        (text, _), decoded, _ = self.fetch(b"\x00garbage", "br")
        self.assertEqual(text, "")
        self.assertEqual(decoded, [None])


class PublicTargetDnsTests(unittest.TestCase):
    def test_dns_failure_fails_closed(self):
        for error in (socket.gaierror("no such host"), UnicodeError("bad idna")):
            with mock.patch.object(web_boost.socket, "getaddrinfo", side_effect=error):
                self.assertFalse(web_boost.public_target("https://does-not-resolve.example.com/"))

    def test_public_dns_still_allowed(self):
        info = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with mock.patch.object(web_boost.socket, "getaddrinfo", return_value=info):
            self.assertTrue(web_boost.public_target("https://example.com/"))


class PanelKeyRedactTests(unittest.TestCase):
    KEY = "0123456789abcdef" * 3  # 48 碼 hex

    def test_fragment_and_bare_key_are_masked(self):
        for text in (f"打開 https://abc.trycloudflare.com/panel#k={self.KEY} 看看",
                     f"/panel/classic?k={self.KEY}", f"k={self.KEY}"):
            clean, hits = line_guard.redact(text, secrets=[])
            self.assertNotIn(self.KEY, clean, text)
            self.assertIn("k=" + line_guard.MASK, clean)
            self.assertEqual(hits, 1)

    def test_other_text_unchanged(self):
        sha = "a" * 64
        for text in (f"commit {self.KEY[:40]}", f"k={sha}", f"blk={self.KEY}", "平常的話 k=12"):
            self.assertEqual(line_guard.redact(text, secrets=[]), (text, 0), text)

    def test_existing_patterns_kept(self):
        clean, hits = line_guard.redact("Bearer " + "x" * 30 + " and sk-" + "a" * 24, secrets=[])
        self.assertEqual(hits, 2)
        self.assertNotIn("sk-", clean)


class DshScrubTests(unittest.TestCase):
    def test_scrub_masks_tokens_and_known_values(self):
        pipe = "pipe-token-value-" + "z" * 26
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "deepseek-secret-value-123456"}), \
                mock.patch.object(dsh_service, "_TOKEN_CACHE", [pipe]):
            text = dsh_service.scrub(
                "HTTPError: 401 Bearer abcdefghijklmnop key=deepseek-secret-value-123456 "
                f"token {pipe} sk-{'b' * 24} /panel#k={'c' * 48}")
        for leaked in ("abcdefghijklmnop", "deepseek-secret-value", pipe, "sk-bbbb", "c" * 48):
            self.assertNotIn(leaked, text)
        self.assertIn("HTTPError: 401", text)

    def test_log_and_task_failure_are_scrubbed(self):
        printed = []
        with mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(map(str, a)))):
            dsh_service.log("task failed RuntimeError: upstream said sk-" + "q" * 30)
        self.assertNotIn("q" * 30, printed[0])
        self.assertIn(dsh_service.MASK, printed[0])

    def test_send_scrubs_error(self):
        handler = dsh_service.Handler.__new__(dsh_service.Handler)
        handler.wfile = io.BytesIO()
        handler.send_response = lambda code: None
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        handler._send(500, {"ok": False, "error": "RuntimeError: Bearer " + "t" * 30})
        self.assertNotIn("t" * 30, handler.wfile.getvalue().decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
