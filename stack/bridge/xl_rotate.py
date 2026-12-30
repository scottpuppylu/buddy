"""xl-host 的會話換代。

一個大腦的會話（例如他的主會話 ob-xl-main）用久了會越來越長、越來越貴，也會帶著過時的東西，
所以要換下一代（ob-xl-main → ob-xl-main-1 → …）。分兩種：
  該換了，等安靜（due）：上下文到 ob_rotate_input、人設檔變了、停機超過 10 分鐘、她去睡了（daily）。
    聊到一半不換；安靜滿 ob_rotate_quiet 分鐘（或她去睡）由 xl_host 背景請她寫好便條（ready），下一句直接用新的。
  這一句之前就要換（reason）：便條已經備好、他打 /new、退回、上一輪被中斷、或上下文到 ob_rotate_hard
    （讀了大檔之後常這樣）。

換代後的第一輪帶一次（take_handoff）：
  - 她自己寫的一段話（xl_host 在換之前請她寫，原文存 xl_handoff；沒寫成就沒有）。
  - 前面聊的原話照抄（xl_shared.recent：最後一整段聊天、最少 ob_rotate_rounds 輪），由 xl_host 交進來。
    不說她換了對話、不說前面幾輪、不教她怎麼用；只講這裡只是一部分、更早的查得到（事實）。
  - 上一輪被長輸入守門擋掉、又沒當場重送：補一行「剛剛那則訊息：他其實講完了，是你沒接到」＋開頭 ob_handoff_missed 字。
便條再加一段【上一段你做過的事】：他叫她做的事、她實際叫過的工具（指令／路徑開頭、成功與否）、
她最後回了什麼開頭。只有這裡列的才算她做過；沒有工具紀錄的那件明寫「還沒動手」。每次換代的原因、門檻、實際值
記進 xl_rotation_log（sqlite，留最近 ROTATION_LOG_KEEP 筆）。
「想不起來先找，找過沒有才說忘了」寫在人設一次。
退回（xl_selfrestore）後的強制換代原因是 restore（force()）；原話紀錄每句帶 request id 和時間
（Said），臨時會話寫便條時退回時間點之後的那段不放。

抄誰：
- xiaokeai（Apache-2.0，Copyright 2026 xiaoke.ai contributors）
  companion/backend/app/modules/harness/service.py：CUT_AFTER_TURNS=36、should_cut、identity＝穩定前綴的 sha256、
  session_label＝gen<=0 用原名、否則「原名-代數」。
  companion/backend/app/modules/harness/memory.py：estimate_tokens＝(UTF-8 位元組+1)//2。

- dsh-session-continuity 0.3.2（MIT）index.js renderPointer：開頭「背景，和當前請求無關就忽略」、最後一句用
  「用戶最後說」＋位元組上限截斷 → 這裡的使用規則和「剛剛那則訊息…是你沒接到」那一行（它只在尾巴加「…」；
  這裡另外明寫「後面還有，這裡只抄開頭」，評語說只有「…」她會以為他沒講完）。
- OpenClaw（MIT）src/agents/embedded-agent-runner/run/overflow-context-recovery.ts：塞不下先救再重試同一輪；
  isCurrentAttemptReplaySafe：已經做過工具動作的那一輪不重播 → resend 和設定 ob_long_resend 的 no_tools。
  它是在原會話壓縮後重試；這裡不壓縮，直接換代（DSH 的會話已作廢）。
- dsh-wechat-bridge-enhanced（MIT）：自動換房帶最近 6 輪交接 → 只取他最後那篇被擋掉的長訊息開頭，不整輪搬。
- Letta（Apache-2.0）letta/agent.py：換上下文時留最近幾則原話、更早的用工具查 → 原話照抄＋「更早的查得到」。只抄做法。
- dsh-handoff-session（MIT，BlueOcean3214）：用上下文實際佔用比例決定要不要交接（不是累計用量），交接文件寫
  目標／現狀／已完成／待辦／關鍵檔案 → 換代門檻改看 context_peak、便條加工作紀錄（只抄做法，句子自己寫）。
- evidence-first（jinguanghai）：每輪記 tool/result、核對「做完了」的說法 → 工作紀錄只列真的叫過的工具，
  「沒紀錄卻說看完了」照送，下一則告訴她上一則沒有用工具。
- 停機太久換代、輸入太大換代、安靜時才換：自己寫（找過 OpenClaw、dsh-im 都只有輪數上限）。
"""
from __future__ import annotations

import collections
import datetime as _dt
import hashlib
import sqlite3
import threading
from pathlib import Path

DOWN_ROTATE = 600  # 停機超過 10 分鐘，重開後第一句換代
HISTORY_CAP = 80
# 【延續】的可調數字（設定頁 xl_host.SETTINGS 同名；cfg 讀不到時用這裡的預設）
KNOBS = {"ob_handoff_missed": 100, "ob_handoff_work": 16}
# 工作紀錄（便條的一段）。整段用【】開頭、條目是系統記的
# 她做的事要第一人稱、像她自己做的（不寫「系統」「交辦」），和 xl_work 的【剛說過】同一個口氣
WORK_LABEL = ("【上一段你做過的事】照實記下來的，不是他說的話。只有下面列的是你真的動手做過的（跑過的指令、讀過的檔），"
              "沒列到的就是還沒做；他問做到哪、看完了沒，就是這份；還沒做完的可以接著做。")
WORK_TURNS = 4           # 最多帶最近幾件
WORK_ASK_CHARS = 60      # 他那句帶開頭幾字
WORK_REPLY_CHARS = 60    # 她最後回的帶開頭幾字
WORK_BRIEF_CHARS = 90    # 一筆工具紀錄的指令／路徑帶幾字
# 舊會話寫便條時，會話裡是她的原稿；送出前被改過（清理、簡轉繁、遮蔽）或整則沒送的那幾輪，
# 另附「他實際收到的」事實（最近幾則、各截幾字）。只是事實，不要求她怎麼寫。
EDITED_KEEP = 6
EDITED_RAW_CHARS = 24
EDITED_SENT_CHARS = 300
ROTATION_LOG_KEEP = 500
# 下面幾行是程式的說明（不是她的話，也不是他的話）
MARK = "【延續】"
WRITTEN = "（這是 {when}那段聊天寫的，裡面的「今天」「剛剛」是指{then}。）"  # 沒有日期，隔天對不上他說的「昨天」
NOTE_HEAD = "【你心裡掛著的】你自己寫的，照抄。"
NOTE_END = "（你寫的到這裡。）"  # 沒有收尾時，他接著打的那句會被看成留話的一部分
SAID_HEAD = "【前面聊的】你們的原話，照抄，舊的在前。這裡只是一部分，更早的 my_log 的 chat 看得到。"
SAID_END = "（前面聊的到這裡。）"
# 他打 /new 不抄原話：她眼前就完全看不出剛剛聊過，問起來以為他沒講過、也就沒去翻
SAID_APART = "【前面聊的】{when}你們來回 {n} 句，原話沒有抄在這裡，my_log 的 chat 看得到。"
REASONS = ("input", "full", "prefix", "daily", "down", "aborted", "manual", "long", "restore", "images", "pause")  # full＝到硬上限；images＝這一段裡有醒來時附的圖；pause＝「這段先不要記」關掉了
# 換代時舊會話已經不能用的原因（便條改在臨時會話寫）：被長輸入擋下、被中斷、退回後強制換代（舊會話裡有被退回的那段）
OLD_UNUSABLE = ("long", "aborted", "restore", "pause")
FORCED = ("manual", "restore")  # 這一代還沒聊過也照換
NOW = ("manual", "restore", "long", "pause")  # 記在 pending 的這幾種不等安靜
BED_QUIET = 300        # 她去睡了：他 5 分鐘沒說話就算聊完
DAILY_EVERY = 43200    # 一個晚上只因為去睡換一次
MISSED_CUT = "（後面還有，這裡只抄開頭）"  # 便條節錄有截掉時的明確標記
ROOT = Path(__file__).resolve().parents[2]


def estimate_tokens(text) -> int:
    return (len(str(text or "").encode("utf-8")) + 1) // 2


def prefix_identity(paths=None) -> str:
    """固定前綴的指紋：人設檔內容的 sha256（只讀、不改）。讀不到的檔不算。"""
    digest = hashlib.sha256()
    files = paths if paths is not None else sorted((ROOT / "stack").glob("persona*.md"))
    for path in files:
        try:
            digest.update(Path(path).read_bytes())
        except OSError:
            continue
    return digest.hexdigest()[:16]


def label(base, gen) -> str:
    return base if gen <= 0 else f"{base}-{gen}"


def context_size(result) -> int:
    """上一輪的上下文實際佔用。dsh_service 回 context_peak（單步送出的輸入＋快取最大值）就用它；
    舊服務沒有這欄：用總輸入 ÷ 步數估（每一步都會把整段上下文重讀一次，加總會隨工具步數倍增）。"""
    result = result if isinstance(result, dict) else {}
    peak = result.get("context_peak")
    if isinstance(peak, (int, float)) and not isinstance(peak, bool) and peak > 0:
        return int(peak)
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    total = _input_total(usage)
    steps = usage.get("steps")
    if isinstance(steps, (int, float)) and not isinstance(steps, bool) and steps > 1:
        return int(total // int(steps))
    return total


def _input_total(usage) -> int:
    usage = usage if isinstance(usage, dict) else {}
    total = 0
    # Anthropic／OpenAI 欄位名，加上 dsh_service /task 回的 input／cache_read／cache_write（探針查到線上只回後者）。
    for name in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "prompt_tokens",
                 "input", "cache_read", "cache_write"):
        value = usage.get(name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            total += int(value)
    return total


class Said(tuple):
    """原話紀錄的一筆：(role, text)，另外帶 rid（大腦 request id）和 at（時間）。和 tuple 一樣比對、拆開
    （`role, text = said`；舊的替身和測試照用），退回後寫便條時用 at 把退回時間點之後的那段拿掉。"""

    def __new__(cls, role, text, rid=None, at=None, n=0):
        obj = super().__new__(cls, (role, text))
        obj.rid, obj.at = rid, at
        obj.n = n  # 第幾筆（主腦和備援共用一條序號，排得出先後）
        return obj


class Rotation:
    """每個會話底名（base）一列狀態，存在 sqlite（xl_rotation 表；沒給 db 就只在記憶體）。
    表裡只有數字和時間，不存對話內容；延續記憶的原話只在記憶體（重開就沒了，那一次的交接便條就少帶一些）。"""

    seq = 0  # 原話紀錄的序號（所有 base 共用）

    def __init__(self, db=None, *, clock, cfg, prefix=None, lock=None):
        self.db, self.clock, self.cfg = db, clock, cfg
        self.prefix = prefix if prefix is not None else prefix_identity
        # xl_host 給它自己那一把：這裡拿著鎖還會叫 cfg（要主鎖），主程式拿著主鎖也會叫這裡。各用一把會互等
        self._lock = lock if lock is not None else threading.RLock()
        self.mem = {}
        self.history = collections.defaultdict(lambda: collections.deque(maxlen=HISTORY_CAP))
        self.handoff = {}  # base → 換代後第一輪要帶的便條（她自己寫的原文；帶過就清掉）
        self.note = {}  # base → 換代前 xl_host 請她寫好的便條（session() 換代時搬進 handoff）
        self.last_note = {}  # base → 上一次換代帶過的便條；新的一代第一輪就失敗、又要換時再帶一次
        self.forced = {}  # base → 退回後強制換代的 {change_id, to}（寫便條時 to 之後的原話不放）
        self.started = {}  # base → 這一代開始的時間（👎 事實只撈這一代的；只在記憶體）
        self.sent = {}  # base → 剛帶出去的【延續】全文（record 時從 prompt 拿掉，不讓它被當成他的話再撿一次）
        self.prepared = {}  # base → (代, 輪數, 原因)：安靜時便條已經備好，下一句就換（只在記憶體，重開就重新備）
        self.when = {}  # base → 換代前那一代是什麼時候聊的（WRITTEN 那行；只在記憶體）
        self.missed = {}  # base → 上一輪被長輸入守門擋掉、她沒回到的那篇（只在記憶體）
        self.log = collections.deque(maxlen=50)
        # 這一代做過的工作（他叫她做的事＋她實際叫過的工具），換代時變成便條的【上一段你做過的事】
        self.work = collections.defaultdict(lambda: collections.deque(maxlen=WORK_TURNS * 2))
        self.work_note = {}  # base → 換代後第一輪要帶的工作紀錄（帶過就清掉）
        self.evidence = {}  # base → 這一代有沒有工具紀錄（自己做過，或便條帶過來）；xl_host 出站檢查用
        # 這一代送出前被改過的那幾輪 (at, 原稿, 送出版或 "")；換代清掉，只在記憶體
        self.edited = collections.defaultdict(lambda: collections.deque(maxlen=EDITED_KEEP))
        # 主腦和備援各有自己的會話，這幾個讓她換過去、換回來都知道另一邊聊了什麼（只在記憶體）
        self.past = collections.defaultdict(lambda: collections.deque(maxlen=HISTORY_CAP))  # 換代前的原話
        self.heard = collections.defaultdict(lambda: collections.deque(maxlen=HISTORY_CAP))  # 這一代補過的另一邊原話
        self.told = {}  # base → 另一邊的原話補到第幾筆
        self.floor = {}  # base → 他打 /new 那時的序號：更早的不再補
        if db is not None:
            with self._lock:
                db.execute("CREATE TABLE IF NOT EXISTS xl_rotation (base TEXT PRIMARY KEY, gen INTEGER NOT NULL, "
                           "turns INTEGER NOT NULL, tokens INTEGER NOT NULL, prefix TEXT NOT NULL, "
                           "aborted INTEGER NOT NULL, last_input INTEGER NOT NULL, last_at REAL NOT NULL, "
                           "alive_at REAL NOT NULL, pending TEXT NOT NULL DEFAULT '')")
                # 換代表（原因、門檻、實際值）；只有數字和時間
                db.execute("CREATE TABLE IF NOT EXISTS xl_rotation_log (at REAL NOT NULL, base TEXT NOT NULL, "
                           "gen INTEGER NOT NULL, reason TEXT NOT NULL, threshold INTEGER, actual INTEGER)")
                db.commit()

    # --- 狀態存取 ---
    def _row(self, base):
        if self.db is None:
            return self.mem.get(base)
        row = self.db.execute("SELECT gen, turns, tokens, prefix, aborted, last_input, last_at, alive_at, pending "
                              "FROM xl_rotation WHERE base=?", (base,)).fetchone()
        if row is None:
            return None
        keys = ("gen", "turns", "tokens", "prefix", "aborted", "last_input", "last_at", "alive_at", "pending")
        return dict(zip(keys, row))

    def _save(self, base, row):
        if self.db is None:
            self.mem[base] = dict(row)
            return
        try:
            self.db.execute("INSERT OR REPLACE INTO xl_rotation VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (base, row["gen"], row["turns"], row["tokens"], row["prefix"], int(row["aborted"]),
                             row["last_input"], row["last_at"], row["alive_at"], row["pending"]))
            self.db.commit()
        except sqlite3.Error:
            self.mem[base] = dict(row)

    def _fresh(self, now):
        return {"gen": 0, "turns": 0, "tokens": 0, "prefix": self.prefix(), "aborted": 0, "last_input": 0,
                "last_at": 0.0, "alive_at": now, "pending": ""}

    # --- 啟動：停太久就記下「下一句換代」 ---
    def on_start(self):
        now = self.clock()
        with self._lock:
            bases = list(self.mem) if self.db is None else [
                r[0] for r in self.db.execute("SELECT base FROM xl_rotation").fetchall()]
            for base in bases:
                row = self._row(base)
                if row and row["alive_at"] and now - row["alive_at"] > DOWN_ROTATE and row["turns"] > 0:
                    row["pending"] = row["pending"] or "down"
                row["alive_at"] = now
                self._save(base, row)

    def alive(self):
        """背景每分鐘叫一次：記下「還活著」的時間（停機多久就靠它算）。"""
        now = self.clock()
        with self._lock:
            if self.db is None:
                for row in self.mem.values():
                    row["alive_at"] = now
                return
            try:
                self.db.execute("UPDATE xl_rotation SET alive_at=?", (now,))
                self.db.commit()
            except sqlite3.Error:
                pass

    # --- 判斷 ---
    def _limit(self, name):
        """換代門檻（ob_rotate_input／ob_rotate_hard）：設定頁的值。"""
        return int(self.cfg(name))

    def reason(self, base, now=None):
        """這一句之前就要換嗎？回傳原因（REASONS 之一）或 None。聊到一半只有真的不能再等的才換。"""
        with self._lock:
            row = self._row(base)
            if row is None or row["turns"] <= 0:
                return row["pending"] if row and row["pending"] in FORCED else None
            if row["pending"] in NOW:
                return row["pending"]
            if row["aborted"]:
                return "aborted"
            ready = self.prepared.get(base)
            if ready and ready[:2] == (row["gen"], row["turns"]):
                return ready[2]
            if row["last_input"] >= self._limit("ob_rotate_hard"):
                return "full"
            return None

    def due(self, base, now=None, *, asleep=False):
        """安靜下來就該換嗎？（xl_host 背景每幾秒問一次；真的換要等 ready 之後的下一句。）回傳原因或 None。"""
        now = self.clock() if now is None else now
        with self._lock:
            row = self._row(base)
            if row is None or row["turns"] <= 0:
                return None
            ready = self.prepared.get(base)
            if ready and ready[:2] == (row["gen"], row["turns"]):
                return None  # 已經備好了
            if row["pending"] in FORCED:
                return row["pending"]  # 他打了 /new、或退回過：下一句就要換，先備好
            quiet = now - self.last_said(base)
            if asleep and quiet >= BED_QUIET and now - self._last_daily(base) > DAILY_EVERY:
                return "daily"
            if quiet < int(self.cfg("ob_rotate_quiet")) * 60:
                return None
            at_once = self.reason(base, now)
            if at_once or row["pending"]:
                return at_once or row["pending"]
            if row["last_input"] >= self._limit("ob_rotate_input"):
                return "input"
            return "prefix" if row["prefix"] != self.prefix() else None

    def ready(self, base, why, gen, turns):
        """便條備好了（或寫不成也算備好，原話照帶）：這段期間他沒有再說話才算數。回有沒有算數。"""
        with self._lock:
            row = self._row(base)
            if row is None or (row["gen"], row["turns"]) != (gen, turns):
                self.note.pop(base, None)  # 他又聊了：剛寫的那張已經舊了
                return False
            self.prepared[base] = (gen, turns, why)
            return True

    def is_ready(self, base):
        with self._lock:
            row, got = self._row(base), self.prepared.get(base)
            return bool(row and got and got[:2] == (row["gen"], row["turns"]))

    def bases(self):
        """有聊過的會話底名。"""
        with self._lock:
            if self.db is None:
                return list(self.mem)
            return [r[0] for r in self.db.execute("SELECT base FROM xl_rotation WHERE turns>0")]

    def kept(self, base):
        """換代前的原話（只在記憶體；xl_host 照抄原話時補交件匣還沒有的那幾句）。"""
        with self._lock:
            return list(self.past.get(base, ()))

    def at(self, base):
        """(第幾代, 這一代聊了幾輪)。"""
        with self._lock:
            row = self._row(base)
            return (row["gen"], row["turns"]) if row else (0, 0)

    def last_said(self, base):
        """他最後一次說話的時間（她自己醒來不算聊天）；重開過沒有原話就用這個會話最後一輪的時間。"""
        with self._lock:
            for said in reversed(self.history.get(base, ())):
                if said[0] == "user" and getattr(said, "at", None):
                    return said.at
            row = self._row(base)
            return float(row["last_at"]) if row else 0.0

    def last_input(self, base):
        with self._lock:
            row = self._row(base)
            return int(row["last_input"]) if row else 0

    def _last_daily(self, base):
        return max((r["at"] for r in self.rotations(50) if r["base"] == base and r["reason"] == "daily"), default=0.0)

    def session(self, base, now=None):
        """這一輪要用的會話 id；需要換代就在這裡換（並備好延續記憶，只給這一輪）。回傳 (session_id, 原因或 None)。"""
        now = self.clock() if now is None else now
        with self._lock:
            why = self.reason(base, now)
            row = self._row(base) or self._fresh(now)
            if why:
                threshold, actual = self._measure(base, why, row)
                self.handoff[base] = self._handoff_items(base, again=row["turns"] <= 1 and why not in FORCED)
                self.prepared.pop(base, None)
                until = (self.forced.pop(base, None) or {}).get("to")
                self.when[base] = written_line(self.gen_started_at(base), min(row["last_at"], until or row["last_at"]))
                self.past[base].extend(self.history[base])
                if until is not None:  # 退回：那之後的原話不留、也不補給另一邊
                    self.past[base] = collections.deque(
                        (s for s in self.past[base] if not _later(s, until)), maxlen=HISTORY_CAP)
                self.history[base].clear()
                self.heard[base].clear()
                self.started[base] = now
                self.work_note[base] = self.work_lines(base)
                self.evidence[base] = any(trace for _ask, trace, _reply in self.work[base])
                self.work[base].clear()
                self._edits(base).clear()
                row = {**self._fresh(now), "gen": row["gen"] + 1}
                entry = {"base": base, "gen": row["gen"], "reason": why, "at": now,
                         "threshold": threshold, "actual": actual}
                self.log.append(entry)
                self._log_rotation(entry)
            self._save(base, row)
            return label(base, row["gen"]), why

    def _handoff_items(self, base, again=False):
        """換代時要帶的：(她寫的便條原文或 "", 程式記的事實行[…])。便條由 set_note 先放好（xl_host 換代前請她寫）。"""
        note = str(self.note.pop(base, "") or "").strip() or (self.last_note.get(base, "") if again else "")
        self.last_note[base] = note
        facts = []
        missed_chars, missed = self.knob("ob_handoff_missed"), self.missed.pop(base, "")
        if missed and missed_chars:
            head = " ".join(missed.split())
            cut = len(head) > missed_chars
            quote = f"「{head[:missed_chars]}…」{MISSED_CUT}" if cut else f"「{head}」"
            facts.append(f"- 剛剛那則訊息：他其實講完了，是你沒接到。開頭是{quote}")
        return (note, facts) if note or facts else None

    def set_note(self, base, note):
        """xl_host 換代前請她寫好的便條（原文，不改寫）；下一次 session() 換代時帶進【延續】。"""
        with self._lock:
            if str(note or "").strip():
                self.note[base] = str(note)

    def force(self, base, change_id=None, to=None, why="restore"):
        """退回後強制換代（xl_selfrestore 立的 force_rotate 旗標，xl_host 讀）：下一輪就換，這一代沒聊過也換。
        舊會話裡有被退回的那段，便條改在臨時會話寫（OLD_UNUSABLE），to 之後的原話不放。
        why="pause"：「這段先不要記」關掉了，to＝打開的時間（pause_notes.refresh），做法一樣。"""
        now = self.clock()
        with self._lock:
            row = self._row(base) or self._fresh(now)
            row["pending"] = why
            self._save(base, row)
            self.forced[base] = {"change_id": change_id, "to": to}
            self.note.pop(base, None)  # 退回前寫好、還沒用的便條作廢
            self.handoff.pop(base, None)  # 已換代、還沒帶出去的便條也作廢（裡面可能有被退回的事）
            self.last_note.pop(base, None)
            self.prepared.pop(base, None)
            if why == "pause":
                self.missed.pop(base, None)  # 太長沒接到的那篇也是那段的

    def forced_info(self, base):
        with self._lock:
            return dict(self.forced.get(base) or {})

    def transcript(self, base):
        """這一代的原話紀錄（Said 的 list，舊的在前）；含中間由另一邊回、後來補給這個會話的那幾句。"""
        with self._lock:
            own, heard = list(self.history.get(base, ())), list(self.heard.get(base, ()))
            return sorted(heard + own, key=_nth) if heard else own

    def catch_up(self, base, other, *, whole=False, rid="", since=None):
        """另一邊（other）有、這個會話還沒看過的原話（Said，舊的在前）。rid＝現在這一則，不重複放。
        whole：這個會話是新開的、也沒有便條（備援）→ 兩邊 since 之後的原話都給。"""
        rid = str(rid or "")
        with self._lock:
            after = max(self.floor.get(base, 0), self.floor.get(other, 0))
            if not whole:
                after = max(after, self.told.get(base, 0))
            pool = [s for name in ((other, base) if whole else (other,))
                    for s in (*self.past.get(name, ()), *self.history.get(name, ()))
                    if s[0] != "wake" and not _later(s, (self.forced.get(name) or {}).get("to"))]
        out = []
        for said in sorted(pool, key=_nth):
            own = str(getattr(said, "rid", None) or "")
            if _nth(said) <= after or (rid and (own == rid or own.startswith(rid + "-"))):
                continue
            if whole and since is not None and (getattr(said, "at", None) or 0) < since:
                continue
            if not out or tuple(out[-1]) != tuple(said):  # 兩邊都沒回成的那句，兩邊各記了一次
                out.append(said)
        return out

    def caught_up(self, base, other, said, *, upto, move_work=False):
        """這一輪成功了：補過的算這個會話知道了。move_work＝換回主腦，備援期間做的事併進主腦這一代的工作紀錄。"""
        with self._lock:
            self.told[base] = max(upto, self.told.get(base, 0))
            self.heard[base].extend(said)
            if self.evidence.get(other):
                self.evidence[base] = True
            if move_work and self.work.get(other):
                self.work[base].extendleft(reversed(self.work[other]))
                self.work[other].clear()

    def unsaid(self, base, rid):
        """這一則主腦沒回成、備援回了：主腦原話紀錄最後那句沒有回覆的拿掉（備援那邊有同一句和回覆，之後會補過來）。"""
        with self._lock:
            history = self.history.get(base)
            while history and history[-1][0] == "user" and str(getattr(history[-1], "rid", "") or "").startswith(str(rid)):
                history.pop()
            self.missed.pop(base, None)

    def part(self, base, other):
        """他打 /new：兩邊都從新的開始，之前的原話不再互相補。"""
        with self._lock:
            self.floor[base] = self.floor[other] = self.seq
            if self._row(other) is not None:
                self.request(other)

    def gen_started_at(self, base):
        """這一代開始的時間：換代時記的（重開過就看換代表）；沒換過就用原話紀錄最早那筆；都沒有回 None。"""
        with self._lock:
            if base in self.started:
                return self.started[base]
            row = self._row(base)
            for one in self.rotations(200) if row else ():
                if one["base"] == base and one["gen"] == row["gen"]:
                    return float(one["at"])
            stamps = [s.at for s in self.history.get(base, ()) if getattr(s, "at", None) is not None]
            return min(stamps) if stamps else None

    def take_handoff(self, base, said="", apart=""):
        """換代後第一輪要帶的（只給一次；之後回空字串）：她寫的一段、做過的事、前面聊的原話（said，xl_host 給）。
        原話放最後，緊接著就是他這句。apart：沒抄原話時，說有這一段、在哪裡看得到。"""
        with self._lock:
            items = self.handoff.pop(base, None)
            work, when = self.work_note.pop(base, None), self.when.pop(base, "")
            note, facts = items or ("", [])
            parts = []
            if note:
                parts.append("\n".join(x for x in (NOTE_HEAD, when, note, NOTE_END) if x))
            if work:
                parts.append("\n".join([WORK_LABEL] + work))
            if said:
                parts.append("\n".join([SAID_HEAD, said, SAID_END]))
            elif apart:
                parts.append(apart)
            if facts:  # 他剛剛那則她沒接到
                parts.append(("" if parts else "\n") + "\n".join(facts))
            text = MARK + "\n\n".join(parts) if parts else ""
            if text:
                self.sent[base] = text
            return text

    def _measure(self, base, why, row):
        """換代原因對應的（門檻, 實際值）；沒有數字可比的原因（prefix、daily、manual…）回 (None, None)。"""
        knob = {"input": "ob_rotate_input", "full": "ob_rotate_hard"}.get(why)
        if knob is None:
            return None, None
        try:
            threshold = self._limit(knob)
        except (TypeError, ValueError):
            threshold = None
        return threshold, int(row.get("last_input") or 0)

    def _log_rotation(self, entry):
        if self.db is None:
            return
        try:
            self.db.execute("INSERT INTO xl_rotation_log VALUES (?, ?, ?, ?, ?, ?)",
                            (entry["at"], entry["base"], entry["gen"], entry["reason"], entry["threshold"],
                             entry["actual"]))
            self.db.execute("DELETE FROM xl_rotation_log WHERE rowid NOT IN "
                            "(SELECT rowid FROM xl_rotation_log ORDER BY at DESC LIMIT ?)", (ROTATION_LOG_KEEP,))
            self.db.commit()
        except sqlite3.Error:
            pass

    def rotations(self, limit=20):
        """換代表（新的在前）：[{at, base, gen, reason, threshold, actual}]。沒有 db 就用記憶體的 log。"""
        keys = ("at", "base", "gen", "reason", "threshold", "actual")
        if self.db is not None:
            try:
                rows = self.db.execute("SELECT at, base, gen, reason, threshold, actual FROM xl_rotation_log "
                                       "ORDER BY at DESC LIMIT ?", (int(limit),)).fetchall()
                return [dict(zip(keys, row)) for row in rows]
            except sqlite3.Error:
                pass
        return [{key: item.get(key) for key in keys} for item in reversed(self.log)][:int(limit)]

    def note_work(self, base, prompt, result):
        """這一輪真的動過手（叫了記憶以外的工具）就記一筆：(他那句, 工具紀錄, 她回的開頭)。交代了還沒動手的，
        看便條裡的原話和她心裡掛著的事（聊完整理的「他交代的」），這裡不猜。"""
        result = result if isinstance(result, dict) else {}
        trace = [t for t in (result.get("trace") or ()) if isinstance(t, dict)
                 and not MEMORY_TOOL.search(str(t.get("tool") or ""))]
        if not trace:  # 舊服務沒有 trace：至少記工具名
            trace = [{"tool": str(name), "brief": "", "ok": None} for name in (result.get("tools_called") or ())
                     if isinstance(name, str) and not MEMORY_TOOL.search(name)]
        if not trace:
            return
        reply = str(result.get("text") or "") if result.get("ok") else ""
        with self._lock:
            self.work[base].append((_clip(prompt, WORK_ASK_CHARS), trace, _clip(reply, WORK_REPLY_CHARS)))
            self.evidence[base] = True

    def work_lines(self, base):
        """便條的工作紀錄條目（最近 WORK_TURNS 件、工具紀錄總共最多 ob_handoff_work 筆，舊的先丟）。"""
        limit = self.knob("ob_handoff_work")
        items = list(self.work.get(base, ()))[-WORK_TURNS:]
        if not items or limit <= 0:
            return []
        budget, out = limit, []
        for ask, trace, reply in reversed(items):
            shown = trace[-budget:] if budget > 0 else []
            budget -= len(shown)
            if shown:
                done = "；".join(_trace_line(t) for t in shown)
                skipped = len(trace) - len(shown)
                body = f"你實際做了 {len(trace)} 次：{done}" + (f"（前面還有 {skipped} 次沒列）" if skipped else "")
            else:
                body = f"你實際做了 {len(trace)} 次（太多沒列）"
            line = f"- 他要你：「{ask}」→ {body}"
            if reply:
                line += f"；你最後回：「{reply}」"
            out.append(line)
        return list(reversed(out))

    def request(self, base):
        """手動換代（他打 /new）：下一輪就換，不管聊了幾輪。"""
        now = self.clock()
        with self._lock:
            row = self._row(base) or self._fresh(now)
            row["pending"] = "manual"
            self._save(base, row)

    def drop_images(self, base):
        """這一段裡有醒來時附的圖：等安靜下來就換一段，圖不會跟著之後每一句重送。"""
        with self._lock:
            row = self._row(base)
            if row and not row["pending"]:
                row["pending"] = "images"
                self._save(base, row)

    def woke_since(self, base, noted=None) -> str:
        """他上一句之後，她自己醒來時最後寫的那段（他看不到）；沒有就空字串。剛重開過、手上沒有原話時問 noted(他上一句的時間)。"""
        with self._lock:
            history, row = list(self.history.get(base, ())), self._row(base)
        if history:
            for role, text in reversed(history):
                if role in ("wake", "user"):
                    return text if role == "wake" else ""
            return ""
        return noted(float(row["last_at"] or 0)) if noted and row and row["turns"] else ""

    def first_turn(self, base) -> bool:
        """這一代還沒聊過（剛換代、或第一次用）：和 reason() 同一份狀態（row 的 turns）。
        session() 之後、record() 之前叫才準。"""
        with self._lock:
            row = self._row(base)
            return row is None or row["turns"] <= 0

    def generation(self, base) -> int:
        with self._lock:
            row = self._row(base)
            return row["gen"] if row else 0

    # --- 每輪結束記帳 ---
    def record(self, base, prompt, result, rid=None, role="user"):
        """每輪結束記帳。工作紀錄另外由 note_work 記（xl-host 在 record 之後叫；舊的替身不給 rid 照用）。
        rid：這一輪的大腦 request id（原話紀錄每句帶著，便條的 ctx_refs 用）。
        role="wake"：她自己醒來那一輪。只留她寫的字、標成醒來時的；不算他說過話，也不算他有一則沒回到。
        role="more"：做到一半先停下來的那件又接著做。他沒有再說話，也只記她的話。"""
        now = self.clock()
        result = result if isinstance(result, dict) else {}
        prompt = str(prompt or "")
        with self._lock:
            note = self.sent.pop(base, "")
            if note and note in prompt:  # 剛帶的【延續】不是他講的（前面可能還有取消附註）
                head, _, tail = prompt.partition(note)
                prompt = head + tail.lstrip("\n")
            row = self._row(base) or self._fresh(now)
            row["turns"] += 1
            row["tokens"] += estimate_tokens(prompt)
            row["last_input"] = context_size(result)  # 上下文實際佔用，不是每步加總
            row["aborted"] = 1 if (result.get("aborted") or result.get("rotate")) else 0
            if role == "user" or not row["last_at"]:
                row["last_at"] = now
            row["alive_at"] = now
            # 停機過：等安靜下來再換，剛開就有人說話不算。這一輪還在想的時候他打了 /new、或剛退回過：下一句照樣換
            row["pending"] = row["pending"] if row["pending"] in ("down", "images", *FORCED) else ""
            self._save(base, row)
            if role != "user":
                if role == "wake" and result.get("tools_called"):
                    self.evidence[base] = True
                if result.get("ok") and result.get("text"):
                    self.history[base].append(Said("wake" if role == "wake" else "assistant", str(result["text"]), rid, now, self._next()))
                return
            self.history[base].append(Said("user", prompt, rid, now, self._next()))
            if result.get("ok") and result.get("text"):
                self.history[base].append(Said("assistant", str(result["text"]), rid, now, self._next()))
            if long_input(result) and prompt.strip():
                self.missed[base] = prompt  # 她沒回到這篇；下一輪換代時【延續】補一行
            else:
                self.missed.pop(base, None)

    def _next(self):
        self.seq += 1
        return self.seq

    def resend(self, base, role="user"):
        """這一輪被長輸入守門擋下（會話已作廢），xl-host 要當場換代、重送同一則。
        這一代第一輪就被擋（新會話也塞得太滿，換了也一樣）回 False，不重送。
        要重送：下一次 session() 立刻換代（原因 long）；便條不補「沒接到」那行、也不把那則當成他講過的話（那則就要重送）。"""
        with self._lock:
            row = self._row(base)
            if row is None or row["turns"] <= 1:
                return False
            row["pending"] = "long"
            self._save(base, row)
            self.missed.pop(base, None)
            history = self.history.get(base)
            if role == "user" and history and history[-1][0] == "user":
                history.pop()
            return True

    def knob(self, name):
        """【延續】的可調數字：設定頁的值；讀不到（測試的假 cfg、舊 db）就用 KNOBS 預設；off＝0。"""
        try:
            value = self.cfg(name)
        except Exception:  # noqa: BLE001 - 設定壞掉不能讓換代失敗
            value = None
        if value in (None, ""):
            return KNOBS[name]
        if str(value) == "off":
            return 0
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return KNOBS[name]

    def void(self, base, text):
        """他取消的那一輪，答案沒送出去——從原話紀錄拿掉（臨時會話寫便條時不會當成她說過）。
        只拿最後一筆、而且內容一樣的那筆；回有沒有拿到。輪數、token 照算（DSH 那邊真的跑過）。"""
        text = str(text or "")
        with self._lock:
            history = self.history.get(base)
            if not history or not text:
                return False
            for index in range(len(history) - 1, -1, -1):
                role, said = history[index]
                if role == "assistant" and said == text:
                    del history[index]
                    return True
                if role == "user":
                    return False  # 最後一輪沒有答案（失敗或已拿掉）：不往更早找
            return False

    def delivered(self, base, raw, text):
        """延續記憶記的是實際送出去的話（送出前清理、簡轉繁、遮蔽之後），不是大腦原文。
        把最後一輪那筆原文換成送出的文字；整則沒送出去（清理後空白）就拿掉。工作紀錄裡她回的開頭也一起換。
        只動最後一輪、內容等於原文的那筆；回有沒有換到。"""
        raw, text = str(raw or ""), str(text or "")
        with self._lock:
            history = self.history.get(base)
            if not history or not raw:
                return False
            for index in range(len(history) - 1, -1, -1):
                role, said = history[index]
                if role == "user":
                    return False  # 最後一輪沒有答案（失敗或已拿掉）：不往更早找
                if role == "assistant" and said == raw:
                    stamp = getattr(history[index], "at", None)
                    if text.strip():  # 保留 rid／at（退回後寫便條要照時間把退回點之後的拿掉）
                        history[index] = Said("assistant", text, getattr(history[index], "rid", None), stamp,
                                              _nth(history[index]))
                    else:
                        del history[index]
                    if " ".join(text.split()) != " ".join(raw.split()):
                        self._edits(base).append((stamp, raw, text))
                    work = self.work.get(base)
                    if work and work[-1][2] == _clip(raw, WORK_REPLY_CHARS):
                        ask, trace, _reply = work[-1]
                        work[-1] = (ask, trace, _clip(text, WORK_REPLY_CHARS))
                    return True
            return False


    def _edits(self, base):
        edited = getattr(self, "edited", None)
        if edited is None:  # 舊的替身（測試用 __new__ 建的）沒有這個表
            edited = self.edited = collections.defaultdict(lambda: collections.deque(maxlen=EDITED_KEEP))
        return edited[base]

    def sent_versions(self, base, until=None):
        """這一代送出前被改過的幾輪，給舊會話寫便條時當事實：「你寫的「…」，他收到的是：「…」」；
        整則沒送出去的寫「沒有送出去，他沒看到」。until 之後的（退回的那段）不放。沒有就回 []。"""
        with self._lock:
            items = list(self._edits(base))
        out = []
        for at, raw, text in items:
            if until is not None and at is not None and at > until:
                continue
            head = f"你寫的「{_clip(raw, EDITED_RAW_CHARS)}」"
            out.append(f"{head}，他收到的是：「{_clip(text, EDITED_SENT_CHARS)}」" if text.strip()
                       else f"{head}沒有送出去，他沒看到")
        return out


class _MemoryTool:
    """同 xl_work.MEMORY_TOOLS；用的時候才 import，避免循環。"""

    @staticmethod
    def search(name):
        import xl_work  # noqa: PLC0415
        return xl_work.is_memory_tool(name)


MEMORY_TOOL = _MemoryTool()


def written_line(start, end):
    """便條寫的那段聊天是哪天、大約幾點（人講時間的說法，不給幾點幾分）。沒有時間就回空字串。"""
    if not end:
        return ""
    import xl_shared  # noqa: PLC0415
    start = start if start and start < end else end
    days = [f"{_dt.date.fromtimestamp(at):%m/%d}" for at in (start, end)]
    first, last = (f"{day} {xl_shared.spoken_time(at)}" for day, at in zip(days, (start, end)))
    if days[0] != days[1]:
        return WRITTEN.format(when=f"{first}到 {last}", then="那時候")
    return WRITTEN.format(when=last if first == last else f"{first}到{xl_shared.spoken_time(end)}", then="那天")


def _nth(said):
    return getattr(said, "n", 0)


def _later(said, until):
    """這句是不是在退回時間點之後（沒有退回、或沒記時間就不是）。"""
    at = getattr(said, "at", None)
    return until is not None and at is not None and at > until


def _clip(text, limit):
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[:limit] + "…"


def _trace_line(entry):
    tool = str(entry.get("tool") or "?")
    brief = _clip(entry.get("brief"), WORK_BRIEF_CHARS)
    status = {True: "成功", False: "失敗"}.get(entry.get("ok"), "結果不明")
    return f"{tool}「{brief}」（{status}）" if brief else f"{tool}（{status}）"


def long_input(result) -> bool:
    """這一輪是不是被長輸入守門擋掉：只看結構化欄位 long_input（dsh_service TaskGuard 設的，
    經 /task 的回應、xl_host.DshTaskBrain 原樣往上傳）。"""
    result = result if isinstance(result, dict) else {}
    return bool(result.get("long_input"))
