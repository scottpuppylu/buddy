"""很像的兩條記憶配成一對，給她自己整理用（xl_tidy）；以前夜間整併的紀錄可以整晚回滾。這裡不叫模型。

配對從哪來：體檢記進 memory_review 的 duplicate（字面幾乎一樣）和 contradiction、新舊版本（version_mark）。
是同一件、後來變了、還是兩件事，由她醒著時用 tidy 決定；她沒動就放著。

以前夜裡由便宜模型分成重複／更新／結束再自動套用，也用語意找近似重複；都拿掉了（流水帳寫法太像，分不出「同一件」和「同一類」）。
留著的：consolidate_plan 舊紀錄（line_context 標新舊說法、設定頁列出）和整晚回滾（revert）；只標失效、不刪，原文和出處都在帳本。
"""
from __future__ import annotations

import array
import asyncio
import hashlib
import importlib.util
import json
import logging
import operator
import re
import sqlite3
import subprocess
import sys

import line_kmerge
import line_memreuse

LOG = logging.getLogger("line_consolidate")

LABELS = {"unrelated": "無關", "repeats": "重複", "changes": "更新", "ends": "結束"}
KINDS = {"repeats": "near_merge", "changes": "near_update", "ends": "near_end"}
NEAR_KINDS = tuple(KINDS.values())
PANEL_NIGHTS = 7
PANEL_ITEMS = 40

SCHEMA = """
CREATE TABLE IF NOT EXISTS consolidate_plan (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, night TEXT NOT NULL,
    old_id TEXT NOT NULL, new_id TEXT NOT NULL, action TEXT NOT NULL, why TEXT, origin TEXT, cos REAL,
    digest TEXT, state TEXT NOT NULL DEFAULT 'planned');
CREATE INDEX IF NOT EXISTS consolidate_plan_night ON consolidate_plan(night);
CREATE INDEX IF NOT EXISTS consolidate_plan_pair ON consolidate_plan(old_id, new_id);
"""

JUDGE_VERSION = "j3"   # 舊紀錄的 digest 裡有這個，拿來認「以前判過、內容沒變」


def ensure(db):
    line_kmerge.ensure(db)
    db.executescript(SCHEMA)


def _digest(*texts):
    return hashlib.sha1("\x1f".join(" ".join((t or "").split()) for t in texts).encode("utf-8")).hexdigest()[:16]


def plan_digest(old_text, new_text):
    """計畫表用的 digest：內容＋當時判斷規則的版本。"""
    return _digest(JUDGE_VERSION, old_text, new_text)


def _grams(text):
    import line_context
    return line_context.bigrams(text or "")


def _dot(a, b):
    return sum(map(operator.mul, a, b))


def _near_here(count, top, raw):
    """每條最像的 top 條 [[cos, 第幾條], …]，用 numpy。raw：每條向量接在一起的 float32。"""
    import numpy as np
    mat = np.frombuffer(raw, dtype=np.float32).reshape(count, -1)
    sims = mat @ mat.T
    np.fill_diagonal(sims, -1.0)
    order = np.argsort(-sims, axis=1)[:, :top]
    return [[(float(sims[i, j]), int(j)) for j in row] for i, row in enumerate(order)]


def _near(vecs, top):
    """有 numpy 就另開行程算：在主程式載入的話，約 40 MB 會占到重開為止。沒有、或那個行程沒做成，就在這裡慢慢算（記憶只有幾百條）。"""
    if importlib.util.find_spec("numpy") is not None:
        try:
            done = subprocess.run([sys.executable, "-X", "utf8", __file__, str(len(vecs)), str(top)], input=b"".join(array.array("f", v).tobytes() for v in vecs),
                                  capture_output=True, timeout=300, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return json.loads(done.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            LOG.warning("near pairs worker failed (%s), counting here", type(exc).__name__)
    return [sorted(((_dot(vi, vj), j) for j, vj in enumerate(vecs) if j != i), reverse=True)[:top] for i, vi in enumerate(vecs)]


VERSION_GAP = 86400   # 新舊版本至少隔一天記下（同一輪講的兩句不是「改了」）


def _stamp(memory):
    try:
        return max(float(memory.get("created_at") or 0), float(memory.get("updated_at") or 0))
    except (TypeError, ValueError):
        return 0.0


def version_pairs(ctx, memories, vectors=None, top=None, floor=None, gap=VERSION_GAP):
    """「住甲地 → 搬到乙地」這種：
    字面不像、gte 的 cos 只有 0.74～0.90，跟無關的配對重疊。所以只當候選：
    每條看最像的 version_top 條，cos ≥ version_cos／1000、兩條記下的時間差 ≥ gap 才配，分類交給模型。"""
    items = [m for m in memories or [] if m.get("id") and (m.get("content") or "").strip()]
    if len(items) < 2:
        return []
    if vectors is None:
        try:
            vectors = ctx._passage_vectors(items) if getattr(ctx, "embedder", None) else None
        except Exception as exc:  # noqa: BLE001
            LOG.warning("version vectors skipped (%s)", type(exc).__name__)
            vectors = None
    if not vectors:
        return []
    items = [m for m in items if vectors.get(m["id"])]
    if len(items) < 2:
        return []
    top = int(line_memreuse.number("version_top") if top is None else top)
    floor = (line_memreuse.number("version_cos") if floor is None else floor) / 1000
    near = _near([vectors[m["id"]] for m in items], top)
    stamps = [_stamp(m) for m in items]
    pairs = {}
    for i, row in enumerate(near):
        for cos, j in row:
            if cos < floor or abs(stamps[i] - stamps[j]) < gap:
                continue
            key = tuple(sorted((items[i]["id"], items[j]["id"])))
            pairs[key] = max(pairs.get(key, 0.0), cos)
    return sorted(((cos, a, b) for (a, b), cos in pairs.items()), reverse=True)


# ---- 配對 ------------------------------------------------------------------------------
def _review_pairs(db):
    """體檢記下、還沒處理的 duplicate／contradiction 配對 [(origin, id_a, id_b)]。"""
    out = []
    try:
        rows = db.execute("SELECT kind, ids FROM memory_review WHERE kind IN ('duplicate', 'contradiction') "
                          "AND status='open' ORDER BY id").fetchall()
    except sqlite3.Error:
        return out
    for kind, ids in rows:
        try:
            group = [str(i) for i in json.loads(ids or "[]")]
        except ValueError:
            continue
        if len(group) == 2:
            out.append((kind, group[0], group[1]))
    return out


def _judged(db):
    """{(old, new): (action, digest, state, why, origin)}：最近一次的判斷（內容沒變就不再問模型）。"""
    out = {}
    for old, new, action, digest, state, why, origin in db.execute(
            "SELECT old_id, new_id, action, digest, state, why, origin FROM consolidate_plan ORDER BY id"):
        out[(old, new)] = (action, digest, state, why, origin)
    return out


def _is_self(memory):
    """line/self（line_selfmem）：她自己做過、說過的事。"""
    return str((memory or {}).get("path") or "").startswith("line/self")


VECTOR_ORIGINS = ("version",)  # 靠向量找到的配對；其他是體檢記下的


async def close_pairs(ctx, memories):
    """靠向量找到的配對 [(origin, id_a, id_b, cos)]；向量拿不到回 None（＝這次不知道，不是沒有）。
    夜裡用：缺的向量先補完，兩兩相比（兩千多條要半分鐘以上）放到別的執行緒，不卡住她回話。"""
    vectors = await ctx.fill_vectors(memories) if hasattr(ctx, "fill_vectors") else None
    return await asyncio.to_thread(_close, ctx, memories, vectors) if vectors else None


def _close(ctx, memories, vectors=None):
    if not line_memreuse.on("version_mark"):
        return []
    return [("version", a, b, cos) for cos, a, b in version_pairs(ctx, memories, vectors)]  # 新舊版本的候選


def candidates(ctx, memories, *, extra=(), close=()):
    """[(origin, old_id, new_id, old_text, new_text, cos)]：兩條都還有現行版本、沒被回滾擋住、狀態一樣、
    要標失效的那條不是狀態槽現在的值。old＝出處最早的那條（和 line_kmerge 同一個算法）。close＝close_pairs 找到的。"""
    db = ctx.db
    by_id = {str(m.get("id")): m for m in memories or [] if m.get("id")}
    raw = [(origin, a, b, None) for origin, a, b in (*extra, *_review_pairs(db))]
    raw += [(origin, str(a), str(b), cos) for origin, a, b, cos in close or ()]
    blocked = line_kmerge.blocked_pairs(db, NEAR_KINDS)
    held = line_kmerge._slot_held(db)
    seen, out, skipped = set(), [], {}
    for origin, a, b, cos in raw:
        key = tuple(sorted((a, b)))
        if key in seen or a not in by_id or b not in by_id:
            continue
        seen.add(key)
        cur = {mid: line_kmerge._current(db, mid) for mid in key}
        if any(v is None for v in cur.values()):
            skipped["gone"] = skipped.get("gone", 0) + 1
            continue
        old, new = sorted(key, key=lambda mid: (line_kmerge._earliest(db, cur[mid][0], cur[mid][2]),
                                                line_kmerge._sec(cur[mid][2]), mid))
        if (old, new) in blocked or (new, old) in blocked:
            skipped["reverted"] = skipped.get("reverted", 0) + 1
            continue
        if line_kmerge._status(db, old) != line_kmerge._status(db, new):
            skipped["status"] = skipped.get("status", 0) + 1
            continue
        if old in held or new in held:
            skipped["slot"] = skipped.get("slot", 0) + 1
            continue
        if _is_self(by_id[old]) != _is_self(by_id[new]):  # 她自己的事和他的事不互相合併／取代
            skipped["self"] = skipped.get("self", 0) + 1
            continue
        out.append((origin, old, new, cur[old][1], cur[new][1], cos))
    return out, skipped


# ---- 回答上限（line_aliases 用） ---


def answer_budget(webui, need, task=None):
    """max_tokens 下限。DeepSeek（關思考）照算好的；其他模型至少 xl_quick.THINK_FLOOR，不然想完就沒字可回。
    會先想的模型，想的量跟內容一起變大（十幾條時 Haiku 想＋答就用到將近 4000），
    所以給兩倍：答案要的量＋差不多一樣多的思考。只是上限，沒用到不收錢。
    task 跟 ask_json 傳同一個，看的是這個工作實際會用的模型。"""
    import xl_quick  # noqa: PLC0415 - 放函式裡避免啟動時的循環引用
    model = xl_quick.housekeeping_model(webui, None, True, task)
    return need if model in xl_quick.DEEPSEEK_JSON else max(2 * need, xl_quick.THINK_FLOOR)  # 關思考的 DeepSeek 清單只放一份


def revert(db, night, now=None):
    """回滾一晚的整併（只動 near_* 那幾種）；計畫表那幾列標 reverted。回傳 (回滾幾對, 對不上沒動幾對)。"""
    done, conflict = line_kmerge.revert(db, night, now, kinds=NEAR_KINDS)
    if done:
        with db:
            db.execute("UPDATE consolidate_plan SET state='reverted' WHERE night=? AND state='applied' AND "
                       "(old_id, new_id) IN (SELECT CASE WHEN kind='near_merge' THEN kept_id ELSE merged_id END, "
                       "CASE WHEN kind='near_merge' THEN merged_id ELSE kept_id END FROM k_runs "
                       "WHERE night=? AND reverted_at IS NOT NULL AND kind IN (?, ?, ?))", (str(night), str(night),
                                                                                       *NEAR_KINDS))
    return done, conflict


# ---- 設定頁 ---------------------------------------------------------------
def _text(db, memory_id, limit=60):
    row = db.execute("SELECT content FROM memory_validity WHERE memory_id=? AND content IS NOT NULL "
                     "AND COALESCE(reason, '') != 'late' ORDER BY version DESC LIMIT 1", (memory_id,)).fetchone()
    text = " ".join((row[0] if row else "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def panel_state(ctx):
    db = getattr(ctx, "db", None)
    out = {"nights": [],
           "enabled": bool(getattr(ctx, "_k_merge_enabled", False))}
    if db is None or not out["enabled"]:
        return out
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='consolidate_plan'").fetchone():
            return out
        nights = [r[0] for r in db.execute("SELECT DISTINCT night FROM consolidate_plan ORDER BY night DESC LIMIT ?",
                                           (PANEL_NIGHTS,))]
        for night in nights:
            rows = db.execute("SELECT action, why, old_id, new_id, state FROM consolidate_plan WHERE night=? "
                              "AND action != 'unrelated' ORDER BY id", (night,)).fetchall()
            counts = dict(db.execute("SELECT action, COUNT(*) FROM consolidate_plan WHERE night=? GROUP BY action",
                                     (night,)).fetchall())
            items = [{"action": LABELS.get(a, a), "why": why or "", "old": _text(db, old), "new": _text(db, new),
                      "state": state} for a, why, old, new, state in rows[:PANEL_ITEMS]]
            out["nights"].append({"night": night, "counts": {LABELS.get(k, k): v for k, v in counts.items()},
                                  "applied": sum(1 for r in rows if r[4] == "applied"), "items": items,
                                  "more": max(0, len(rows) - PANEL_ITEMS)})
    except sqlite3.Error:
        LOG.warning("consolidate panel state unavailable")
    return out


def panel_act(ctx, op, value):
    db = getattr(ctx, "db", None)
    if db is None or not getattr(ctx, "_k_merge_enabled", False):
        return "記憶系統沒有連上。"
    if op != "revert":
        return "不認得的動作。"
    night = str(value or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", night):
        return "要指定哪一晚。"
    done, conflict = revert(db, night)
    if not done and not conflict:
        return f"{night} 沒有可以回滾的整併。"
    return f"{night} 的夜間整併已回滾 {done} 對" + (f"（{conflict} 對之後又改過，沒動）" if conflict else "") + \
        "；回滾過的這幾對之後不會再自動處理。"


if __name__ == "__main__":  # _near 另開的行程：<幾條> <top>，向量從標準輸入進來
    print(json.dumps(_near_here(int(sys.argv[1]), int(sys.argv[2]), sys.stdin.buffer.read())))
