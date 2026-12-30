"""記憶的出處、有效區間、夥伴犯過的錯，以及封存原文的全文索引。

都放在 LineContext 自己的 sqlite，記憶庫的結構不動。
- memory_validity：每條記憶的每個版本。改口時舊版本不刪、標上失效時間，superseded_by 指向新版本。
- memory_source：每個版本的出處（原話、原話時間、管道、聊天／訊息 id、說話的人）。舊記憶標 speaker='none'（無出處）。
- errors_log：被他更正過的錯（夥伴說錯的、正確的、他的原話）。
- archive_fts：archive 全部訊息、全文的 FTS5 索引（zh_bigram 斷詞＋unicode61）；壞了可以從 archive 重建。
  斷詞規則改版時把 TOKENIZER_VERSION 加一，ensure() 看到 fts_version 不同就自動重建一次索引。

退回舊版的步驟：archive 的三個觸發器呼叫 Python UDF zh_bigram，沒有註冊它的連線寫 archive 會失敗；
舊版程式的 CREATE TRIGGER IF NOT EXISTS 又不會蓋掉新觸發器。要退回沒有 zh_bigram 的舊版，
先執行 downgrade()：先停 bridge，
用新版程式開資料庫執行一次 line_facts.downgrade(db)（或手動 DROP TRIGGER archive_fts_ai／archive_fts_ad／
archive_fts_au，DROP TABLE archive_fts、archive_fts_map、fts_version），再換回舊版程式；舊版啟動時會自己建
trigram 索引並從 archive 重建。archive 原文不受影響。
- guard_log：送出前「共同過去」檢查抓到的句子（夥伴自己的回覆句，不是他的原話）和處理方式，給檢查用。
"""
import json
import logging
import re
import sqlite3
import time
import unicodedata
import uuid

import line_memcheck
import line_zh
import xl_unsaved

LOG = logging.getLogger("buddy.line-facts")

# 手寫表、OpenCC 字表、變體折疊都在 line_zh；這裡留同名的名字給舊呼叫端。
_HAND_PAIRS = line_zh._HAND_PAIRS

_OPENCC_PAIRS = line_zh._OPENCC_PAIRS
OPENCC_FOLD = line_zh.set_opencc(True)  # 預設開（設定頁 mr_sw_opencc_fold；關掉就回到只用手寫表）
_fold_pairs = line_zh.fold_pairs  # 一對一表（變體折疊不在裡面）

_FOLD_PAIRS = _fold_pairs(OPENCC_FOLD)
# 中日文字（含假名 U+3040–30FF、擴充 A、相容區、擴充 B 以後 U+20000–2FFFF）連續切 2-gram；
# 英文字母和數字在交界處分開（iPhone15 → iphone 15），帶重音的拉丁字母先去掉重音（café → cafe）。
_CJK = "\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\U00020000-\U0002ffff"
_TOKEN_RUN = re.compile(f"[{_CJK}]+|[a-z]+|[0-9]+")
_SINGLE_CJK = re.compile(f"[{_CJK}]")
_LATIN_MARKED = re.compile(r"[\u00c0-\u024f\u1e00-\u1eff]")
_COMBINING = re.compile(r"[\u0300-\u036f]")
TOKENIZER_BASE = 2  # 1＝最早的版本（英數整詞、沒有假名）；斷詞規則改了就加一，ensure() 會重建索引
TOKENIZER_OPENCC = 4  # OpenCC 字表打開時的版本（關掉退回 2）；換版 ensure()／search 會重建索引。
TOKENIZER_VERSION = TOKENIZER_OPENCC if OPENCC_FOLD else TOKENIZER_BASE
_VERSION_SEEN = {}  # {id(db): 上次確認過的斷詞版本}：設定頁切換 OpenCC 後，下一次檢索才重建一次


def set_opencc(flag):
    """設定頁切換 OpenCC 字表（line_memreuse.apply 每輪叫）。回傳有沒有改；索引在下一次檢索時自己重建。"""
    global OPENCC_FOLD, _FOLD_PAIRS, TOKENIZER_VERSION
    flag = bool(flag) and bool(_OPENCC_PAIRS)
    if flag == OPENCC_FOLD:
        return False
    OPENCC_FOLD = line_zh.set_opencc(flag)
    _FOLD_PAIRS = _fold_pairs(flag)
    TOKENIZER_VERSION = TOKENIZER_OPENCC if flag else TOKENIZER_BASE
    return True


def check_version(db):
    """索引的斷詞版本跟現在的設定對不上就重建（每個連線每個版本只查一次）。"""
    if _VERSION_SEEN.get(id(db)) == TOKENIZER_VERSION:
        return
    try:
        row = db.execute("SELECT tokenizer FROM fts_version WHERE id = 1").fetchone()
        if row and row[0] != TOKENIZER_VERSION:
            rebuild(db)
    except sqlite3.Error as exc:
        LOG.warning("tokenizer version check skipped (%s)", type(exc).__name__)
        return
    _VERSION_SEEN[id(db)] = TOKENIZER_VERSION
_PARTICLES = set("的了嗎呢吧啊喔哦呀嘛啦耶囉嗯哈嘿哇喂嗨")
# 停用詞只放虛字、代詞、問句詞和「上次／記得」這類回憶套話，不放實義詞（工作、喜歡、出門…）。
_STOP_GRAMS = frozenset({
    "上次", "記得", "那個", "這個", "什麼", "時候", "之前", "以前", "告訴", "跟你",
    "說過", "提到", "聊過", "最近", "今天", "昨天", "明天", "一下", "怎麼", "為什",
    "還是", "就是", "真的", "覺得", "感覺", "好像", "應該", "可以", "沒有", "不是",
    "不要", "我們", "你們", "他們", "自己", "東西", "事情", "有點", "一個", "一部",
    "一次", "一些", "一點", "這種", "那種", "好嗎", "對吧", "是不是", "請問", "幫我",
    "幹嘛", "怎樣", "剛剛", "你在", "我在",
})
# 寒暄套語：沒有可檢索的內容。整句只有寒暄（加虛字）時整句略過；跟實質內容同句時只去掉套語本身。
_GREETING_GRAMS = frozenset({"你好", "早安", "午安", "晚安", "嗨嗨", "哈哈", "呵呵", "嘿嘿", "掰掰", "拜拜"})
# 單一漢字查詢退回 LIKE 時，不拿代詞、繫詞和虛字去掃（幾乎每則訊息都有）。
_SINGLE_STOP = set("我你妳他她它是在有不也就都很好要會去來說看把被給讓跟和與")


def normalize_zh(text, merge=True):
    """NFKC 小寫＋拉丁字母去重音＋簡繁、台灣異體、一對多變體折疊（原文保留，只供索引與比對）。實作在 line_zh（全 bridge 共用）。"""
    return line_zh.normalize_zh(text, merge)


def bigram_tokens(text):
    """連續中文切 2-gram（單字保留 1-gram）、英數保留整詞，保留順序以支援片語 MATCH。"""
    tokens = []
    for run in _TOKEN_RUN.findall(normalize_zh(text)):
        if run.isascii():
            tokens.append(run)
        elif len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


def tokenize_zh_bigram(text):
    return " ".join(bigram_tokens(text))


def _has_particle(tok):
    return not tok.isascii() and any(ch in _PARTICLES for ch in tok)


def query_tokens(text, limit=32):
    """查詢用 token：去重、濾掉功能詞與虛字 bigram（純功能詞／整句寒暄回空，實質短句保底）。"""
    raw = list(dict.fromkeys(bigram_tokens(text)))
    if not raw:
        return []
    if any(t in _GREETING_GRAMS for t in raw):
        # 先把寒暄套語從句子拿掉再切；剩下沒有可用的 token 才回空（「晚安啦」「哈哈哈」），
        # 「早安，我的貓呢」要留下「的貓／貓呢」，不能因為內容詞都帶虛字就整句丟掉。
        rest = normalize_zh(text)
        for greet in _GREETING_GRAMS:
            rest = rest.replace(greet, " ")
        raw = [t for t in dict.fromkeys(bigram_tokens(rest))
               if not (len(t) == 1 and (t in _PARTICLES or t in _SINGLE_STOP))]
        if not raw:
            return []
    non_stop = [t for t in raw if t not in _STOP_GRAMS and t not in _GREETING_GRAMS]
    content = [t for t in non_stop if not _has_particle(t)]
    if not non_stop:
        return []
    picked = content or non_stop
    return picked[:limit]


def single_char_terms(tokens):
    """查詢裡只剩單一漢字時，值得退回 LIKE 的字（去掉代詞、虛字）。"""
    return [t for t in tokens if len(t) == 1 and _SINGLE_CJK.fullmatch(t) and t not in _SINGLE_STOP
            and t not in _PARTICLES]


def char_forms(ch):
    """單一漢字在原文裡可能的寫法：折疊後的字、折疊前的異體／簡體、台臺。"""
    forms = {ch} | {a for a, b in _FOLD_PAIRS if b == ch}
    for pair in ALIASES:
        if ch in pair:
            forms.update(pair)
    return sorted(forms)

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_validity (
    version INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL, content TEXT,
    valid_from INTEGER NOT NULL, invalid_at INTEGER, superseded_by INTEGER, reason TEXT);
CREATE INDEX IF NOT EXISTS validity_memory ON memory_validity(memory_id, invalid_at);
CREATE TABLE IF NOT EXISTS memory_source (
    id INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT NOT NULL, version INTEGER, evidence TEXT,
    said_at INTEGER, channel TEXT, chat_id TEXT, msg_id TEXT, speaker TEXT NOT NULL, ts INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS source_memory ON memory_source(memory_id);
CREATE TABLE IF NOT EXISTS errors_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL, wrong TEXT,
    right TEXT NOT NULL, evidence TEXT, msg_id TEXT, said_at INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS errors_once ON errors_log(right, evidence);
CREATE TABLE IF NOT EXISTS guard_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, kind TEXT NOT NULL, mode TEXT, sentence TEXT);
CREATE TABLE IF NOT EXISTS memory_outbox (
    op_id TEXT PRIMARY KEY, ts INTEGER NOT NULL, state TEXT NOT NULL, op TEXT NOT NULL, memory_id TEXT,
    content TEXT, type TEXT, path TEXT, before TEXT, label TEXT, importance INTEGER, source TEXT, said_at INTEGER,
    done_at INTEGER);
CREATE INDEX IF NOT EXISTS outbox_state ON memory_outbox(state);
CREATE TABLE IF NOT EXISTS memory_pending (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, content TEXT NOT NULL, type TEXT, path TEXT,
    reason TEXT, importance INTEGER, source TEXT, state TEXT NOT NULL DEFAULT 'held');
CREATE TABLE IF NOT EXISTS memory_meta (
    memory_id TEXT PRIMARY KEY, fact_kind TEXT, event_date TEXT, ts INTEGER);
CREATE TABLE IF NOT EXISTS memory_slot (
    id INTEGER PRIMARY KEY AUTOINCREMENT, slot_key TEXT NOT NULL, memory_id TEXT, value TEXT NOT NULL,
    valid_at INTEGER, invalid_at INTEGER, superseded_by INTEGER, state TEXT NOT NULL DEFAULT 'current',
    evidence TEXT, msg_id TEXT, speaker TEXT, locked INTEGER NOT NULL DEFAULT 0, ts INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS slot_key_state ON memory_slot(slot_key, state);
CREATE TABLE IF NOT EXISTS memory_status (
    memory_id TEXT PRIMARY KEY, status TEXT NOT NULL, event_date TEXT, status_at INTEGER);
CREATE TABLE IF NOT EXISTS memory_bot (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, content TEXT NOT NULL, evidence TEXT,
    msg_id TEXT, said_at INTEGER, reason TEXT, channel TEXT);
"""
# 舊資料庫補欄位（有預設值，舊列不用回填）。memory_slot／memory_status／memory_bot 是新表。
SOURCE_COLUMNS = (("basis", "TEXT NOT NULL DEFAULT 'stated'"), ("corrected_by_bot", "INTEGER NOT NULL DEFAULT 0"),
                  ("bot_evidence", "TEXT"))

# 自己存一份斷詞後的雙字詞索引，並以 archive_fts_map 記錄 msg_id → fts_id。
# 不綁 archive 隱式 rowid，VACUUM 後 delete/update 觸發器也不會誤刪或錯列。
FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS archive_fts USING fts5(content_idx, msg_id UNINDEXED, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS archive_fts_map (msg_id TEXT PRIMARY KEY, fts_id INTEGER NOT NULL);
CREATE TRIGGER IF NOT EXISTS archive_fts_ai AFTER INSERT ON archive BEGIN
    INSERT INTO archive_fts(content_idx, msg_id) VALUES (zh_bigram(new.content), new.msg_id);
    DELETE FROM archive_fts_map WHERE msg_id = new.msg_id;
    INSERT INTO archive_fts_map(msg_id, fts_id) VALUES (new.msg_id, last_insert_rowid());
END;
CREATE TRIGGER IF NOT EXISTS archive_fts_ad AFTER DELETE ON archive BEGIN
    DELETE FROM archive_fts WHERE rowid = (SELECT fts_id FROM archive_fts_map WHERE msg_id = old.msg_id);
    DELETE FROM archive_fts_map WHERE msg_id = old.msg_id;
END;
CREATE TRIGGER IF NOT EXISTS archive_fts_au AFTER UPDATE ON archive BEGIN
    DELETE FROM archive_fts WHERE rowid = (SELECT fts_id FROM archive_fts_map WHERE msg_id = old.msg_id);
    DELETE FROM archive_fts_map WHERE msg_id = old.msg_id;
    INSERT INTO archive_fts(content_idx, msg_id) VALUES (zh_bigram(new.content), new.msg_id);
    INSERT INTO archive_fts_map(msg_id, fts_id) VALUES (new.msg_id, last_insert_rowid());
END;
CREATE TABLE IF NOT EXISTS fts_version (id INTEGER PRIMARY KEY CHECK (id = 1), tokenizer INTEGER NOT NULL);
"""
SPLIT = re.compile(r"[\s，。！？、；：,.!?;:「」『』（）()\"']+")


def _register_udf(db):
    try:
        db.create_function("zh_bigram", 1, tokenize_zh_bigram, deterministic=True)
    except TypeError:
        db.create_function("zh_bigram", 1, tokenize_zh_bigram)


def ensure(db):
    """建表、升級舊版 trigram 索引為 bigram unicode61 FTS5，筆數不一致時自動從 archive 重建。"""
    db.executescript(SCHEMA)
    xl_unsaved.init(db)  # 整理時沒存成、下次要跟她說一聲的
    _migrate(db)
    _register_udf(db)
    db.execute("PRAGMA recursive_triggers = ON")  # INSERT OR REPLACE 換掉的舊列也要觸發刪索引
    try:
        ddl_row = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='archive_fts'").fetchone()
        ddl = ddl_row[0] if ddl_row and ddl_row[0] else ""
        if ddl and ("content_idx" not in ddl or "unicode61" not in ddl):
            db.executescript("""
                DROP TRIGGER IF EXISTS archive_fts_ai;
                DROP TRIGGER IF EXISTS archive_fts_ad;
                DROP TRIGGER IF EXISTS archive_fts_au;
                DROP TABLE IF EXISTS archive_fts;
                DROP TABLE IF EXISTS archive_fts_map;
            """)
        db.executescript(FTS)
    except sqlite3.Error as exc:  # 缺 FTS5 或沒有 archive 表（如部分測試）：退回關鍵字檢索
        LOG.warning("archive full-text index unavailable (%s)", type(exc).__name__)
        return False
    archived = db.execute("SELECT COUNT(*) FROM archive").fetchone()[0]
    indexed = db.execute("SELECT COUNT(*) FROM archive_fts").fetchone()[0]
    mapped = db.execute("SELECT COUNT(*) FROM archive_fts_map").fetchone()[0]
    version = db.execute("SELECT tokenizer FROM fts_version WHERE id = 1").fetchone()
    if archived != indexed or indexed != mapped or not version or version[0] != TOKENIZER_VERSION:
        rebuild(db)  # 斷詞規則換版也要整份重建一次，不然舊 token 永遠對不上新查詢
    return True


def _migrate(db):
    """舊的 memory_source 補上後來加的欄位：basis（stated／inferred）、corrected_by_bot、bot_evidence。"""
    have = {row[1] for row in db.execute("PRAGMA table_info(memory_source)")}
    for name, ddl in SOURCE_COLUMNS:
        if name not in have:
            db.execute(f"ALTER TABLE memory_source ADD COLUMN {name} {ddl}")


def downgrade(db):
    """退版前執行：拿掉依賴 zh_bigram UDF 的觸發器和 bigram 索引，舊版程式才寫得進 archive。

    archive 原文不動；舊版啟動時會用自己的 DDL 建 trigram 索引並從 archive 重建。"""
    db.executescript("""
        DROP TRIGGER IF EXISTS archive_fts_ai;
        DROP TRIGGER IF EXISTS archive_fts_ad;
        DROP TRIGGER IF EXISTS archive_fts_au;
        DROP TABLE IF EXISTS archive_fts;
        DROP TABLE IF EXISTS archive_fts_map;
        DROP TABLE IF EXISTS fts_version;
    """)
    LOG.info("archive full-text index downgraded (bigram triggers removed)")


def rebuild(db):
    """從 archive 重建 bigram FTS5 全文索引與映射表（索引本身不用備份）。"""
    _register_udf(db)
    with db:
        db.execute("DELETE FROM archive_fts")
        db.execute("DELETE FROM archive_fts_map")
        for msg_id, content in db.execute("SELECT msg_id, content FROM archive").fetchall():
            fts_id = db.execute(
                "INSERT INTO archive_fts(content_idx, msg_id) VALUES (?, ?)",
                (tokenize_zh_bigram(content), msg_id),
            ).lastrowid
            db.execute("INSERT OR REPLACE INTO archive_fts_map(msg_id, fts_id) VALUES (?, ?)", (msg_id, fts_id))
        db.execute("INSERT OR REPLACE INTO fts_version (id, tokenizer) VALUES (1, ?)", (TOKENIZER_VERSION,))
    LOG.info("archive full-text index rebuilt")


def _hit(content, terms, width):
    """挑覆蓋最多不同查詢詞（同分取最早位置）的視窗，讓 >600 字長訊後段的稀有詞命中也看得見。

    命中位置排序後用雙指標滑動視窗一次掃過（O(n log n)），結果和逐一重算的舊寫法相同。"""
    norm = normalize_zh(content)
    norm_terms = []
    for t in terms:
        nt = normalize_zh(t)
        if nt and nt not in norm_terms:
            norm_terms.append(nt)
    hits = []
    for idx, nt in enumerate(norm_terms):
        start_from = 0
        while True:
            pos = norm.find(nt, start_from)
            if pos < 0:
                break
            hits.append((pos, idx))
            start_from = pos + 1
    if not hits:
        return content[:width]
    hits.sort()
    left_pad = width // 3
    counts, distinct = {}, 0
    left = right = 0
    best_pos, best_cov = hits[0][0], -1
    for pos, _ in hits:  # 視窗左右界都只往右移
        lo = max(0, pos - left_pad)
        hi = lo + width
        while right < len(hits) and hits[right][0] < hi:
            idx = hits[right][1]
            counts[idx] = counts.get(idx, 0) + 1
            distinct += counts[idx] == 1
            right += 1
        while left < right and hits[left][0] < lo:
            idx = hits[left][1]
            counts[idx] -= 1
            distinct -= counts[idx] == 0
            left += 1
        if distinct > best_cov:
            best_cov, best_pos = distinct, pos
    start = max(0, best_pos - left_pad)
    return content[start:start + width]


def search(db, query, limit=20, width=240):
    """全文找封存原文：[{msg_id, chat_id, role, ts, text}]，新的在前。≥2 字詞全走 bigram FTS5，僅單漢字走 LIKE。"""
    terms = [t for t in SPLIT.split(query or "") if t][:8]
    if not terms:
        return []
    where, args, fts_phrases, hit_terms = [], [], [], []
    for t in terms:
        norm_t = normalize_zh(t)
        if len(norm_t) == 1 and _SINGLE_CJK.fullmatch(norm_t):
            forms = variants(t)
            where.append("(" + " OR ".join("a.content LIKE ? ESCAPE '\\'" for _ in forms) + ")")
            args.extend("%" + re.sub(r"([%_\\])", r"\\\1", v) + "%" for v in forms)
            hit_terms.extend(forms)
        else:
            toks = bigram_tokens(t)
            if not toks:
                continue
            phrase = " ".join(toks)
            fts_phrases.append(f'"{phrase}"')
            hit_terms.append(t)
            hit_terms.extend(variants(t))
    if not fts_phrases and not where:
        return []
    if fts_phrases:
        check_version(db)
        where.insert(0, "archive_fts MATCH ?")
        args.insert(0, " AND ".join(fts_phrases))
    rows = db.execute(
        "SELECT a.msg_id, a.chat_id, a.role, a.ts, a.content FROM archive_fts f JOIN archive a ON a.msg_id = f.msg_id "
        f"WHERE {' AND '.join(where)} ORDER BY a.ts DESC LIMIT ?", (*args, int(limit))).fetchall()
    return [{"msg_id": r[0], "chat_id": r[1], "role": r[2], "ts": r[3], "text": _hit(r[4], hit_terms, width)}
            for r in rows]


ALIASES = (("台", "臺"),)  # 異體字：相容舊呼叫端；FTS 索引本身已全面折疊


def variants(term):
    """一個詞的異體寫法（含原詞）：台北 → [台北, 臺北]；台中臺南 → 四種組合裡的前幾種。"""
    forms = [term]
    for pair in ALIASES:
        for a in pair:
            for b in pair:
                if a != b:
                    forms += [f.replace(a, b) for f in forms if a in f]
    return list(dict.fromkeys(forms))[:4]


_CJK3 = re.compile(r"[㐀-鿿豈-﫿]{3,}")  # 相容舊符號引用


def user_lines_scored(db, text, limit=12):
    """封存裡他自己說過、命中 bigram/英數詞的話（bm25 排序）：[(msg_id, ts, content, bm25_pos)]。"""
    grams = query_tokens(text, limit=32)
    if not grams:
        return []
    if all(len(g) == 1 and not g.isascii() for g in grams):
        # 索引只存孤立單字，連在詞裡的單字（「我家的貓」的貓）FTS 找不到，改用 LIKE 掃他的原話
        chars = single_char_terms(grams)[:4]
        if not chars:
            return []
        forms = [f for ch in chars for f in char_forms(ch)]
        rows = db.execute(
            "SELECT msg_id, ts, content FROM archive WHERE role = 'user' AND ("
            + " OR ".join("content LIKE ?" for _ in forms) + ") ORDER BY ts DESC LIMIT ?",
            (*(f"%{f}%" for f in forms), int(limit))).fetchall()
        return [(r[0], r[1], r[2], 1.0) for r in rows]
    check_version(db)
    rows = db.execute(
        "SELECT a.msg_id, a.ts, a.content, -bm25(archive_fts) FROM archive_fts f JOIN archive a ON a.msg_id = f.msg_id "
        "WHERE archive_fts MATCH ? AND a.role = 'user' ORDER BY bm25(archive_fts) LIMIT ?",
        (" OR ".join(f'"{g}"' for g in grams), int(limit))).fetchall()
    return [(r[0], r[1], r[2], max(0.0, float(r[3] or 0.0))) for r in rows]


def user_lines(db, text, limit=12):
    """封存裡他自己說過、跟這段文字共用雙字片段或英數詞的話（任一命中，bm25 排序）：[(msg_id, ts, content)]。"""
    return [(r[0], r[1], r[2]) for r in user_lines_scored(db, text, limit)]


def support(db, sentence, limit=12):
    """一句講到過去的回覆，在封存裡找他自己說過、可能撐得住它的原話。"""
    return [row[2][:2000] for row in user_lines(db, sentence, limit) if row[2]]


# ---- 有效區間與出處 ------------------------------------------------------------
def _current(db, memory_id):
    row = db.execute("SELECT version FROM memory_validity WHERE memory_id=? AND invalid_at IS NULL "
                     "ORDER BY version DESC LIMIT 1", (memory_id,)).fetchone()
    return row[0] if row else None


def _version(db, memory_id, content, valid_from):
    return db.execute("INSERT INTO memory_validity (memory_id, content, valid_from) VALUES (?, ?, ?)",
                      (memory_id, content, int(valid_from))).lastrowid


def _source(db, memory_id, version, source, label, now):
    """source＝review 帶來的原話資訊；沒有就記成這次寫入的來源（consolidate、undo、manual…）或無出處。"""
    info = source if isinstance(source, dict) else {}
    msg_id = info.get("msg_id")
    chat = db.execute("SELECT chat_id FROM archive WHERE msg_id=?", (msg_id,)).fetchone() if msg_id else None
    speaker = info.get("speaker") or ("system" if label and label != "review" else "none")
    row_id = db.execute("INSERT INTO memory_source (memory_id, version, evidence, said_at, channel, chat_id, msg_id, "
                        "speaker, ts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (memory_id, version, (info.get("evidence") or None), info.get("said_at"),
                         info.get("channel") or (label or None), info.get("chat_id") or (chat[0] if chat else None),
                         msg_id, speaker, int(now))).lastrowid
    extra = {k: info[k] for k in ("basis", "corrected_by_bot", "bot_evidence") if info.get(k)}
    if extra:  # 只有雙邊抽取開著時才會帶；沒帶就是欄位預設值（stated／0／空）
        if "corrected_by_bot" in extra:
            extra["corrected_by_bot"] = 1
        db.execute(f"UPDATE memory_source SET {', '.join(f'{k}=?' for k in extra)} WHERE id=?", (*extra.values(), row_id))


def track(db, op, memory_id, before, after, *, source=None, label="", now=None, reason=None):
    """記憶寫入只有三種：新增、更新、刪除（使用者明說／整理／手動標失效）。呼叫端已經在交易裡。"""
    if not memory_id:
        return
    now = int(now or time.time())
    current = _current(db, memory_id)
    if op == "add":
        version = _version(db, memory_id, after, now)
        if current is not None:
            db.execute("UPDATE memory_validity SET invalid_at=?, superseded_by=?, reason=? "
                       "WHERE memory_id=? AND invalid_at IS NULL AND version != ?",
                       (now, version, reason or label or "add", memory_id, version))
        _source(db, memory_id, version, source, label, now)
    elif op == "update":
        if current is None and before is not None:  # 沒有出處表之前就有的記憶：補一筆舊版本（無出處）再讓它失效
            current = _version(db, memory_id, before, now)
            _source(db, memory_id, current, None, "", now)
        version = _version(db, memory_id, after, now)
        if current is not None:
            db.execute("UPDATE memory_validity SET invalid_at=?, superseded_by=?, reason=? WHERE version=?",
                       (now, version, reason or label or "update", current))
        _source(db, memory_id, version, source, label, now)
    elif op == "delete":
        if current is None and before is not None:  # 沒有出處表之前就有的記憶被刪：先補一筆舊版本，原文才留得住
            current = _version(db, memory_id, before, now)
            _source(db, memory_id, current, None, "", now)
        if current is None:
            return
        db.execute("UPDATE memory_validity SET invalid_at=?, reason=? WHERE version=?",
                   (now, reason or (f"deleted:{label}" if label else "deleted"), current))


def mark_unsourced(db, memories, now=None):
    """還沒有任何版本紀錄的記憶（之前存的）：開始有效時間用建立時間，出處標「無出處」，不回填、不猜。"""
    known = {row[0] for row in db.execute("SELECT DISTINCT memory_id FROM memory_validity")}
    fresh = [m for m in memories or [] if m.get("id") and m["id"] not in known]
    if not fresh:
        return 0
    now = int(now or time.time())
    with db:
        for memory in fresh:
            version = _version(db, memory["id"], memory.get("content"), memory.get("created_at") or now)
            _source(db, memory["id"], version, None, "", now)
    return len(fresh)


def history(db, memory_id):
    """一條記憶的全部版本（舊到新），每個版本附出處。"""
    versions = db.execute("SELECT version, content, valid_from, invalid_at, superseded_by, reason FROM memory_validity "
                          "WHERE memory_id=? ORDER BY version", (memory_id,)).fetchall()
    out = []
    for version, content, start, end, newer, reason in versions:
        sources = db.execute("SELECT evidence, said_at, channel, chat_id, msg_id, speaker FROM memory_source "
                             "WHERE version=? ORDER BY id", (version,)).fetchall()
        out.append({"version": version, "content": content, "valid_from": start, "invalid_at": end,
                    "superseded_by": newer, "reason": reason,
                    "sources": [dict(zip(("evidence", "said_at", "channel", "chat_id", "msg_id", "speaker"), s))
                                for s in sources]})
    return out


def invalid_facts(db, limit=-1):
    """已失效的舊版本內容（只能支持「以前…」，不能支持現在式）。
    預設不設上限（-1）：能記就記，失效很久的舊版本一樣查得到，不因為新的太多就被擠掉。
    標成錯的和當初記錯、他更正過的不算：
    那是從來沒發生過的事，連「以前」都不能支持。"""
    return [row[0] for row in db.execute(
        "SELECT content FROM memory_validity WHERE invalid_at IS NOT NULL AND content IS NOT NULL "
        "AND COALESCE(reason, '') NOT LIKE 'wrong:%' AND COALESCE(reason, '') != 'mistake' ORDER BY invalid_at DESC LIMIT ?", (int(limit),))]


def past_versions(db, limit=-1):
    """被改口或整理取代、或在設定頁手動標失效的舊說法 [(content, valid_from, invalid_at)]，新失效的在前。
    使用者明說要刪的、當初就記錯的（mistake）不在裡面（不再帶回來，原文在 history）。預設不設上限：失效多久都撈得到（不模擬遺忘）。"""
    return db.execute(
        "SELECT content, valid_from, invalid_at FROM memory_validity WHERE invalid_at IS NOT NULL "
        "AND content IS NOT NULL AND COALESCE(reason, '') != 'mistake' AND (superseded_by IS NOT NULL OR reason IN ('deleted:consolidate', 'invalid:panel')) "
        "AND memory_id NOT IN (SELECT memory_id FROM memory_validity WHERE memory_id IS NOT NULL "
        "AND reason IN ('deleted:panel', 'deleted:forget', 'deleted:user')) "
        "ORDER BY invalid_at DESC LIMIT ?", (int(limit),)).fetchall()


def dup_contents(db):
    """加出處合併掉的那條（reason=dup）的內容；跟保留的那條一字不差，past_block 不能把它標成「已經不是這樣」。"""
    return {row[0] for row in db.execute("SELECT content FROM memory_validity WHERE reason='dup' AND invalid_at IS NOT NULL "
                                         "AND content IS NOT NULL")}


def supersede(db, memory_id, by_memory_id):
    """整理時被合併掉的那條：最後一個失效版本指向取代它的那條的現行版本（原文和出處都留著）。"""
    newer = _current(db, by_memory_id)
    if newer is None:
        return
    db.execute("UPDATE memory_validity SET superseded_by=? WHERE version=(SELECT MAX(version) FROM memory_validity "
               "WHERE memory_id=? AND invalid_at IS NOT NULL AND COALESCE(reason, '') != 'late') "
               "AND superseded_by IS NULL", (newer, memory_id))


def source_levels(db):
    """每條記憶現行版本的出處程度 {memory_id: 2 有原話或他自己寫／叫夥伴記住的；1 只有系統摘要（整理、還原）；0 沒有出處}。"""
    return dict(db.execute(
        "SELECT v.memory_id, MAX(CASE WHEN s.evidence IS NOT NULL AND s.evidence != '' THEN 2 "
        "WHEN s.channel IN ('panel', 'manual') THEN 2 WHEN s.speaker IS NOT NULL AND s.speaker != 'none' THEN 1 "
        "ELSE 0 END) FROM memory_validity v LEFT JOIN memory_source s ON s.version = v.version "
        "WHERE v.invalid_at IS NULL GROUP BY v.memory_id").fetchall())


def evidence_of(db, memory_id):
    """一條記憶現行版本最近一筆原話（沒有就 None）。"""
    row = db.execute("SELECT s.evidence FROM memory_validity v JOIN memory_source s ON s.version = v.version "
                     "WHERE v.memory_id=? AND v.invalid_at IS NULL AND s.evidence IS NOT NULL AND s.evidence != '' "
                     "ORDER BY s.id DESC LIMIT 1", (memory_id,)).fetchone()
    return row[0] if row else None


# ---- 犯過的錯 ------------------------------------------------------------------
def log_error(db, kind, wrong, right, evidence=None, msg_id=None, said_at=None, now=None):
    """記一筆被他更正的錯；同一句更正（正確內容＋原話）只記一次。回傳是否新增。"""
    if not isinstance(right, str) or not right.strip():
        return False
    with db:
        cursor = db.execute(
            "INSERT OR IGNORE INTO errors_log (ts, kind, wrong, right, evidence, msg_id, said_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(now or time.time()), str(kind or "fact")[:20], (wrong or "").strip()[:300] or None,
             right.strip()[:300], (evidence or "").strip()[:300] or None, msg_id, said_at))
    return cursor.rowcount > 0


def recent_errors(db, limit=20):
    rows = db.execute("SELECT id, ts, kind, wrong, right, evidence FROM errors_log ORDER BY id DESC LIMIT ?",
                      (int(limit),)).fetchall()
    return [dict(zip(("id", "ts", "kind", "wrong", "right", "evidence"), row)) for row in rows]


def _loads(text):
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


# ---- 寫入的 outbox--------------------------------
# 先記一筆「要寫」（op_id），寫進記憶庫成功後補上記憶 id、標 sent，出處和有效區間記好才標 committed。
# 遠端寫成功但回應掉了、或寫完還沒記出處就重啟：下一次寫入前對帳（line_memory.reconcile_outbox）。
OUTBOX_KEYS = ("op_id", "ts", "state", "op", "memory_id", "content", "type", "path", "before", "label", "importance",
               "source", "said_at", "done_at")


def outbox_begin(db, op, content, memory_type, path, *, memory_id=None, before=None, label="review",
                 importance=None, source=None, now=None):
    op_id = uuid.uuid4().hex
    info = source if isinstance(source, dict) else None
    with db:
        db.execute("INSERT INTO memory_outbox (op_id, ts, state, op, memory_id, content, type, path, before, label, "
                   "importance, source, said_at) VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (op_id, int(now or time.time()), op, memory_id, content, memory_type, path, before, label,
                    importance, json.dumps(info, ensure_ascii=False) if info else None,
                    (info or {}).get("said_at")))
    return op_id


def outbox_mark(db, op_id, state, memory_id=None, now=None):
    with db:
        db.execute("UPDATE memory_outbox SET state=?, memory_id=COALESCE(?, memory_id), done_at=? WHERE op_id=?",
                   (state, memory_id, None if state == "sent" else int(now or time.time()), op_id))


def outbox_open(db):
    """還沒收尾的寫入（pending＝不知道遠端有沒有寫成、sent＝寫成了但出處還沒記），舊的在前。"""
    rows = db.execute(f"SELECT {', '.join(OUTBOX_KEYS)} FROM memory_outbox WHERE state IN ('pending', 'sent') "
                      "ORDER BY ts, rowid").fetchall()
    out = []
    for row in rows:
        item = dict(zip(OUTBOX_KEYS, row))
        item["source"] = _loads(item["source"])
        out.append(item)
    return out


def outbox_counts(db):
    return dict(db.execute("SELECT state, COUNT(*) FROM memory_outbox GROUP BY state").fetchall())


def sourced_ids(db):
    """有真正出處（不是「無出處」）的記憶 id：對帳時不能拿去認領。"""
    return {row[0] for row in db.execute("SELECT DISTINCT memory_id FROM memory_source WHERE speaker != 'none'")}


def attach_source(db, memory_id, content, source, label, now=None):
    """這條已經有一個「無出處」的現行版本（設定頁打開時先被 mark_unsourced 標了）而且內容一樣：把出處掛上去。"""
    row = db.execute("SELECT version, content FROM memory_validity WHERE memory_id=? AND invalid_at IS NULL "
                     "ORDER BY version DESC LIMIT 1", (memory_id,)).fetchone()
    if not row or row[1] != content:
        return False
    with db:
        _source(db, memory_id, row[0], source, label, int(now or time.time()))
    return True


# ---- 寫入前檢查擋下的（不注入，看得到，可以手動記下或丟掉）------------------------
def hold(db, content, memory_type, path, reason, *, importance=None, source=None, now=None):
    """同一句已經在待確認裡就不重複放。回傳 id（重複時回 None）。
    同一句在「過期的」清單裡：他又說了一次，搬回待確認（時間改成這次），不另放一筆。"""
    if db.execute("SELECT 1 FROM memory_pending WHERE content=? AND state='held'", (content,)).fetchone():
        return None
    stamp = int(now or time.time())
    old = db.execute("SELECT id FROM memory_pending WHERE content=? AND state='expired' ORDER BY id DESC LIMIT 1",
                     (content,)).fetchone()
    if old:
        with db:
            db.execute("UPDATE memory_pending SET state='held', ts=? WHERE id=?", (stamp, old[0]))
        return None
    with db:
        return db.execute("INSERT INTO memory_pending (ts, content, type, path, reason, importance, source) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (stamp, content, memory_type, path, reason, importance,
                           json.dumps(source, ensure_ascii=False) if isinstance(source, dict) else None)).lastrowid


PENDING_STATES = ("held", "expired")  # 待確認／過期的：兩種都還能按「記下」或「丟掉」


def held(db, limit=50, state="held"):
    """state＝held（待確認）或 expired（放太久沒處理、移到「過期的」清單，紀錄照留）。"""
    rows = db.execute("SELECT id, ts, content, type, path, reason, importance, source, state FROM memory_pending "
                      "WHERE state=? ORDER BY id DESC LIMIT ?", (state, int(limit))).fetchall()
    out = []
    for row in rows:
        item = dict(zip(("id", "ts", "content", "type", "path", "reason", "importance", "source", "state"), row))
        item["source"] = _loads(item["source"])
        out.append(item)
    return out


def expire_held(db, days, now=None):
    """待確認放超過 days 天沒處理的移到「過期的」清單（state='expired'）。不刪（不模擬遺忘）：
    設定頁照樣看得到、照樣能按記下。回傳移了幾筆。"""
    cutoff = int((now or time.time()) - max(1, int(days)) * 86400)
    with db:
        return db.execute("UPDATE memory_pending SET state='expired' WHERE state='held' AND ts < ?",
                          (cutoff,)).rowcount


def settle_held(db, held_id, state):
    """state＝kept（他按了記下）／dropped（丟掉）。待確認和過期的都能處理。回傳那一筆（state 是原本的）或 None。"""
    row = db.execute("SELECT id, ts, content, type, path, reason, importance, source, state FROM memory_pending "
                     f"WHERE id=? AND state IN ({','.join('?' * len(PENDING_STATES))})",
                     (int(held_id), *PENDING_STATES)).fetchone()
    item = None
    if row:
        item = dict(zip(("id", "ts", "content", "type", "path", "reason", "importance", "source", "state"), row))
        item["source"] = _loads(item["source"])
        with db:
            db.execute("UPDATE memory_pending SET state=? WHERE id=?", (state, int(held_id)))
    return item


# ---- 晚到的寫入不能讓舊事實復活-----------------------------
def _grams(text):
    body = "".join(c for c in (text or "").casefold() if c.isalnum())
    return {body[i:i + 2] for i in range(len(body) - 1)}


def resurrects(db, content, said_at, overlap=None):
    """這條候選是在某個舊版本「失效之前」說的，而且內容就是那個舊版本：寫進去等於把改口前的事實復活。"""
    if not said_at or not content:
        return False
    if overlap is None:
        overlap = line_memcheck.number("resurrect_pct") / 100.0
    mine = _grams(content)
    if not mine:
        return False
    # 失效的時間點用「讓它失效的那句話」說的時間；沒有原話時間（整理、設定頁）才用失效時間
    for old, ended, newer in db.execute(
            "SELECT content, invalid_at, superseded_by FROM memory_validity WHERE invalid_at IS NOT NULL "
            "AND content IS NOT NULL AND invalid_at > ?", (int(said_at),)):
        when = (_said_of(db, newer) if newer else None) or ended
        if when <= int(said_at):
            continue
        if line_memcheck.negation_flipped(old, content):
            continue
        theirs = _grams(old)
        if theirs and len(mine & theirs) / max(1, min(len(mine), len(theirs))) >= overlap:
            return True
    return False


def _said_of(db, version):
    row = db.execute("SELECT MAX(said_at) FROM memory_source WHERE version=?", (version,)).fetchone()
    return row[0] if row and row[0] else None


def add_late(db, memory_id, content, source, now=None):
    """晚到的舊消息——原話比這條記憶現行版本的原話還早。不改現行版本，只補一個「已經失效」的舊版本：
    生效＝那句原話的時間，失效＝現行版本原話的時間，指向現行版本（reason='late'），原話留在出處。
    對標 Graphiti 的 expire-on-arrival：新進來的邊如果比既有的事實舊，進來時就直接標失效。
    同一句（同內容、同原話時間）已經記過就不再記。回傳新版本號或 None。"""
    said_at = (source or {}).get("said_at")
    if not memory_id or not content or not said_at:
        return None
    row = db.execute("SELECT version, valid_from FROM memory_validity WHERE memory_id=? AND invalid_at IS NULL "
                     "ORDER BY version DESC LIMIT 1", (memory_id,)).fetchone()
    if not row:
        return None
    current, start = row
    if db.execute("SELECT 1 FROM memory_validity WHERE memory_id=? AND reason='late' AND content=? AND valid_from=?",
                  (memory_id, content, int(said_at))).fetchone():
        return None
    ended = _said_of(db, current) or start
    now = int(now or time.time())
    with db:
        version = db.execute("INSERT INTO memory_validity (memory_id, content, valid_from, invalid_at, superseded_by, "
                             "reason) VALUES (?, ?, ?, ?, ?, 'late')",
                             (memory_id, content, int(said_at), int(ended), current)).lastrowid
        _source(db, memory_id, version, source, "review", now)
    return version


def newer_than(db, memory_id, said_at):
    """這條記憶的現行版本是在這句原話之後才說的（或之後在設定頁改的）：用舊原話去更新它會倒退。
    比的是現行版本的原話時間；沒有原話時間（設定頁、整理）才用它生效的時間。"""
    if not said_at or not memory_id:
        return False
    row = db.execute("SELECT version, valid_from FROM memory_validity WHERE memory_id=? AND invalid_at IS NULL "
                     "ORDER BY version DESC LIMIT 1", (memory_id,)).fetchone()
    if not row:
        return False
    when = _said_of(db, row[0]) or row[1]
    return bool(when and when > int(said_at))


# ---- 在 Open WebUI 網頁上直接改的（還接著的時候）-----------------------------
EXTERNAL = {"speaker": "none", "channel": "openwebui"}


def reconcile_external(db, memories, now=None):
    """只改 bridge 自己的出處表，不動記憶庫：
    - 內容跟出處表的現行版本不一樣：舊版本標失效（reason＝external），新內容記成新版本、出處「無出處（外部編輯）」。
    - 出處表有、記憶庫已經沒有：標成 deleted:external。
    還在 outbox 裡沒收尾的（正在寫的）先不看。讀到空清單時不動（避免讀取失敗被當成全部刪光）。
    回傳 {"edited": n, "deleted": n}。"""
    if not memories:
        return {"edited": 0, "deleted": 0}
    busy = {row[0] for row in db.execute("SELECT memory_id FROM memory_outbox WHERE state IN ('pending', 'sent') "
                                         "AND memory_id IS NOT NULL")}
    current = dict(db.execute("SELECT memory_id, content FROM memory_validity WHERE invalid_at IS NULL").fetchall())
    live = {str(m.get("id")): m for m in memories if m.get("id")}
    now = int(now or time.time())
    edited = deleted = 0
    with db:
        for memory_id, memory in live.items():
            if memory_id in busy or memory_id not in current:
                continue
            if (memory.get("content") or "") != (current[memory_id] or ""):
                track(db, "update", memory_id, current[memory_id], memory.get("content"), source=dict(EXTERNAL),
                      label="external", now=now)
                edited += 1
        for memory_id in current:
            if memory_id not in live and memory_id not in busy:
                track(db, "delete", memory_id, current[memory_id], None, label="external", now=now)
                deleted += 1
    if edited or deleted:
        LOG.info("external memory edits recorded: %d edited, %d removed", edited, deleted)
    return {"edited": edited, "deleted": deleted}


# ---- 事件日期與種類（選填）---------------------------------------
def set_meta(db, memory_id, fact_kind=None, event_date=None, now=None):
    if not memory_id or not (fact_kind or event_date):
        return
    with db:
        db.execute("INSERT OR REPLACE INTO memory_meta (memory_id, fact_kind, event_date, ts) VALUES (?, ?, ?, ?)",
                   (memory_id, fact_kind, event_date, int(now or time.time())))


def meta(db):
    return {row[0]: {"fact_kind": row[1], "event_date": row[2]}
            for row in db.execute("SELECT memory_id, fact_kind, event_date FROM memory_meta")}
