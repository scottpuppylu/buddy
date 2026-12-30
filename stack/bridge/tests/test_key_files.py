"""金鑰檔：包起來再打開是同一把，壞掉的檔不收。"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_crypto  # noqa: E402
import dpapi_key  # noqa: E402


class Keys(unittest.TestCase):
    KEY = bytes(range(32))  # 假金鑰

    def test_app_pairing_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "devices.json")
            one = app_crypto.Devices(path)
            one.start_pairing(["https://a.trycloudflare.com"])
            row = one.finish_pairing("i-1", "Pixel")
            self.assertEqual(app_crypto.Devices(path).get(row["id"])["key"], row["key"])
            self.assertNotIn(json.dumps(base64.b64encode(row["key"]).decode()) if isinstance(row["key"], bytes) else row["key"],
                             Path(path).read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name == "nt", "DPAPI")
    def test_a_key_wrapped_by_windows_itself_opens(self):
        """已經在檔案裡的金鑰＝DPAPI1: 加上 Windows 包好的那一段。這裡用 PowerShell 包，不經過我們的程式。"""
        script = ("Add-Type -AssemblyName System.Security; $k = [byte[]](0..31); [Convert]::ToBase64String("
                  "[Security.Cryptography.ProtectedData]::Protect($k, $null, 'CurrentUser'))")
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                              timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(dpapi_key._unwrap_key(b"DPAPI1:" + base64.b64decode(done.stdout)), self.KEY)

    def test_round_trip_and_bad_files(self):
        self.assertEqual(dpapi_key._unwrap_key(dpapi_key._wrap_key(self.KEY)), self.KEY)
        self.assertEqual(dpapi_key._unwrap_key(b"RAW1:" + self.KEY), self.KEY)
        for bad in (self.KEY, b"RAW1:" + self.KEY[:31], b""):
            with self.assertRaises(ValueError):
                dpapi_key._unwrap_key(bad)


if __name__ == "__main__":
    unittest.main()
