"""他碰桌寵 → 一件事實「他碰了你一下」；連點合成一次；不叫大腦；聊天、閒時各帶一次。"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import discord_human  # noqa: E402
import line_pet  # noqa: E402
import line_pet_worker as W  # noqa: E402
import pet_touch  # noqa: E402
import pet_touch_patch as patch  # noqa: E402
import xl_idle  # noqa: E402
from test_pet_worker import run, runtime  # noqa: E402

NOW = 1_797_000_000.0


def hm(at):
    return time.strftime("%m/%d %H:%M", time.localtime(at))


class Facts(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        xl_idle.init(self.db)

    def test_one_touch_told_once_on_each_side(self):
        pet_touch.note(self.db, "U1", 1, NOW)
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW + 5, idle=False), ["他在桌面上碰了你一下（剛剛）。"])
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW + 6, idle=False), [])
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW + 600), ["他在桌面上碰了你一下（10 分鐘前）。"])
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW + 601), [])

    def test_bursts_become_one_line(self):
        pet_touch.note(self.db, "U1", 5, NOW)
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW + 120, idle=False), ["他在桌面上連著碰了你 5 下（剛剛）。"])
        pet_touch.note(self.db, "U1", 3, NOW + 300)
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW + 360), [f"他在桌面上{hm(NOW)}～{hm(NOW + 300)[6:]} 碰了你 2 次，一共 8 下"
                         "（最近一次剛剛；都是上次跟你說過以後的）。"])

    def test_does_not_guess_pat_or_poke(self):
        pet_touch.note(self.db, "U1", 4, NOW)
        self.assertNotRegex("".join(pet_touch.facts(self.db, "U1", NOW)), "摸|戳|拍|打")

    def test_only_his_and_only_recent(self):
        pet_touch.note(self.db, "U1", 1, NOW)
        self.assertEqual(pet_touch.facts(self.db, "U2", NOW + 5), [])
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW + pet_touch.KEEP + 1), [])

    def test_bad_database_is_quiet(self):
        self.db.close()
        self.assertFalse(pet_touch.note(self.db, "U1", 1, NOW))
        self.assertEqual(pet_touch.facts(self.db, "U1", NOW), [])
        self.db = sqlite3.connect(":memory:")

    def test_wake_carries_it_once(self):
        pet_touch.note(self.db, "U1", 2, NOW)
        self.assertIn("連著碰了你 2 下", xl_idle.wake_facts(self.db, "U1", NOW + 60))
        self.assertNotIn("碰了你", xl_idle.wake_facts(self.db, "U1", NOW + 120))

    def test_wake_goes_on_without_it(self):
        with mock.patch.object(pet_touch, "facts", side_effect=RuntimeError("x")):
            self.assertIn("現在", xl_idle.wake_facts(self.db, "U1", NOW))

    def test_next_chat_turn_carries_it_once(self):
        pet_touch.note(self.db, "U1", 1, NOW)
        channel = discord_human.HumanChannel.__new__(discord_human.HumanChannel)
        channel.db, channel.clock, channel._desk_told, channel.react, channel.act_note = self.db, lambda: NOW + 5, {}, None, None
        state = {"event_id": "e", "reply": "r", "sender": "U1"}
        self.assertIn("他在桌面上碰了你一下（剛剛）。", channel.human_lines(state))
        self.assertNotIn("碰了你", "".join(channel.human_lines(state)))


class Bridge(unittest.TestCase):
    def rt(self):
        rt, model, _desk, clock = runtime()
        run(rt.tick())
        return rt, model, clock

    def test_touch_is_noted_without_calling_the_brain(self):
        rt, model, clock = self.rt()
        before = len(rt.client.calls)
        self.assertEqual(run(rt.on_tool(line_pet.TOUCH + "#3")), line_pet.TOUCH)
        self.assertEqual(model["write"] + model["answer"], 0)
        self.assertEqual(len(rt.client.calls), before)  # 不冒泡泡、不換動作
        self.assertEqual(pet_touch.facts(rt.db, "owner", clock.now), ["他在桌面上連著碰了你 3 下（剛剛）。"])

    def test_label_is_registered(self):
        rt, _model, _clock = self.rt()
        self.assertIn(("menu_tools", W.TOOLS), rt.client.calls)
        self.assertIn(line_pet.TOUCH, W.TOOLS)
        self.assertLessEqual(len(W.TOOLS), 20)  # dsh-pet 每個 owner 最多 20 項

    def test_standby_mode_notes_nothing(self):
        rt, _model, clock = self.rt()
        rt.standby = lambda sender: True
        run(rt.on_tool(line_pet.TOUCH))
        self.assertEqual(pet_touch.facts(rt.db, "owner", clock.now), [])

    def test_other_labels_unchanged(self):
        rt, _model, clock = self.rt()
        self.assertIsNone(run(rt.on_tool("別的#3")))
        run(rt.on_tool(W.MURMUR))
        self.assertEqual(pet_touch.facts(rt.db, "owner", clock.now), [])

    def test_count_comes_through_the_pet_field(self):
        pet = line_pet.Pet.__new__(line_pet.Pet)
        pet.timeout = 1
        events = {line_pet.TOUCH: "main#4", "碎碎念": "main", "睡覺": None, "查詢天氣": "我的#寵"}
        pet.call = lambda *a, **k: {"ok": True, "events": events}
        self.assertEqual(pet.menu_events(), [line_pet.TOUCH + "#4", "碎碎念", "查詢天氣"])
        events[line_pet.TOUCH] = "main#2#throw"  # 後面多了怎麼碰
        self.assertEqual(pet.menu_events()[0], line_pet.TOUCH + "#2#throw")


# 只留 onClick 和放手那段的骨架（自己寫的替身，不是 dsh-pet 的檔）
FAKE = """'use strict';
const BASE = '/x';
const sent = [];
const S = { postAction: (url, body) => { sent.push([url, body]); return Promise.resolve(true); } };
class PetSprite {}
Object.assign(PetSprite.prototype, {
  startThrow() {},
  position() {},
  letGo(d, vel) {
    const px = 1;
    const py = 2;
    const v = { vx: 3, vy: 4 };
      if (d.sling) {
        this.startThrow(px, py, v.vx, v.vy);
      } else {
        if (vel) {
          this.startThrow(px, py, vel.vx, vel.vy);
        } else {
          this.position();
          // 释放后的最终窗口位置：冒烟断言「释放不位移」用
        }
      }
  },

  onClick(e) {
    if (e.ctrlKey) return;
    if (this.pressScoreFired) {
      this.pressScoreFired = false;
      return;
    }
    if (this.sleeping) return;
    this.played = (this.played || 0) + 1;
  },
});
"""
DRIVE = """
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const p = new PetSprite();
  p.pet = { id: 'main' };
  for (let i = 0; i < 3; i++) { p.onClick({}); await wait(60); }
  p.onClick({ ctrlKey: true });
  await wait(QUIET + 200);
  p.onClick({});
  await wait(QUIET + 200);
  p.onClick({});
  p.letGo({ sling: true });
  await wait(60);
  p.letGo({}, { vx: 1, vy: 1 });
  await wait(QUIET + 200);
  p.letGo({});
  await wait(QUIET + 200);
  p.sleeping = true;
  p.letGo({});
  p.onClick({});
  await wait(QUIET + 200);
  console.log(JSON.stringify({ sent, played: p.played }));
})();
"""


class Patch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Path(folder.name)
        self.js = self.app / patch.INPUT_JS
        self.js.parent.mkdir(parents=True)

    def go(self, *args):
        with mock.patch("builtins.print") as said:
            code = patch.main(["--pet", str(self.app), *args])
        return code, " ".join(str(c.args[0]) for c in said.call_args_list)

    def test_apply_twice_then_restore_is_byte_identical(self):
        for raw in (FAKE.encode(), FAKE.replace("\n", "\r\n").encode()):
            self.js.write_bytes(raw)
            self.assertEqual(self.go()[0], 0)
            once = self.js.read_bytes()
            self.assertNotEqual(once, raw)
            self.assertEqual(once.count(b"\r\n"), once.count(b"\n") if b"\r\n" in raw else 0)
            self.assertEqual(self.js.with_name(patch.BACKUP).read_bytes(), raw)
            self.assertEqual(self.go()[0], 0)
            self.assertEqual(self.js.read_bytes(), once)  # 重跑不重複套
            self.assertEqual(self.go("--restore")[0], 0)
            self.assertEqual(self.js.read_bytes(), raw)
            self.assertFalse(self.js.with_name(patch.BACKUP).exists())
            self.assertEqual(self.go("--restore")[0], 0)  # 沒套過也能還原（什麼都不做）
            self.assertEqual(self.js.read_bytes(), raw)

    def test_restore_keeps_what_others_changed_later(self):
        self.js.write_bytes(FAKE.encode())
        self.go()
        self.js.write_bytes(self.js.read_bytes().replace(b"const BASE = '/x';", b"const BASE = '/y';"))
        self.go("--restore")
        self.assertEqual(self.js.read_bytes(), FAKE.replace("'/x'", "'/y'").encode())
        self.assertTrue(self.js.with_name(patch.BACKUP).exists())

    def test_check_writes_nothing(self):
        self.js.write_bytes(FAKE.encode())
        code, said = self.go("--check")
        self.assertEqual((code, self.js.read_bytes()), (0, FAKE.encode()))
        self.assertIn("還沒套", said)
        self.assertFalse(self.js.with_name(patch.BACKUP).exists())

    def test_failing_half_way_leaves_nothing_behind(self):
        self.js.write_bytes(FAKE.encode())
        real = patch.os.replace
        for n in (1, 2):  # 備份失敗、寫入失敗
            count = []

            def replace(source, target, n=n, count=count):
                count.append(target)
                if len(count) == n:
                    raise PermissionError("檔案正在使用")
                return real(source, target)
            with self.subTest(n=n), mock.patch.object(patch.os, "replace", replace):
                code, said = self.go()
                self.assertEqual(code, 1)
                self.assertIn("都還原", said)
                self.assertEqual([p.name for p in self.js.parent.iterdir()], [self.js.name])
                self.assertEqual(self.js.read_bytes(), FAKE.encode())

    def test_unknown_file_is_left_alone(self):
        for text in ("別的版本\n", FAKE + FAKE):
            self.js.write_text(text, encoding="utf-8", newline="")
            before = self.js.read_bytes()
            self.assertEqual(self.go()[0], 1)
            self.assertEqual(self.js.read_bytes(), before)
        self.js.unlink()
        self.assertEqual(self.go()[0], 1)

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_clicks_are_merged_and_sleep_is_not_a_touch(self):
        self.js.write_bytes(FAKE.encode())
        self.go()
        script = self.js.read_text(encoding="utf-8") + DRIVE.replace("QUIET", str(patch.QUIET_MS))
        done = subprocess.run([shutil.which("node"), "-"], input=script, capture_output=True, encoding="utf-8",
                              timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result = json.loads(done.stdout)
        self.assertEqual(result["played"], 5)  # 點擊動畫照舊
        self.assertEqual([body["pet"] for _url, body in result["sent"]], 
                         ["main#3#tap", "main#1#tap", "main#1#tap", "main#2#throw", "main#1#drag"])
        url, body = result["sent"][0]
        self.assertEqual(url, "/x/menu/click?by=" + line_pet.TOOLS_OWNER)
        self.assertEqual((body["owner"], body["label"]), (line_pet.TOOLS_OWNER, line_pet.TOUCH))

    @unittest.skipUnless(shutil.which("node"), "沒有 node")
    def test_broken_result_is_not_written(self):
        self.js.write_bytes(FAKE.replace("class PetSprite {}", "class PetSprite {").encode())
        before = self.js.read_bytes()
        self.assertEqual(self.go()[0], 1)
        self.assertEqual(self.js.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
