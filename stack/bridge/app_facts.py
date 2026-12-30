"""手機告訴她的事（打開過 App、半夜還在 App 裡、這句過了幾點就不用理、現在別吵我到幾點、交代的事的期限、收藏了哪張明信片）。聊天和閒時醒來各說一次，說過就不再說。
要不要提、怎麼說是她的事；這裡只寫發生了什麼。半夜的時段照 DSH Go 的 companion_late_use.dart（23:00～07:00、開著滿 15 分鐘）。

做法同 pet_touch、discord_human 的表情：told／told_idle 兩欄。xl-host 的閒時會話也讀這裡，所以只用標準函式庫。
"""
import sqlite3
import time

import his_acts

KEEP = 7 * 86400.0
QUIET_OPEN = 600.0      # 打開 App 這麼久了才開口，就說那時候他沒說話；更近的說「剛打開」
LATE = (23, 7)          # 幾點到幾點算半夜
STAY_MIN = 900.0        # 開著多久才算待著
STAY_KEEP = 12 * 3600.0  # 半夜的事，過了這麼久就不提了


def note(db, event_id, kind, at, until=0.0):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS app_notes (event_id TEXT PRIMARY KEY, kind TEXT NOT NULL, at REAL NOT NULL, "
                   "until REAL NOT NULL, told INTEGER NOT NULL DEFAULT 0, told_idle INTEGER NOT NULL DEFAULT 0)")
        db.execute("DELETE FROM app_notes WHERE at<?", (at - KEEP,))
        fresh = db.execute("INSERT OR IGNORE INTO app_notes (event_id, kind, at, until) VALUES (?, ?, ?, ?)",
                           (event_id, kind, at, until)).rowcount == 1
    if fresh and (what := _kept(event_id, kind, until)):   # 這張幾天後就清；留一份她以後翻得到的
        his_acts.note(db, "", what, at)


def _kept(event_id, kind, until):
    return {"open": "打開手機上的 App", "stay": "半夜還待在手機的 App 裡",
            "quiet": "在手機上按了「現在別吵我」" if until else "在手機上關掉了「現在別吵我」",
            "helper": f"在手機上停掉了{his_acts.ME}派出去的幫手「{his_acts.clip(event_id.split(':', 3)[-1])}」",
            "card": f"把{his_acts.ME}寄的明信片「{event_id.split(':', 2)[-1]}」收進手帳"}.get(kind, "")


def _late(at):
    hour = time.localtime(at).tm_hour
    return hour >= LATE[0] or hour < LATE[1]


def _night(at):
    """這是哪一晚的半夜（早上七點前算前一晚）。"""
    return time.strftime("%Y%m%d", time.localtime(at - LATE[1] * 3600))


def stay(db, at, until):
    """他從 at 打開 App 到 until 還開著。白天的不記；同一次打開只有一筆，時間往後推。"""
    if until - at < STAY_MIN or not _late(until):
        return
    ident = f"stay:{at:.0f}"
    note(db, ident, "stay", at, until)
    with db:
        db.execute("UPDATE app_notes SET until=? WHERE event_id=? AND until<?", (until, ident, until))


def quiet(db, at, until):
    """「現在別吵我」到 until；0 是關掉。手機自己把通知靜音，這裡只讓她知道。"""
    note(db, f"quiet:{at:.3f}", "quiet", at, until)


def helper_stopped(db, rid, helper, name, at):
    """他在手機上停掉她派出去的一個幫手。"""
    note(db, f"helper:{rid}:{helper}:{name}", "helper", at)


def card(db, ident, text, kept, at):
    """他把她寄的明信片收進手帳；又拿掉的，她還沒聽說就不提了。"""
    if kept:
        note(db, f"card:{ident}:{' '.join(text.split())[:30]}", "card", at)
        return
    his_acts.note(db, "", f"把{his_acts.ME}寄的明信片「{his_acts.clip(text, 30)}」從手帳拿掉", at)
    with db:
        db.execute("DELETE FROM app_notes WHERE kind='card' AND event_id LIKE ? AND told=0 AND told_idle=0", (f"card:{ident}:%",))


def _quiet(db, now, col, idle):
    """只看最後按的那一次。聊天說一次；閒時還沒到點，每次醒來都看得到。"""
    rows = db.execute(f"SELECT event_id, at, until, {col} FROM app_notes WHERE kind='quiet' ORDER BY at DESC LIMIT 2").fetchall()
    if not rows or rows[0][3] and not (idle and rows[0][2] > now):
        return []
    ident, at, until, _ = rows[0]
    with db:
        db.execute(f"UPDATE app_notes SET {col}=1 WHERE event_id=?", (ident,))
    if until > now:
        return [f"他 {_clock(at)} 在手機上按了「現在別吵我」，到 {_clock(until)}。"]
    if not until and len(rows) > 1 and rows[1][3] and rows[1][2] > at:   # 她知道他按過，才跟她說關掉了
        return [f"他 {_clock(at)} 把「現在別吵我」關掉了。"]
    return []


def _due_table(db):
    db.execute("CREATE TABLE IF NOT EXISTS app_due (request_id TEXT PRIMARY KEY, what TEXT NOT NULL, due REAL NOT NULL, at REAL NOT NULL, "
               "told INTEGER NOT NULL DEFAULT 0)")


def due(db, rid, what, until, now):
    """他在手機「交代的事」那頁設的期限；0 是拿掉。程式不催、不取消，只讓她知道。"""
    with db:
        _due_table(db)
        db.execute("DELETE FROM app_due WHERE at<? AND due<?", (now - 30 * 86400, now))
        db.execute("INSERT INTO app_due (request_id, what, due, at) VALUES (?, ?, ?, ?) ON CONFLICT(request_id) DO UPDATE SET "
                   "due=excluded.due, at=excluded.at, told=CASE WHEN told=0 THEN 0 ELSE 2 END", (rid, what, until, now))
    his_acts.note(db, "", f"幫交代{his_acts.ME}的「{his_acts.clip(what)}」" + (f"設了期限（{_clock(until)} 前）" if until else "拿掉了期限"), now)


def dues(db):
    try:
        return dict(db.execute("SELECT request_id, due FROM app_due WHERE due>0").fetchall())
    except sqlite3.Error:
        return {}


def move_due(db, old, new, now):
    """他再說一次、或連發的幾則併成一件：編號換了，期限跟過去。過了的不跟。"""
    try:
        with db:
            db.execute("UPDATE OR IGNORE app_due SET request_id=? WHERE request_id=? AND due>?", (new, old, now))
    except sqlite3.Error:   # 沒設過期限
        pass


def _dues(db, now, idle):
    """聊天說一次；閒時只要還沒到點，醒來都看得到。過了、做完了、取消了的不提；拿掉的，她聽過才提。
    told：0 還沒聽過、1 說了、2 聽過之後他又改了。"""
    try:
        rows = db.execute("SELECT request_id, what, due, told FROM app_due ORDER BY at").fetchall()
    except sqlite3.Error:
        return []
    out = []
    for rid, what, until, told in rows:
        if until and until <= now or not until and (idle or told != 2) or not idle and told == 1 or _ended(db, rid):
            continue
        if not idle:
            with db:
                db.execute("UPDATE app_due SET told=1 WHERE request_id=?", (rid,))
        name = f"「{what[:80]}」" if what else "他交代的一件事"
        out.append(f"{name}他在手機上設了期限：{_clock(until)} 前。" if until else f"{name}原本設的期限，他拿掉了。")
    return out


def _ended(db, rid):
    try:
        return bool(db.execute("SELECT 1 FROM ob_work WHERE request_id=? AND (outcome='done' OR delivery='cancelled')", (rid,)).fetchone())
    except sqlite3.Error:
        return False


def _clock(at):
    return time.strftime("%m/%d %H:%M", time.localtime(at))


def _long(seconds):
    hours, minutes = divmod(int(seconds // 60), 60)
    return (f"{hours} 小時" if hours else "") + (f"{minutes} 分鐘" if minutes else "")


def _told_tonight(db, col, until):
    """這一晚已經說過了（他關掉又打開也不再說一次）。"""
    return any(_night(at) == _night(until) for (at,) in db.execute(f"SELECT until FROM app_notes WHERE kind='stay' AND {col}=1"))


def facts(db, now, event_id="", *, idle=False):
    return [*_facts(db, now, event_id, idle), *_dues(db, now, idle)]


def _facts(db, now, event_id, idle):
    """還沒說過的事實，一件一行；說過就不再說。event_id：聊天這一輪是哪一則（併進來的前幾則也算）。"""
    col = "told_idle" if idle else "told"
    try:
        rows = db.execute(f"SELECT n.event_id, n.kind, n.at, n.until, j.status FROM app_notes n LEFT JOIN jobs j ON "
                          f"j.channel='app' AND j.event_id=n.event_id WHERE n.{col}=0 ORDER BY n.at").fetchall()
    except sqlite3.Error:  # 沒有這張表＝App 沒開過
        return []
    lines, done, opened, stayed, inside = _quiet(db, now, col, idle), [], None, None, set()
    for ident, kind, at, until, status in rows:
        if kind == "open":
            opened, done = at, [*done, ident]
        elif kind == "stay":
            stayed, done = (at, until), [*done, ident]
            inside.add(at)
        elif kind == "quiet":
            continue
        elif kind == "helper":
            done.append(ident)
            name = ident.split(":", 3)[3]
            lines.append(f"你派出去的幫手{f'「{name}」' if name else ''}，他 {_clock(at)} 在手機上停掉了。")
        elif kind == "card":
            done.append(ident)
            lines.append(f"你寄的那張明信片「{ident.split(':', 2)[2]}」，他 {_clock(at)} 收進手帳了。")
        elif not idle and (ident == event_id or status == "merged"):
            done.append(ident)
            lines.append(f"他傳這句時說好：過了 {_clock(until)} 就不用理它了。")
    if stayed and now - stayed[1] < STAY_KEEP and not _told_tonight(db, col, stayed[1]):
        at, until = stayed
        lines.insert(0, f"半夜了，他 {_clock(at)} 打開手機上的 App，到 {_clock(until)[-5:]} 還開著，待了 {_long(until - at)}。")
        opened = None if opened in inside else opened
    if opened:
        early = not idle and now - opened >= QUIET_OPEN
        lines.insert(0, f"他剛打開手機上的 App（{_clock(opened)}）。" if now - opened < QUIET_OPEN else
                     f"他 {_clock(opened)} 打開過手機上的 App{'，那時候沒有說話' if early else ''}。")
    if done:
        with db:
            db.executemany(f"UPDATE app_notes SET {col}=1 WHERE event_id=?", [(ident,) for ident in done])
    return lines
