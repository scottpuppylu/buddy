"""備份放哪裡：不是正式那份資料庫，就不能寫進正式的備份資料夾和鏡像。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
ROOT = HERE.parents[1]
ASK = ("import json, line_memory_backup as b; "
       "print(json.dumps([str(b.FOLDER), str(b.MIRROR)]))")


def places(**env):
    base = {k: v for k, v in os.environ.items() if k not in ("DB_PATH", "LINE_MEMORY_BACKUPS", "LINE_BACKUP_MIRROR")}
    out = subprocess.run([sys.executable, "-X", "utf8", "-c", ASK], cwd=HERE, env={**base, **env}, capture_output=True,
                         text=True, encoding="utf-8", timeout=60, check=True)
    return [os.path.normcase(x) for x in json.loads(out.stdout.strip().splitlines()[-1])]


class BackupPlace(unittest.TestCase):
    LIVE = os.path.normcase(ROOT / "runtime" / "memory-backups")

    def test_the_real_database_uses_the_real_folder(self):
        folder, mirror = places(DB_PATH=str(ROOT / "runtime" / "phone" / "line.sqlite3"))
        self.assertEqual(folder, self.LIVE)
        self.assertEqual(mirror, "")

    def test_a_sandbox_database_keeps_its_own(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder, mirror = places(DB_PATH=str(Path(tmp) / "bridge.sqlite3"))
            for place in (folder, mirror):
                self.assertTrue(place.startswith(os.path.normcase(tmp)), place)

    def test_no_database_named_is_not_the_real_one(self):
        folder, mirror = places()
        self.assertNotEqual(folder, self.LIVE)
        self.assertNotIn("backup-copy", mirror)

    def test_the_public_copy_has_no_mirror_until_he_picks_one(self):
        """備份位置預設空的。開著但沒填資料夾：不複製、不當成失敗、不提醒；填了才算。"""
        ask = """
import asyncio, pathlib, shutil, sqlite3, tempfile
real = pathlib.Path.is_dir
pathlib.Path.is_dir = lambda self, **k: self.name == "personas" or real(self, **k)
import line_care, line_memory_backup as b, settings_doc
from datetime import datetime
db = sqlite3.connect(":memory:"); db.row_factory = sqlite3.Row; line_care.init(db)
assert (b.HOME_MIRROR, b.MIRROR, settings_doc.ROWS["mirror_path"][2]) == ("", "", "")
folder = pathlib.Path(tempfile.mkdtemp()); (folder / "a.txt").write_text("x")
b.today_files = lambda *a, **k: [folder / "a.txt"]
assert "還要填" in b.mirror_act(db, "on", True)
assert asyncio.run(b.run_item(db, None, "mirror", datetime.now())) == (True, None)
assert "mirror_h" not in b.health(db, folder=folder) and "複製到備份硬碟" not in b.health(db, folder=folder)["alert"]
assert "同一顆" in b.mirror_act(db, "path", str(b.ROOT / "x"))
line_care.mark(db, "mirror_path", str(folder / "m"))
assert asyncio.run(b.run_item(db, None, "mirror", datetime.now())) == (True, None) and list((folder / "m").rglob("a.txt"))
assert "清掉" in b.mirror_act(db, "path", "") and b.mirror_settings(db)["path"] == ""
shutil.rmtree(folder)
print("fine")
"""
        out = subprocess.run([sys.executable, "-X", "utf8", "-c", ask], cwd=HERE, capture_output=True, text=True, encoding="utf-8", timeout=60,
                             env={**{k: v for k, v in os.environ.items() if k not in ("LINE_MEMORY_BACKUPS", "LINE_BACKUP_MIRROR")},
                                  "DB_PATH": str(ROOT / "runtime" / "phone" / "line.sqlite3")})
        self.assertEqual(out.stdout.strip(), "fine", out.stderr[-1500:])

    def test_an_explicit_folder_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(places(LINE_MEMORY_BACKUPS=tmp)[0], os.path.normcase(tmp))


if __name__ == "__main__":
    unittest.main()
