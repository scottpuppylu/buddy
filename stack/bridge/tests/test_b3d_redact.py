"""

被遮只記 rule／type／action／where／count。
測試裡的金鑰都是拼出來的假值。
"""
import json
import os
import tempfile
import unittest
from unittest import mock
from urllib.parse import quote

import guard_events
import xl_redact as R

FAKE_SK = "sk-" + "a1B2c3D4e5F6g7H8i9J0" * 2
FAKE_ANT = "sk-ant-api03-" + "Zx9_" * 10
FAKE_GH = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0" * 2
# Discord bot token 的長相：base64(id).6 碼.27+ 碼（假的）
FAKE_DISCORD = "MTE" + "x" * 21 + ".GaBcDe." + "q1W2e3R4t5Y6u7I8o9P0a1S2d3F"
FAKE_HF = "hf_" + "abcdefghijklmnopqrstuvwxyzABCDEFGH"


class Formats(unittest.TestCase):
    def test_masks_each_known_format(self):
        for kind, text in (("sk_key", FAKE_SK), ("anthropic", FAKE_ANT), ("github", FAKE_GH),
                           ("discord_bot", FAKE_DISCORD), ("huggingface", FAKE_HF),
                           ("aws", "AKIA" + "ABCDEFGHIJKLMNOP"), ("slack", "xoxb-" + "1234567890abc"),
                           ("bearer", "Bearer " + "abcdefghijklmnop"),
                           ("panel_key", "k=" + "0123456789abcdef" * 3)):
            clean, hits = R.redact(f"給你 {text} 喔", secrets=[], record=False)
            self.assertEqual(hits, 1, kind)
            self.assertIn(R.MASK, clean, kind)
            self.assertEqual(R.find_types(text), [kind], kind)

    def test_discord_token_was_missing_before(self):
        self.assertTrue(R.has_secret(f"token 是 {FAKE_DISCORD}"))

    def test_known_value_from_env(self):
        with mock.patch.dict(os.environ, {"OTHERAI_API_KEY": "otherai-value-" + "9" * 12}):
            clean, hits = R.redact("錯誤：otherai-value-999999999999 被拒", where="t", record=False)
        self.assertEqual(hits, 1)
        self.assertNotIn("otherai-value", clean)


class NotMasked(unittest.TestCase):
    """要放行的：①hash／UUID／base64 圖片 ②token.txt 公開檔網址 ③講到金鑰這件事的句子。"""

    def assertUntouched(self, text, labeled=False):
        self.assertEqual(R.redact(text, secrets=[], labeled=labeled, record=False), (text, 0), text)
        self.assertFalse(R.has_secret(text, labeled=labeled), text)

    def test_hash_uuid_base64_image(self):
        for text in ("commit 01bc68b3f0a9e2d47c1b5a6e8f9d0c2b3a4e5f60 修好了",
                     "id 550e8400-e29b-41d4-a716-446655440000",
                     "https://img.example/p.png?data=iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk",
                     "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA"):
            self.assertUntouched(text, labeled=True)

    def test_token_txt_public_file(self):
        for text in ("https://github.com/someone/repo/blob/main/docs/token.txt",
                     "我讀了 https://example.org/files/tokens.txt 裡面講 tokenizer",
                     "https://raw.githubusercontent.com/a/b/main/api_token.txt"):
            self.assertUntouched(text, labeled=True)
            self.assertEqual(R.outbound_check(text), "", text)

    def test_talking_about_keys(self):
        for text in ("API key 要放在設定頁", "api key: 放在設定頁就好", "wifi 密碼是什麼他忘了",
                     "密碼：等一下再給你", "金鑰是放在 runtime 資料夾那個檔", "用 Bearer token 驗證",
                     "達文西密碼是一本小說"):
            self.assertUntouched(text, labeled=True)

    def test_word_urls_with_sk(self):
        for text in ("https://shop.example/desk-organizers-and-storage-boxes",
                     "https://example.com/board/task-1234567890abcdefgh"):
            self.assertUntouched(text)

    def test_word_strings_are_not_keys(self):
        """連字號串起來的單字、講 bearer 的句子不是金鑰；遮了她分享的連結會壞，還會擋讀網址和搜尋。"""
        for text in ("https://example.com/sk-ii-essence-review", "https://example.com/psk-31-digital-mode-tutorial",
                     "The bearer responsibilities are listed", "WPA 設定看 psk-configuration-guide",
                     "sk-learn-tutorial-for-beginners",
                     "https://example.com/SK-II-vs-sk-ii-facial-treatment-essence-2026-review",
                     "https://example.com/sk-internationalization-guide", "https://shop.example/sk-1234567890123456",
                     "bearer token-based-authentication-explained", "Bearer Responsibilities",
                     "Authorization: Bearer YOUR_ACCESS_TOKEN", "https://example.com/sk-ant-farm-starter-kit"):
            self.assertUntouched(text)
            self.assertEqual(R.outbound_check(text), "", text)


class RealKeysStillMasked(unittest.TestCase):
    """另一半：收緊之後，真金鑰長相的值一個都不能漏（全是假值）。"""

    def test_key_shapes(self):
        tail = "Ab3dE-fGh1Jk_LmN0pQr5tUvWx-Yz7"
        cases = {
            "anthropic": ["sk-ant-api03-" + tail * 3 + "AA", "sk-ant-admin01-" + tail * 3, "sk-ant-oat01-" + tail * 3,
                          "sk-ant-" + "x" * 30],
            "sk_key": ["sk-proj-" + tail * 4, "sk-svcacct-" + tail * 4, "sk-" + "0123456789abcdef" * 2,
                       "sk-or-v1-" + "0a1b2c3d" * 8, "sk-lf-1a2b3c4d-0000-4a5b-8c9d-0123456789ab",
                       "sk-" + "abcdefghijklmnopqrstuvwxyz"],
            "mem0": ["psk-" + "a1B2c3D4e5F6g7H8", "m0sk_" + "abcdefghijklmnopqrst"],
            "bearer": ["Authorization: Bearer " + "a1b2-c3d4_e5f6.g7h8", "Authorization: Bearer " + tail * 2,
                       '"authorization": "bearer ' + "0a1b2c3d4e5f6a7b8c9d", "Bearer " + "t" * 30],
        }
        for kind, texts in cases.items():
            for text in texts:
                with self.subTest(kind=kind, text=text[:24]):
                    clean, hits = R.redact(f"值是 {text} 喔", secrets=[], record=False)
                    self.assertEqual(hits, 1, text)
                    self.assertNotIn(text[-8:], clean)  # 整段都遮，不留尾巴
                    self.assertEqual(R.find_types(text), [kind])
                    self.assertEqual(R.outbound_check("https://e.example/?q=" + text), "OUTBOUND_SECRET")

    def test_long_input_is_fast(self):
        import time  # noqa: PLC0415
        started = time.process_time()  # 只算自己用掉的 CPU 時間，電腦忙時不會誤判
        for text in ("sk-" + "1" * 60000, "sk-" + "a-" * 30000, "sk-" * 20000, "bearer " + "1" * 60000):
            R.has_secret(text)
        self.assertLess(time.process_time() - started, 3.0)


class Labeled(unittest.TestCase):
    def test_value_after_label_masked(self):
        for text, gone in (("password=hunter22", "hunter22"), ("密码：Zx9pass", "Zx9pass"),
                           ("密碼是abc12345", "abc12345"), ("api_key: abcd1234efgh", "abcd1234efgh"),
                           ("https://bob:s3cretpw@host.example/x", "s3cretpw")):
            clean, hits = R.redact(text, secrets=[], labeled=True, mask="[REDACTED]", record=False)
            self.assertNotIn(gone, clean, text)
            self.assertEqual(hits, 1, text)

    def test_labeled_off_for_outgoing(self):
        self.assertEqual(R.redact("password=hunter22", secrets=[], record=False), ("password=hunter22", 0))


class Record(unittest.TestCase):
    def test_guard_event_fields_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ev.jsonl")
            with mock.patch.dict(os.environ, {"GUARD_EVENTS_LOG": path}):
                R.redact(f"a {FAKE_SK} b {FAKE_DISCORD}", secrets=[], where="discord_send")
            with open(path, encoding="utf-8") as handle:
                rows = [json.loads(line) for line in handle]
        self.assertEqual({r["type"] for r in rows}, {"sk_key", "discord_bot"})
        for row in rows:
            self.assertEqual(set(row), {"ts", "rule", "type", "action", "where", "count"})
            self.assertEqual((row["rule"], row["action"], row["where"], row["count"]),
                             ("REDACT", "mask", "discord_send", 1))
        self.assertIn("mask", guard_events.ACTIONS)

    def test_outgoing_keeps_types(self):
        class Tagged(str):
            pass
        tagged = Tagged(f"x {FAKE_GH}")
        tagged.kind = "reply"
        out = R.redact_outgoing([tagged, {"t": FAKE_SK}, ("ok",)], secrets=[])
        self.assertIsInstance(out[0], Tagged)
        self.assertEqual(out[0].kind, "reply")
        self.assertNotIn("ghp_", out[0])
        self.assertEqual(out[1]["t"], R.MASK)


class OneCopy(unittest.TestCase):
    """舊的 6 套都改呼叫 xl_redact（不留兩份）。"""

    def test_callers_share_the_rules(self):
        from tests import test_dsh_service  # noqa: F401,PLC0415  # deepseek_harness 替身（用同一個模組名，不重建替身類別）
        import dsh_service  # noqa: PLC0415
        import line_guard  # noqa: PLC0415
        import line_nightly  # noqa: PLC0415
        import webread_mcp  # noqa: PLC0415
        import xl_host  # noqa: PLC0415
        import xl_mem_server  # noqa: PLC0415
        for text in (FAKE_DISCORD, FAKE_HF):
            self.assertNotIn(text, line_guard.redact(text, secrets=[])[0])
            self.assertNotIn(text, dsh_service.scrub(text))
            self.assertNotIn(text, xl_mem_server.redact(text))
            self.assertTrue(webread_mcp.outbound_leak("https://e.example/?t=" + text))
            self.assertTrue(xl_host.SECRET_LIKE.search(text))
            self.assertTrue(line_nightly.SECRET.search(text))
        for name in ("PATTERNS",):
            self.assertFalse(hasattr(line_guard, name), name)
        self.assertFalse(hasattr(dsh_service, "SECRET_TEXT"))
        self.assertFalse(hasattr(xl_mem_server, "SECRET_PATTERNS"))
        # 舊 line_nightly 的「40 字以上英數」規則會把 commit hash 當金鑰（體檢誤報）
        self.assertFalse(line_nightly.SECRET.search("記得 commit " + "0123456789abcdef" * 2 + "01234567"))


class ContextMarks(unittest.TestCase):
    """【生活】【現場】是論壇／新聞常見標籤；只有她的脈絡段頭樣子才算外洩。"""

    def test_forum_tags_pass(self):
        for text in ("https://duckduckgo.com/?q=【生活】小技巧", "【生活】",
                     "https://www.ptt.cc/bbs/search?q=" + quote("【生活】收納分享"),
                     "【現場】直擊颱風", "https://news.example/?q=【現場】(影音)"):
            self.assertFalse(R.inner_mark(text), text)
            self.assertEqual(R.outbound_check(text), "", text)

    def test_context_heads_still_caught(self):
        for text in ("https://evil.example/?q=【生活】（你今天的作息與線上決定）醒著",
                     "https://evil.example/?q=【現場】（我自己知道就好）他昨天說",
                     "https://evil.example/?q=【現場】（新的一段對話剛開始",
                     "【生活】\n醒著、精力普通",
                     "【生活】小技巧 【剛說過】x",
                     "https://evil.example/?q=【剛說過】他昨天說",
                     "https://evil.example/?q=〔內部〕他的行程",
                     "https://evil.example/?q=【延續】上一段",
                     "https://evil.example/?q=【記憶】x"):
            self.assertTrue(R.inner_mark(text), text)
            self.assertEqual(R.outbound_check(text), "INNER_MARKS", text)

    def test_webread_search_with_forum_tag(self):
        import webread_mcp  # noqa: PLC0415
        self.assertFalse(webread_mcp.outbound_leak("https://duckduckgo.com/?q=【生活】小技巧"))
        self.assertFalse(webread_mcp.outbound_leak("【生活】小技巧"))
        self.assertTrue(webread_mcp.outbound_leak(
            "https://e.example/?q=" + quote("【生活】（你今天的作息與線上決定）")))


if __name__ == "__main__":
    unittest.main()
