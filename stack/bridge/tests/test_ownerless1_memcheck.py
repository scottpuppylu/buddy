"""

- line_memcheck.scope(db, sender)：一輪對話／一列善後包在裡面，words／number 讀他自己的設定；
  這個行程第一次碰到他時先從設定讀回來。
- 預設桶（沒有 sender 的背景工作讀的）只收主人的值：別人套設定不會蓋掉主人的（以前最後寫的人說了算）。
- 正式呼叫端：app.process（舊路徑每一輪）、/xl/hook、桌寵、xl_after 每一列善後。
"""
from __future__ import annotations

import asyncio
import inspect
import sqlite3
import unittest

import line_inner
import line_memcheck as MC
import xl_after

ALICE, BOB = "U_alice_owner", "U_bob_other"


def _db(owner=None):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    line_inner.init(db)
    if owner:
        db.execute("CREATE TABLE owners (channel TEXT, sender TEXT)")
        db.execute("INSERT INTO owners VALUES ('line', ?)", (owner,))
    return db


def _save(db, sender, **values):
    """直接寫進設定表（像設定頁存過），不經過記憶體裡的桶。"""
    for name, value in values.items():
        line_inner.set_setting(db, sender, f"mc_{name}", value)


class Base(unittest.TestCase):
    def setUp(self):
        MC.reset_user()
        self.addCleanup(MC.reset_user)


class ScopeIsolation(Base):
    def setUp(self):
        super().setUp()
        self.db = _db(owner=ALICE)
        self.addCleanup(self.db.close)
        _save(self.db, ALICE, month_vague="前後", month_last="上回那個月", pending_days="3")
        _save(self.db, BOB, month_vague="附近", month_last="前一個月", pending_days="40")

    def test_each_user_reads_own_words_and_numbers(self):
        with MC.scope(self.db, ALICE):
            self.assertEqual(MC.words("month_vague"), ["前後"])
            self.assertEqual(MC.number("pending_days"), 3)
        with MC.scope(self.db, BOB):
            self.assertEqual(MC.words("month_vague"), ["附近"])
            self.assertEqual(MC.number("pending_days"), 40)
        with MC.scope(self.db, ALICE):  # 換回來不會被 BOB 蓋掉
            self.assertEqual(MC.words("month_last"), ["上回那個月"])
            self.assertEqual(MC.number("pending_days"), 3)

    def test_scope_loads_settings_once_and_panel_change_is_seen(self):
        with MC.scope(self.db, BOB):
            self.assertEqual(MC.number("pending_days"), 40)
        MC.set_option(self.db, BOB, "pending_days", "12")  # 設定頁改了
        with MC.scope(self.db, BOB):
            self.assertEqual(MC.number("pending_days"), 12)
        with MC.scope(self.db, ALICE):
            self.assertEqual(MC.number("pending_days"), 3)

    def test_concurrent_turns_do_not_leak(self):
        seen = {}

        async def turn(sender):
            with MC.scope(self.db, sender):
                for _ in range(3):
                    await asyncio.sleep(0)
                    seen.setdefault(sender, set()).add(MC.number("pending_days"))

        async def both():
            await asyncio.gather(turn(ALICE), turn(BOB))
        asyncio.run(both())
        self.assertEqual(seen, {ALICE: {3}, BOB: {40}})

    def test_empty_sender_is_noop(self):
        with MC.scope(self.db, ""):
            self.assertEqual(MC.number("pending_days"), MC.NUMBERS["pending_days"][1])


class DefaultBucketOwnerOnly(Base):
    def test_other_user_does_not_overwrite_owner_default(self):
        db = _db(owner=ALICE)
        self.addCleanup(db.close)
        _save(db, ALICE, pending_days="3", month_vague="前後")
        _save(db, BOB, pending_days="40", month_vague="附近")
        MC.apply(db, ALICE)
        MC.apply(db, BOB)  # 以前：沒在 for_user 裡就把 BOB 的值寫回預設桶（最後寫的人說了算）
        MC.set_option(db, BOB, "pending_days", "50")
        self.assertEqual(MC.number("pending_days"), 3)  # 背景工作（沒有 sender）讀到的還是主人的
        self.assertEqual(MC.words("month_vague"), ["前後"])
        self.assertEqual(MC.number("pending_days", user=BOB), 50)

    def test_owner_turn_inside_scope_still_refreshes_default(self):
        db = _db(owner=ALICE)
        self.addCleanup(db.close)
        MC.apply(db, ALICE)
        _save(db, ALICE, pending_days="9")
        with MC.for_user(ALICE):
            MC.apply(db, ALICE)  # 一輪對話裡重套（apply_guards）
        self.assertEqual(MC.number("pending_days"), 9)

    def test_without_owner_table_keeps_old_single_owner_behaviour(self):
        db = _db()
        self.addCleanup(db.close)
        _save(db, BOB, pending_days="40")
        MC.apply(db, BOB)
        self.assertEqual(MC.number("pending_days"), 40)


class CallerWiring(Base):
    def test_xl_after_steps_run_in_row_sender_scope(self):
        db = _db(owner=ALICE)
        self.addCleanup(db.close)
        xl_after.init(db)
        _save(db, ALICE, pending_days="3")
        _save(db, BOB, pending_days="40")
        seen = []

        def archive(row):
            seen.append((row["sender"], MC.number("pending_days")))
        rows = [{"rid": f"r{i}", "channel": "discord", "chat": "", "sender": who, "prompt": "p", "answer": "a",
                 "at": 0.0, "attempts": 0, "steps": ""} for i, who in enumerate((ALICE, BOB, ALICE))]

        async def run():
            for row in rows:
                await xl_after.run_row(db, row, {"archive": archive})
        asyncio.run(run())
        self.assertEqual(seen, [(ALICE, 3), (BOB, 40), (ALICE, 3)])

    def test_app_entry_points_wrap_turns_in_scope(self):
        import app  # noqa: PLC0415
        self.assertIn('line_memcheck.scope(db, job["sender"])', inspect.getsource(app.process))
        # /xl/hook（每輪附註的入口）拿掉了，桌面這邊只剩 process 一條

    def test_pet_path_writes_memory_only_inside_the_new_brain_scope(self):
        # 桌寵走大腦（xl_pet.ask → xl-host channel="pet"），bridge 這邊只轉接、
        # 不碰記憶，所以 scope 不在 app.pet_runtime 裡。記憶寫入在大腦：她自己記他的事走 xl_mind._bond_apply，
        # 只比原話、不讀設定值；LINE／Discord 的善後走 xl_after._run（上面那題）。
        import app  # noqa: PLC0415
        bridge_side = inspect.getsource(app.pet_runtime) + inspect.getsource(app.pet_reply)
        self.assertIn("xl_pet.ask(", bridge_side)
        # 碰她時的話由她先寫好，只叫一次小模型，不讀寫記憶
        self.assertEqual(bridge_side.count("line_inner."), bridge_side.count("line_inner.ask_flash("))
        for memory_call in ("line_memory.", "line_memcheck.", "webui.answer("):
            self.assertNotIn(memory_call, bridge_side, memory_call)

    def test_writing_his_things_reads_no_settings(self):
        """她記他的事只比原話：上一個碰到的是別人，也不會用到別人的設定。"""
        import xl_mind  # noqa: PLC0415
        self.assertNotIn("line_memcheck", inspect.getsource(xl_mind._bond_apply) + inspect.getsource(xl_mind._quote_check))


if __name__ == "__main__":
    unittest.main()
