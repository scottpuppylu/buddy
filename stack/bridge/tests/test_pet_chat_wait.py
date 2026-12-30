"""桌面對話等待（想很久沒關係，但要看得出有在想）：
想超過 3 秒先冒「我想一下」泡泡、答案回來就收；思考強度預設跟 LINE 一樣、可以單獨調低；準備步驟同時做。"""
import asyncio
import sqlite3
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app  # noqa: E402
import line_pet_presence  # noqa: E402
import line_pet_worker  # noqa: E402
import line_reachout  # noqa: E402
import xl_base as webui_mod  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class FakeClient:
    def __init__(self):
        self.said, self.cleared = [], 0

    def broadcast(self, text, ms):
        self.said.append((text, ms))

    def clear(self):
        self.cleared += 1


def fake_runtime(setting="on"):
    client = FakeClient()
    me = SimpleNamespace(db=None, client=client, owner=lambda: "u")
    me.hint_thinking = lambda job, after=0.05: line_pet_worker.PetRuntime.hint_thinking(me, job, after)
    me.clear_hint = lambda: line_pet_worker.PetRuntime.clear_hint(me)
    patch = mock.patch.object(line_pet_worker.presence, "setting",
                              lambda db, sender, name: setting if name == "chat_hint" else "")
    return me, client, patch


class HintTest(unittest.TestCase):
    def slow_answer(self, me, delay):
        async def reply(text, images=None):
            await asyncio.sleep(delay)
            return "好喔"
        me.reply = reply
        me.hushed = lambda: False

    def test_slow_answer_shows_hint_then_clears(self):
        me, client, patch = fake_runtime()
        self.slow_answer(me, 0.2)
        with patch:
            reply = run(app.pet_answer(me, "早安"))
        self.assertEqual(reply, "好喔")
        self.assertEqual(client.said, [(line_pet_worker.THINK_HINT, line_pet_worker.PET_HINT_MS)])
        self.assertEqual(client.cleared, 1)

    def test_fast_answer_no_hint(self):
        me, client, patch = fake_runtime()
        self.slow_answer(me, 0)
        with patch:
            self.assertEqual(run(app.pet_answer(me, "早安")), "好喔")
        self.assertEqual((client.said, client.cleared), ([], 0))

    def test_setting_off_no_hint(self):
        me, client, patch = fake_runtime("off")
        self.slow_answer(me, 0.2)
        with patch:
            run(app.pet_answer(me, "早安"))
        self.assertEqual((client.said, client.cleared), ([], 0))

    def test_broadcast_failure_is_quiet(self):
        me, client, patch = fake_runtime()
        self.slow_answer(me, 0.2)
        client.broadcast = mock.Mock(side_effect=OSError("dsh-pet 沒開"))
        with patch:
            self.assertEqual(run(app.pet_answer(me, "早安")), "好喔")
        self.assertEqual(client.cleared, 0)

    def test_runtime_without_hint_still_answers(self):
        async def reply(text, images=None):
            return "嗯"
        me = SimpleNamespace(reply=reply, hushed=lambda: False)
        self.assertEqual(run(app.pet_answer(me, "嗨")), "嗯")


class EffortTest(unittest.TestCase):
    def test_setting_default_and_in_panel(self):
        self.assertEqual(line_pet_presence.SETTINGS["chat_hint"][2], "on")
        import line_web_panel
        names = [n for _, singles, _ in line_web_panel.PET_GROUPS for n in singles]
        self.assertIn("chat_hint", names)


if __name__ == "__main__":
    unittest.main()
