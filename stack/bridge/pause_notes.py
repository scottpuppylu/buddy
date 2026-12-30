"""「這段先不要記」：standby 的開關。設定頁最上面、電腦聊天頁各有一顆。

開著的時候她照常回話，這段對話不進封存、記憶、日記，也不自己看螢幕、不主動說、不設提醒、桌寵睡著。什麼時候用：電腦借別人聊一下、測試、今天只想隨口講講。
- 開關存在 pause_notes 表（一次一列：從什麼時候到什麼時候），重開程式照舊；讀不到就當開著。
- 一則算不算在這段裡，看他傳的時間（covers）：開著時傳的，回完才關掉也不記；開之前傳的照記。
- 關掉的時候還在回這段的最後一則：等她回完才真的關（wrapping），她手上的工具到那時候才又能記。
- 關掉以後：聊天頁上這段的字和附檔一起清掉（settle）；她接下來換一段新的對話，這段的原話不帶過去（refresh）。
- 不會不見的寫在 ABOUT，畫面上按鈕旁邊就是這一句。
"""
import asyncio
import json
import logging
import sqlite3
import time

from her_name import HER

LOG = logging.getLogger("line.pause_notes")
OP = "pause_notes"            # 設定頁送來的名字
LABEL = "這段先不要記"
ABOUT = ("開著時照常聊，但這段不進記憶、日記和對話紀錄，也不自己看螢幕、不主動找你、不設提醒。關掉時聊天頁上這段會清掉。"
         f"會留下的：你請{HER}做的事和檔案、看過的網址、模型程式的對話檔、花費數字，還有 Discord 和手機 App 上的訊息。")
ON_SAID, OFF_SAID = "好，從現在開始這段先不記。", "關掉了，接下來照常記。"
HOLD = f"「{LABEL}」開著，這個先不存；關掉以後再說一次。"   # 他自己按「記住內容」、新增提醒、新增到價
FACT = "他把「這段先不要記」打開了：這段不進我的記憶、日記和對話紀錄，提醒也先不能設。"
AFTER = "{first} 到 {last} 他開著「這段先不要記」：那段他有跟我說話，只是內容沒有留下來。他問起那時候說的事，我查不到是因為這樣，不是他沒說過。"
WRAP_MAX = 900.0              # 關掉以後最多等她幾秒把最後一則回完
TICK = 1.0


def init(db):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS pause_notes (id INTEGER PRIMARY KEY AUTOINCREMENT, since REAL NOT NULL, until REAL, "
                   "settled INTEGER NOT NULL DEFAULT 0, renewed INTEGER NOT NULL DEFAULT 0)")


def _has(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def covers(db, first, last=None):
    """first 到 last 之間傳的這幾句，有沒有哪一句落在開著的那段。讀不到就當有。"""
    if db is None:
        return False
    try:
        return _has(db, OP) and db.execute("SELECT 1 FROM pause_notes WHERE since<=? AND (until IS NULL OR until>?) LIMIT 1",
                                           (first if last is None else last, first)).fetchone() is not None
    except sqlite3.Error as exc:
        LOG.warning("pause_notes unreadable (%s)", type(exc).__name__)
        return True


def said_during(db, event, now):
    """xl-host 收到的這一則（等他講完併起來的也算）是不是開著時傳的。"""
    times = event.get("times") or {}
    return covers(db, float(times.get("received") or now), float(times.get("last_in") or now))


def fact(item, over):
    """這一輪要讓她知道的一句：現在開著，或剛才開著過（over＝refresh 回的）。都不是就空的。"""
    if item.get("paused"):
        return FACT
    return AFTER.format(**{name: time.strftime("%m/%d %H:%M", time.localtime(at)) for name, at in zip(("first", "last"), over)}) if over else ""


def refresh(rotation, db, bases):
    """xl-host：關掉以後的第一輪。那段聊過的話就換一段新的對話，開著之後的原話不帶過去。回他剛才從什麼時候到什麼時候開著（沒有就 None）。"""
    if db is None or not _has(db, OP):
        return None
    rows = db.execute("SELECT id, since, until FROM pause_notes WHERE until IS NOT NULL AND renewed=0 ORDER BY id").fetchall()
    if not rows:
        return None
    since, until = rows[0][1], rows[-1][2]
    talked = False
    for base in bases:
        if rotation.last_said(base) >= since:
            talked = True
            rotation.force(base, f"{OP}-{rows[-1][0]}", since, why="pause")
    with db:
        db.executemany("UPDATE pause_notes SET renewed=1 WHERE id=?", [(row[0],) for row in rows])
    return (since, until) if talked else None


def wipe(db, since, until):
    """他開著的時候在電腦聊天頁說的、她回那幾則的：字、表情、附檔，還有「回覆哪一句」留的原話。提醒、通知、開著之前傳的都不動。"""
    for table in ("dc_quotes", "dc_reactions"):   # 他回覆的是哪一句、按了哪一句：各平台都記在這兩張，留著原話
        if _has(db, table):
            with db:
                db.execute(f"DELETE FROM {table} WHERE at>=? AND at<?", (since, until))
    if not _has(db, "web_talk"):
        return
    mine = "SELECT rid FROM web_talk WHERE role='me' AND at>=? AND at<?"
    rows = db.execute(f"SELECT key, files FROM web_talk WHERE kind='' AND rid IN ({mine})", (since, until)).fetchall()
    keys = [(row[0],) for row in rows]
    files = [file["id"] for row in rows for file in json.loads(row[1])]
    with db:
        db.executemany("DELETE FROM web_marks WHERE key=?", keys)
        db.executemany("DELETE FROM web_talk WHERE key=?", keys)
        if files:
            import app_store  # noqa: PLC0415
            for ident in files:
                db.execute("DELETE FROM app_blobs WHERE id=? OR key=?", (ident, "thumb:" + ident))
                app_store.folder().joinpath(f"{ident}.bin").unlink(missing_ok=True)


class Store:
    """放在 app.STANDBY["store"]。只有 bridge 會改；別的行程看表，或看 her_log 公布的。"""

    def __init__(self, db, owner=lambda: ""):
        init(db)
        self.db, self.owner = db, owner

    def _last(self):
        return self.db.execute("SELECT id, since, until, settled FROM pause_notes ORDER BY id DESC LIMIT 1").fetchone()

    def on(self):
        row = self._last()
        return row is not None and row[2] is None

    def active(self, _sender=None):
        """還不能記嗎：開著，或剛關掉、那段的最後一則還沒回完。"""
        row = self._last()
        return row is not None and (row[2] is None or not row[3])

    def state(self):
        row = self._last()
        on = row is not None and row[2] is None
        return {"on": on, "from": time.strftime("%m/%d %H:%M", time.localtime(row[1])) if on else "", "wrapping": bool(row is not None and not on and not row[3])}

    def set(self, on, now=None):
        """按下去。已經是那樣就不動。回現在的樣子。"""
        now = time.time() if now is None else now
        if bool(on) != self.on():
            with self.db:
                if on:   # 剛關掉又打開：前一段先照關掉那樣收好
                    self.db.execute("INSERT INTO pause_notes (since) VALUES (?)", (now,))
                else:
                    self.db.execute("UPDATE pause_notes SET until=? WHERE until IS NULL", (now,))
            self.settle(now)
            self._publish(now)
        return self.state()

    def _publish(self, now=None):
        """馬上讓她的工具和 xl-host 知道；沒寫成的 her_log.publish_loop 會補。"""
        import her_log  # noqa: PLC0415
        owner = self.owner()
        if owner:
            her_log.publish_standby(self.db, owner, "on" if self.active() else "off", now=now)

    def _busy(self, since, until, now):
        """那段的最後幾則她還在回。"""
        return now - until < WRAP_MAX and _has(self.db, "jobs") and self.db.execute(
            "SELECT 1 FROM jobs WHERE received_at>=? AND received_at<? AND status IN ('xl', 'xlhold', 'queued', 'running') LIMIT 1",
            (since, until)).fetchone() is not None

    def settle(self, now=None):
        """關掉了、最後一則也回完了：把那段在這台電腦的聊天頁上留的清掉。回收好了幾段。"""
        now, done = time.time() if now is None else now, 0
        for ident, since, until in self.db.execute("SELECT id, since, until FROM pause_notes WHERE until IS NOT NULL AND settled=0").fetchall():
            if self._busy(since, until, now):
                continue
            wipe(self.db, since, until)
            with self.db:
                self.db.execute("UPDATE pause_notes SET settled=1 WHERE id=?", (ident,))
            done += 1
        return done

    async def loop(self):
        """bridge 的背景工作：上次關掉後沒收完的（重開過、最後一則還沒回完）在這裡收。"""
        while True:
            try:
                if self.settle():
                    self._publish()
            except sqlite3.Error as exc:
                LOG.warning("pause_notes not settled (%s)", type(exc).__name__)
            await asyncio.sleep(TICK)


# ---------- 設定頁 ----------
def _store(hooks):
    return hooks["pause"]() if "pause" in hooks else None


def panel_state(hooks):
    """設定頁最上面那一塊；她還沒準備好就不畫。"""
    store = _store(hooks)
    return {**store.state(), "label": LABEL, "about": ABOUT} if store else None


def panel_act(hooks, on):
    store = _store(hooks)
    if store is None:
        return "還沒準備好，等一下再試。"
    store.set(on)
    return ON_SAID if on else OFF_SAID
