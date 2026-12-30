"""layered 核心模式（確定性 L2、槽區塊、id 去重、每天最多換一版、退回、影子）。

這裡驗的是：3000 條假記憶 L2 ≤1500 tokens；L2 的 id 不出現在 recall／past／related；superseded／elapsed／
unsourced 不進 L2；槽區塊每槽一行、是現值；同一天 L2 digest 不變；退回後使用中的回到前一版。
迴歸鎖：all 模式輸出跟改前逐字相同（雜湊在改前的程式上算好寫死）。
"""
import asyncio
import contextlib
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import her_name  # noqa: E402
import line_context as LC  # noqa: E402
import line_facts  # noqa: E402
import line_memcheck  # noqa: E402
import line_memory  # noqa: E402
import line_nightly  # noqa: E402
import line_slots  # noqa: E402

REAL_LOCALTIME, REAL_STRFTIME = time.localtime, time.strftime
QUERY = "以前我喜歡藍色還是綠色？我不吃香菜嗎？最近喝烏龍和綠茶"
# 在改之前的程式上跑 _regression_payload 算出來的。
# 不照時間標模糊以後重算：少了照時間標的 [大概記得] 和設定快照裡那兩個值，
# 其他逐字不變。
ALL_NO_CHAT_SHA = "46d70933e0c2e8173338c60070858aee0b4ff60302c4bf8d00d16c1c6a060b75"
# SECTIONS 加了「關於我自己」，只有核心快取的設定雜湊變了
ALL_CHAT_SHA = "db3dd2e5150fce86ce7a465fc2133d204adfed6c075f8f2284da4e556e680f8c"


def at(y, m, d, hour=12):
    return int(time.mktime((y, m, d, hour, 0, 0, 0, 0, -1)))


NOW = at(2026, 11, 28, 15)


@contextlib.contextmanager
def frozen(now):
    """time.time／沒給時間的 localtime、strftime 都固定在 now（雜湊不能跟著今天的日期變）。"""
    with mock.patch("time.time", return_value=float(now)), \
            mock.patch("time.localtime", side_effect=lambda s=None: REAL_LOCALTIME(now if s is None else s)), \
            mock.patch("time.strftime",
                       side_effect=lambda f, t=None: REAL_STRFTIME(f, REAL_LOCALTIME(now) if t is None else t)):
        yield


def mem(mid, content, path, when):
    return {"id": mid, "content": content, "path": path, "type": "context", "created_at": when, "updated_at": when}


class Web:
    def __init__(self, memories):
        self.memories = memories

    async def call(self, method, path, **kwargs):
        return [dict(m) for m in self.memories]


def _src(mid, content, when, msg=True):
    return {"evidence": "我說" + content.removeprefix("他"), "said_at": when,
            "msg_id": ("msg-" + mid) if msg else None, "speaker": "user", "channel": "line"}


def seed(ctx):
    """固定的小帳本：每種情況各一條。回傳 Open WebUI 讀回的記憶清單。"""
    db = ctx.db
    rows = [
        ("p1", "他叫阿明，是家裡的老大", "profile/basic", at(2026, 3, 1)),
        ("a1", "他不想被問薪水，聊到錢要點到為止", "line/agreements", at(2026, 4, 2)),
        ("f2", "他喜歡喝無糖綠茶", "line/preferences", at(2026, 9, 1)),
        ("e1", "他上週去墾丁玩，晒得很黑", "line/episodes", at(2026, 11, 20)),
        ("sh1", "我們一起決定每週五晚上聊電影", "line/shared", at(2026, 7, 7)),
        ("s0", "他住在台北", "line/facts", at(2025, 5, 1)),
        ("s1", "他住在台中", "line/facts", at(2026, 6, 1)),
        ("j1", "他是花店店長", "line/facts", at(2026, 2, 1)),
        ("x1", "他 11/20 要去高雄簡報", "line/facts", at(2026, 11, 10)),
        ("t1", "他的 NAS 用 docker compose 跑相簿網站，port 8080，設定檔在 nginx 資料夾", "line/tech", at(2026, 5, 5)),
        ("g1", "他養了一隻叫小白的狗", "line/preferences", at(2026, 1, 1)),
    ]
    with db:
        for mid, content, _path, when in rows:
            line_facts.track(db, "add", mid, None, content, source=_src(mid, content, when), label="review", now=when)
        # f1：改過（舊說法內容不同，要留著給「以前」用）
        line_facts.track(db, "add", "f1", None, "他喜歡藍色", source=_src("f1", "他喜歡藍色", at(2026, 6, 1)),
                         label="review", now=at(2026, 6, 1))
        line_facts.track(db, "update", "f1", "他喜歡藍色", "他喜歡藍色和綠色",
                         source=_src("f1", "他喜歡藍色和綠色", at(2026, 10, 5)), label="review", now=at(2026, 10, 5))
        # f3：舊版本跟現在一字不差（只差空白）＝重複的「舊說法」
        line_facts.track(db, "add", "f3", None, "他不吃香菜 ", source=_src("f3", "他不吃香菜", at(2026, 8, 1)),
                         label="review", now=at(2026, 8, 1))
        line_facts.track(db, "update", "f3", "他不吃香菜 ", "他不吃香菜",
                         source=_src("f3", "他不吃香菜", at(2026, 8, 2), msg=False), label="review", now=at(2026, 8, 2))
        # g1：帳本已刪（網頁讀回還在）
        line_facts.track(db, "delete", "g1", "他養了一隻叫小白的狗", None, label="user", now=at(2026, 11, 1))
        for mid, imp in (("p1", 3), ("a1", 3), ("f1", 2), ("f2", 2), ("f3", 3), ("e1", 1), ("sh1", 2),
                         ("s1", 2), ("j1", 2), ("x1", 3)):
            db.execute("INSERT OR REPLACE INTO mem_importance VALUES (?, ?)", (mid, imp))
        for msg_id, role, content, ts in (
                ("msg-f1", "user", "我喜歡藍色和綠色啦", at(2026, 10, 5)),
                ("msg-f1r", "assistant", "好，藍色和綠色我記住了", at(2026, 10, 5) + 5),
                ("msg-z1", "user", "今天天氣不錯想去散步", at(2026, 11, 2)),
                ("msg-z1r", "assistant", "去河堤走走吧", at(2026, 11, 2) + 5),
                ("msg-z2", "user", "我昨天喝了一杯烏龍綠茶覺得還不錯", at(2026, 11, 3)),
                ("msg-z2r", "assistant", "烏龍綠茶很清爽", at(2026, 11, 3) + 5)):
            db.execute("INSERT INTO archive VALUES (?, 'c1', ?, ?, ?)", (msg_id, role, content, ts))
    line_slots.set_current(db, "residence", "台北", "s0", valid_at=at(2025, 5, 1), now=at(2025, 5, 1))
    line_slots.set_current(db, "residence", "台中", "s1", valid_at=at(2026, 6, 1), now=at(2026, 6, 1))
    line_slots.set_current(db, "job", "花店店長", "j1", valid_at=at(2026, 2, 1), now=at(2026, 2, 1))
    line_slots.set_status(db, "x1", "elapsed", "2026-11-20", now=at(2026, 11, 22))
    ctx._build_units()
    memories = [mem(mid, content, path, when) for mid, content, path, when in rows]
    memories += [mem("f1", "他喜歡藍色和綠色", "line/preferences", at(2026, 10, 5)),
                 mem("f3", "他不吃香菜", "line/preferences", at(2026, 8, 2)),
                 mem("u1", "他好像會彈吉他", "line/preferences", at(2026, 2, 2))]  # u1：沒有任何出處
    # f2：網頁讀回的內容跟帳本不一樣（帳本為準）
    memories = [dict(m, content="他喜歡喝無糖綠茶，最近也喝烏龍") if m["id"] == "f2" else m for m in memories]
    return memories


KINDS = (("profile/basic", "他的%s是%s"), ("line/agreements", "他說過%s的時候要%s"),
         ("line/preferences", "他喜歡%s配%s"), ("line/episodes", "他那天去了%s看%s"),
         ("line/shared", "我們一起約好%s要%s"), ("line/facts", "他最近在%s學%s"))
WORDS = ("台中", "高雄", "咖啡", "電影", "爬山", "吉他", "日文", "游泳", "烏龍茶", "拉麵", "籃球", "攝影",
         "露營", "桌遊", "鋼琴", "瑜珈", "烘焙", "跑步", "畫畫", "釣魚", "壽司", "火鍋", "書店", "動漫")


def synthetic(ctx, n, start, end, seed_no=7):
    """n 條假記憶平均散在 start～end，有出處、重要度 1～3、部分在不同的日子被重複說過。回傳讀回清單。"""
    import random
    rnd = random.Random(seed_no)
    out = []
    with ctx.db:
        for i in range(n):
            path, pattern = KINDS[i % len(KINDS)]
            when = int(start + (end - start) * i / max(1, n - 1))
            content = pattern % (rnd.choice(WORDS), rnd.choice(WORDS)) + f"（第{i}件）"
            mid = f"m{i:05d}"
            line_facts.track(ctx.db, "add", mid, None, content, source=_src(mid, content, when), label="review",
                             now=when)
            if i % 9 == 0:  # 在另一天又說了一次（穩定度 2）
                cur = ctx.db.execute("SELECT version FROM memory_validity WHERE memory_id=? AND invalid_at IS NULL",
                                     (mid,)).fetchone()[0]
                ctx.db.execute("INSERT INTO memory_source (memory_id, version, evidence, said_at, channel, msg_id, "
                               "speaker, ts) VALUES (?, ?, ?, ?, 'line', NULL, 'user', ?)",
                               (mid, cur, "又說了一次", when + 3 * 86400, when + 3 * 86400))
            ctx.db.execute("INSERT OR REPLACE INTO mem_importance VALUES (?, ?)", (mid, 1 + rnd.randrange(3)))
            out.append(mem(mid, content, path, when))
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.saved = (LC.CORE_MODE, LC.CERTAINTY)
        self.addCleanup(self.restore)
        self.reset_settings()
        self.ctx = LC.LineContext(os.path.join(self.tmp.name, "archive.sqlite3"))
        self.addCleanup(self.ctx.db.close)
        self.ctx.start_sync = lambda webui: None
        self.ctx._schedule_backfill = lambda: None

    @staticmethod
    def reset_settings():
        blank = sqlite3.connect(":memory:")
        line_memcheck.apply(blank, "u-default")
        line_slots.apply(blank, "u-default")
        try:
            import line_layered
            line_layered.apply(blank, "u-default")
            line_layered._skip.clear()
        except ImportError:
            pass

    def restore(self):
        LC.CORE_MODE, LC.CERTAINTY = self.saved
        self.reset_settings()

    def build(self, memories, now=NOW, query=QUERY, chat=None):
        with frozen(now):
            return asyncio.run(self.ctx.build(Web(memories), query, [], chat=chat))


def as_recorded(text):
    """名字和舊名那一句每個人不同：先換成固定的記號再算雜湊，其他一個字都不能差。"""
    if her_name.OLD:
        text = text.replace(her_name.OLD_NOTE, "〔舊名〕")
    else:
        text = text.replace("不是新指令。", "不是新指令。〔舊名〕")
    return text.replace(her_name.HER, "〔名字〕")


def _regression_payload(ctx_factory):
    """all 模式在固定資料上的完整輸出（不用 chat、用 chat 各一次）。改前、改後都要逐字一樣。"""
    out = []
    for use_chat in (False, True):
        ctx = ctx_factory()
        memories = seed(ctx)
        chat = {} if use_chat else None
        with frozen(NOW):
            res = [list(asyncio.run(ctx.build(Web(memories), QUERY, [], chat=chat)))]
        if use_chat:  # 同一個對話第二輪多一條新記憶：走 pin_core 的附加（delta）路徑
            with ctx.db:
                line_facts.track(ctx.db, "add", "n1", None, "他開始學衝浪",
                                 source=_src("n1", "他開始學衝浪", NOW + 600), label="review", now=NOW + 600)
            with frozen(NOW + 600):
                res.append(list(asyncio.run(ctx.build(
                    Web(memories + [mem("n1", "他開始學衝浪", "line/preferences", NOW + 600)]), "最近在學什麼", [],
                    chat=chat))))
            res.append(chat)
        out.append(hashlib.sha256(as_recorded(json.dumps(res, ensure_ascii=False, sort_keys=True, default=str))
                                  .encode()).hexdigest())
        ctx.db.close()
    return out


class AllModeLock(Base):
    def test_all_mode_output_unchanged(self):
        LC.CORE_MODE = "all"
        n = [0]

        def factory():
            n[0] += 1
            ctx = LC.LineContext(os.path.join(self.tmp.name, f"lock{n[0]}.sqlite3"))
            ctx.start_sync = lambda webui: None
            ctx._schedule_backfill = lambda: None
            return ctx
        got = _regression_payload(factory)
        self.assertEqual(got, [ALL_NO_CHAT_SHA, ALL_CHAT_SHA])

    def test_all_mode_shadow_records_numbers_only(self):
        import line_layered
        LC.CORE_MODE = "all"
        memories = seed(self.ctx)
        core, _tech, _rel = self.build(memories)
        self.assertIn("他住在台北", core)  # all 模式照舊全部放（含被取代的舊值）
        rows = self.ctx.db.execute("SELECT kind, version_id, tokens, ids, stats FROM l2_shadow").fetchall()
        self.assertEqual(len(rows), 1)
        kind, version_id, tokens, ids, stats = rows[0]
        self.assertEqual(kind, "turn")
        self.assertIsNotNone(version_id)
        self.assertGreater(tokens, 0)
        stats = json.loads(stats)
        for key in ("all_count", "all_tokens", "l2_count", "l2_tokens", "recall", "recall_in_l2"):
            self.assertIn(key, stats)
        blob = json.dumps(rows[0], ensure_ascii=False)
        for m in memories:  # 影子紀錄不存正文
            self.assertNotIn(m["content"], blob)
        self.assertIn("p1", json.loads(ids))
        # 影子建的 L2 版本 active=0，all 模式的核心區版本指標沒被動
        self.assertIsNone(self.ctx.db.execute("SELECT id FROM core_versions WHERE active=1").fetchone())
        self.assertIsNotNone(line_layered.active(self.ctx.db))


class Layered(Base):
    def setUp(self):
        super().setUp()
        LC.CORE_MODE = "layered"

    def l2(self):
        import line_layered
        row = line_layered.active(self.ctx.db)
        self.assertIsNotNone(row)
        return row, json.loads(row["line_sources"])

    def test_l2_under_token_budget_with_3000_memories(self):
        memories = seed(self.ctx) + synthetic(self.ctx, 3000, at(2025, 11, 28), at(2026, 11, 27))
        core, _tech, _rel = self.build(memories)
        body = core
        for head in (LC.CORE_HEADER, LC.CERTAINTY_NOTE):
            body = body.removeprefix(head)
        self.assertTrue(body.strip())
        self.assertLessEqual(line_memory.estimate_tokens(body), 1500)
        row, sources = self.l2()
        self.assertLessEqual(line_memory.estimate_tokens(row["text"]), 1500)
        self.assertGreater(len(sources), 20)
        # 500 條身分資料也擠不掉「現在的狀態」；「關於你」最多佔一半
        import line_layered
        self.assertEqual([e["ids"] for e in sources if e["section"] == line_layered.SECTION_SLOTS], [["s1"], ["j1"]])
        ident = "\n".join(e["text"] for e in sources if e["section"] == line_layered.SECTION_IDENTITY)
        self.assertLessEqual(line_memory.estimate_tokens(ident), 750)
        self.assertIn(line_layered.SECTION_STABLE, row["text"])

    def test_ineligible_memories_stay_out(self):
        import line_layered
        line_layered._on["l2_unsourced"] = False  # 沒出處的預設也常駐；這題測的是關掉時的排除（開著的在 test_memfix_k3_default）
        memories = seed(self.ctx)
        core, _tech, _rel = self.build(memories)
        row, sources = self.l2()
        ids = {i for e in sources for i in e["ids"]}
        for bad in ("s0", "x1", "u1", "g1", "t1"):  # 被取代的舊值、已過、沒出處、帳本已刪、技術
            self.assertNotIn(bad, ids)
        for text in ("他住在台北", "高雄簡報", "彈吉他", "小白", "docker"):
            self.assertNotIn(text, row["text"])
        self.assertIn("他喜歡喝無糖綠茶", row["text"])  # 帳本為準
        self.assertNotIn("最近也喝烏龍", row["text"])
        for mid in ("p1", "a1", "f1", "f2", "f3", "s1", "j1"):
            self.assertIn(mid, ids)
            self.assertTrue(line_facts.evidence_of(self.ctx.db, mid))  # 每行都追得回原話

    def test_slot_block_one_line_per_slot_current_value(self):
        memories = seed(self.ctx)
        self.build(memories)
        row, sources = self.l2()
        import line_layered
        slot_lines = [e for e in sources if e["section"] == line_layered.SECTION_SLOTS]
        self.assertEqual([e["text"] for e in slot_lines], ["- 住在哪：台中（2026/6 起）", "- 工作：花店店長（2026/2 起）"])
        self.assertEqual([e["ids"] for e in slot_lines], [["s1"], ["j1"]])
        self.assertEqual(sum("住在" in line or "住在哪" in line for line in row["text"].splitlines()), 1)
        self.assertNotIn("他住在台中", row["text"])  # 已經在槽區塊，不在別段重複

    def test_l2_ids_not_in_recall_past_related(self):
        import line_layered
        memories = seed(self.ctx)
        _core, tech, related = self.build(memories)
        l2_ids = self.ctx._l2_ids
        self.assertTrue(l2_ids and {"f1", "f2", "f3"} <= l2_ids)
        recall_ids = {i["key"][4:] for i in self.ctx._last_recall_items}
        self.assertFalse(recall_ids & l2_ids)
        self.assertNotIn("最近也喝烏龍", tech)  # f2 網頁讀回那版文字不同，只有 id 去重擋得住
        self.assertNotIn("- 他不吃香菜（", tech)  # 跟 L2 那句一樣的舊版本不再當舊說法
        self.assertIn("- 他喜歡藍色（", tech)  # 內容不同的舊說法照帶（不遺忘）
        self.assertNotIn("我喜歡藍色和綠色啦", related)  # f1 的原話那段舊對話
        # 對照：關掉 id 去重，同一輪三個地方都會再帶一次
        line_layered._on["dedupe_by_id"] = False
        _core, tech2, related2 = self.build(memories)
        self.assertIsNone(self.ctx._l2_ids)
        self.assertIn("最近也喝烏龍", tech2)
        self.assertIn("- 他不吃香菜（", tech2)
        self.assertIn("我喜歡藍色和綠色啦", related2)

    def test_digest_stable_within_day_and_night_switch(self):
        import line_layered
        memories = seed(self.ctx)
        self.build(memories)
        v1, _ = self.l2()
        # 白天新記一條：版本不換，新的那條走 delta
        with self.ctx.db:
            line_facts.track(self.ctx.db, "add", "n1", None, "他開始學衝浪",
                             source=_src("n1", "他開始學衝浪", NOW + 3600), label="review", now=NOW + 3600)
        memories2 = memories + [mem("n1", "他開始學衝浪", "line/preferences", NOW + 3600)]
        core, tech, _ = self.build(memories2, now=NOW + 3600)
        same, _ = self.l2()
        self.assertEqual((same["id"], same["digest"]), (v1["id"], v1["digest"]))
        self.assertNotIn("衝浪", core)
        self.assertIn("他開始學衝浪", tech)
        self.assertIn("n1", self.ctx._l2_ids)  # delta 帶過的也不再另外撈
        # 同一天夜間整理也不換（今天已經有一版）
        with frozen(NOW + 7200):
            asyncio.run(line_layered.nightly(self.ctx, memories2, NOW + 7200))
        self.assertEqual(self.l2()[0]["id"], v1["id"])
        # 隔天夜間換版，之後同一天再跑不再換
        night = at(2026, 11, 29, 3)
        with frozen(night):
            rep = asyncio.run(line_layered.nightly(self.ctx, memories2, night))
        v2, _ = self.l2()
        self.assertTrue(rep["changed"])
        self.assertNotEqual(v2["id"], v1["id"])
        self.assertIn("衝浪", v2["text"])
        with frozen(night + 3600):
            asyncio.run(line_layered.nightly(self.ctx, memories2, night + 3600))
        self.assertEqual(self.l2()[0]["id"], v2["id"])
        core, _, _ = self.build(memories2, now=night + 7200)
        self.assertIn("衝浪", core)
        # layered 不走 all／壓縮的核心區版本
        self.assertEqual(asyncio.run(line_nightly.version_core(self.ctx, None, memories2, night)), "skipped:layered")

    def test_rollback_points_active_to_previous(self):
        import line_layered
        memories = seed(self.ctx)
        self.build(memories)
        v1, _ = self.l2()
        with self.ctx.db:
            line_facts.track(self.ctx.db, "add", "n1", None, "他開始學衝浪",
                             source=_src("n1", "他開始學衝浪", NOW + 3600), label="review", now=NOW + 3600)
        memories2 = memories + [mem("n1", "他開始學衝浪", "line/preferences", NOW + 3600)]
        night = at(2026, 11, 29, 3)
        with frozen(night):
            asyncio.run(line_layered.nightly(self.ctx, memories2, night))
        v2, _ = self.l2()
        self.assertNotEqual(v2["id"], v1["id"])
        ctx_panel = type("W", (), {"db": self.ctx.db, "_layered_enabled": True})()
        with frozen(night + 60):
            msg = line_layered.panel_act(sqlite3.connect(":memory:"), "u", ctx_panel, "rollback", "")
        self.assertIn("退回", msg)
        self.assertEqual(self.l2()[0]["id"], v1["id"])
        # 退回的那天不再換版；隔晚也不會被同一版（已標退回）換回去
        with frozen(night + 3600):
            asyncio.run(line_layered.nightly(self.ctx, memories2, night + 3600))
        self.assertEqual(self.l2()[0]["id"], v1["id"])
        later = at(2026, 11, 30, 3)
        with frozen(later):
            asyncio.run(line_layered.nightly(self.ctx, memories2, later))
        self.assertEqual(self.l2()[0]["id"], v1["id"])
        # all 模式的退回不會選到 layered 版本
        line_nightly.save_core(self.ctx.db, "A", ["p1"], "rules", NOW)
        line_nightly.save_core(self.ctx.db, "B", ["p1"], "rules", NOW + 1)
        line_nightly.rollback_core(self.ctx.db)
        self.assertEqual(self.ctx.db.execute("SELECT text FROM core_versions WHERE active=1").fetchone()[0], "A")
        self.assertEqual(self.l2()[0]["id"], v1["id"])

    def test_purge_scrubs_line_from_active_l2(self):
        memories = seed(self.ctx)
        self.build(memories)
        v1, _ = self.l2()
        self.assertIn("他喜歡喝無糖綠茶", v1["text"])
        with self.ctx.db:
            line_facts.track(self.ctx.db, "delete", "f2", "他喜歡喝無糖綠茶", None, label="user", now=NOW + 60)
        later = NOW + (line_nightly.TRASH_DAYS + 1) * 86400
        line_nightly.purge_trash(self.ctx.db, later)
        row, sources = self.l2()
        self.assertEqual(row["id"], v1["id"])  # 使用中那版還在，只拿掉那一行
        self.assertNotIn("無糖綠茶", row["text"])
        self.assertNotIn("f2", {i for e in sources for i in e["ids"]})
        self.assertIn("他不吃香菜", row["text"])

    def test_panel_state_switches(self):
        import line_layered
        memories = seed(self.ctx)
        self.build(memories)
        ctx_panel = type("W", (), {"db": self.ctx.db, "_layered_enabled": True})()
        panel_db = sqlite3.connect(":memory:")
        state = line_layered.panel_state(panel_db, "u", ctx_panel)
        self.assertEqual([k for k, _l, _on in state["switches"]], ["l2_slot_block", "l2_hub_promote", "dedupe_by_id",
                                                                     "l2_unsourced"])  # 後來加的開關
        self.assertIn("台中", state["version"]["text"])
        self.assertGreater(state["version"]["tokens"], 0)
        line_layered.panel_act(panel_db, "u", ctx_panel, "sw_l2_slot_block", False)
        self.assertFalse(line_layered.on("l2_slot_block"))
        line_layered.apply(panel_db, "u")
        self.assertFalse(line_layered.on("l2_slot_block"))  # 存在 k_sw_ 設定裡
        self.assertEqual(
            panel_db.execute("SELECT value FROM inner_settings WHERE name='k_sw_l2_slot_block'").fetchone()[0], "off")
        names = set(line_memcheck.NUMBERS)
        self.assertTrue({"l2_tokens", "l2_min_sources", "l2_hub_mu", "l2_hub_items"} <= names)
        import line_style
        self.assertIn("layered", line_style.SETTINGS["core_mode"][1])


if __name__ == "__main__":
    unittest.main()
