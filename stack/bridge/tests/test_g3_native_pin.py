"""limited 不載任何 native 插件。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

from tests.test_dsh_onebrain import Base  # noqa: E402

import xl_host  # noqa: E402


def _pkg(folder: Path, version: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text(json.dumps({"version": version}), encoding="utf-8")


class LimitedHasNoNativePlugins(Base):
    def test_any_native_plugin_in_limited_is_rejected(self) -> None:
        for name in ("dsh-windows-mcp", "dsh-memory", "dsh-alpha"):
            ob = self.profiles({"profiles": {"limited": {"native_plugins": [name]}}})
            self.assertTrue(any("limited" in e and name in e for e in ob.errors), (name, ob.errors))

    def test_main_may_still_load_native_plugins(self) -> None:
        ob = self.profiles({"profiles": {"main": {"native_plugins": ["dsh-windows-mcp"]}}})
        self.assertFalse(any("limited" in e for e in ob.errors), ob.errors)


class NativeVersionPin(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="g3pin_")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.store = self.tmp / "native"
        self.source = self.tmp / "line" / xl_host.NATIVE_PACKAGE
        self.target = self.store / "node_modules" / xl_host.NATIVE_PACKAGE

    def test_same_version_is_ok(self) -> None:
        _pkg(self.source, "0.2.9")
        _pkg(self.target, "0.2.9")
        got = xl_host.native_check(self.store, self.source)
        self.assertEqual((got["ok"], got.get("version")), (True, "0.2.9"))

    def test_different_version_fails_with_a_fix(self) -> None:
        _pkg(self.source, "0.2.9")
        _pkg(self.target, "0.2.15")
        got = xl_host.native_check(self.store, self.source)
        self.assertEqual((got["ok"], got["reason"], got["have"], got["want"]),
                         (False, "version_mismatch", "0.2.15", "0.2.9"))
        self.assertIn("backups", got["fix"])

    def test_the_desktop_version_does_not_matter(self) -> None:
        """電腦上另外裝了別版的桌面版 DSH：照樣開；缺件時也不叫他去複製那一份。"""
        _pkg(self.source, "0.2.15")
        self.assertIn("setup.ps1", xl_host.native_check(self.store, self.source)["fix"])
        _pkg(self.target, "0.2.9")
        self.assertTrue(xl_host.native_check(self.store, self.source)["ok"])
        _pkg(self.target, "0.2.15")
        got = xl_host.native_check(self.store, self.source)
        self.assertEqual((got["ok"], got["want"]), (False, "0.2.9"))
        self.assertIn("setup.ps1", got["fix"])

    def test_no_list_does_not_block(self) -> None:
        _pkg(self.target, "0.2.15")
        self.assertEqual(xl_host.pinned_native_version(self.tmp / "none.json"), "")
        self.assertTrue(xl_host.native_check(self.store, self.source, want="")["ok"])

    def test_the_pinned_one_is_what_setup_downloads(self) -> None:
        self.assertEqual(xl_host.pinned_native_version(), "0.2.9")

    def test_copy_source_prefers_the_live_line_package(self) -> None:
        line = self.tmp / "root" / "runtime" / "dsh-line" / "home" / "profiles" / "sdk" / "node_modules" / xl_host.NATIVE_PACKAGE
        with mock.patch.object(xl_host, "ROOT", self.tmp / "root"), \
                mock.patch.dict(os.environ, {"USERPROFILE": str(self.tmp / "user")}):
            self.assertIn(".dsh", str(xl_host.desktop_native_package()))
            _pkg(line, "0.2.9")
            self.assertEqual(xl_host.desktop_native_package(), line)


if __name__ == "__main__":
    unittest.main()
