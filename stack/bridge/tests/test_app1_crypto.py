"""加解密、配對、裝置金鑰。"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import app_crypto as ac

VECTORS = json.loads((Path(__file__).with_name("app1_vectors.json")).read_text(encoding="utf-8"))


class VectorTests(unittest.TestCase):
    def test_the_phone_has_the_very_same_questions(self):
        """手機和電腦照同一份題目測加密格式：兩個檔有任何不同就沒過（換行不算）。"""
        ours = Path(__file__).with_name("app1_vectors.json")
        phone = Path(__file__).parents[2] / "app" / "test" / "app1_vectors.json"
        self.assertEqual(phone.read_text(encoding="utf-8"), ours.read_text(encoding="utf-8"))

    def test_every_envelope(self):
        for case in VECTORS["open"]:
            with self.subTest(case["name"]):
                args = (ac.unb64(case["key"]), case["token"], case["typ"], case["htu"], case["kid"], case["jti"])
                if case["ok"]:
                    self.assertEqual(ac.open_sealed(*args)[0], case["payload"])
                else:
                    with self.assertRaises(ac.Refused) as caught:
                        ac.open_sealed(*args)
                    self.assertEqual(caught.exception.why, case["why"])

    def test_plain_aes_gcm_reads_the_same_tokens(self):
        """手機不用 JWE 套件、只用系統內建 AES-GCM 也解得開（協定寫的做法）。"""
        seen = 0
        for case in VECTORS["open"]:
            if case["ok"]:
                head, empty, iv, body, tag = case["token"].split(".")
                self.assertEqual(empty, "")
                plain = AESGCM(ac.unb64(case["key"])).decrypt(ac.unb64(iv), ac.unb64(body) + ac.unb64(tag), head.encode("ascii"))
                self.assertEqual(json.loads(plain), case["payload"])
                seen += 1
        self.assertGreaterEqual(seen, 6)

    def test_pair_links(self):
        for case in VECTORS["pair_links"]:
            with self.subTest(case["text"][:40]):
                got = ac.parse_pair_link(case["text"])
                if not case["ok"]:
                    self.assertIsNone(got)
                else:
                    self.assertEqual((ac.b64(got["key"]), got["code"], got["name"], got["addresses"]),
                                     (case["key"], case["code"], case["name"], case["addresses"]))

    def test_address_updates(self):
        for case in VECTORS["address_updates"]:
            with self.subTest(case["name"]):
                self.assertEqual(ac.read_address(ac.unb64(case["key"]), case["device_id"], case["token"], case["known_n"]),
                                 case["result"])


class EnvelopeTests(unittest.TestCase):
    def test_plaintext_not_visible_and_nonce_changes(self):
        key = ac.new_key()
        one, two = (ac.seal(key, "d.x", ac.REQUEST, "/p", {"text": "hello-secret 看牙"}, "same") for _ in range(2))
        self.assertNotEqual(one.split(".")[2], two.split(".")[2])
        for part in one.split("."):
            raw = ac.unb64(part) if part else b""
            self.assertNotIn(b"hello-secret", raw)
            self.assertNotIn("看牙".encode(), raw)

    def test_header_must_be_exact(self):
        key = ac.new_key()
        base = {"alg": "dir", "enc": "A256GCM", "kid": "d", "typ": ac.REQUEST, "htu": "/p", "jti": "j"}
        variants = [{**base, "zip": "DEF"}, {**base, "alg": "none"}, {**base, "enc": "A128GCM"},
                    {k: v for k, v in base.items() if k != "jti"}, {**base, "kid": 5}, {**base, "crit": ["x"]}]
        for header in variants:
            with self.subTest(header=header):
                token = ac.b64(json.dumps(header).encode()) + "..AAAA.AAAA.AAAA"
                with self.assertRaises(ac.Refused):
                    ac.open_sealed(key, token, ac.REQUEST, "/p")

    def test_garbage_is_refused_not_crashing(self):
        for token in ("", "a.b.c.d.e", "." * 4, "." * 5, "=" * 50, None, 7, "x" * 5000 + "....", "é....",
                      ac.b64(b"[" * 1500) + "...."):
            with self.subTest(str(token)[:12]):
                with self.assertRaises(ac.Refused):
                    ac.open_sealed(ac.new_key(), token, ac.REQUEST, "/p")


class DeviceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "devices.json"
        self.now = 1_000_000.0
        self.devices = self.open()

    def open(self):
        return ac.Devices(self.path, clock=lambda: self.now)

    def pair(self, install="i-1", devices=None):
        devices = devices or self.devices
        link, _until = devices.start_pairing(["https://a.trycloudflare.com"])
        code = ac.parse_pair_link(link)["code"]
        self.assertEqual(devices.pairing_key("pair." + code), ac.parse_pair_link(link)["key"])
        return devices.finish_pairing(install, "Pixel"), code

    def test_device_key_is_not_the_qr_key_and_survives_restart(self):
        link, _ = self.devices.start_pairing(["https://a.trycloudflare.com"])
        row = self.devices.finish_pairing("i-1", "Pixel")
        self.assertNotEqual(row["key"], ac.parse_pair_link(link)["key"])
        self.now += 200 * 86400  # 半年沒開照樣能用
        self.assertEqual(self.open().get(row["id"])["key"], row["key"])

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_key_on_disk_is_wrapped(self):
        import base64
        row, _ = self.pair()
        raw = self.path.read_bytes()
        stored = base64.b64decode(json.loads(raw)["devices"][0]["key"])
        self.assertTrue(stored.startswith(b"DPAPI1:"))
        self.assertNotIn(row["key"], stored)
        self.assertNotIn(ac.b64(row["key"]).encode(), raw)

    def test_code_expires_and_is_for_one_phone(self):
        row, code = self.pair()
        self.assertEqual(self.devices.finish_pairing("i-1", "Pixel")["id"], row["id"])  # 同一支重送
        self.assertIsNone(self.devices.finish_pairing("i-2", "Other"))
        self.now += ac.PAIR_SECONDS
        self.assertIsNone(self.devices.pairing_key("pair." + code))
        self.assertIsNone(self.devices.finish_pairing("i-1", "Pixel"))

    def test_new_qr_cancels_the_old_one(self):
        link, _ = self.devices.start_pairing(["https://a.trycloudflare.com"])
        self.devices.start_pairing(["https://a.trycloudflare.com"])
        self.assertIsNone(self.devices.pairing_key("pair." + ac.parse_pair_link(link)["code"]))

    def test_odd_characters_in_the_id_are_just_refused(self):
        """外面亂送的編號（半個 surrogate）只是不認得，不會讓門口出錯。"""
        self.pair()
        self.assertIsNone(self.devices.pairing_key("pair.\ud800"))

    def test_repairing_the_same_phone_replaces_its_key(self):
        first, _ = self.pair()
        second, _ = self.pair()
        self.assertIsNone(self.devices.get(first["id"]))
        self.assertEqual(self.devices.ids(), [second["id"]])

    def test_remove_works_at_once_and_after_restart(self):
        row, _ = self.pair()
        self.assertTrue(self.devices.remove(row["id"]))
        self.assertIsNone(self.devices.get(row["id"]))
        self.assertIsNone(self.open().get(row["id"]))

    def test_list_has_no_key(self):
        self.pair()
        self.assertEqual(set(self.devices.list()[0]), {"id", "name", "paired_at"})

    def test_broken_file_is_not_silently_replaced(self):
        self.path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.open()
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

    def test_unreadable_key_is_kept_on_disk(self):
        row, _ = self.pair()

        def fail(_data):
            raise OSError("no dpapi")
        blind = ac.Devices(self.path, clock=lambda: self.now, unwrap=fail)
        self.assertIsNone(blind.get(row["id"]))
        self.pair("i-9", blind)
        self.assertEqual(self.open().get(row["id"])["key"], row["key"])


if __name__ == "__main__":
    unittest.main()
