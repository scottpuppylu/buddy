"""App 接上真正的夥伴（xl_app_run）。"""
import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import first_setup  # noqa: E402
import guard_events  # noqa: E402
import transport  # noqa: E402
import xl_app_run  # noqa: E402

OWNER = "owner-1"


class Case(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict(os.environ, {"DB_PATH": str(Path(self.tmp.name) / "bridge.sqlite3")})
        patch.start()
        self.addCleanup(patch.stop)
        self.db = app.open_db()
        self.addCleanup(self.db.close)
        self.notes = []
        noted = mock.patch.object(guard_events, "note",
                                  lambda rule, kind, action="block", where="", *_a: self.notes.append((rule, kind, action, where)))
        noted.start()
        self.addCleanup(noted.stop)


class OffTests(Case):
    """開關關著（預設）：什麼都不起，門口的模組連載入都沒有。"""

    async def test_off_by_default_starts_nothing(self):
        hooks = {"owner": lambda: OWNER, "channels": {}}
        task = asyncio.create_task(xl_app_run.run(self.db, None, hooks, every=0.01))
        await asyncio.sleep(0.1)
        self.assertFalse(task.done())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual((xl_app_run.RUN, hooks["channels"], transport.APP_SINK["send"]),
                         ({"live": None, "error": ""}, {}, None))
        self.assertIsNone(xl_app_run.health())

    @unittest.skipIf(first_setup.ON, "有電腦上的聊天頁時，用的就是這幾支，本來就要載入")
    def test_bridge_does_not_load_the_door_while_off(self):
        code = "import app, sys; print([n for n in ('xl_app_live', 'app_gateway', 'app_tunnel', 'app_crypto') if n in sys.modules])"
        done = subprocess.run([sys.executable, "-X", "utf8", "-c", code], cwd=BRIDGE, capture_output=True, text=True,
                              encoding="utf-8", timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(done.stdout.strip(), "[]", done.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
