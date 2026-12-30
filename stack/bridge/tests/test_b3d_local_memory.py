"""一般記憶只走本機記憶庫（line_xl_store），沒有設定可以切回別的地方。"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import xl_base  # noqa: E402


class Host(unittest.TestCase):
    """bridge：一般記憶只走本機記憶庫，沒有設定可以切回去。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "xl.sqlite3"
        patch = mock.patch.dict(os.environ, {"XL_MEM_DB": str(self.target)})
        patch.start()
        self.addCleanup(patch.stop)

    def test_no_switch_back(self):
        import line_memreuse
        import settings_doc_rows
        self.assertNotIn("mem_backend", {**line_memreuse.SWITCHES, **line_memreuse.NUMBERS})
        self.assertNotIn("memreuse_c_mem_backend", json.dumps(sorted(settings_doc_rows.ROWS), ensure_ascii=False))

    def test_offline_host_remembers_from_an_empty_store(self):
        host = xl_base.Host(None)

        async def go():
            await host.add_memory("他住台中")
            return await host.memories()
        got = asyncio.run(go())
        host._xl.close()
        self.assertEqual([m["content"] for m in got], ["他住台中"])


if __name__ == "__main__":
    unittest.main()
