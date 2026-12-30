"""圖表：抽出 ```chart 區塊、驗證、畫成 PNG、附在 LINE 回覆裡。不連 LINE、不連模型。"""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import app  # noqa: E402
import line_chart as C  # noqa: E402
import line_voice  # noqa: E402

LINE_SPEC = {"type": "line", "title": "台積電近五日", "x": ["11/10", "11/11", "11/12"],
             "series": [{"name": "收盤", "values": [1400, 1425.5, 1410]}], "unit": "元"}


def reply(spec, before="台積電這幾天小漲～", after="〔追問〕外資買超多少｜明天會漲嗎"):
    return f"{before}\n```chart\n{json.dumps(spec, ensure_ascii=False)}\n```\n{after}"


class ParseTests(unittest.TestCase):
    def test_extract_removes_block(self):
        body, specs = C.extract(reply(LINE_SPEC))
        self.assertNotIn("chart", body)
        self.assertIn("台積電這幾天小漲", body)
        self.assertIn("〔追問〕", body)  # 追問那行還在，交給 split_suggestions
        self.assertEqual(specs[0]["type"], "line")
        self.assertEqual(specs[0]["series"][0]["values"], [1400.0, 1425.5, 1410.0])

    def test_bad_blocks_are_dropped_not_shown(self):
        for bad in ('{"type":"radar","x":["a"],"series":[{"values":[1]}]}', "not json",
                    '{"type":"bar","x":["a","b"],"series":[{"values":["1","x"]}]}',
                    '{"type":"pie","x":["a","b"],"series":[{"values":[3,-1]}]}'):
            body, specs = C.extract(f"文字\n```chart\n{bad}\n```")
            self.assertEqual((body, specs), ("文字", []))

    def test_limits(self):
        many = "".join(reply(LINE_SPEC, before="", after="") for _ in range(4))
        self.assertEqual(len(C.extract(many)[1]), C.MAX_CHARTS)
        long = dict(LINE_SPEC, x=[str(i) for i in range(200)],
                    series=[{"name": "a", "values": list(range(200))}])
        self.assertEqual(len(C.parse(json.dumps(long))["x"]), C.MAX_POINTS)

    def test_other_code_blocks_untouched(self):
        text = "看這段\n```python\nprint(1)\n```"
        self.assertEqual(C.extract(text), (text, []))


class RenderTests(unittest.TestCase):
    def test_render_every_type(self):
        with tempfile.TemporaryDirectory() as folder:
            specs = [C.parse(json.dumps(LINE_SPEC)),
                     C.parse(json.dumps(dict(LINE_SPEC, type="bar", series=[
                         {"name": "今年", "values": [1, 2, 3]}, {"name": "去年", "values": [2, None, 1]}]))),
                     C.parse(json.dumps({"type": "pie", "title": "支出", "x": ["吃", "住", "玩"],
                                         "series": [{"values": [50, 30, 20]}]}))]
            for spec in specs:
                token = C.render(spec, folder)
                path = C.file_for(token, folder)
                self.assertTrue(path)
                data = Path(path).read_bytes()
                self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
                self.assertLess(len(data), 1_000_000)  # LINE 預覽圖上限 1MB
            self.assertIsNone(C.file_for("../../etc", folder))

    def test_take_gives_a_local_name(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(C, "FOLDER", Path(folder)):
            body, urls = C.take(reply(LINE_SPEC))
            self.assertNotIn("```", body)
            self.assertRegex(urls[0], r"^/chart/[0-9a-f]{24}\.png$")


class DshImageTests(unittest.TestCase):
    def test_marker_is_removed_and_outbox_image_attached(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            out, box = Path(tmp), Path(tmp) / "box"
            box.mkdir()
            token = C.render(C.parse(json.dumps(
                {"type": "bar", "x": ["a", "b"], "series": [{"values": [1, 2]}]})), out)
            shutil.copy(out / f"{token}.png", box / "pic.png")
            with mock.patch.object(C, "FOLDER", out), mock.patch.object(C, "OUTBOX", box):
                body, urls = C.take("畫好了～\n[[圖片:pic.png]]\n[[圖片:../evil.png]]")
            self.assertEqual(body, "畫好了～")
            self.assertEqual(len(urls), 1)
            self.assertTrue(urls[0].startswith("/chart/"))


def tiny_png(width=4, height=4):
    """不靠 Pillow／matplotlib 的 4x4 白色 PNG（假的 DSH 畫圖用）。"""
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\xff\xff\xff" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    unittest.main()
