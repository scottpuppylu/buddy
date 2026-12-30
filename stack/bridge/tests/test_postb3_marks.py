"""標記只收到一半先不顯示；桌寵多出來的動作自動取好名字給她用。"""
from __future__ import annotations

import datetime
import sqlite3
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import line_desk_voice  # noqa: E402
import line_pet_act as A  # noqa: E402
import xl_react  # noqa: E402
from test_pet_worker import run, runtime  # noqa: E402

NOON = datetime.datetime(2026, 11, 24, 15, 0, tzinfo=A.TAIPEI).timestamp()


_ROOT = next((p for p in Path(__file__).resolve().parents if (p / "runtime" / "phone").is_dir()), Path(__file__).resolve().parents[3])  # 專案資料夾
class HalfMark(unittest.TestCase):
    def test_held_back_while_arriving(self):
        whole = "我看看〔動作：揮手〕[表情:👀]"
        for end in range(3, len(whole) + 1):
            self.assertEqual(A.arriving(whole[:end]), "我看看", whole[:end])
        for half in ("我看看[", "我看看【表", "我看看[表情:開", "我看看〔動作：揮", "我看看（移", "我看看〔移動："):
            self.assertEqual(A.arriving(half), "我看看", half)

    def test_words_come_back_when_it_was_not_a_mark(self):
        for text in ("我看看[圖一]在這裡", "健身菜單（動作：深蹲）三組", "表情包好好笑", "（笑", "他說【公告", "動作：快一點",
                     "我妹妹今年高中畢業旅行去哪好", "提醒我八點餵貓", "你以前小時候的日記呢"):
            self.assertEqual(A.arriving(text), text)

    def test_cut_off_reply_does_not_show_half_a_mark(self):
        for half in ("好啊\n〔動作：揮", "好啊〔動作", "好啊\n〔移動：左上"):
            self.assertEqual(A.split(half, NOON, strict=True), ("好啊", {"anim": None, "spot": None}), half)
        self.assertEqual(xl_react.split("好啊[表情:👀"), ("好啊", ["👀"]))

    def test_finished_words_are_left_alone(self):
        for text in ("今天的重點（動作：深蹲", "清單：[", "〔第一章〕開始", "他寫了〔動", "〔註：動作要快"):
            self.assertEqual(A.split(text, NOON, strict=True)[0], text)


class OwnMoves(unittest.TestCase):
    def config(self, *more):
        return {"animations": {
            "idle": ["待机呼吸休闲"], "drag": ["被鼠标拖拽悬空反馈"], "clicks": ["点击回应-元气挥手"],
            "categories": [{"id": "玩耍", "actions": ["写代码", "优雅女仆舞", "吃Token", *more]},
                           {"id": "文字", "noMirror": True, "actions": ["新的文字"]}],
            "events": {"balance": ["余额-新的"], "workStatus": ["工作状态-思考冒泡"], "whisper": []}, "baifan": []}}

    def test_names_are_made_readable(self):
        self.assertEqual(A.auto_label("extra/04 弹吉他.motion3.json"), "彈吉他")
        self.assertEqual(A.auto_label("工作状态-修理机器"), "修理機器")
        self.assertEqual(A.auto_label("12"), "12")

    def test_only_new_ones_get_a_name(self):
        self.assertEqual(A.own_moves(self.config()), {})
        got = A.own_moves(self.config("弹吉他", "02_弹吉他.webm", "哼歌", "》《", "idle2", "水印开关"))
        self.assertEqual(got, {"彈吉他": "弹吉他", "彈吉他 2": "02_弹吉他.webm", "哼歌 2": "哼歌"})
        self.assertEqual(len(A.own_moves(self.config(*(f"新动作{c}" for c in "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥天地人")))),
                         A.OWN_MOST)
        self.assertEqual(A.own_moves(None), {})

    def test_what_our_pet_ships_with_is_all_decided(self):
        """現在這隻的動作：不是已經有名字，就是寫明不給的；自動取名只碰以後新加的。"""
        shipped = Path(str(_ROOT / "runtime/pet/anim-catalog.md"))
        if not shipped.exists():
            self.skipTest("這台電腦沒有動畫目錄")
        rows = [r.split("|") for r in shipped.read_text(encoding="utf-8").splitlines() if r.startswith("| c") or
                r.startswith("| baifan") or r.startswith("| events/w")]
        names = [n.strip() for r in rows if "文字" not in r[1] for n in r[3].split("、")]
        self.assertGreater(len(names), 80)
        self.assertEqual(A.own_moves({"animations": {"categories": [{"id": "x", "actions": names}]}}), {})

    def test_she_is_told_and_it_plays(self):
        rt, _model, _desk, _clock = runtime()
        rt.client.config = lambda: self.config("弹吉他")
        run(rt.tick())
        extra = A.saved_moves(rt.db)
        self.assertEqual(extra, {"彈吉他": "弹吉他"})
        self.assertIn("彈吉他", A.note(NOON, extra=extra))
        self.assertEqual(A.split("聽我彈〔動作：彈吉他〕", NOON, strict=True, extra=extra),
                         ("聽我彈", {"anim": "弹吉他", "spot": None}))

    def test_no_table_no_trouble(self):
        self.assertEqual(A.saved_moves(sqlite3.connect(":memory:")), {})


class Gone(unittest.TestCase):
    def test_announce_is_gone(self):
        self.assertFalse(hasattr(line_desk_voice.Desk, "announce"))


if __name__ == "__main__":
    unittest.main()
