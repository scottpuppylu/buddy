"""提醒與每日早報：夥伴在約好的時間主動傳到 Discord／App（送哪邊看 notify_route）。"""
import asyncio
import contextvars
import html
import json
import logging
import re
import sys
import time
from datetime import datetime, timedelta

import uuid

import discord_outbox
import line_deliver
import line_memory
import xl_quick
import line_phrases
import line_usage
import pause_notes
import notify_route
import web_boost
import xl_app_say
import xl_postcard
from web_boost import TAIPEI, WEEKDAYS

LOG = logging.getLogger("line_schedule")
TICK = 30
LATE_GRACE = 6 * 3600  # 橋接停機太久：超過 6 小時的提醒照樣送，但會註明遲到
MORNING_WINDOW = 3 * 3600  # 早報時間過了 3 小時還沒送（例如電腦剛開機）就跳過今天
REPEATS = {"none": "", "daily": "每天", "weekdays": "平日", "weekly": "每週", "monthly": "每月"}
REMIND_COMMANDS = ("/remind", "/提醒")
MORNING_COMMANDS = ("/morning", "/早報")
CANCEL_REMIND = re.compile(r"^(取消|刪除|刪掉)提醒\s*#?(\d+)$")
LIST_REMIND = re.compile(r"^(我的提醒|提醒清單|有哪些提醒|看提醒)[？?]?$")
# 這一輪訊息從哪個平台來（app.process_turn 設）：在 Discord 設的提醒記住來源，到點在 Discord 響
ORIGIN = contextvars.ContextVar("schedule_origin", default="")
# 提醒、早報送出時的識別碼（送出時帶著，對方認得同一把）用「哪一則、哪一次」算出固定值。關機剛好卡在送的途中時
# 照舊改回未送（不會漏），重開機再送時 認得是同一則，不會變成兩則
PUSH_KEY = contextvars.ContextVar("schedule_push_key", default="")


def push_key(*parts) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "buddy-push:" + ":".join(str(p) for p in parts)))

PARSE_PROMPT = (
    "你是行程助理，把使用者要設的提醒轉成 JSON，只輸出一個 JSON 物件：\n"
    '{"ok":true,"when":"YYYY-MM-DD HH:MM","repeat":"none|daily|weekdays|weekly|monthly","text":"要提醒的事"}\n'
    "規則：時間一律台北時間；payload 的 now 是現在時間（含星期）。沒講幾點：早上→08:00、中午→12:00、"
    "下午→15:00、晚上→20:00、什麼都沒講→09:00。「等一下／待會」→ 現在加 30 分鐘；「X 分鐘後／X 小時後」照算。"
    "算出來的時間已經過了就排到下一次。「每天／每週三／每個月 5 號／平日」要填 repeat，when 填第一次。"
    "text 用簡短的待辦句，不要包含時間詞，也不要「提醒我」。看不出要提醒什麼或時間，就回 "
    '{"ok":false,"question":"一句話反問缺的資訊"}。'
)


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS reminders (id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT NOT NULL, sender TEXT NOT NULL, text TEXT NOT NULL, due REAL NOT NULL,
            repeat TEXT NOT NULL DEFAULT 'none', created_at REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS reminders_due ON reminders (done, due);
        CREATE TABLE IF NOT EXISTS morning_reports (channel TEXT NOT NULL, sender TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 0, at TEXT NOT NULL DEFAULT '07:30', city TEXT NOT NULL DEFAULT '台北',
            watch TEXT NOT NULL DEFAULT '[]', last_sent TEXT NOT NULL DEFAULT '', PRIMARY KEY(channel, sender));
        CREATE TABLE IF NOT EXISTS push_usage (month TEXT PRIMARY KEY, count INTEGER NOT NULL);
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(reminders)").fetchall()}
    if "anchor_day" not in columns:  # 每月提醒記住原本是幾號：1/31 → 2/28 → 3/31，不會一路飄成 28 號
        with db:
            db.execute("ALTER TABLE reminders ADD COLUMN anchor_day INTEGER NOT NULL DEFAULT 0")
    if "origin" not in columns:  # 在哪個平台設的（只留紀錄；送哪邊一律照設定）
        with db:
            db.execute("ALTER TABLE reminders ADD COLUMN origin TEXT NOT NULL DEFAULT ''")
    import line_care
    line_care.init(db)


def _old_morning_ok(db, sender):
    """舊的固定早報還送不送：她的生活沒開、或 life_morning_mode=old_report 才送。"""
    try:
        import xl_reach  # noqa: PLC0415
        if not xl_reach._life_on(db, sender):  # noqa: SLF001
            return True
        return xl_reach.setting(db, sender, "life_morning_mode") == "old_report"
    except Exception:  # noqa: BLE001 - 讀不到設定：照舊送
        return True


def now_taipei():
    return datetime.now(TAIPEI)


def fmt_when(ts):
    when = datetime.fromtimestamp(ts, TAIPEI)
    return f"{when:%m/%d}（{WEEKDAYS[when.weekday()]}）{when:%H:%M}"


def parse_at(value):
    """早報時間 "HH:MM" → (時, 分)；壞掉的舊資料（例如 07:99）回 None，不讓整個排程每輪拋錯。"""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value or "").strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        return None
    return int(match[1]), int(match[2])


def next_due(due, repeat, anchor_day=0):
    when = datetime.fromtimestamp(due, TAIPEI)
    if repeat == "daily":
        when += timedelta(days=1)
    elif repeat == "weekly":
        when += timedelta(days=7)
    elif repeat == "weekdays":
        when += timedelta(days=1)
        while when.weekday() >= 5:
            when += timedelta(days=1)
    elif repeat == "monthly":
        month = when.month % 12 + 1
        year = when.year + (when.month == 12)
        day = anchor_day or when.day
        while True:
            try:
                when = when.replace(year=year, month=month, day=day)
                break
            except ValueError:  # 31 號遇到小月：改成月底
                day -= 1
    else:
        return None
    return when.timestamp()


# ---------- 指令 ----------

def is_schedule_command(text):
    text = (text or "").strip()
    head = text.split(maxsplit=1)[0].lower() if text else ""
    return (head in REMIND_COMMANDS or head in MORNING_COMMANDS or bool(CANCEL_REMIND.match(text))
            or bool(LIST_REMIND.match(text)))


async def handle(db, webui, channel, sender, text, *, now=None):
    """處理提醒／早報的固定指令；用講的一律是聊天，由她用 reminder 工具設。不是指令就回 None。"""
    text = (text or "").strip()
    head, _, rest = text.partition(" ")
    lowered = head.lower()
    now = now or now_taipei()
    if lowered in MORNING_COMMANDS:
        return await morning_command(db, webui, channel, sender, rest.strip(), now)
    cancel = CANCEL_REMIND.match(text)
    if cancel:
        return cancel_reminder(db, channel, sender, int(cancel[2]))
    if LIST_REMIND.match(text):
        return list_reminders(db, channel, sender)
    if lowered in REMIND_COMMANDS:
        rest = rest.strip()
        if not rest or rest in ("list", "清單"):
            return list_reminders(db, channel, sender)
        parts = rest.split()
        if parts[0] in ("del", "delete", "刪除", "取消") and len(parts) == 2 and parts[1].lstrip("#").isdigit():
            return cancel_reminder(db, channel, sender, int(parts[1].lstrip("#")))
        return await add_reminder(db, webui, channel, sender, rest, now)
    return None


@line_usage.tagged("remind")
async def _ask_time(webui, text, now):
    """每天、下週三、幾分鐘後這些交給模型：(時間, 重複, 內容, 要回他的話)；要回他的話有字＝沒解析成。"""
    payload = {"now": f"{now:%Y-%m-%d %H:%M} 星期{WEEKDAYS[now.weekday()]}", "request": text}
    try:
        parsed = await xl_quick.ask_json(webui, webui.model, PARSE_PROMPT, payload, 300)
    except Exception as exc:
        LOG.warning("reminder parse failed (%s)", type(exc).__name__)
        return None, "none", "", "嗚，我剛剛沒聽懂時間 😵 換個說法再講一次？例如「明天早上 8 點提醒我繳電話費」。"
    if not parsed.get("ok"):
        return None, "none", "", str(parsed.get("question")
                                     or "要提醒什麼、什麼時候呢？例如「週五晚上 9 點提醒我倒垃圾」。")
    try:
        when = datetime.strptime(str(parsed["when"]).strip(), "%Y-%m-%d %H:%M").replace(tzinfo=TAIPEI)
    except (KeyError, ValueError):
        return None, "none", "", "時間我沒抓準，再講一次幾月幾號幾點好不好？"
    repeat = parsed.get("repeat") if parsed.get("repeat") in REPEATS else "none"
    return when, repeat, str(parsed.get("text") or "").strip()[:200] or text[:200], ""


async def add_reminder(db, webui, channel, sender, text, now):
    if line_deliver.standby_on(sender):
        return pause_notes.HOLD
    when, repeat, what, problem = await _ask_time(webui, text, now)
    if problem:
        return problem
    if when <= now - timedelta(minutes=1) and repeat == "none":
        return f"{when:%m/%d %H:%M} 已經過了耶，要改成什麼時候？"
    row = store(db, channel, sender, what, when, repeat, now, ORIGIN.get())
    cycle = f"（{REPEATS[repeat]}重複）" if repeat != "none" else ""
    return (f"好，記下來了 ✍️\n#{row['id']} {fmt_when(row['due'])}{cycle}：{what}\n"
            f"傳「我的提醒」看清單，傳「取消提醒 {row['id']}」取消。")


def first_due(when, repeat, now):
    """(第一次響的時間, 每月幾號)：重複的第一次已經過了、平日的落在週末，就排到下一次，不要馬上響。"""
    due, anchor = when.timestamp(), when.day if repeat == "monthly" else 0
    while repeat != "none" and (due <= now.timestamp() - 60 or (
            repeat == "weekdays" and datetime.fromtimestamp(due, TAIPEI).weekday() >= 5)):
        due = next_due(due, repeat, anchor)
    return due, anchor


def store(db, channel, sender, what, when, repeat, now, origin=""):
    """存一筆，回存進去的那一列。origin 只記 Discord；LINE 照舊存空字串。"""
    due, anchor = first_due(when, repeat, now)
    with db:
        rid = db.execute(
            "INSERT INTO reminders (channel, sender, text, due, repeat, created_at, anchor_day, origin) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (channel, sender, what, due, repeat, now.timestamp(), anchor,
                                                "discord" if origin == "discord" else "")).lastrowid
    return {"id": rid, "text": what, "due": due, "repeat": repeat}


def day_part(hour):
    return "凌晨" if hour < 5 else "早上" if hour < 12 else "中午" if hour < 13 else "下午" if hour < 18 else "晚上"


WAITING_MAX = 5
TEXT_SHOWN = 60


def waiting_lines(db, senders):
    """他設了、還沒響的提醒（給她看的事實，帶編號，她的 reminder 工具用同一個）。最近的在前，多的只說還有幾個。"""
    senders = [s for s in dict.fromkeys(senders or ()) if s]
    if db is None or not senders or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='reminders'").fetchone():
        return []
    rows = db.execute(f"SELECT text, due, repeat, id FROM reminders WHERE done=0 AND sender IN "
                      f"({','.join('?' * len(senders))}) ORDER BY due", senders).fetchall()
    lines = ["・" + saved_line({"id": rid, "due": due, "repeat": repeat,
                               "text": text[:TEXT_SHOWN] + ("…" if len(text) > TEXT_SHOWN else "")})
             for text, due, repeat, rid in rows[:WAITING_MAX]]
    if len(rows) > WAITING_MAX:
        lines.append(f"（還有 {len(rows) - WAITING_MAX} 個，reminder list 看全部）")
    return lines


# ---------- 她的工具 reminder ----------
# 形狀抄 AstrBot 的 future_task（單一工具、edit 只動有給的欄位、回真正存進去的時間），出處見 third_party/NOTICES.md。
# 時間由她換算好；這裡只檢查格式、過去時間、編號存在。
LIST_MAX = 30


def saved_line(row):
    """存進去的樣子，寫全（年月日、星期、凌晨／早上／下午、重複），她一眼看得出有沒有設錯。"""
    when = datetime.fromtimestamp(row["due"], TAIPEI)
    cycle = REPEATS.get(row["repeat"])
    return (f"#{row['id']} {when:%Y-%m-%d}（週{WEEKDAYS[when.weekday()]}）{day_part(when.hour)} {when:%H:%M}"
            f"{'，' + cycle + '重複' if cycle else ''}：{row['text']}")


def _tool_when(args, now):
    """(時間或 None, 問題)。"""
    if args.get("in_minutes") not in (None, ""):
        return now + timedelta(minutes=float(args["in_minutes"])), None
    said = str(args.get("when") or "").strip()
    if not said:
        return None, None
    try:
        when = datetime.strptime(said.replace("T", " ")[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TAIPEI)
    except ValueError:
        return None, f"when 看不懂（{said}），要寫成 YYYY-MM-DD HH:MM（24 小時制）"
    return when, None


def waiting_one(db, owner, rid):
    """他還沒響的某一個提醒；已經響過、取消了、不是他的就是 None。"""
    import line_cooldown  # noqa: PLC0415
    senders = line_cooldown.senders_for(db, owner)
    row = db.execute(f"SELECT * FROM reminders WHERE done=0 AND id=? AND sender IN ({','.join('?' * len(senders))})",
                     (rid, *senders)).fetchone()
    return dict(row) if row else None


def remind_tool(db, owner, args, *, origin="", now=None):
    """設、改、取消、列出他的提醒：(文字, 有沒有錯)。"""
    import line_cooldown  # noqa: PLC0415
    now = now or now_taipei()
    action, text = args.get("action"), " ".join(str(args.get("text") or "").split())
    senders = line_cooldown.senders_for(db, owner)
    rows = [dict(r) for r in db.execute(f"SELECT * FROM reminders WHERE done=0 AND sender IN "
                                        f"({','.join('?' * len(senders))}) ORDER BY due", senders)]
    listing = "\n".join(saved_line(r) for r in rows[:LIST_MAX]) or "（目前沒有提醒）"
    if len(rows) > LIST_MAX:
        listing += f"\n（還有 {len(rows) - LIST_MAX} 個沒列）"
    if action == "list":
        return listing, False
    when, problem = _tool_when(args, now)
    repeat = args.get("repeat")
    if problem or (repeat and repeat not in REPEATS):
        return f"{problem or 'repeat 只能是 ' + '、'.join(REPEATS)}。沒存。", True
    row = None
    if action in ("change", "cancel"):
        row = next((r for r in rows if str(r["id"]) == str(args.get("id") or "").strip().lstrip("#")), None)
        if row is None:
            return f"沒有這個編號的提醒（或已經響過了），什麼都沒動。目前的：\n{listing}", True
    if action == "cancel":
        with db:
            db.execute("UPDATE reminders SET done=1 WHERE id=?", (row["id"],))
        return f"取消了：{saved_line(row)}", False
    if action == "add" and not (text and when):
        return "add 要有 text（提醒什麼）和時間（when 或 in_minutes），沒存。", True
    if action == "change" and not (text or when or repeat):
        return "change 要寫改什麼（text、when 或 repeat），沒改。", True
    repeat = repeat or (row["repeat"] if row else "none")
    if when and repeat == "none" and when <= now - timedelta(minutes=1):
        return f"{when:%Y-%m-%d %H:%M} 已經過了（現在 {now:%Y-%m-%d %H:%M}），沒存。", True
    if action == "add":
        same = next((r for r in rows if (r["text"], r["due"], r["repeat"])
                     == (text, first_due(when, repeat, now)[0], repeat)), None)
        if same:
            return f"本來就有一模一樣的，沒有再加：{saved_line(same)}", False
        return "設好了：" + saved_line(store(db, "line", owner, text, when, repeat, now, origin)), False
    new = {**row, "text": text or row["text"], "repeat": repeat}
    if when or repeat != row["repeat"]:
        new["due"], new["anchor_day"] = first_due(when or datetime.fromtimestamp(row["due"], TAIPEI), repeat, now)
    with db:  # 剛好在這時候響了（due 變了）就不蓋過去
        done = db.execute("UPDATE reminders SET text=?, due=?, repeat=?, anchor_day=? WHERE id=? AND done=0 AND due=?",
                          (new["text"], new["due"], repeat, new["anchor_day"], row["id"], row["due"])).rowcount
    if not done:
        return "這個提醒剛剛響了，沒改到；list 看現在的樣子。", True
    return f"改好了：{saved_line(new)}\n原本是：{saved_line(row)}", False


def list_reminders(db, channel, sender):
    rows = db.execute("SELECT id, text, due, repeat FROM reminders WHERE channel=? AND sender=? AND done=0 "
                      "ORDER BY due LIMIT 20", (channel, sender)).fetchall()
    if not rows:
        return "目前沒有提醒喔。想設的話直接跟我說，例如「明天早上 8 點提醒我繳費」。"
    lines = [f"#{r['id']} {fmt_when(r['due'])}" + (f"（{REPEATS[r['repeat']]}）" if r["repeat"] != "none" else "")
             + f"：{r['text']}" for r in rows]
    return "你的提醒：\n" + "\n".join(lines) + "\n\n傳「取消提醒 編號」可以刪掉。"


def cancel_reminder(db, channel, sender, rid):
    with db:
        row = db.execute("SELECT text FROM reminders WHERE id=? AND channel=? AND sender=? AND done=0",
                         (rid, channel, sender)).fetchone()
        if not row:
            return f"找不到 #{rid} 這個提醒耶，傳「我的提醒」看看編號？"
        db.execute("UPDATE reminders SET done=1 WHERE id=?", (rid,))
    return f"#{rid}「{row['text']}」取消了 👌"


def morning_row(db, channel, sender):
    row = db.execute("SELECT * FROM morning_reports WHERE channel=? AND sender=?", (channel, sender)).fetchone()
    if row:
        return dict(row)
    return {"channel": channel, "sender": sender, "enabled": 0, "at": "07:30", "city": "台北", "watch": "[]",
            "last_sent": ""}


def save_morning(db, row):
    with db:
        db.execute("INSERT OR REPLACE INTO morning_reports VALUES (?, ?, ?, ?, ?, ?, ?)",
                   (row["channel"], row["sender"], row["enabled"], row["at"], row["city"], row["watch"],
                    row["last_sent"]))


MORNING_HELP = ("每日早報指令：\n/早報 開 07:30（每天這時間傳天氣、關注清單、今天的提醒和新聞重點）\n"
                "/早報 關\n/早報 時間 08:00（只改時間，不會順便打開）\n/早報 城市 高雄\n/早報 關注 2330 鴻海 NVDA 美元 日圓（清空：/早報 關注 清空）\n"
                "/早報 現在（馬上看一份）")


async def morning_command(db, webui, channel, sender, rest, now):
    row = morning_row(db, channel, sender)
    parts = rest.split()
    action = parts[0].lower() if parts else ""
    if action in ("", "help", "說明"):
        state = f"目前：{'開啟' if row['enabled'] else '關閉'}，{row['at']}，{row['city']}"
        watch = json.loads(row["watch"] or "[]")
        return f"{MORNING_HELP}\n\n{state}" + (f"，關注 {' '.join(watch)}" if watch else "")
    if action in ("on", "開", "開啟", "時間", "time"):
        only_time = action in ("時間", "time")
        if only_time and len(parts) < 2:
            return "要改成幾點？例如「/早報 時間 08:00」。"
        if len(parts) > 1:
            match = re.fullmatch(r"(\d{1,2})[:：點]?(\d{2})?", parts[1])
            if not match or int(match[1]) > 23 or int(match[2] or 0) > 59:
                return "時間格式像 07:30 這樣喔。"
            row["at"] = f"{int(match[1]):02d}:{int(match[2] or 0):02d}"
        if not only_time:
            row["enabled"] = 1
        if row["enabled"] and f"{now:%H:%M}" >= row["at"]:
            row["last_sent"] = f"{now:%Y-%m-%d}"  # 今天的時間已過：從明天開始，不要一開就推
        save_morning(db, row)
        if only_time and not row["enabled"]:
            return f"早報時間改成 {row['at']} 了（早報目前是關的，要開傳「/早報 開」）。"
        return f"早報開好了 ☀️ 每天 {row['at']} 傳給你（城市：{row['city']}）。早報一天一則，送到哪邊看設定頁「主動訊息和通知送哪邊」。"
    if action in ("off", "關", "關閉"):
        row["enabled"] = 0
        save_morning(db, row)
        return "早報關掉了。想再開就傳「/早報 開」。"
    if action in ("城市", "city") and len(parts) > 1:
        if parts[1] not in web_boost.CITIES:
            return "這個城市我還不認得 😅 台灣縣市和東京、首爾、香港這些常見城市都可以。"
        row["city"] = parts[1]
        save_morning(db, row)
        return f"早報的天氣改成 {parts[1]} 了。"
    if action in ("關注", "watch"):
        items = parts[1:]
        watch = [] if items[:1] == ["清空"] else list(dict.fromkeys(items))[:8]
        row["watch"] = json.dumps(watch, ensure_ascii=False)
        save_morning(db, row)
        return ("關注清單清空了。" if not watch else f"早報會附上：{' '.join(watch)}")
    if action in ("now", "現在", "預覽"):
        return await build_morning(webui, db, row, now)
    return MORNING_HELP


async def build_morning(webui, db, row, now):
    booster = getattr(webui, "booster", None) or web_boost.WebBoost(webui.http)
    city = row["city"]
    watch = json.loads(row["watch"] or "[]")
    parts = [line_phrases.phrase(db, row["sender"], "morning", date=f"{now:%m/%d}", weekday=WEEKDAYS[now.weekday()])]
    weather, quotes, news = await asyncio.gather(
        booster.weather_facts(f"{city}天氣", now), watch_lines(booster, watch), headlines(booster),
        return_exceptions=True)
    if isinstance(weather, list) and weather:
        today = [line for line in weather if "今天" in line or "現在" in line]
        parts.append("🌤 天氣\n" + "\n".join(line.lstrip("- ") for line in today[:2]))
    if isinstance(quotes, list) and quotes:
        parts.append("📈 關注\n" + "\n".join(quotes))
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.execute("SELECT text, due FROM reminders WHERE channel=? AND sender=? AND done=0 AND due>=? AND due<? "
                      "ORDER BY due", (row["channel"], row["sender"], start.timestamp(),
                                       (start + timedelta(days=1)).timestamp())).fetchall()
    if rows:
        parts.append("⏰ 今天的提醒\n" + "\n".join(f"{datetime.fromtimestamp(r['due'], TAIPEI):%H:%M} {r['text']}"
                                                  for r in rows))
    if isinstance(news, list) and news:
        parts.append("📰 新聞重點\n" + "\n".join(news))
    return "\n\n".join(parts)


async def watch_lines(booster, watch):
    if not watch:
        return []
    text = " ".join(watch)
    lines = []
    stocks = [w for w in watch if w not in web_boost.CURRENCIES and w.upper() not in ("USD", "JPY", "EUR")]
    if stocks:
        names = {v: k for k, v in (await booster.stock_names()).items() if not k.isdigit()}
        for symbol in await booster.symbols(" ".join(stocks)):
            q = await booster.quote(symbol, names.get(symbol) or symbol)
            if q:
                change = f"{(q['price'] - q['previous']) / q['previous'] * 100:+.2f}%" if q["previous"] else ""
                lines.append(f"{q['name']} {q['price']:g} {q['currency']} {change}".strip())
    if any(w in web_boost.CURRENCIES for w in watch):
        for line in await booster.fx_facts(" ".join(w for w in watch if w in web_boost.CURRENCIES) + " 匯率"):
            lines.append(line.lstrip("- ").split("（")[0])
    return lines


NEWS_FEED = "https://news.google.com/rss?hl=zh-TW&gl=TW&ceid=TW:zh-Hant"


async def headlines(booster, limit=5):
    """Google 新聞台灣版的頭條 RSS（免金鑰）；標題後面的「 - 媒體名」拆成出處。"""
    response = await booster._get(NEWS_FEED, timeout=8)
    lines, seen = [], set()
    for raw in re.findall(r"<item>.*?<title>(.*?)</title>", response.text, re.S):
        title = html.unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", raw)).strip()
        head, _, source = title.rpartition(" - ")
        head = (head or title).strip()
        if not head or head in seen:
            continue
        seen.add(head)
        lines.append(f"・{head}" + (f"（{source.strip()}）" if source else ""))
        if len(lines) >= limit:
            break
    return lines


# ---------- 排程與推播 ----------

class Lanes:
    """要打模型的定時工作各跑各的 task。抄 APScheduler 3.x 的做法、不換框架
    （https://github.com/agronholm/apscheduler ，MIT；`max_instances=1`、`coalesce`、`misfire_grace_time`）：
    - 同一個工作上一次還沒做完，這次不另開一份（coalesce：錯過好幾次只做一次）；
    - 該做的時間已經過了超過寬限（grace 秒），這次跳過、記一行 INFO（misfire）；
    - 工作出錯只記 log，不影響到期的提醒；CancelledError 照樣往外拋（關機時一起取消）。
"""

    def __init__(self):
        self.tasks = {}
        self.counts = {"started": 0, "coalesced": 0, "misfired": 0, "failed": 0}

    def busy(self, name) -> bool:
        task = self.tasks.get(name)
        return task is not None and not task.done()

    def misfired(self, name, planned=None, grace=None, now=None) -> bool:
        if planned is None or grace is None:
            return False
        late = (time.time() if now is None else now) - planned
        if late <= grace:
            return False
        self.counts["misfired"] += 1
        LOG.info("schedule job %s misfired: %.0fs late > grace %.0fs; skipped", name, late, grace)
        return True

    async def run(self, name, factory):
        try:
            return await factory()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 一個工作出錯不拖垮排程
            self.counts["failed"] += 1
            LOG.warning("schedule job %s failed (%s)", name, type(exc).__name__)
            return None

    def kick(self, name, factory, *, planned=None, grace=None, now=None) -> bool:
        """背景開一個 task；回 True＝開了。"""
        if self.busy(name):
            self.counts["coalesced"] += 1
            return False
        if self.misfired(name, planned, grace, now):
            return False
        self.counts["started"] += 1
        self.tasks[name] = asyncio.create_task(self.run(name, factory), name=f"schedule:{name}")
        return True

    def stop(self):
        for task in self.tasks.values():
            if not task.done():
                task.cancel()


def _app(db, sender, role, text, kind, where, attachments=()):
    """App 那一份。回接下來還要走哪邊：("app",)＝App 接手了；App 沒接成就照 Discord。
    同一則提醒重送時用固定的 PUSH_KEY，收件匣不會多一則。"""
    key = PUSH_KEY.get() or ""
    if role == "settings":
        xl_app_say.system(db, sender, text, key)
        return where
    if where == ("app",):
        return where if xl_app_say.first(db, sender, text, kind, key, attachments=attachments) else ("discord",)
    if where and xl_app_say.way(db, sender, role) == "both":
        xl_app_say.also(db, sender, text, kind, key, attachments)
    return where


def _page():
    """電腦上的聊天頁。沒開聊天頁就是 None，下面都照原本的。"""
    page = sys.modules.get("web_chat")
    return page and page.RUN["live"]


async def _hand(sched, sender, role, text, kind="", attachments=()):
    """route、send_proactive 共用的送出尾段。回實際走哪邊。"""
    where = _app(sched.db, sender, role, text, kind, sched.targets(sender, role), attachments)
    page = _page()
    if where != ("app",) and page is not None and sched.page_only(sender):
        where = ("web",)
    if page is not None and (where == ("web",) or role == "chat"):
        await _tell_page(sched, page, sender, role, text, kind, attachments, only=where == ("web",))
    if where not in (("app",), ("web",)) and not await sched._discord(sender, role, text, kind, attachments):
        sched._note_unsent(sender, role)
        if not (page is not None and role == "chat" and sched.app_has_it(sender)):
            discord_outbox.queue(sched, sender, role, text, kind)  # 先存、之後重試
    return where


async def _tell_page(sched, page, sender, role, text, kind, attachments, only):
    """聊天頁那一份。只有這一頁的：寫不進去就丟例外（提醒、早報下一輪會再試）；別的地方也送的：寫不進去只記 log。"""
    try:
        await page.tell(sender, text, kind, PUSH_KEY.get(), (*attachments, *xl_postcard.attachments(sched.db, kind)),
                        "note" if role == "settings" else "first" if only else "copy")
    except Exception as exc:  # noqa: BLE001
        if only:
            raise
        LOG.warning("chat page copy not written (%s)", type(exc).__name__)


class Scheduler:
    def __init__(self, db, http, channel, webui, hold, *, dsh_url=None, discord=None):
        self.db, self.http, self.channel, self.webui = db, http, channel, webui
        self.hold = hold  # hold(db, channel, sender, text)：推不出去時暫存，使用者下次傳訊息就拿到
        self.dsh_url = dsh_url
        self.discord = discord  # () → Discord 通道物件或 None（Discord 開關切換不用重建排程）
        self.voice = None  # () → line_voice.Voice 或 None（主動閒聊偶爾附語音；app 接上）
        self.fullscreen = None  # () → 桌寵看到前景全螢幕（玩遊戲）嗎；app 接上
        self.lanes = Lanes()  # 要打模型的工作各跑各的 task
        self.background = False  # run() 起來才放背景；測試直接叫 tick() 時照舊一步一步做完
        import line_care  # 互相引用：line_care 用 Scheduler 的 deliver
        self.care = line_care.Care(self)

    async def run(self):
        self.background = True
        try:
            while True:
                try:
                    await self.tick()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # 排程掛掉不該拖垮整個橋接
                    LOG.warning("schedule tick failed (%s)", type(exc).__name__)
                await asyncio.sleep(TICK)
        finally:
            self.lanes.stop()  # 關機時背景的早報、主動關心、她的生活一起停
            self.care.stop_daily()  # 關機時背景的夜間整理一起停
            import line_idle  # noqa: PLC0415
            line_idle.stop()
            import social_feed  # noqa: PLC0415
            social_feed.stop()
            import social_hand  # noqa: PLC0415
            social_hand.stop()

    async def job(self, name, factory, *, planned=None, grace=None, now=None):
        """要打模型的工作：run() 裡放背景（Lanes.kick，上一次沒做完就不另開、太晚就跳過）；
        直接叫 tick()（測試、手動）時照舊在這裡做完。回 True＝有開始做。"""
        if self.background:
            return self.lanes.kick(name, factory, planned=planned, grace=grace, now=now)
        if self.lanes.misfired(name, planned, grace, now):
            return False
        await self.lanes.run(name, factory)
        return True

    async def tick(self, now=None):
        now = now or now_taipei()
        self.sync_archive()
        try:  # 先送 App 的那幾則，手機沒收到就由 Discord 補送
            await xl_app_say.tick(self, now.timestamp())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 補送出錯不能拖垮提醒
            LOG.warning("app backup tick failed (%s)", type(exc).__name__)
        try:  # Discord 送不出去的重試、暫存自動帶出
            await discord_outbox.tick(self, now.timestamp())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 重試出錯不能拖垮提醒
            LOG.warning("discord outbox tick failed (%s)", type(exc).__name__)
        due = self.db.execute("SELECT * FROM reminders WHERE done=0 AND due<=? ORDER BY due LIMIT 20",
                              (now.timestamp(),)).fetchall()
        for row in due:
            late = now.timestamp() - row["due"]
            note = f"（晚了 {int(late // 3600)} 小時才送到，電腦剛剛沒開）" if late > LATE_GRACE else ""
            text = line_phrases.phrase(self.db, row["sender"], "reminder", text=row["text"], note=note)
            anchor = row["anchor_day"] if "anchor_day" in row.keys() else 0
            following = next_due(row["due"], row["repeat"], anchor)
            while following and following <= now.timestamp():
                following = next_due(following, row["repeat"], anchor)
            # 先標記再送（下一輪不會再撈到同一則）；送的途中出錯就改回去，下一輪再試
            with self.db:
                if following:
                    marked = self.db.execute("UPDATE reminders SET due=? WHERE id=? AND done=0 AND due=?",
                                             (following, row["id"], row["due"])).rowcount
                else:
                    marked = self.db.execute("UPDATE reminders SET done=1 WHERE id=? AND done=0 AND due=?",
                                             (row["id"], row["due"])).rowcount
            if not marked:  # 剛剛被取消或改掉了
                continue
            if following:
                text += f"\n下一次：{fmt_when(following)}"
            key = PUSH_KEY.set(push_key("remind", row["id"], row["due"]))
            try:
                await self.route(row["channel"], row["sender"], text, role="chat")
                import line_reachout  # noqa: PLC0415 - 她提醒過他：大腦下一輪帶進會話
                line_reachout.said(self.db, row["sender"], text, "said:remind")
            except (Exception, asyncio.CancelledError) as exc:
                # 關機取消也改回（不漏），改回後 CancelledError 照樣往外拋；
                # 重送不會重複靠上面固定的 PUSH_KEY（App 收件匣）。
                # 只改回「還是剛剛標記的樣子」的那一筆。送的途中他取消了（done=1）
                # 或改了時間，就不能把它救回來
                with self.db:
                    if following:
                        self.db.execute("UPDATE reminders SET due=?, done=0 WHERE id=? AND done=0 AND due=?",
                                        (row["due"], row["id"], following))
                    else:
                        self.db.execute("UPDATE reminders SET done=0 WHERE id=? AND done=1 AND due=?",
                                        (row["id"], row["due"]))
                if isinstance(exc, asyncio.CancelledError):
                    raise
                # 一則出錯不擋後面的提醒、早報和主動關心；這則下一輪再試
                LOG.warning("reminder delivery failed (%s)", type(exc).__name__)
            finally:
                PUSH_KEY.reset(key)
        today = f"{now:%Y-%m-%d}"
        for row in self.db.execute("SELECT * FROM morning_reports WHERE enabled=1 AND last_sent<>?", (today,)).fetchall():
            if not _old_morning_ok(self.db, row["sender"]):
                continue
            at = parse_at(row["at"])
            if not at:  # 舊資料存到壞時間：跳過這一筆，不拖垮後面的主動關心
                LOG.warning("morning report has a bad time, skipped")
                continue
            planned = now.replace(hour=at[0], minute=at[1], second=0, microsecond=0)
            if now < planned:
                continue
            lane = f"morning:{row['sender']}"
            if self.lanes.busy(lane):  # 上一份早報還在做（coalesce）：這輪不動帳
                continue
            record = dict(row)
            record["last_sent"] = today
            save_morning(self.db, record)
            # misfire 寬限＝MORNING_WINDOW：時間過了 3 小時還沒送（例如電腦剛開機）就跳過今天
            await self.job(lane, lambda row=row, record=record: self._morning(row, record, now),
                           planned=planned.timestamp(), grace=MORNING_WINDOW, now=now.timestamp())
        try:  # 主動關心（價格提醒、生日、月回顧、週報…）：打模型，放自己的 task，不拖延提醒
            await self.job("care", lambda: self.care.tick(now))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # 主動關心出錯不能拖垮提醒
            LOG.warning("care tick failed (%s)", type(exc).__name__)
        try:  # 閒時的她（不規則醒來、自己決定做什麼、要不要找他）；取代心跳寫手和 what_now
            import line_idle  # noqa: PLC0415
            line_idle.kick(self, now)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("idle tick failed (%s)", type(exc).__name__)
        try:  # 她自己一步一步滑：這裡只負責開著聽她叫哪一步
            import social_hand  # noqa: PLC0415
            social_hand.watch(self)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("scroll listener failed (%s)", type(exc).__name__)
        try:  # 登入滑 IG／Threads；設定頁「來源：登入滑」預設關，app 照 LINE_SOCIAL_FEED 開
            import social_feed  # noqa: PLC0415
            social_feed.kick(self, now)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("social feed tick failed (%s)", type(exc).__name__)

    async def _morning(self, row, record, now):
        key = PUSH_KEY.set(push_key("morning", row["channel"], row["sender"], record["last_sent"]))
        try:
            report = await build_morning(self.webui, self.db, record, now)
            await self.route(row["channel"], row["sender"], report, role="chat")
            import line_reachout  # noqa: PLC0415
            line_reachout.said(self.db, row["sender"], report, "said:brief")
        except (Exception, asyncio.CancelledError) as exc:  # 沒送出去：改回原本的 last_sent，下一輪（還在時間窗內）再試
            save_morning(self.db, dict(row))
            if isinstance(exc, asyncio.CancelledError):  # 關機取消改回後照樣往外拋
                raise
            LOG.warning("morning report failed (%s)", type(exc).__name__)
        finally:
            PUSH_KEY.reset(key)

    def sync_archive(self):
        """他只在 Open WebUI 網頁或桌寵說話時，jobs 表看不到；封存同步（自帶 10 分鐘節流）
        平常只在她回 LINE／Discord 時才跑，這裡每輪叫一次，心跳和主動找你才看得到他剛回過。"""
        context = getattr(self.webui, "context", None)
        start = getattr(context, "start_sync", None)
        if start is None or not hasattr(context, "_synced_at"):  # 只有真的 LineContext 才同步（測試的假 context 不叫）
            return
        try:
            start(self.webui)
        except Exception as exc:  # noqa: BLE001 - 同步是額外的，不擋排程
            LOG.warning("archive sync kick failed (%s)", type(exc).__name__)

    def discord_channel(self):
        resolve = self.discord
        if resolve is None:
            return None
        try:
            return resolve() if callable(resolve) else resolve
        except Exception:  # noqa: BLE001 - 拿不到就當 Discord 沒開
            return None

    def targets(self, sender, role="chat"):
        """這則走 App 還是 Discord。設定是 App、而且現在送得到 → ("app",)；其他一律 ("discord",)，現在送不了也一樣
        （route／send_proactive 放進 discord_outbox 重試，用完存 Discord 暫存區）。
        「Discord＋App」這裡還是 ("discord",)，App 那份另外寫。
        Discord 和 App 都沒接 → ("web",)，放在電腦上的聊天頁。"""
        if xl_app_say.way(self.db, sender, role) == "first" and xl_app_say.reachable(sender):
            return ("app",)
        return ("web",) if self.page_only(sender) else ("discord",)

    def page_only(self, sender):
        """他只有電腦上的聊天頁：Discord 沒接好，手機 App 也沒有（或設定成不送 App）。暫時連不上不算沒接。"""
        return _page() is not None and self._no_discord(sender) and not (
            xl_app_say.way(self.db, sender) and xl_app_say.paired())

    def app_has_it(self, sender):
        """他根本沒接 Discord、手機 App 那份已經收下了，就不必排 Discord 重試（永遠送不出去）。"""
        return self._no_discord(sender) and bool(xl_app_say.way(self.db, sender)) and xl_app_say.paired()

    def _no_discord(self, sender):
        """Discord 沒接好；暫時查不到不算。"""
        why = notify_route.discord_problem(self.db, sender, "chat", self.discord_channel())
        return bool(why) and not why.startswith("lookup_failed")

    async def route(self, channel, sender, text, *, role="chat", kind="", attachments=()):
        """照「主動訊息和通知送哪邊」送。Discord 送不出去（沒登記、HTTP 錯誤）放進重試佇列
        （discord_outbox，重試用完存暫存區、他下次在 Discord 說話時自動帶出）；一樣回傳 ("discord",)（已經接手、不會消失）。
        channel：資料列上記的名下（主人那一份叫 "line"），不影響送哪邊。
        attachments（語音等）只跟 Discord 那一路送；文字裡的圖表標記在 send_discord 畫成檔案。
        重試佇列只存文字（圖表標記還在文字裡，重試時重畫；語音不重做）。"""
        return await _hand(self, sender, role, text, kind, attachments)

    def _note_unsent(self, sender, role):
        """Discord 送不出去時記一筆查得到原因的 log（不含內容、不含 ID）；送不出去的那則進重試。"""
        why = notify_route.discord_problem(self.db, sender, role, self.discord_channel()) or "send_failed"
        LOG.warning("discord notice not sent (%s, role=%s); queued for retry", why, role)

    async def _discord(self, sender, role, text, kind="", attachments=(), buttons=()):
        """
        明信片的圖在這裡帶：第一次送、App 沒收到的補送、失敗後的重試都走這裡。"""
        try:
            attachments = (*attachments, *xl_postcard.attachments(self.db, kind))
            return bool(await notify_route.send_discord(self.db, self.http, self.discord_channel(), sender, role,
                                                        text, kind=kind, attachments=attachments, buttons=buttons))
        except Exception as exc:  # noqa: BLE001 - Discord 出錯不能讓這則消失
            LOG.warning("discord proactive send failed (%s)", type(exc).__name__)
            return False

    async def notify(self, channel, sender, text):
        """系統通知（備份、評測退步等）：Discord 那一路送 #設定。"""
        return await self.route(channel, sender, text, role="settings")

    async def send_proactive(self, sender, text, kind="reachout", allowed=None, attachments=()):
        """主動找你（reachout）：照設定送 #夥伴／App。Discord 送不出去放進重試佇列（discord_outbox），算「已經接手」。
        allowed：可以送的通道；都不在裡面就不送。
        回傳實際送出（或已排進重試）的通道 tuple（空的＝都沒送出；當成真假值用跟以前一樣）。"""
        if kind == "diary":
            # DIARY_PUSH 的目的：程式不把她的日記排程推給他。只看 kind，不比對內容：
            # 她自己想分享日記裡的一段，照一般主動訊息（reachout）送；他要看、設定頁、網頁連結都不經這裡。
            import guard_events  # noqa: PLC0415
            import xl_idle  # noqa: PLC0415
            guard_events.note("DIARY_PUSH", "push", "block", where="send_proactive")
            if getattr(self, "db", None) is not None:
                xl_idle.log_block(self.db, "DIARY_PUSH", "push", topic="程式排的日記推送")
            return ()
        if allowed is not None and not {"app", "discord", "web"} & set(allowed):
            return ()
        # 幾邊可以互相頂替：問的時候和送的時候，App 可能剛好斷了或接回來
        return await _hand(self, sender, "chat", text, kind, attachments)
