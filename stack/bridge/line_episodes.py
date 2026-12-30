"""以前整理好的「那天」小卡：他問起那天時帶進對話，她用 my_log 也查得到。這裡只讀，不叫模型。

舊卡留著，照樣查得到。
只有他問起那天（回憶詞＋字面對得上，或語意很接近）才帶，閒聊不帶；關掉開關就不帶。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3

import line_memreuse

LOG = logging.getLogger("line_episodes")

SCHEMA = """
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, title TEXT NOT NULL, card TEXT NOT NULL,
    text TEXT NOT NULL, sources TEXT NOT NULL, digest TEXT NOT NULL, built_at INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'active');
CREATE INDEX IF NOT EXISTS episodes_day ON episodes(day, state);
"""
HEADER = "【那天的情節：他問起那天時參考；細節以這裡和記憶為準，這裡沒有的不要補】\n"
LEX_CUE = 2             # 有回憶詞時，字面對到幾個二字詞就算相關
LEX_ALONE = 4           # 沒有回憶詞時，要對到更多才算（還要語意也接近）
Z_CUE = 3.0             # 有回憶詞時，語意 z 到這個也算
Z_ALONE = 4.0


def ensure(db):
    db.executescript(SCHEMA)


_SENTENCE_END = "。！？!?；;"
_CLAUSE_END = "，,、："


def clip_sentence(text, limit):
    """超過 limit 字就在句子結尾截：
    limit 以內最後一個句號／問號／分號在後半段就截在那裡；找不到就退到逗號；都沒有才硬截。截了一律補「…」。"""
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:max(1, limit - 1)]
    for marks in (_SENTENCE_END, _CLAUSE_END):
        pos = max(cut.rfind(mark) for mark in marks)
        if pos >= limit // 2:
            return cut[:pos + 1] + "…" if marks is _SENTENCE_END else cut[:pos] + "…"
    return cut + "…"


def cards(db):
    """[(id, day, text, source_ids)]：現行的卡（空的那種不算）。"""
    try:
        rows = db.execute("SELECT id, day, text, sources FROM episodes WHERE state='active' AND text != '' "
                          "ORDER BY day DESC, id").fetchall()
    except sqlite3.Error:
        return []
    out = []
    for cid, day, text, sources in rows:
        try:
            ids = [str(x) for x in json.loads(sources or "[]")]
        except ValueError:
            ids = []
        out.append((cid, day, text, ids))
    return out


_VECS: dict = {}


def _card_vectors(embedder, texts):
    """卡的向量照（模型資料夾, 內容）快取在記憶體（卡很少，夜裡才換）。"""
    model = str(getattr(embedder, "model_dir", ""))
    todo = [t for t in dict.fromkeys(texts) if (model, t) not in _VECS]
    if todo:
        if len(_VECS) > 2000:
            _VECS.clear()
        for text, vec in zip(todo, embedder.embed(todo, "passage")):
            _VECS[(model, text)] = vec
    return [_VECS[(model, t)] for t in texts]


_DATE = re.compile(r"(\d{1,2})[/月](\d{1,2})")


def _date_hit(query, day):
    for month, date in _DATE.findall(query or ""):
        if day.endswith(f"-{int(month):02d}-{int(date):02d}"):
            return True
    return False


def _asks_back(line_context, query):
    """他是不是在問以前的事（LineContext._gate_queries 的回憶意圖：只看最新一句，有指代詞時加看前一句）。"""
    try:
        return bool(line_context.LineContext._gate_queries(query)[0])  # noqa: SLF001
    except Exception:  # noqa: BLE001 - 判斷不了就照舊當回憶詞
        return True


def relevant(ctx, query, live_ids=None):
    """跟這句話有關的卡（最多 episode_top 張）。要嘛有回憶詞（還記得、那天、上次…）而且字面或語意對得上，
    要嘛字面對到很多又語意很近；問到某月某日就直接對那天。卡的出處都已經不在了（記憶全刪）就不帶。"""
    import line_context
    db = getattr(ctx, "db", None)
    if db is None or not line_memreuse.on("episodes") or not (query or "").strip():
        return []
    found = cards(db)
    if live_ids is not None:
        live = {str(i) for i in live_ids}
        found = [c for c in found if not c[3] or live & set(c[3])]
    if not found:
        return []
    # 回憶詞改用 line_context 同一套回憶意圖（還記得／記不記得／你記得，或回憶詞＋疑問語氣）。
    # 以前「那天好冷喔」「記得帶傘」這種閒聊也算回憶詞，字面對到兩個二字詞就帶卡
    loose = bool(line_context.RECALL_CUE.search(query))
    cue = loose and _asks_back(line_context, query)
    grams = line_context.bigrams(query)
    z = {}
    embedder = getattr(ctx, "embedder", None)
    if embedder is not None:
        try:
            qvec = embedder.embed([query], "query")[0]
            vecs = dict(zip((c[0] for c in found), _card_vectors(embedder, [c[2] for c in found])))
            z = ctx._null_z(qvec, vecs) or {}
        except Exception as exc:  # noqa: BLE001 - 語意只是加分
            LOG.warning("episode semantic skipped (%s)", type(exc).__name__)
            z = {}
    scored, casual = [], 0
    for cid, day, text, _ids in found:
        lex = len(grams & line_context.bigrams(text))
        zs = z.get(cid)
        hit = (_date_hit(query, day) and cue) or (cue and (lex >= LEX_CUE or (zs is not None and zs >= Z_CUE))) \
            or (lex >= LEX_ALONE and zs is not None and zs >= Z_ALONE)
        if hit:
            scored.append((lex + (zs or 0.0), day, text))
        elif loose and not cue and (_date_hit(query, day) or lex >= LEX_CUE or (zs is not None and zs >= Z_CUE)):
            casual += 1
    if casual:
        try:
            import guard_events  # noqa: PLC0415
            guard_events.note("EPISODE_CASUAL", "casual_cue", "log", "line_episodes.relevant", casual)
        except Exception:  # noqa: BLE001 - 紀錄壞了不影響
            pass
    scored.sort(reverse=True)
    # 存的是完整的卡（比對也用完整的），帶進去時才照 episode_chars 在句子結尾截
    limit = line_memreuse.number("episode_chars")
    return [clip_sentence(text, limit) for _s, _d, text in scored[:line_memreuse.number("episode_top")]]


def block(ctx, query, memories=None):
    """注入用的整段（沒有就空字串）。"""
    try:
        lines = relevant(ctx, query, [m.get("id") for m in memories or [] if isinstance(m, dict)] if memories else None)
    except sqlite3.Error as exc:
        LOG.warning("episodes skipped (%s)", type(exc).__name__)
        return ""
    return HEADER + "\n".join(lines) if lines else ""


def panel_state(ctx, limit=10):
    """設定頁：查得到的舊卡。"""
    db = getattr(ctx, "db", None)
    return {"on": line_memreuse.on("episodes"),
            "cards": [{"day": day, "text": text} for _cid, day, text, _ids in cards(db)[:limit]] if db is not None else []}
