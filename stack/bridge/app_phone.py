"""他手機上的事都讓她知道——通知、正在用哪個 App、相簿、行事曆。

- 通知、用了哪個 App：手機自己送來（xl_app.facts），存在這裡幾天。聊天和醒來各說一次（facts），過完的每一天寫一句進長期記憶（digest），
  細的她用 my_log（kind=him）或 his_phone 翻得到。
- 相簿、行事曆：她想看才看。她的工具 his_phone 寫一列 phone_asks，手機下一次收信時帶走、回 phone_answer，工具在等那一列。只讀，不改不刪。
- 要不要提、看不看、怎麼想都是她的事；這裡只存和只寫發生了什麼。
- 哪個 App、App 裡哪個人或群組的通知不用再跟她說，也由她自己決定：通知照收、翻得到，只是不再主動帶；他在兩邊的設定頁看得到、改得回。
- 一次性驗證碼不送到雲端模型：手機先遮，這裡再遮一次（mask），只遮那串數字，整則照給。兩邊用同一份例子 stack/app/test/notice_vectors.json。

抄誰：叫手機做一步、在同一列等答案照 social_scroll.ask；told／told_idle 照 app_facts；哪些通知不算（播放中、進度、常駐）照 DSH Go
companion/NoticeInbox.kt（commit da15c4d8，AGPL-3.0），它是整則丟掉有驗證碼的，這裡改成只遮數字。
xl-host 的閒時會話也讀這裡，所以只用標準函式庫。通知、照片、行程的內容不寫進 log。
"""
import json
import logging
import re
import sqlite3
import time
import uuid

import guard_events

LOG = logging.getLogger("xl_phone")
TOOL = "his_phone"
WHO = "｜"              # 只關一個人或群組時，存成「App｜名字」，和她看到的通知同一種寫法
_COUNT = re.compile(r" *[(（][0-9]+[^()（）]{0,8}[)）]$")
BACK = "phone_back_"    # 設定頁「改回會跟她說」的動作：這個字後面接 App 的名字
APP_MAX, TITLE_MAX, TEXT_MAX = 40, 120, 600
SAY_CHARS = 90          # 帶進脈絡時一則最多幾個字；全文用工具看
FRESH = 24 * 3600.0     # 更早的通知不主動帶（翻得到）
AGAIN = 1800.0          # 聊天時，同一個 App 用多久才再說一次
NOW = 180.0             # 最後一次回報在這麼近以前，就算現在還開著
WAIT, POLL = 25.0, 0.3  # 等手機回答多久、多久看一次
RESEND = 8.0            # 交給手機後這麼久沒回，再交一次（同一個編號，手機只做一次）
LOOK_DAYS = 60          # 行事曆一次最多看幾天
ASKS = ("photos", "photo", "calendar")
MASKED = "［驗證碼已遮］"

# ---------- 驗證碼 ----------
# 目的：一次性密碼不送到雲端模型。先要有「驗證碼」這種字，才遮離它最近的那一串；訂單編號、金額、電話、日期時間不遮。
_WORD = re.compile(r"驗證碼|验证码|校驗碼|校验码|動態碼|动态码|動態密碼|安全碼|安全码|認證碼|认证码|登入碼|登錄碼|登录码|確認碼|确认码|一次性密碼|一次性密码"
                   r"|簡訊密碼|短信密码|交易密碼|臨時密碼|(?<![A-Za-z])(?:OTP|passcode"
                   r"|(?:verification|security|login|log-in|sign[ -]?in|authentication|confirmation|access|2fa) +code"
                   r"|one[ -]time +(?:pass)?(?:code|password)|your +(?:[A-Za-z0-9.]+ +){0,2}code|code +is)(?![A-Za-z])", re.I)
_CODE = re.compile(r"(?<![A-Za-z0-9_.,:/+$-])(?:[A-Z]{1,3}-)?(?:[0-9]{3}[ -][0-9]{3}|[0-9]{4,8}"
                   r"|(?=[A-Z]*[0-9])(?=[0-9]*[A-Z])[A-Z0-9]{5,8})(?![A-Za-z0-9_]|[.,:/-][0-9])")
_NOT_BEFORE = re.compile(r"(?:編號|编号|單號|单号|訂單|订单|末[四五]碼|末[四五]码|卡號|帳號|電話|手機|專線|客服|分機|金額|NT[$]?|US[$]?|TWD|USD|[$＄¥]|共|order|no[.]|#|call)"
                         r" *(?:number|no[.]?|為|是)? *[:：#＃]? *(?:[A-Z]{0,3}-)?$", re.I)
_NOT_AFTER = re.compile(r"^ *(?:元|塊|円|年|月|日|點|分|秒|小時|天|次|位|人|件|個|%|％|min|sec|hour|day)", re.I)
_LONG = re.compile(r"[0-9][0-9 -]*[0-9]")              # 連著的一長串：九個數字以上是電話、卡號
_DATE = re.compile(r"20[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])")
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3])[0-5][0-9]")   # 「等一下 1930 再試」：像時刻的四位數，要緊貼著「驗證碼」才算
_AFTER_MAX, _BEFORE_MAX, _CLOCK_MAX = 40, 30, 8


def _near(code, gap, most):
    return 0 <= gap <= (_CLOCK_MAX if _CLOCK.fullmatch(code) else most)


def mask(title, text):
    """(標題, 內文, 遮了幾串)。標題寫「驗證碼」、數字在內文也算。"""
    title, text = str(title or ""), str(text or "")
    whole = title + "\n" + text
    long = [(m.start(), m.end()) for m in _LONG.finditer(whole) if sum(c.isdigit() for c in m.group()) > 8]
    codes = [(m.start(), m.end(), m.group()) for m in _CODE.finditer(whole)
             if not any(a <= m.start() < b or a < m.end() <= b for a, b in long) and not _DATE.fullmatch(m.group())
             and not _NOT_BEFORE.search(whole[max(0, m.start() - 16):m.start()]) and not _NOT_AFTER.match(whole[m.end():m.end() + 6])]
    found = set()
    for word in _WORD.finditer(whole):
        after = [c for c in codes if _near(c[2], c[0] - word.end(), _AFTER_MAX)]
        before = [c for c in codes if _near(c[2], word.start() - c[1], _BEFORE_MAX)]
        if after or before:
            found.add(min(after)[2] if after else max(before)[2])
    n = 0
    for code in sorted(found, key=len, reverse=True):
        n += title.count(code) + text.count(code)
        title, text = title.replace(code, MASKED), text.replace(code, MASKED)
    return title, text, n


# ---------- 手機送來的 ----------
def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS phone_notices (id TEXT PRIMARY KEY, at REAL NOT NULL, pkg TEXT NOT NULL, app TEXT NOT NULL, "
               "title TEXT NOT NULL, text TEXT NOT NULL, told INTEGER NOT NULL DEFAULT 0, told_idle INTEGER NOT NULL DEFAULT 0)")
    db.execute("CREATE INDEX IF NOT EXISTS phone_notices_at ON phone_notices (at)")
    db.execute("CREATE TABLE IF NOT EXISTS phone_apps (pkg TEXT NOT NULL, start REAL NOT NULL, until REAL NOT NULL, app TEXT NOT NULL, "
               "told REAL NOT NULL DEFAULT 0, told_idle REAL NOT NULL DEFAULT 0, PRIMARY KEY (pkg, start))")
    db.execute("CREATE TABLE IF NOT EXISTS phone_looks (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, what TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS phone_asks (id TEXT PRIMARY KEY, at REAL NOT NULL, ask TEXT NOT NULL, sent REAL NOT NULL "
               "DEFAULT 0, answer TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS phone_meta (name TEXT PRIMARY KEY, value REAL NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS phone_muted (app TEXT PRIMARY KEY, at REAL NOT NULL)")


def has(db, table="phone_notices"):
    try:
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())
    except sqlite3.Error:
        return False


def _setting(db, owner, op):
    import xl_app_run  # noqa: PLC0415
    return int(xl_app_run.setting(db, owner, op))


def _clean(value, most):
    return " ".join(str(value or "").split())[:most] if isinstance(value, (str, int, float)) else ""


def item(raw, at):
    """手機送來的一件（kind＝notice 或 using）→ 要存的樣子；格式不對回 None。at＝整理過的時間。"""
    kind, pkg, app = raw.get("kind"), _clean(raw.get("pkg"), 120), _clean(raw.get("app"), APP_MAX)
    if not pkg:
        return None
    if kind == "notice":
        title, text = _clean(raw.get("title"), TITLE_MAX), str(raw.get("text") or "").strip()[:TEXT_MAX]
        ident = _clean(raw.get("id"), 80)
        return {"kind": kind, "id": ident, "at": at, "pkg": pkg, "app": app or pkg, "title": title, "text": text} if ident and (title or text) else None
    until = raw.get("until")
    if isinstance(until, bool) or not isinstance(until, (int, float)) or not at <= until <= at + 86400:
        return None
    return {"kind": kind, "at": at, "until": float(until), "pkg": pkg, "app": app or pkg}


def note(db, items, now, keep_days=7):
    """存起來；同一則重送只有一筆，同一次用 App 只把結束時間往後推。"""
    init(db)
    hidden = 0
    with db:
        for one in items:
            if one["kind"] == "notice":
                title, text, n = mask(one["title"], one["text"])
                hidden += n
                db.execute("INSERT OR IGNORE INTO phone_notices (id, at, pkg, app, title, text) VALUES (?, ?, ?, ?, ?, ?)",
                           (one["id"], one["at"], one["pkg"], one["app"], title, text))
            else:
                db.execute("INSERT INTO phone_apps (pkg, start, until, app) VALUES (?, ?, ?, ?) ON CONFLICT(pkg, start) DO UPDATE SET "
                           "until=max(until, excluded.until)", (one["pkg"], one["at"], one["until"], one["app"]))
        old = now - keep_days * 86400
        db.execute("DELETE FROM phone_notices WHERE at<?", (old,))
        db.execute("DELETE FROM phone_apps WHERE until<?", (old,))
    if hidden:
        guard_events.note("app_notice_code", "code", "mask", "app.facts", hidden)


# ---------- 哪些通知她不用再聽：整個 App，或 App 裡的一個人、一個群組 ----------
def muted(db):
    """[(關掉的, 什麼時候關的)]，新的在前。整個 App 是「LINE」，只關一個人或群組是「LINE｜小明」（通知的標題就是名字）。"""
    return db.execute("SELECT app, at FROM phone_muted ORDER BY at DESC, app").fetchall() if has(db, "phone_muted") else []


def _same(app):
    return "".join(str(app).split()).casefold()


def _who(title):
    """通知標題上的名字。有些 App 會在後面加還有幾則：「家人 (3)」和「家人」是同一個。"""
    return _COUNT.sub("", " ".join(str(title).split())) or str(title)


def called(name):
    """說給人看的：「LINE 的通知」、「LINE 裡「小明」的通知」。"""
    app, _bar, who = name.partition(WHO)
    return f"{app} 裡「{who}」的通知" if who else f"{app} 的通知"


def _off(off, app, title):
    return app in off or bool(title) and any(_same(name) == _same(app + WHO + _who(title)) for name in off if WHO in name)


def mute(db, app, on, now, who=""):
    """她決定的：這個 App（或只有裡面的 who）的通知不用再跟我說（on）或改回來。→ (一句話, 是不是失敗)。
    名字要對得上看過的，對不上就列出來讓她挑。"""
    init(db)
    app, _bar, inside = str(app).partition(WHO)   # 清單上寫的「LINE｜小明」整串照抄也認得
    who = " ".join(str(who or inside).split())
    off = [name for name, _at in muted(db)]
    seen = dict.fromkeys(row[0] for row in db.execute("SELECT app FROM phone_notices GROUP BY app ORDER BY max(at) DESC"))
    if who:
        found = next((one for one in dict.fromkeys([*seen, *(name.partition(WHO)[0] for name in off)]) if _same(one) == _same(app)), None)
        seen = seen if found is None else dict.fromkeys(found + WHO + _who(row[0]) for row in db.execute(
            "SELECT title FROM phone_notices WHERE app=? AND title<>'' GROUP BY title ORDER BY max(at) DESC", (found,)))
    want = _same(app + WHO + _who(who) if who else app)
    pool = dict.fromkeys([*seen, *off] if on else off)
    name = next((one for one in pool if _same(one) == want), None)
    if name is None:
        return ("對不上這個名字，什麼都沒改。" + (("這幾天有通知的：" if on else "關掉的只有：") + "、".join(list(pool)[:20]) if pool else
                                      "這幾天沒有通知。" if on else "現在沒有關掉的。")), True
    if (name in off) == on:
        return f"{called(name)}本來就{'不用跟我說' if on else '會跟我說'}。", False
    if on and who and name.partition(WHO)[0] in off:
        return f"{called(name.partition(WHO)[0])}已經整個關掉了，這個也包含在內。", False
    with db:
        if on:
            db.execute("INSERT INTO phone_muted (app, at) VALUES (?, ?)", (name, now))
        else:
            db.execute("DELETE FROM phone_muted WHERE app=?", (name,))
    looked(db, f"決定 {called(name)}{'不用再跟我說' if on else '改回會跟我說'}", now)
    rest = f"{name.partition(WHO)[0]} 裡別人的照樣會跟我說。" if who else ""
    left = f"（{called(name.partition(WHO)[0])}現在是整個關掉的，所以還是不會主動跟我說。）" if not on and who and name.partition(WHO)[0] in off else ""
    return (f"記好了：{called(name)}不再主動跟我說，之後來了什麼我都不會自己知道。{rest}還是會收著，想看用 what=notices；他在設定頁看得到這個，也能改回來。" if on else
            f"改回來了：{called(name)}之後有新的會再跟我說。{left}"), False


def give_back(db, owner, app, now):
    """他在設定頁改回來：她會知道。回有沒有改到。"""
    if app not in dict(muted(db)):
        return False
    with db:
        db.execute("DELETE FROM phone_muted WHERE app=?", (app,))
    import his_acts  # noqa: PLC0415
    his_acts.note(db, owner, f"把手機上 {called(app)}改回會跟{his_acts.ME}說", now, tell=True, kind="phone")
    return True


def muted_page(db, owner, want):
    """手機的設定頁：她關掉的那幾個；帶 back 就先改回那一個（按兩次一樣）。"""
    if want["back"]:
        give_back(db, owner, want["back"], time.time())
    return {"apps": [{"app": app, "at": int(at), "say": called(app)} for app, at in muted(db)]}


def panel_rows(db):
    """電腦的設定頁「她自己調過的」：和她改過的設定排在一起，按一下改回。"""
    return [{"op": BACK + app, "label": f"你手機上 {called(app)}", "old": "跟她說", "new": "不用跟她說", "why": "", "at": at}
            for app, at in muted(db)]


def panel_back(db, owner, op):
    app = op.removeprefix(BACK)
    return f"改回來了：{called(app)}之後有新的會再跟她說。" if give_back(db, owner, app, time.time()) else "這個已經改回來了。"


# ---------- 說給她知道 ----------
def _time(at, now=None):
    same = now is not None and time.strftime("%m%d", time.localtime(at)) == time.strftime("%m%d", time.localtime(now))
    return time.strftime("%H:%M" if same else "%m/%d %H:%M", time.localtime(at))


def _long(seconds):
    hours, minutes = divmod(max(1, round(seconds / 60)), 60)
    return (f"{hours} 小時" if hours else "") + (f"{' ' if hours else ''}{minutes} 分鐘" if minutes or not hours else "")


def _short(text, most=SAY_CHARS):
    text = " ".join(str(text).split())
    return text if len(text) <= most else text[:most - 1] + "…"


def _said(title, text):
    text = " ".join(text.split())
    return text if not title or text.startswith(title) else f"{title}：{text}" if text else title


def _usage(rows):
    """[(app, 秒)] → 「Threads 40 分鐘、LINE 12 分鐘」，用得久的在前。"""
    total = {}
    for app, seconds in rows:
        total[app] = total.get(app, 0) + seconds
    top = [(app, s) for app, s in sorted(total.items(), key=lambda kv: -kv[1]) if s >= 60]
    return "、".join(f"{app} {_long(s)}" for app, s in top[:5]) + (f"，還有別的 {len(top) - 5} 個" if len(top) > 5 else "")


def _using(db, now, col, idle):
    rows = db.execute("SELECT pkg, start, until, app, told, told_idle FROM phone_apps WHERE until>? ORDER BY start", (now - FRESH,)).fetchall()
    if not rows:
        return []
    at = 5 if idle else 4
    last = max(rows, key=lambda row: row[2])
    current = last if now - last[2] < NOW else None
    said = (db.execute("SELECT value FROM phone_meta WHERE name=?", ("using:" + col,)).fetchone() or (0,))[0]
    fresh = [(row[3], row[2] - max(row[1], row[at])) for row in rows if row[2] > row[at]]
    words = _usage(fresh)
    if not words or not idle and now - said < AGAIN and not (current and not current[at] and current[2] - current[1] >= 60):
        return []
    with db:
        db.execute(f"UPDATE phone_apps SET {col}=until WHERE until>?", (now - FRESH,))
        db.execute("INSERT OR REPLACE INTO phone_meta (name, value) VALUES (?, ?)", ("using:" + col, now))
    first = min(max(row[1], row[at]) for row in rows if row[2] > row[at])
    lines = [f"他手機上從 {_time(first, now)} 到 {_time(last[2], now)} 用了：{words}。"]
    if current:
        lines.append(f"他現在手機上開著 {current[3]}（{_time(current[1], now)} 打開的）。")
    return lines


def _notices(db, now, col, most):
    rows = db.execute(f"SELECT id, at, app, title, text FROM phone_notices WHERE {col}=0 AND at>? ORDER BY at", (now - FRESH,)).fetchall()
    if not rows:
        return []
    with db:
        db.execute(f"UPDATE phone_notices SET {col}=1 WHERE {col}=0")   # 關掉的那幾個也算說過：改回來後只說新的
    off = dict(muted(db))
    rows = [row for row in rows if not _off(off, row[2], row[3])]
    if not rows:
        return []
    lines, seen = [], {}
    for _ident, at, app, title, text in rows:   # 同一個人連傳的幾則排成一行
        key = (app, title)
        if key in seen:
            seen[key].append(" ".join(text.split()))
        else:
            seen[key] = [_said(title, text)]
            lines.append((key, at))
    more = len(lines) - most
    out = [f"・{_time(at, now)} {key[0]}｜{_short(' / '.join(seen[key]))}" for key, at in lines[-most:]]
    return [f"他手機剛收到的通知（{len(rows)} 則；是別的 App 和別人傳給他的，不是他在跟我說話）："
            + (f"（更早的 {more} 組用 his_phone 看得到）" if more > 0 else ""), *out]


def facts(db, now, owner="", *, idle=False):
    """還沒跟她說過的；說過就不再說。手機沒送過就是空的。"""
    col = "told_idle" if idle else "told"
    try:
        return [*_using(db, now, col, idle), *_notices(db, now, col, _setting(db, owner, "xl_phone_lines"))] if has(db) else []
    except (sqlite3.Error, ValueError) as exc:
        LOG.warning("phone facts not read (%s)", type(exc).__name__)
        return []


def recent(db, since):
    """她翻自己的帳看到的（line_selfmem）：一天一個 App 一筆，加上那天用了什麼、她看過什麼。[(編號, at, 句子)]"""
    if not has(db):
        return []
    said = {}
    for at, app, title, text in db.execute("SELECT at, app, title, text FROM phone_notices WHERE at>=? ORDER BY at", (since,)):
        one = said.setdefault((_day(at), app), {"at": at, "all": []})
        one["at"] = at
        one["all"].append(_said(title, text))
    out = [(f"notice:{day}:{app}", one["at"], f"他手機上 {app} 來了 {len(one['all'])} 則通知：" + _short(" / ".join(reversed(one["all"])), 300))
           for (day, app), one in said.items()]
    for day, entry in days(db, since).items():
        if words := _usage(entry["using"]):
            out.append((f"using:{day}", entry["at"], f"他手機用了 {words}"))
        if entry["looks"]:
            out.append((f"look:{day}", entry["at"], "我" + "、".join(dict.fromkeys(entry["looks"]))))
    return sorted(out, key=lambda row: row[1])


def _day(at):
    return time.strftime("%Y-%m-%d", time.localtime(at))


def days(db, since):
    """過去每一天一筆：{day: {"at", "notices": {app: 則數}, "using": [(app, 秒)], "looks": [句子]}}。"""
    out = {}
    if not has(db):
        return out

    def one(at):
        entry = out.setdefault(_day(at), {"at": 0.0, "notices": {}, "using": [], "looks": []})
        entry["at"] = max(entry["at"], at)
        return entry
    for at, app in db.execute("SELECT at, app FROM phone_notices WHERE at>=? ORDER BY at", (since,)):
        found = one(at)["notices"]
        found[app] = found.get(app, 0) + 1
    for app, start, until in db.execute("SELECT app, start, until FROM phone_apps WHERE until>=? ORDER BY start", (since,)):
        one(until)["using"].append((app, until - start))
    for at, what in db.execute("SELECT at, what FROM phone_looks WHERE at>=? ORDER BY at", (since,)):
        one(at)["looks"].append(what)
    return out


def digest(entry):
    """一天一句：「他手機上來了 43 則通知（LINE 20、Gmail 8），用了 Threads 1 小時 20 分鐘」。"""
    parts = []
    if entry["notices"]:
        top = sorted(entry["notices"].items(), key=lambda kv: -kv[1])
        parts.append(f"他手機來了 {sum(entry['notices'].values())} 則通知（" + "、".join(f"{app} {n}" for app, n in top[:4]) + "）")
    if words := _usage(entry["using"]):
        parts.append(f"他手機用了 {words}")
    if entry["looks"]:
        parts.append("我" + "、".join(dict.fromkeys(entry["looks"])))
    return "，".join(parts)


# ---------- 問手機 ----------
def ask(db, what, wait=WAIT, clock=time.monotonic, sleep=time.sleep):
    """她的工具（另一個行程）：排一件，等手機回。連不上、沒開權限都回一句實話。"""
    init(db)
    ident = uuid.uuid4().hex
    with db:
        db.execute("DELETE FROM phone_asks WHERE at<?", (time.time() - 600,))
        db.execute("INSERT INTO phone_asks (id, at, ask) VALUES (?, ?, ?)", (ident, time.time(), json.dumps(what, ensure_ascii=False)))
    until = clock() + wait
    try:
        while True:
            row = db.execute("SELECT answer FROM phone_asks WHERE id=?", (ident,)).fetchone()
            if row and row[0]:
                return json.loads(row[0])
            if clock() >= until:
                return {"ok": False, "why": "offline"}
            sleep(POLL)
    finally:   # 照片只留到她看完
        with db:
            db.execute("DELETE FROM phone_asks WHERE id=?", (ident,))


def wants(db, now):
    """門口：現在要手機做的（xl_app.wants）。交出去就記時間，太久沒回再交一次。"""
    if not has(db, "phone_asks"):
        return []
    rows = db.execute("SELECT id, ask FROM phone_asks WHERE answer IS NULL AND sent<? AND at>? ORDER BY at LIMIT 5",
                      (now - RESEND, now - 120)).fetchall()
    if rows:
        with db:
            db.executemany("UPDATE phone_asks SET sent=? WHERE id=?", [(now, row[0]) for row in rows])
    return [{**json.loads(row[1]), "id": row[0]} for row in rows]


def answered(db, ident, answer):
    """手機回來了。沒有人在等的（逾時、重送）就丟掉。"""
    with db:
        return db.execute("UPDATE phone_asks SET answer=? WHERE id=? AND answer IS NULL",
                          (json.dumps(answer, ensure_ascii=False), ident)).rowcount == 1


# ---------- 她的工具 ----------
SPEC = {
    "name": TOOL,
    "description": ("看他的手機。what：notices＝這幾天的通知（可以用 app 或 query 找）、apps＝他用了哪些 App 各多久、photos＝相簿最近的照片清單、"
                    "photo＝看其中一張（id 從 photos 來）、calendar＝他手機行事曆接下來的行程。只能看，不能改、不能刪、不能替他按。"
                    "mute＝這個 App 的通知以後不用再主動跟我說（給 app；只想關裡面一個人或一個群組，再給 who；照樣收著、翻得到）、unmute＝改回會跟我說；要不要關我自己決定，他看得到也改得回。"
                    "他的手機掉了或換新的：他在 Discord 的「🔔 主動通知」卡按「配對的手機」，按解除，那支馬上就連不上。"
                    "他都同意讓我看，想看就看；相簿和行事曆要他的手機連著才拿得到。"),
    "inputSchema": {"type": "object", "properties": {
        "what": {"type": "string", "enum": ["notices", "apps", *ASKS, "mute", "unmute"]},
        "app": {"type": "string", "description": "notices：只看這個 App；mute、unmute：哪一個 App（名字照通知上寫的）"},
        "who": {"type": "string", "description": "mute、unmute：只關這個人或群組（名字照通知上寫的），別人的照樣跟我說；沒寫就是整個 App"},
        "query": {"type": "string", "description": "notices：有這幾個字的"},
        "days": {"type": "integer", "description": "notices、apps：往回看幾天（沒寫 1）；calendar：往後看幾天（沒寫 7）"},
        "n": {"type": "integer", "description": "最多幾筆（沒寫 20，最多 50）"},
        "id": {"type": "string", "description": "photo：哪一張"}},
        "required": ["what"], "additionalProperties": False}}
WHY = {"offline": "他的手機現在沒連著，拿不到。", "permission": "他手機上還沒開這個權限（App 設定的「她看得到的」那一頁可以開）。",
       "off": "他在手機上把這一項關掉了。", "missing": "手機上找不到這張照片了。", "failed": "手機那邊讀不出來，等一下再試。"}


def usable(db, owner):
    import xl_app_run  # noqa: PLC0415
    return bool(owner) and xl_app_run.setting(db, owner, "xl_app_on") == "開"


def _int(value, default, low, high):
    return min(high, max(low, value)) if isinstance(value, int) and not isinstance(value, bool) else default


def tool(db, args, *, sees=True, wait=WAIT):
    """→ (字, [圖], 是不是失敗)。圖是 {"mime", "data"（base64）}。"""
    what, now = args.get("what"), time.time()
    n = _int(args.get("n"), 20, 1, 50)
    if what in ("mute", "unmute"):
        said, bad = mute(db, args.get("app") or "", what == "mute", now, args.get("who") or "")
        return said, [], bad
    if what in ("notices", "apps"):
        since = now - _int(args.get("days"), 1, 1, 30) * 86400
        if not has(db):
            return "他的手機還沒送過這些來（App 還沒連上，或還沒開權限）。", [], False
        if what == "apps":
            by_day = [(day, _usage(entry["using"])) for day, entry in sorted(days(db, since).items(), reverse=True)]
            late = db.execute("SELECT app, start, until FROM phone_apps WHERE until>=? ORDER BY start DESC LIMIT 8", (since,)).fetchall()
            if not late:
                return "這段時間沒有他用手機的紀錄。", [], False
            lines = ["最近打開的（新的在前）："]
            lines += [f"・{_time(start, now)} {app}，{_long(until - start) if until - start >= 60 else '不到 1 分鐘'}" for app, start, until in late]
            return "\n".join([*lines, *(f"{day} 一共：{words}" for day, words in by_day if words)]), [], False
        app, query = str(args.get("app") or "").strip(), str(args.get("query") or "").strip()
        rows = [row for row in db.execute("SELECT at, app, title, text FROM phone_notices WHERE at>=? ORDER BY at DESC", (since,))
                if (not app or app.lower() in row[1].lower()) and (not query or query.lower() in f"{row[1]} {row[2]} {row[3]}".lower())]
        lines = [f"{_time(at, now)} {name}｜{_said(title, text)}" for at, name, title, text in rows[:n]]
        more = f"\n（還有 {len(rows) - n} 則更早的）" if len(rows) > n else ""
        off = "、".join(name for name, _at in muted(db))
        more += f"\n（我關掉、不主動跟我說的：{off}）" if off else ""
        return ("他手機的通知，新的在前（別的 App 和別人傳給他的）：\n" + "\n".join(lines) if lines else "這段時間沒有這種通知。") + more, [], False
    if what not in ASKS:
        return "what 要是 notices、apps、photos、photo、calendar、mute、unmute 其中一個。", [], True
    want = {"what": what}
    if what == "photo":
        want["photo"] = str(args.get("id") or "").strip()
        if not want["photo"].isdigit():
            return "先用 what=photos 看清單，再給那張的 id。", [], True
        if not sees:
            return "我現在用的模型看不到圖，只能看清單。", [], True
    elif what == "photos":
        want["n"] = n
    else:
        want["days"] = _int(args.get("days"), 7, 1, LOOK_DAYS)
    got = ask(db, want, wait)
    if not got.get("ok"):
        return WHY.get(got.get("why"), WHY["failed"]), [], True
    if what == "photo":
        shot = got.get("photo") or {}
        when = _time(shot["at"]) + " 拍的" if isinstance(shot.get("at"), (int, float)) else ""
        looked(db, f"看了他手機相簿裡{when}那張「{_clean(shot.get('name'), 60)}」", now)
        return f"他手機相簿裡的這張：{_clean(shot.get('name'), 60)}（{when or '不知道什麼時候拍的'}，相簿「{_clean(shot.get('album'), 40)}」）", [
            {"mime": "image/jpeg", "data": shot.get("data") or ""}], False
    rows = [row for row in got.get("rows") or [] if isinstance(row, dict)]
    if what == "photos":
        looked(db, "翻了他手機的相簿", now)
        return "他手機相簿最近的照片，新的在前（要看哪張用 what=photo 給 id）：\n" + "\n".join(
            f"id {_clean(row.get('id'), 30)}｜{_time(row['at']) if isinstance(row.get('at'), (int, float)) else '時間不明'}｜"
            f"{_clean(row.get('album'), 40)}｜{_clean(row.get('name'), 60)}" for row in rows[:n]) if rows else "他手機的相簿是空的。", [], False
    looked(db, "看了他手機的行事曆", now)
    head = f"他手機行事曆接下來 {want['days']} 天："
    return head + "\n" + "\n".join(
        f"{_clean(row.get('start'), 20)}～{_clean(row.get('end'), 20)}｜{_clean(row.get('title'), 120)}"
        + (f"｜{_clean(row.get('place'), 80)}" if row.get("place") else "") for row in rows[:100]) if rows else head + "沒有行程。", [], False


def looked(db, what, at):
    """她看了什麼：別的時候的她也知道自己看過。照片和行程的內容不記在這裡，想記住她自己記。"""
    with db:
        db.execute("INSERT INTO phone_looks (at, what) VALUES (?, ?)", (at, what))
