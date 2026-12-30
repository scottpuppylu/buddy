"""送達可靠：分段貼上合併、逾時說明、主動訊息共用節流。

設定都在設定頁「📨 送達」；這裡只放純邏輯和設定讀寫，送訊息、排隊還是 app.py 的事。
- 分段貼上：他一次貼很長的東西，LINE 會拆成好幾則；長訊息先等幾秒，等他貼完再一起回（短訊息照常立刻回）。
- 長任務（LINE）：快到 reply token 時限還沒好，先回固定句 app.INTERIM_TEXT＋「看結果」；Discord 是「處理中…」先送再改。
- 逾時說明：做到一半失敗時，用她的口吻說卡在哪一步、怎麼接著做（不再只回「工作未完成」）。
- 主動訊息節流：主動找你、紀念日祝賀、記憶回顧共用冷卻和每日上限；不新增任何推播種類。
"""
import re
import time


CHANNEL = "line"

SETTINGS = {
    "paste_merge": ("分段貼上等貼完再回", ("on", "off"), "on"),
    "paste_wait": ("等幾秒", ("3", "6", "10", "15"), "6"),
    "paste_min": ("多長才等", ("300", "800", "1500", "3000"), "800"),
    # 主動訊息傳幾則、隔多久由她自己決定，所以預設「不限」；他自己選了數字才照數字擋
    "proactive_gap": ("主動訊息至少隔幾分鐘（0＝不限）", ("0", "30", "60", "120", "240", "480"), "0"),
    "proactive_daily": ("主動訊息一天最多幾則（0＝不限）", ("0", "1", "2", "3", "5"), "0"),
    "notice_vary": ("提醒、早報、到價通知換著說", ("on", "off"), "on"),
    # 短訊息連發合併不在這裡：擬人節奏（reply_pacing，預設開）等他講完，
    # 大腦由 xl_turn 的 xlt_burst_merge 併排隊中的幾則
    "chat_split": ("閒聊拆成幾個泡泡", ("on", "off"), "on"),
    "chat_split_mode": ("閒聊怎麼拆", ("self", "sentence"), "self"),  # 她自己決定／照句子切
    "chat_parts": ("閒聊最多拆成幾則", ("2", "3", "4", "5"), "5"),
    # 看門狗要重啟一個 /health 不正常的 bridge 時，她正在回話就先等；卡超過這麼久照樣重啟。
    # 預設 20 分＝DSH 一件工作最長 15 分（dsh_service DSH_LINE_TASK_MAX_SECONDS=900 秒就停）
    # ＋一般回覆最長 4 分，再留一點給分段、語音、送出。
    "restart_wait": ("重開服務前最多等她回完幾分鐘（0＝不等）", ("0", "5", "10", "20", "30", "60"), "20"),
    # Discord 送不出去時先放進 discord_outbox，照這兩個設定重試；重試用完改存暫存區，
    # 他下次在 Discord 說話時自動帶出（不退回 LINE）。
    "dc_retry": ("Discord 送不出去重試幾次（0＝直接存起來等你來）", ("0", "1", "3", "5", "10"), "3"),
    "dc_retry_gap": ("Discord 重試間隔幾分鐘", ("1", "2", "5", "10", "30"), "2"),
}
RESTART_WAIT_DEFAULT = int(SETTINGS["restart_wait"][2]) * 60
PASTE_CAP = 30  # 最多等 30 秒（最後一則的 reply token 還有效）


# ---------- 設定 ----------

def setting(db, sender, name):
    import line_inner  # noqa: PLC0415 - 共用 inner_settings 表
    value = str(line_inner.setting(db, sender, name, SETTINGS[name][2]))
    return value if value in SETTINGS[name][1] else SETTINGS[name][2]


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    if value in ("True", "true"):
        value = "on"
    if value in ("False", "false"):
        value = "off"
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    label = SETTINGS[name][0]
    if value in ("on", "off"):
        return f"{label}：{'開' if value == 'on' else '關'}。"
    return f"{label}：{value}。"


def restart_wait_seconds(db, sender):
    """重開服務前最多等幾秒（/health 給 Line.ps1 看）；讀不到就用預設。"""
    try:
        return int(setting(db, sender, "restart_wait")) * 60
    except Exception:  # noqa: BLE001 - 資料庫壞了也要回一個數字
        return RESTART_WAIT_DEFAULT


def panel_state(db, sender):
    import line_cooldown  # noqa: PLC0415 - 設定頁一起顯示「他說不用管的事」
    try:
        hush = line_cooldown.panel_state(db, sender)
    except Exception:  # noqa: BLE001 - 清單壞了不影響其他設定
        hush = []
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items() if spec[1] != ("on", "off")},
        "hush": hush}


# ---------- 分段貼上合併 ----------

def plain_text(prompt, *, command_prefix="/", media_prefix="\x01media "):
    # \x01 開頭的都是內部標記（附件），不算他貼的文字
    return isinstance(prompt, str) and bool(prompt.strip()) and not prompt.startswith((command_prefix, media_prefix,
                                                                                       "\x01"))


def should_wait(db, sender, prompt):
    """這一則要不要先等等看他是不是還在貼。只對長的純文字生效。"""
    if not plain_text(prompt) or setting(db, sender, "paste_merge") != "on":
        return False
    return len(prompt) >= int(setting(db, sender, "paste_min"))


def follow_ups(db, job, is_fast, gap=None):
    """job 之後同一個人連續排隊的純文字（遇到指令、附件、快速道就停）。回傳 rows（含 job 本身）。
    gap：相鄰兩則在 LINE 上送出的時間（sent_at）差超過幾秒也停。排隊積壓時大家都早就「等完了」，
    不看這個會把隔了好一陣子另外問的話併進前一則長貼文。"""
    rows = db.execute(
        "SELECT rowid AS rid, * FROM jobs WHERE channel=? AND sender=? AND status='queued' AND rowid>=? "
        "ORDER BY rowid", (job["channel"], job["sender"], job["rid"])).fetchall()
    return paste_run(rows, lambda row: plain_text(row["prompt"]) and not is_fast(row["prompt"]),
                     lambda row: row["sent_at"], gap)


# ---------- 分段貼上：和入口無關的共用規則 ----------
# 舊路徑（上面的 follow_ups／gather_paste，jobs 表）和收發站 xl-host（記憶體佇列）都用這兩個判斷，
# 規則只有一份：「連續、都是純文字、相鄰兩則不隔超過 gap 秒」才算同一段貼上；
# 「最後一則進來後 wait 秒沒有新的、或總共等了 cap 秒」就不再等。

def paste_run(entries, is_plain, sent_at, gap=None):
    """entries（依序）從第一筆開始、連續算同一段貼上的那幾筆；遇到不是純文字的、或隔太久的就停。"""
    out = []
    for entry in entries:
        if not is_plain(entry):
            break
        if gap is not None and out and sent_at(entry) - sent_at(out[-1]) > gap:
            break
        out.append(entry)
    return out


def paste_left(latest, wait, started, now, cap=PASTE_CAP):
    """還要等幾秒（<=0＝不用再等了）：最後一則 latest 進來後等 wait 秒，總共最多等 cap 秒。"""
    if now - started >= cap:
        return 0.0
    return min(latest + wait - now, cap - (now - started))


PASTE_FILE = "message.txt"  # Discord 把太長的貼上自動變成這個附件
PASTE_FILE_MAX = 20000      # 和收件的字數安全網一樣


def paste_file_text(files, *, read=None):
    """Discord 太長的貼上會變成 message.txt 附件。把它讀回文字（他貼的就是字，不是檔案）。
    files：[{"name","mime","path"}]；回傳 (文字, 其他附件)。讀不到或不是純文字就照附件處理。"""
    texts, rest = [], []
    for item in files or ():
        name = str((item or {}).get("name") or "")
        mime = str((item or {}).get("mime") or "")
        if name.lower() == PASTE_FILE and (not mime or mime.startswith("text/")):
            try:
                if read:
                    raw = read(item["path"])
                else:
                    with open(item["path"], "rb") as handle:
                        raw = handle.read(PASTE_FILE_MAX * 4 + 4)
                texts.append(raw.decode("utf-8", "replace")[:PASTE_FILE_MAX] if isinstance(raw, bytes) else str(raw))
                continue
            except (OSError, KeyError, TypeError):
                pass
        rest.append(item)
    return "\n\n".join(t.strip() for t in texts if t.strip()), rest


def paste_wait(db, sender):
    return float(setting(db, sender, "paste_wait"))


async def gather_paste(db, job, is_fast, *, wait, cap=PASTE_CAP, sleep=None, clock=time.time, joiner="\n\n"):
    """等他貼完：最後一則進來後 wait 秒內沒有新的就合併。回傳要處理的那一列（合併後的最後一則）。"""
    import asyncio  # noqa: PLC0415
    sleep = sleep or asyncio.sleep
    start = clock()
    gap = 2 * wait  # 他還在貼的話，相鄰兩則不會隔這麼久
    while True:
        rows = follow_ups(db, job, is_fast, gap) or [job]
        latest = max(row["received_at"] for row in rows)
        remaining = paste_left(latest, wait, start, clock(), cap)
        if remaining <= 0:
            break
        await sleep(remaining or 0.01)
    rows = follow_ups(db, job, is_fast, gap) or [job]
    if len(rows) == 1:
        return rows[0]
    merged = joiner.join(row["prompt"].strip() for row in rows)
    last = rows[-1]
    with db:
        for row in rows[:-1]:
            db.execute("UPDATE jobs SET status='merged', prompt=NULL, reply=NULL WHERE channel=? AND event_id=?",
                       (row["channel"], row["event_id"]))
        db.execute("UPDATE jobs SET prompt=? WHERE channel=? AND event_id=?",
                   (merged, last["channel"], last["event_id"]))
    return db.execute("SELECT rowid AS rid, * FROM jobs WHERE channel=? AND event_id=?",
                      (last["channel"], last["event_id"])).fetchone()


# ---------- 閒聊拆泡泡 ----------

LINE_MAX_MESSAGES = 5  # LINE 一次 reply 最多 5 則
SENTENCE_END = re.compile(r"(?<=[。！？!?～~…])(?![。！？!?～~…」』）)])|\n+")
NOT_SPLIT = re.compile(r"```|https?://|\[\d+\]|【\d+】|^來源", re.M)
BUBBLE_MIN = 24  # 太短的不拆（一句話拆成兩泡泡很怪）
PIECE_MIN = 6


def can_split(text):
    """只看文字本身：有來源標記、網址、程式碼的不拆。閒聊與否、是不是轉述由呼叫端判斷。"""
    return isinstance(text, str) and len(text.strip()) >= BUBBLE_MIN and not NOT_SPLIT.search(text)


BUBBLE_BREAK = re.compile(r"\n[ \t　]*\n\s*")  # 空行＝她要的泡泡邊界
PUNCT_ONLY = re.compile(r"^[\s。，、．.,！？!?～~…]+$")


def has_breaks(text):
    """她自己分（self）：回覆裡有空行、沒有來源標記、網址、程式碼才算要拆。"""
    return (isinstance(text, str) and bool(BUBBLE_BREAK.search(text.strip()))
            and not NOT_SPLIT.search(text))


def self_bubbles(text, max_parts=5, limit=LINE_MAX_MESSAGES):
    """照她留的空行拆；超過 max_parts 的接回最後一則（換行接上；limit＝這個管道一次能送幾則）。只有標點的碎片黏回前一則。
    沒空行、max_parts<2、或有來源／網址／程式碼就原樣一則。每則照原文、不改字。"""
    text = (text or "").strip()
    cap = max(1, min(int(max_parts), int(limit)))
    if cap < 2 or not has_breaks(text):
        return [text]
    pieces = []
    for piece in (p.strip() for p in BUBBLE_BREAK.split(text)):
        if not piece:
            continue
        if pieces and PUNCT_ONLY.match(piece):
            pieces[-1] += piece
        else:
            pieces.append(piece)
    if len(pieces) > cap:
        pieces = pieces[:cap - 1] + ["\n".join(pieces[cap - 1:])]
    return pieces or [text]


def chat_bubbles(text, max_parts=3):
    """在句子邊界把閒聊回覆分成 2～max_parts 則；斷不出兩句就原樣一則。每則照原文、不改字。"""
    text = (text or "").strip()
    max_parts = max(1, min(int(max_parts), LINE_MAX_MESSAGES))
    if max_parts < 2 or not can_split(text):
        return [text]
    # 每一句連同後面的換行一起留著：同一泡泡裡的句子接回去時，原本換行的地方照樣換行
    pieces, start = [], 0
    for match in SENTENCE_END.finditer(text):
        pieces.append(text[start:match.end()])
        start = match.end()
    pieces.append(text[start:])
    pieces = [p for p in pieces if p.strip()]
    if len(pieces) < 2:
        return [text]
    # 太短的碎句（「嗯。」「欸～」）黏到下一句，不單獨成泡泡
    merged = []
    for piece in pieces:
        if merged and len(merged[-1].strip()) < PIECE_MIN:
            merged[-1] = merged[-1] + piece
        else:
            merged.append(piece)
    if len(merged) > 1 and len(merged[-1].strip()) < PIECE_MIN:
        tail = merged.pop()
        merged[-1] = merged[-1] + tail
    if len(merged) < 2:
        return [text]
    count = 2 if len(text) < 60 else max_parts
    count = min(count, len(merged))
    # 照字數平均分成 count 段，句子順序不變
    total = sum(len(p) for p in merged)
    groups, current, used = [], [], 0
    for index, piece in enumerate(merged):
        current.append(piece)
        used += len(piece)
        left = len(merged) - index - 1
        need = count - len(groups) - 1
        if need and (used >= total * (len(groups) + 1) / count or left == need):
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return ["".join(group).strip() for group in groups if group]


# ---------- 長任務：做到哪一步 ----------

STAGE = {}  # sender -> (階段, 開始時間)；只在記憶體，重啟就沒了（重啟本來就會中斷這一輪）
STAGES = {
    "read": "看你傳的訊息",
    "media": "看你傳的檔案",
    "dsh": "在電腦上幫你做",
    "relay": "整理電腦做完的結果",
    "search": "查資料",
    "write": "想怎麼回你",
    "deep": "深查",
}


def set_stage(sender, key):
    if sender and key in STAGES:
        STAGE[sender] = (key, time.time())


def stage(sender):
    item = STAGE.get(sender)
    return item[0] if item else "read"


def clear_stage(sender):
    STAGE.pop(sender, None)


FAILURE = {
    "read": "我剛剛讀你的訊息時卡住了，沒回成😣",
    "media": "你傳的檔案我讀到一半卡住了😣",
    "dsh": "電腦那邊做到一半卡住了，這次沒做完😣",
    "relay": "電腦那邊做完了，可是我整理結果的時候卡住了😣",
    "search": "我查資料查到一半卡住了😣",
    "write": "我想到一半卡住了，這次沒回成😣",
    "deep": "深查做到一半卡住了😣",
}
RESUME = {
    "dsh": "回我「繼續」我就接著電腦那邊做到的地方弄；要從頭來就把剛剛那句再傳一次。",
    "relay": "回我「繼續」我就把電腦做完的結果重新整理給你。",
}


def failure_text(stage_key, *, retry_hint=True):
    """失敗時用她的口吻：卡在哪一步＋怎麼接著做。"""
    head = FAILURE.get(stage_key, FAILURE["write"])
    tail = RESUME.get(stage_key) or ("點下面「再試一次」或把剛剛那句再傳一次，我就重弄。" if retry_hint
                                     else "把剛剛那句再傳一次，我就重弄。")
    return f"{head}\n{tail}"


# ---------- 主動訊息共用節流 ----------

def _init(db):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS proactive_log (channel TEXT NOT NULL, sender TEXT NOT NULL, "
                   "kind TEXT NOT NULL, at REAL NOT NULL)")


STANDBY_ON = None  # app 放「這個人 standby 開著嗎」的判斷（sender → bool）；判斷不了當開著


def standby_on(sender):
    check = STANDBY_ON
    if check is None:
        return False
    try:
        return bool(check(sender))
    except Exception:  # noqa: BLE001 - fail closed：寧可這次不主動
        return True


# 他自己設了間隔或每日上限時才用得到（預設兩個都是 0＝不限）。跨通道合算，LINE、Discord 不各算一份。
# 不算進來的：桌寵泡泡、Discord 的心跳（Discord 心跳每天上限另外算）。
# LINE 的心跳照舊算（跟以前一樣）。
SHARED = "channel<>'pet' AND (kind<>'heartbeat' OR channel='line')"


def allow_proactive(db, sender, now=None):
    """(可不可以傳, 原因)。預設只有一條：standby 開著時，主動訊息不送。
    傳幾則、隔多久由她自己決定；他在設定頁選了數字才照數字擋（0＝不限）。呼叫端只有 line_care.proactive
    （紀念日祝賀、每月回顧）；她自己說的話（line_idle）只記帳、不經這關；提醒、他自己設的警示不算主動。"""
    if standby_on(sender):
        return False, "不能送"
    _init(db)
    now = time.time() if now is None else now
    gap = int(setting(db, sender, "proactive_gap")) * 60
    daily = int(setting(db, sender, "proactive_daily"))
    last = db.execute(f"SELECT max(at) FROM proactive_log WHERE sender=? AND {SHARED}", (sender,)).fetchone()[0]
    if gap and last is not None and now - last < gap:
        return False, f"距離上一則主動訊息不到 {gap // 60} 分鐘"
    if not daily:
        return True, ""
    count = db.execute(f"SELECT count(*) FROM proactive_log WHERE sender=? AND at>? AND {SHARED}",
                       (sender, now - 24 * 3600)).fetchone()[0]
    if count >= daily:
        return False, f"24 小時內已經傳了 {count} 則主動訊息"
    return True, ""


PET_CHANNEL = "pet"  # 桌寵泡泡記在自己的通道，不跟 LINE、Discord 的主動訊息混著算


def day_start(now):
    """now（秒）那天本地時間 0 點的秒數。"""
    local = time.localtime(now)
    return time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1))


def record_proactive(db, sender, kind, now=None, channel=CHANNEL):
    """記一則主動訊息。channel＝實際送出的通道（心跳送 Discord 記 "discord"，不算進 LINE 的共用每日上限）。"""
    _init(db)
    now = time.time() if now is None else now
    with db:
        db.execute("DELETE FROM proactive_log WHERE at<?", (now - 7 * 24 * 3600,))
        db.execute("INSERT INTO proactive_log VALUES (?, ?, ?, ?)", (str(channel or CHANNEL), sender, kind, now))


# ---------- 心跳：各通道今天送了幾則（只給人看，不擋） ----------
HEARTBEAT_KIND = "heartbeat"


def proactive_count(db, sender, channel, since, kind=None):
    """從 since 起這個通道送了幾則主動訊息（kind 給了就只算那一種）。"""
    _init(db)
    sql = "SELECT count(*) FROM proactive_log WHERE channel=? AND sender=? AND at>=?"
    args = [channel, sender, since]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    return db.execute(sql, args).fetchone()[0]
