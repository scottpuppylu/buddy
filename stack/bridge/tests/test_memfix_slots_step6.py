"""只用假資料與暫存資料庫（不碰 runtime、不連真的 Open WebUI）。"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_inner  # noqa: E402
import line_memory  # noqa: E402
import line_memview  # noqa: E402
import line_slots  # noqa: E402

NOW = int(time.mktime((2026, 11, 20, 20, 0, 0, 0, 0, -1)))
NOV28 = int(time.mktime((2026, 11, 28, 12, 0, 0, 0, 0, -1)))


def make_ctx(tmp):
    ctx = LC.LineContext(os.path.join(tmp, "archive.sqlite3"))
    ctx.start_sync = lambda webui: None
    return ctx


class FakeWeb:
    def __init__(self, ctx, reply=None):
        self.context = ctx
        self.reply = reply
        self.items = {}
        self.next = 1
        self.bodies = []

    async def call(self, method, path, json=None, **_):
        if path == "/api/chat/completions":
            self.bodies.append(json)
            return {"choices": [{"message": {"content": dump(self.reply)}}]}
        if path == "/api/v1/memories/" and method == "GET":
            return [dict(m) for m in self.items.values()]
        if path == "/api/v1/memories/add":
            ident = f"n{self.next}"
            self.next += 1
            self.items[ident] = {"id": ident, **json, "created_at": NOW, "updated_at": NOW}
            return dict(self.items[ident])
        if path.endswith("/update"):
            ident = path.split("/")[-2]
            self.items[ident] = {**self.items.get(ident, {"id": ident}), **json, "updated_at": NOW}
            return dict(self.items[ident])
        raise AssertionError((method, path))


def dump(obj):
    return json.dumps(obj, ensure_ascii=False)


def msg(ident, role, text, ts):
    return {"id": ident, "role": role, "content": text, "timestamp": ts}


class Base(unittest.TestCase):
    SWITCHES = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = make_ctx(self.tmp.name)
        self.addCleanup(self.ctx.db.close)
        saved = dict(line_slots._on)
        self.addCleanup(lambda: line_slots._on.update(saved))
        for name in line_slots.SWITCHES:
            line_slots._on[name] = bool(self.SWITCHES.get(name))

    def seed(self, web, ident, content, path="line/preferences", kind="user", said_at=NOW - 86400 * 30):
        web.items[ident] = {"id": ident, "content": content, "type": kind, "path": path,
                            "created_at": said_at, "updated_at": said_at}
        self.ctx.log_memory_event("add", ident, None, content, now=said_at,
                                  evidence={"said_at": said_at, "speaker": "user", "evidence": content})

    def run_review(self, web, batch, items):
        web.reply = {"memories": items, "corrections": []}
        existing = list(web.items.values())
        _, proposed = asyncio.run(line_memory.review(web, "deepseek-flash", batch, "", existing, summarise=False))
        remaining, written = asyncio.run(line_memory.save_memories(web, proposed, existing))
        return proposed, remaining, written

    def slot_rows(self, key):
        return self.ctx.db.execute("SELECT value, state, valid_at, invalid_at, superseded_by, locked, memory_id "
                                   "FROM memory_slot WHERE slot_key=? ORDER BY id", (key,)).fetchall()


class SwitchesOffTests(Base):
    """三個開關都關：提示詞、payload、寫入結果跟沒有這功能時一樣，新表都是空的。"""

    def test_defaults_on_but_off_behaves_like_before(self):
        self.assertEqual({k: d for k, (_, d) in line_slots.SWITCHES.items()},
                         {"slots": True, "bilateral": True, "elapsed": True})
        self.assertEqual(line_slots.prompt_rules(), "")
        # 佐證行號預設開，會在抽取提示詞後面加一段（刻意改的行為）；
        # 這裡驗的是「以前的做法」，所以記憶零件的開關也全關，原本的斷言不動。
        import line_memreuse
        saved = dict(line_memreuse._on)
        self.addCleanup(lambda: (line_memreuse._on.clear(), line_memreuse._on.update(saved)))
        for name in line_memreuse.SWITCHES:
            line_memreuse._on[name] = False
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "住在嘉義", path="profile/location")
        self.run_review(web, [msg("u1", "user", "我上週搬到台中了，現在住台中", NOW)], [
            {"type": "user", "content": "11/20 搬到台中", "evidence": "我上週搬到台中了", "slot": "residence",
             "slot_value": "台中", "replace_id": "m1", "speaker": "user"}])
        body = web.bodies[0]["messages"]
        self.assertEqual(body[0]["content"], line_memory.EXTRACT_PROMPT)
        self.assertNotIn("current_slots", json.loads(body[1]["content"]))
        # 舊行為：保留不到一半舊字 → 新記一條，舊的「住在嘉義」還在（兩條同時有效，這就是要修的）
        self.assertEqual(web.items["m1"]["content"], "住在嘉義")
        self.assertEqual(len(web.items), 2)
        for table in ("memory_slot", "memory_status", "memory_bot"):
            self.assertEqual(self.ctx.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)

    def test_bot_item_still_ignored_when_off(self):
        web = FakeWeb(self.ctx)
        _, _, written = self.run_review(web, [msg("a1", "assistant", "要不要試試看晨光咖啡的手沖", NOW - 5),
                                              msg("u1", "user", "嗯嗯好像不錯", NOW)], [
            {"type": "user", "content": "想去晨光咖啡喝手沖", "evidence": "嗯嗯好像不錯"}])
        self.assertEqual(written, 1)  # 舊行為：只要證據是他的原話就寫成他的事實


class SlotTests(Base):
    SWITCHES = {"slots": True}

    def test_prompt_and_payload_carry_slots(self):
        rules = line_slots.prompt_rules()
        self.assertIn("residence（住在哪）", rules)
        self.assertGreaterEqual(len(line_slots.DEFAULT_SLOTS), 15)
        self.assertLessEqual(len(line_slots.DEFAULT_SLOTS), 20)
        for slot in line_slots.DEFAULT_SLOTS:
            self.assertTrue(slot["description"] and slot["update_description"], slot["key"])
        line_slots.set_current(self.ctx.db, "job", "店長", "m9", valid_at=NOW - 100)
        web = FakeWeb(self.ctx, {"memories": [], "corrections": []})
        asyncio.run(line_memory.review(web, "m", [msg("u1", "user", "今天好累", NOW)], "", [], summarise=False))
        self.assertIn("單值狀態槽", web.bodies[0]["messages"][0]["content"])
        self.assertEqual(json.loads(web.bodies[0]["messages"][1]["content"])["current_slots"],
                         [{"slot": "job", "label": "工作", "value": "店長", "locked": False}])

    def test_supersede_in_place_invalid_at_is_said_at(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "住在嘉義", path="profile/location")
        line_slots.set_current(self.ctx.db, "residence", "嘉義", "m1", valid_at=NOW - 86400 * 30)
        self.run_review(web, [msg("u1", "user", "我上週搬到台中了，現在住台中", NOW)], [
            {"type": "user", "content": "11/20 搬到台中", "evidence": "我上週搬到台中了", "slot": "residence",
             "slot_value": "台中", "replace_id": "m1"}])
        self.assertEqual(len(web.items), 1)
        self.assertEqual(web.items["m1"]["content"], "11/20 搬到台中")
        rows = self.slot_rows("residence")
        self.assertEqual([(r[0], r[1]) for r in rows], [("嘉義", "superseded"), ("台中", "current")])
        self.assertEqual(rows[0][3], NOW)  # invalid_at＝新事實的原話時間（valid time），不是寫入時間
        self.assertEqual(rows[1][2], NOW)
        old = self.ctx.db.execute("SELECT content, invalid_at FROM memory_validity WHERE memory_id='m1' "
                                  "ORDER BY version").fetchall()
        self.assertEqual(old[0][0], "住在嘉義")  # 舊版本留著，不刪
        self.assertIsNotNone(old[0][1])

    def test_slot_without_replace_id_finds_current(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "在民雄當店長")
        line_slots.set_current(self.ctx.db, "job", "民雄店長", "m1", valid_at=NOW - 86400)
        self.run_review(web, [msg("u1", "user", "我離職了，下個月開始去銀行上班", NOW)], [
            {"type": "user", "content": "11/20 離職，12 月起在銀行上班", "evidence": "我離職了，下個月開始去銀行上班",
             "slot": "job", "slot_value": "銀行"}])
        self.assertEqual(len(web.items), 1)
        self.assertIn("銀行", web.items["m1"]["content"])
        self.assertEqual(line_slots.current(self.ctx.db, "job")["value"], "銀行")

    def test_first_value_adds_memory_and_slot(self):
        web = FakeWeb(self.ctx)
        self.run_review(web, [msg("u1", "user", "我現在住高雄", NOW)], [
            {"type": "user", "content": "住在高雄", "evidence": "我現在住高雄", "slot": "residence", "slot_value": "高雄"}])
        cur = line_slots.current(self.ctx.db, "residence")
        self.assertEqual((cur["value"], cur["memory_id"]), ("高雄", "n1"))

    def test_same_value_not_rewritten(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "住在高雄")
        line_slots.set_current(self.ctx.db, "residence", "高雄", "m1", valid_at=NOW - 86400)
        _, _, written = self.run_review(web, [msg("u1", "user", "高雄最近好熱，我住這邊快熱死", NOW)], [
            {"type": "user", "content": "住高雄，覺得最近很熱", "evidence": "我住這邊快熱死", "slot": "residence",
             "slot_value": "高雄"}])
        self.assertEqual(written, 0)
        self.assertEqual(len(self.slot_rows("residence")), 1)

    def test_late_old_message_goes_to_history_only(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "11/20 搬到台中")
        line_slots.set_current(self.ctx.db, "residence", "台中", "m1", valid_at=NOW)
        _, _, written = self.run_review(web, [msg("u1", "user", "我住在嘉義啦", NOW - 86400 * 10)], [
            {"type": "user", "content": "住在嘉義", "evidence": "我住在嘉義啦", "slot": "residence", "slot_value": "嘉義"}])
        self.assertEqual(written, 0)
        self.assertEqual(web.items["m1"]["content"], "11/20 搬到台中")
        self.assertEqual(line_slots.current(self.ctx.db, "residence")["value"], "台中")
        hist = [r for r in self.slot_rows("residence") if r[1] == "history"]
        self.assertEqual([(r[0], r[2], r[3]) for r in hist], [("嘉義", NOW - 86400 * 10, NOW)])

    def test_locked_slot_goes_to_pending_then_keep(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "單身")
        line_slots.set_current(self.ctx.db, "relationship", "單身", "m1", valid_at=NOW - 86400, locked=1)
        _, _, written = self.run_review(web, [msg("u1", "user", "我跟小美在一起了", NOW)], [
            {"type": "user", "content": "11/20 開始跟小美交往", "evidence": "我跟小美在一起了", "slot": "relationship",
             "slot_value": "跟小美交往"}])
        self.assertEqual(written, 0)
        self.assertEqual(web.items["m1"]["content"], "單身")
        held = line_facts.held(self.ctx.db)
        self.assertEqual(held[0]["reason"], "slot_locked")
        self.assertEqual(held[0]["source"]["slot"], "relationship")
        # 他在設定頁按「記下」：原地換掉現值那條，槽換成新值、保持鎖住
        reply = asyncio.run(line_memview.keep_held(web, held[0]["id"]))
        self.assertEqual(reply, "記下了。")
        self.assertEqual(len(web.items), 1)
        self.assertEqual(web.items["m1"]["content"], "11/20 開始跟小美交往")
        cur = line_slots.current(self.ctx.db, "relationship")
        self.assertEqual((cur["value"], cur["locked"]), ("跟小美交往", 1))

    def test_panel_edit_locks_slot(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "住在嘉義")
        line_slots.set_current(self.ctx.db, "residence", "嘉義", "m1", valid_at=NOW - 86400)
        reply = asyncio.run(line_memview.edit(web, "m1", "住在嘉義民雄"))
        self.assertIn("鎖住", reply)
        cur = line_slots.current(self.ctx.db, "residence")
        self.assertEqual((cur["value"], cur["locked"]), ("住在嘉義民雄", 1))

    def test_non_slot_relation_follows_what_she_marked(self):
        """她標 STALE／REPLACE 就換（舊版留著）；標 KEEP 或沒標就兩條都留，不看句子裡有沒有「已經、不再」。"""
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "每週三晚上去打羽球")
        self.seed(web, "m2", "每天早上喝一杯美式咖啡")
        self.run_review(web, [msg("u1", "user", "羽球我肩膀受不了，先這樣了", NOW),
                              msg("u2", "user", "最近早上喝美式有時候喝拿鐵", NOW + 5)], [
            {"type": "user", "content": "11/20 因肩膀不再打羽球", "evidence": "羽球我肩膀受不了", "replace_id": "m1",
             "relation": "STALE"},
            {"type": "user", "content": "早上有時候改喝拿鐵", "evidence": "最近早上喝美式有時候喝拿鐵",
             "replace_id": "m2", "relation": "KEEP"}])
        self.assertEqual(web.items["m1"]["content"], "11/20 因肩膀不再打羽球")
        self.assertEqual(web.items["m2"]["content"], "每天早上喝一杯美式咖啡")
        self.assertEqual(len(web.items), 3)
        kept = self.ctx.db.execute("SELECT content FROM memory_validity WHERE memory_id='m1' ORDER BY version").fetchone()
        self.assertEqual(kept[0], "每週三晚上去打羽球")  # 換掉的舊版查得到


class TempGuardTests(Base):
    """出差、暫住不能被當成搬家：她標 fact_kind=temporary 就不換槽，另記一條；舊的現值留著（程式不看字詞）。"""
    SWITCHES = {"slots": True}

    def home(self, web):
        self.seed(web, "m1", "住在台北大安", path="profile/location")
        line_slots.set_current(self.ctx.db, "residence", "台北大安", "m1", valid_at=NOW - 86400 * 30)

    def test_prompt_rule_exists_and_retired_settings_are_ignored(self):
        self.assertIn("temporary", line_slots.prompt_rules())
        self.assertIn("不填 slot", line_slots.prompt_rules())
        for op in ("w_temporary", "sw_temp_guard", "n_echo_pct"):  # 退役的設定：存過的讀到不出錯，也改不動
            self.assertIn("不認得", line_slots.panel_act(self.ctx.db, "U1", self.ctx, op, "出差"))

    def test_business_trip_marked_temporary_keeps_home(self):
        web = FakeWeb(self.ctx)
        self.home(web)
        _, _, written = self.run_review(web, [msg("u1", "user", "這週在台中出差，住台中的飯店", NOW)], [
            {"type": "user", "content": "11/20 這週住台中", "evidence": "這週在台中出差，住台中的飯店",
             "slot": "residence", "slot_value": "台中", "replace_id": "m1", "fact_kind": "temporary"}])
        self.assertEqual(written, 1)
        self.assertEqual(web.items["m1"]["content"], "住在台北大安")  # 現值不被覆蓋
        contents = [m["content"] for m in web.items.values()]
        self.assertEqual(len(contents), 2)
        self.assertTrue(any("台中" in c for c in contents if c != "住在台北大安"))  # 出差那條另外記
        rows = self.slot_rows("residence")
        self.assertEqual([(r[0], r[1]) for r in rows], [("台北大安", "current")])

    def test_real_move_next_month_still_changes_slot(self):
        web = FakeWeb(self.ctx)
        self.home(web)
        self.run_review(web, [msg("u1", "user", "我下個月要搬到台中了", NOW)], [
            {"type": "user", "content": "12 月搬到台中", "evidence": "我下個月要搬到台中了",
             "slot": "residence", "slot_value": "台中", "replace_id": "m1"}])
        self.assertEqual(len(web.items), 1)
        self.assertEqual(web.items["m1"]["content"], "12 月搬到台中")
        self.assertEqual([(r[0], r[1]) for r in self.slot_rows("residence")],
                         [("台北大安", "superseded"), ("台中", "current")])

    def test_temporary_word_with_move_word_still_changes_slot(self):
        web = FakeWeb(self.ctx)
        self.home(web)
        self.run_review(web, [msg("u1", "user", "我這週搬家了，現在住台中", NOW)], [
            {"type": "user", "content": "11/20 搬到台中", "evidence": "我這週搬家了，現在住台中",
             "slot": "residence", "slot_value": "台中", "replace_id": "m1"}])
        self.assertEqual(line_slots.current(self.ctx.db, "residence")["value"], "台中")

    def test_this_week_start_counts_as_real_change(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "騎機車通勤")
        line_slots.set_current(self.ctx.db, "commute", "機車", "m1", valid_at=NOW - 86400 * 100)
        self.run_review(web, [msg("u1", "user", "這週開始改搭捷運上班", NOW)], [
            {"type": "user", "content": "11/20 改搭捷運上班", "evidence": "這週開始改搭捷運上班",
             "slot": "commute", "slot_value": "捷運"}])
        self.assertEqual(line_slots.current(self.ctx.db, "commute")["value"], "捷運")
        self.assertEqual(len(web.items), 1)

    def test_locked_slot_trip_still_goes_to_pending(self):
        web = FakeWeb(self.ctx)
        self.seed(web, "m1", "住在台北大安", path="profile/location")
        line_slots.set_current(self.ctx.db, "residence", "台北大安", "m1", valid_at=NOW - 86400 * 30, locked=1)
        _, _, written = self.run_review(web, [msg("u1", "user", "這週在台中出差，住台中的飯店", NOW)], [
            {"type": "user", "content": "11/20 這週住台中", "evidence": "這週在台中出差，住台中的飯店",
             "slot": "residence", "slot_value": "台中", "replace_id": "m1"}])
        self.assertEqual(written, 0)
        self.assertEqual(line_facts.held(self.ctx.db)[0]["reason"], "slot_locked")

    def test_her_mistake_can_be_undone(self):
        """她把出差誤標成搬家（沒標 temporary）：槽會換，但舊的「台北大安」留著、查得到，她或他都改得回來。"""
        web = FakeWeb(self.ctx)
        self.home(web)
        self.run_review(web, [msg("u1", "user", "這週在台中出差，住台中的飯店", NOW)], [
            {"type": "user", "content": "11/20 這週住台中", "evidence": "這週在台中出差，住台中的飯店",
             "slot": "residence", "slot_value": "台中", "replace_id": "m1"}])
        self.assertEqual([(r[0], r[1]) for r in self.slot_rows("residence")],
                         [("台北大安", "superseded"), ("台中", "current")])
        self.assertIn("住在台北大安", [r[0] for r in self.ctx.db.execute("SELECT content FROM memory_validity")])


class BilateralTests(Base):
    SWITCHES = {"bilateral": True}

    def test_bot_said_stored_apart(self):
        web = FakeWeb(self.ctx)
        _, _, written = self.run_review(web, [msg("a1", "assistant", "我覺得你可以試試早上先跑步再上班", NOW - 5),
                                              msg("u1", "user", "今天又睡過頭了", NOW)], [
            {"type": "user", "content": "早上先跑步再上班", "evidence": "今天又睡過頭了", "speaker": "bot",
             "bot_evidence": "試試早上先跑步再上班"}])
        self.assertEqual(written, 0)
        self.assertEqual(web.items, {})
        bots = line_slots.bot_items(self.ctx.db)
        self.assertEqual((bots[0]["content"], bots[0]["reason"]), ("早上先跑步再上班", "bot_said"))

    def test_joint_needs_explicit_accept(self):
        web = FakeWeb(self.ctx)
        self.run_review(web, [msg("a1", "assistant", "要不要週六一起規劃去陽明山看芒草", NOW - 5),
                              msg("u1", "user", "好啊就這樣，週六去", NOW)], [
            {"type": "shared", "content": "約好週六去陽明山看芒草", "evidence": "好啊就這樣", "speaker": "joint",
             "bot_evidence": "週六一起規劃去陽明山看芒草"}])
        self.assertEqual(len(web.items), 1)
        src = self.ctx.db.execute("SELECT speaker, bot_evidence, basis FROM memory_source WHERE memory_id='n1'").fetchone()
        self.assertEqual(src, ("joint", "週六一起規劃去陽明山看芒草", "stated"))

    def test_no_acceptance_is_marked_as_hers(self):
        """他只說「再說吧」：她標成自己提的（speaker=bot），記在她那邊，不當成約好了。"""
        web = FakeWeb(self.ctx)
        _, _, written = self.run_review(web, [msg("a1", "assistant", "要不要週六一起規劃去陽明山看芒草", NOW - 5),
                                              msg("u1", "user", "嗯嗯，再說吧", NOW)], [
            {"type": "shared", "content": "我提議週六去陽明山看芒草，他說再說", "evidence": "嗯嗯，再說吧", "speaker": "bot",
             "bot_evidence": "週六一起規劃去陽明山看芒草"}])
        self.assertEqual((written, web.items), (0, {}))
        bot = line_slots.bot_items(self.ctx.db)[0]
        self.assertEqual((bot["reason"], bot["content"]), ("bot_said", "我提議週六去陽明山看芒草，他說再說"))

    def test_acceptance_in_any_wording(self):
        """他怎麼答應都算數，不靠「好啊、就這樣」詞表。"""
        for yes in ("可以啊那天我剛好沒事", "衝", "那就麻煩妳訂位囉"):
            with self.subTest(yes):
                web = FakeWeb(self.ctx)
                self.run_review(web, [msg("a1", "assistant", "要不要週六一起規劃去陽明山看芒草", NOW - 5),
                                      msg("u1", "user", yes, NOW)], [
                    {"type": "shared", "content": f"約好週六去陽明山看芒草（他說{yes}）", "evidence": yes, "speaker": "joint",
                     "bot_evidence": "週六一起規劃去陽明山看芒草"}])
                self.assertEqual(len(web.items), 1)

    def test_joint_without_her_real_words_is_not_written_and_she_is_told(self):
        """程式只查事實：兩邊的原話都要在。她那句對不上，內容的字又只有她說過，就不寫成他答應的，下次告訴她。"""
        import xl_unsaved
        web = FakeWeb(self.ctx)
        self.run_review(web, [msg("a1", "assistant", "要不要週六一起規劃去陽明山看芒草", NOW - 5),
                              msg("u1", "user", "嗯嗯，再說吧", NOW)], [
            {"type": "context", "content": "週六去陽明山看芒草", "evidence": "嗯嗯，再說吧", "speaker": "joint",
             "bot_evidence": "我們說好週六去看芒草了"}])
        self.assertEqual(web.items, {})
        self.assertEqual([r["why"] for r in xl_unsaved.waiting(self.ctx.db, "review")], ["not_her_words"])

    def test_bot_echo_is_never_written_as_his(self):
        """夥伴只是重複他的話而標成 bot：記在夥伴那邊，不會變成第二條「他的事」。"""
        web = FakeWeb(self.ctx)
        _, _, written = self.run_review(web, [msg("u1", "user", "我明天要去台南出差", NOW - 5),
                                              msg("a1", "assistant", "明天要去台南出差喔，路上小心", NOW)], [
            {"type": "user", "content": "11/21 去台南出差", "evidence": "我明天要去台南出差", "speaker": "bot",
             "bot_evidence": "明天要去台南出差"}])
        self.assertEqual((written, web.items), (0, {}))

    def test_user_label_but_content_only_from_bot(self):
        import xl_unsaved
        web = FakeWeb(self.ctx)
        _, _, written = self.run_review(web, [msg("a1", "assistant", "我推薦大稻埕的晨光咖啡，他們的手沖很棒", NOW - 5),
                                              msg("u1", "user", "嗯嗯好像不錯", NOW)], [
            {"type": "user", "content": "想去大稻埕晨光咖啡喝手沖", "evidence": "嗯嗯好像不錯", "speaker": "user"}])
        self.assertEqual((written, web.items), (0, {}))
        self.assertEqual([r["why"] for r in xl_unsaved.waiting(self.ctx.db, "review")], ["only_mine"])

    def test_inferred_goes_to_pending_and_flags_recorded(self):
        web = FakeWeb(self.ctx)
        self.run_review(web, [msg("a1", "assistant", "你是說你養的是柯基嗎", NOW - 10),
                              msg("u1", "user", "這週每天值班到十點", NOW - 5),
                              msg("u2", "user", "不是啦，我家是柴犬叫麻糬", NOW)], [
            {"type": "user", "content": "最近工作壓力很大", "evidence": "這週每天值班到十點", "basis": "inferred"},
            {"type": "user", "content": "養一隻柴犬叫麻糬", "evidence": "我家是柴犬叫麻糬", "basis": "stated",
             "corrected_by_bot": True}])
        held = line_facts.held(self.ctx.db)
        self.assertEqual([(h["content"], h["reason"]) for h in held], [("最近工作壓力很大", "inferred")])
        mid = next(k for k, v in web.items.items() if "麻糬" in v["content"])
        self.assertEqual(self.ctx.db.execute("SELECT corrected_by_bot, basis FROM memory_source WHERE memory_id=?",
                                             (mid,)).fetchone(), (1, "stated"))


class ElapsedTests(Base):
    SWITCHES = {"elapsed": True}

    def memories(self, web):
        return list(web.items.values())

    def setUp(self):
        super().setUp()
        self.web = FakeWeb(self.ctx)
        self.seed(self.web, "m1", "11/25 要去高雄看演唱會", path="line/agreements")
        self.seed(self.web, "m2", "11/24 跟大學同學聚餐", path="line/shared/episodes")
        self.seed(self.web, "m3", "11/23 看牙醫，已經看完了", path="line/agreements")
        for mid, date in (("m1", "2026-11-25"), ("m2", "2026-11-24"), ("m3", "2026-11-23")):
            line_facts.set_meta(self.ctx.db, mid, fact_kind="scheduled", event_date=date)
        # 看完以後他又講過這件事——事實，不用從「已經看完了」這幾個字猜
        self.ctx.log_memory_event("update", "m3", "11/23 看牙醫", "11/23 看牙醫，已經看完了",
                                  evidence={"said_at": int(time.mktime((2026, 11, 24, 9, 0, 0, 0, 0, -1))), "speaker": "user",
                                            "evidence": "牙醫看完了"}, now=NOV28)

    def test_nightly_mark_is_deterministic_and_keeps_text(self):
        self.assertEqual(line_slots.mark_elapsed(self.ctx.db, self.memories(self.web), now=NOV28), 1)
        self.assertEqual(line_slots.mark_elapsed(self.ctx.db, self.memories(self.web), now=NOV28), 0)
        self.assertEqual({k: v["status"] for k, v in line_slots.statuses(self.ctx.db).items()}, {"m1": "elapsed"})
        self.assertEqual(self.web.items["m1"]["content"], "11/25 要去高雄看演唱會")
        self.assertEqual(line_facts.meta(self.ctx.db)["m1"], {"fact_kind": "scheduled", "event_date": "2026-11-25"})

    def test_a_yearly_day_never_expires(self):
        self.seed(self.web, "m9", "他生日是 11/20", path="line/preferences")
        line_facts.set_meta(self.ctx.db, "m9", fact_kind="yearly", event_date="2026-11-20")
        line_slots.mark_elapsed(self.ctx.db, self.memories(self.web), now=NOV28)
        self.assertNotIn("m9", line_slots.statuses(self.ctx.db))

    def test_injection_renders_note(self):
        line_slots.mark_elapsed(self.ctx.db, self.memories(self.web), now=NOV28)
        life = self.ctx.life_block(self.memories(self.web), now=NOV28)
        self.assertIn(LC.ELAPSED_HEADER.strip(), life)
        self.assertIn("- 11/25 要去高雄看演唱會（原訂 11/25，已過 3 天，那天之後沒再聽你說起）", life)
        line_slots._on["elapsed"] = False
        self.assertNotIn("那天之後沒再聽你說起", self.ctx.life_block(self.memories(self.web), now=NOV28))

    def test_outcome_adds_new_version(self):
        line_slots.mark_elapsed(self.ctx.db, self.memories(self.web), now=NOV28)
        self.run_review(self.web, [msg("u1", "user", "上週去看演唱會超好玩", NOV28)], [
            {"type": "user", "content": "11/25 去高雄看了演唱會，很好玩", "evidence": "上週去看演唱會超好玩",
             "replace_id": "m1", "event_status": "done"}])
        self.assertEqual(self.web.items["m1"]["content"], "11/25 去高雄看了演唱會，很好玩")
        self.assertEqual(line_slots.statuses(self.ctx.db)["m1"]["status"], "done")
        versions = self.ctx.db.execute("SELECT content FROM memory_validity WHERE memory_id='m1' ORDER BY version").fetchall()
        self.assertEqual(versions[0][0], "11/25 要去高雄看演唱會")
        self.assertNotIn("那天之後沒再聽你說起", self.ctx.life_block(self.memories(self.web), now=NOV28))

    def test_cancel_without_replace_id_finds_single_elapsed(self):
        line_slots.mark_elapsed(self.ctx.db, self.memories(self.web), now=NOV28)
        self.run_review(self.web, [msg("u1", "user", "高雄演唱會那天颱風取消了", NOV28)], [
            {"type": "user", "content": "11/25 高雄演唱會因颱風取消", "evidence": "高雄演唱會那天颱風取消了",
             "event_status": "cancelled"}])
        self.assertEqual(self.web.items["m1"]["content"], "11/25 高雄演唱會因颱風取消")
        self.assertEqual(line_slots.statuses(self.ctx.db)["m1"]["status"], "cancelled")


class StorageAndPanelTests(Base):
    def test_old_memory_source_migrates_with_defaults(self):
        path = os.path.join(self.tmp.name, "old.sqlite3")
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("CREATE TABLE memory_source (id INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL, "
                         "version INTEGER, evidence TEXT, said_at INTEGER, channel TEXT, chat_id TEXT, msg_id TEXT, "
                         "speaker TEXT NOT NULL, ts INTEGER NOT NULL);"
                         "INSERT INTO memory_source (memory_id, speaker, ts) VALUES ('m1', 'user', 1);")
        line_facts.ensure(db)
        self.assertEqual(db.execute("SELECT basis, corrected_by_bot, bot_evidence FROM memory_source").fetchone(),
                         ("stated", 0, None))
        line_facts.ensure(db)  # 再跑一次不會壞
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"memory_slot", "memory_status", "memory_bot"} <= tables)

    def test_panel_settings_roundtrip(self):
        db, sender = self.ctx.db, "U1"
        saved_slots, saved_on = list(line_slots._slots), dict(line_slots._on)
        self.addCleanup(lambda: setattr(line_slots, "_slots", saved_slots))
        self.addCleanup(lambda: line_slots._on.update(saved_on))
        state = line_slots.panel_state(db, sender, self.ctx)
        self.assertEqual(len(state["slots"]), len(line_slots.DEFAULT_SLOTS))
        self.assertEqual([s[0] for s in state["switches"]], ["slots", "bilateral", "elapsed"])
        self.assertIn("打開", line_slots.panel_act(db, sender, self.ctx, "sw_slots", True))
        self.assertIn("存好了", line_slots.panel_act(db, sender, self.ctx, "def_residence", "住哪｜現在住的城市｜搬家時換"))
        self.assertIn("加了", line_slots.panel_act(db, sender, self.ctx, "add", "pet_now｜養的寵物｜現在養的寵物｜新養或送走時換"))
        self.assertIn("先不用", line_slots.panel_act(db, sender, self.ctx, "enable_phone", False))
        self.assertIn("1～10", line_slots.panel_act(db, sender, self.ctx, "n_elapsed_items", "99"))
        line_slots._on["slots"] = False
        line_slots._slots = []
        line_slots.apply(db, sender)  # 重開機後從 inner_settings 讀回來
        self.assertTrue(line_slots.slots_on())
        defs = line_slots.slot_map()
        self.assertEqual(defs["residence"]["label"], "住哪")
        self.assertIn("pet_now", defs)
        self.assertNotIn("phone", defs)
        line_slots.set_current(self.ctx.db, "residence", "台中", "m1", valid_at=NOW)
        self.assertIn("鎖住", line_slots.panel_act(db, sender, self.ctx, "lock_residence", ""))
        self.assertEqual(line_slots.current(self.ctx.db, "residence")["locked"], 1)
        self.assertIn("改回預設", line_slots.panel_act(db, sender, self.ctx, "reset", ""))


if __name__ == "__main__":
    unittest.main()
