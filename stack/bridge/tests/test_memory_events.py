"""記憶變更紀錄（可還原）、重要度排序、背景整理用便宜模型。"""
import asyncio
import os
import tempfile
import unittest

import line_memory
import xl_quick
from line_context import LineContext
import line_context  # noqa: E402


def setUpModule():  # 現在全部放；這裡測的是超過上限時的分塊挑法
    global _SAVED_MODE
    _SAVED_MODE = line_context.CORE_MODE
    line_context.CORE_MODE = "sections"


def tearDownModule():
    line_context.CORE_MODE = _SAVED_MODE


def mem(ident, content, created, path="line/preferences", mtype="user"):
    return {"id": ident, "content": content, "created_at": created, "updated_at": created, "path": path,
            "type": mtype}


class FakeWebUI:
    def __init__(self, memories=None):
        self.calls = []
        self.memories = [dict(m) for m in (memories or [])]

    async def call(self, method, path, **kwargs):
        if method == "GET":
            return [dict(m) for m in self.memories]
        self.calls.append((method, path, kwargs.get("json")))
        if method == "DELETE":
            mid = path.rsplit("/", 1)[-1]
            self.memories = [m for m in self.memories if m["id"] != mid]
        elif path.endswith("/update"):
            mid = path.split("/")[-2]
            for m in self.memories:
                if m["id"] == mid:
                    m["content"] = kwargs["json"]["content"]
        elif path.endswith("/add"):
            self.memories.append({"id": "new-1", "content": kwargs["json"]["content"]})
        return {"id": "new-1"} if path.endswith("/add") else {}


class EventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ctx = LineContext(os.path.join(self.tmp.name, "a.sqlite3"))

    def tearDown(self):
        self.ctx.db.close()
        self.tmp.cleanup()

    def test_undo_delete_update_and_add(self):
        web = FakeWebUI([{"id": "m2", "content": "住台南"}, {"id": "m3", "content": "喜歡貓"}])
        self.ctx.log_memory_event("delete", "m1", "對花生過敏", None, "user", "line/preferences", "panel")
        self.ctx.log_memory_event("update", "m2", "住台北", "住台南", "context", "line/agreements", "review")
        self.ctx.log_memory_event("add", "m3", None, "喜歡貓", "user", "line/preferences", "review")
        events = {e["op"]: e for e in self.ctx.memory_events()}
        self.assertEqual(asyncio.run(self.ctx.undo_memory_event(web, events["delete"]["id"])), "還原好了。")
        self.assertEqual(web.calls[0][1], "/api/v1/memories/add")
        self.assertEqual(web.calls[0][2]["content"], "對花生過敏")
        asyncio.run(self.ctx.undo_memory_event(web, events["update"]["id"]))
        self.assertEqual(web.calls[1], ("POST", "/api/v1/memories/m2/update", {"content": "住台北"}))
        asyncio.run(self.ctx.undo_memory_event(web, events["add"]["id"]))
        self.assertEqual(web.calls[2][:2], ("DELETE", "/api/v1/memories/m3"))
        self.assertIn("還原過", asyncio.run(self.ctx.undo_memory_event(web, events["add"]["id"])))

    def test_a_change_from_long_ago_can_still_be_undone(self):
        """自動整理弄丟的記憶，後面已經有上千筆變更，照樣放得回來。"""
        web = FakeWebUI([])
        self.ctx.log_memory_event("delete", "m1", "那趟釣魚", None, "context", "line/shared", "consolidate")
        old = self.ctx.memory_events()[0]["id"]
        for i in range(520):
            self.ctx.log_memory_event("add", f"n{i}", None, f"第 {i} 件", "context", "line/self", "review")
        self.assertEqual(asyncio.run(self.ctx.undo_memory_event(web, old)), "還原好了。")
        self.assertEqual(web.memories[-1]["content"], "那趟釣魚")
        self.assertIn("還原過", asyncio.run(self.ctx.undo_memory_event(web, old)))
        self.assertIn("找不到", asyncio.run(self.ctx.undo_memory_event(web, 999999)))

    def test_undo_old_add_refused_after_later_edit(self):
        # 新增「週二」→ 之後改成「週四」，還原那筆舊的新增不能把現在的「週四」刪掉
        web = FakeWebUI([{"id": "m1", "content": "每週四去游泳"}])
        self.ctx.log_memory_event("add", "m1", None, "每週二去游泳", "user", "line/preferences", "review")
        self.ctx.log_memory_event("update", "m1", "每週二去游泳", "每週四去游泳", "user", "line/preferences", "panel")
        add = next(e for e in self.ctx.memory_events() if e["op"] == "add")
        message = asyncio.run(self.ctx.undo_memory_event(web, add["id"]))
        self.assertIn("之後又改過了", message)
        self.assertEqual(web.calls, [])  # 沒有刪也沒有改
        self.assertEqual(web.memories, [{"id": "m1", "content": "每週四去游泳"}])
        self.assertFalse(next(e for e in self.ctx.memory_events() if e["id"] == add["id"])["undone"])

    def test_undo_old_update_refused_when_remote_changed(self):
        # 事件之後沒有紀錄，但遠端已經不是那筆變更留下的樣子（別的地方改過）：不覆寫
        web = FakeWebUI([{"id": "m2", "content": "住桃園"}])
        self.ctx.log_memory_event("update", "m2", "住台北", "住台南", "context", "line/agreements", "review")
        event = self.ctx.memory_events(1)[0]
        self.assertIn("之後又改過了", asyncio.run(self.ctx.undo_memory_event(web, event["id"])))
        self.assertEqual(web.memories[0]["content"], "住桃園")
        self.assertEqual(web.calls, [])

    def test_undo_latest_update_then_older_one_still_works(self):
        # 正常情況：先還原最新那筆，再還原更早那筆，都對得上就照做
        web = FakeWebUI([{"id": "m1", "content": "每週四去游泳"}])
        self.ctx.log_memory_event("add", "m1", None, "每週二去游泳", "user", "line/preferences", "review")
        self.ctx.log_memory_event("update", "m1", "每週二去游泳", "每週四去游泳", "user", "line/preferences", "panel")
        add, update = sorted((e for e in self.ctx.memory_events() if e["source"] != "undo"), key=lambda e: e["id"])
        self.assertEqual(asyncio.run(self.ctx.undo_memory_event(web, update["id"])), "還原好了。")
        self.assertEqual(web.memories[0]["content"], "每週二去游泳")
        self.assertEqual(asyncio.run(self.ctx.undo_memory_event(web, add["id"])), "還原好了。")
        self.assertEqual(web.memories, [])

    def test_undo_refused_when_memories_cannot_be_read(self):
        class Blind(FakeWebUI):
            async def call(self, method, path, **kwargs):
                return None if method == "GET" else await super().call(method, path, **kwargs)
        web = Blind()
        self.ctx.log_memory_event("add", "m9", None, "喜歡狗", "user", "line/preferences", "review")
        self.assertIn("沒有還原", asyncio.run(self.ctx.undo_memory_event(web, self.ctx.memory_events(1)[0]["id"])))
        self.assertEqual(web.calls, [])

    def test_double_click_undoes_once(self):  # 復原按鈕連點兩下：刪掉的記憶只加回一條
        class Slow(FakeWebUI):
            async def call(self, method, path, **kwargs):
                await asyncio.sleep(0.01)
                return await super().call(method, path, **kwargs)
        web = Slow()
        self.ctx.log_memory_event("delete", "m1", "對花生過敏", None, "user", "line/preferences", "panel")
        event = self.ctx.memory_events(1)[0]["id"]

        async def both():
            return await asyncio.gather(self.ctx.undo_memory_event(web, event), self.ctx.undo_memory_event(web, event))
        first, second = asyncio.run(both())
        self.assertEqual(first, "還原好了。")
        self.assertIn("正在還原", second)
        self.assertEqual([c[0] for c in web.calls], ["POST"])
        self.assertIn("還原過", asyncio.run(self.ctx.undo_memory_event(web, event)))  # 之後再點：已經還原過

    def test_panel_shows_the_refusal(self):
        import line_web_panel
        web = FakeWebUI([{"id": "m1", "content": "每週四去游泳"}])
        self.ctx.log_memory_event("add", "m1", None, "每週二去游泳", "user", "line/preferences", "review")
        self.ctx.log_memory_event("update", "m1", "每週二去游泳", "每週四去游泳", "user", "line/preferences", "panel")
        add = next(e for e in self.ctx.memory_events() if e["op"] == "add")

        async def undo(event_id):
            return await self.ctx.undo_memory_event(web, event_id)
        notice = asyncio.run(line_web_panel.act(None, web, "owner", {"op": "memory_undo", "value": add["id"]},
                                                {"undo_memory": undo}))
        self.assertIn("之後又改過了", notice)
        self.assertEqual(web.memories[0]["content"], "每週四去游泳")

    def test_important_old_preference_survives_budget(self):
        old = mem("old", "重要：對花生嚴重過敏，" + "很" * 30, 1)
        newer = [mem(f"n{i}", f"小偏好第{i}條" + "嗯" * 300, 10 + i) for i in range(10)]
        self.ctx.log_memory_event("add", "old", None, old["content"], "user", "line/preferences", "review",
                                  importance=3)
        block = self.ctx.memory_block([old] + newer)
        self.assertIn("花生", block)
        plain = LineContext(os.path.join(self.tmp.name, "b.sqlite3"))
        self.assertNotIn("花生", plain.memory_block([old] + newer))
        plain.db.close()


class CheapModelTests(unittest.TestCase):
    def test_background_work_uses_her_own_model(self):
        self.assertEqual(xl_quick.housekeeping_model(None, "claude-opus-5-6", cheap=True),
                         xl_quick.ob_brain.model())
        self.assertEqual(xl_quick.housekeeping_model(None, "claude-opus-5-6"), "claude-opus-5-6")


if __name__ == "__main__":
    unittest.main()
