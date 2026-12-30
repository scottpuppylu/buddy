"""她在手機房間裡能做的動作。手機把舞台做得出來的報上來，名字和開關存在這裡；她回話時照桌寵那個標記挑一個。

做法照 line_pet_act.own_moves（自動取名、看不懂的和零件開關不給她、最多 24 個、同名編號）；標記和次數上限就是桌寵那一份
（line_pet_act.split、Budget，設定 self_act、self_hourly）。xl-host 是另一個行程，從同一張表讀。
說明的分法也照桌寵那一份（line_pet_act.body、ways）：她現在怎麼樣、怎麼寫、挑得到什麼，xl-host 一段對話各說一次（xl_notes.take_ways）。
「改名」「開關」的樣子參考 DSH Go 的 companion_moves.dart（AGPL-3.0，見 NOTICES）。
"""
import re
import sqlite3

import guard_events
import his_acts
import line_inner
import line_pet_act
import line_pet_presence

MARK = "app:"      # 標記選到的是手機的動作，不是桌寵的（picked["anim"] 的開頭）
NAME_MAX = 20
NO_LIMIT = 10 ** 6
BODY = "他在手機上看得到你"
NOTE = ("〔動作：名稱〕寫在回話最後另起一行，手機房間裡的我會照著做，他看不到那行字；一則最多一個。\n"
        "〔動作〕手機房間裡現在挑得到的：{names}")  # 兩行都是「說一次」的（xl_notes.WAYS、LIST）
_BRACKETS = re.compile(r"[〔〕\[\]［］【】（）()]")


def _table(db):
    db.execute("CREATE TABLE IF NOT EXISTS app_moves (id TEXT PRIMARY KEY, pos INTEGER NOT NULL, raw TEXT NOT NULL, "
               "kind TEXT NOT NULL, name TEXT NOT NULL DEFAULT '', on_ INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS app_moved (id TEXT NOT NULL)")  # 一列：她上一個動作


def _rows(db):
    """整張清單，照手機報的順序。name、on 已經算好（他改過的優先）。沒報過是 None。"""
    try:
        rows = db.execute("SELECT id, raw, kind, name, on_ FROM app_moves ORDER BY pos").fetchall()
    except (sqlite3.Error, AttributeError):  # 沒有這張表＝手機還沒報過
        return None
    out, taken = [], set()
    for ident, raw, kind, his, on in rows:
        auto = line_pet_act.auto_label(raw)
        base = label = _BRACKETS.sub("", his or auto).strip()[:NAME_MAX] or "動作"
        n = 2
        while label in taken:
            label, n = f"{base} {n}", n + 1
        taken.add(label)
        clear = line_pet_act._WORD.search(auto) and not line_pet_act._SWITCH.search(raw) and not line_pet_act._IDLE.match(raw)
        out.append({"id": ident, "name": label, "kind": kind, "on": bool(clear if on is None else on)})
    return out or None


def _seen(db):
    return {row["id"]: (row["name"], row["on"]) for row in _rows(db) or ()}


def offered(db):
    """她現在挑得到的 {名字: MARK+id}。手機沒報過清單回 None（照舊用桌寵那一份）。"""
    rows = _rows(db)
    if rows is None:
        return None
    return dict([(row["name"], MARK + row["id"]) for row in rows if row["on"]][:line_pet_act.OWN_MOST])


class Moves:
    def __init__(self, db, clock):
        self.db, self.clock, self.budget, self.told = db, clock, line_pet_act.Budget(), 0.0

    def ask(self, want):
        """moves 介面：want 是 app_room.asked 整理過的。先換清單再改；重送結果一樣。"""
        with self.db:
            _table(self.db)
            if want["list"] is not None:
                kept = {row[0]: row[1:] for row in self.db.execute("SELECT id, name, on_ FROM app_moves")}
                self.db.execute("DELETE FROM app_moves")
                self.db.executemany("INSERT INTO app_moves VALUES (?,?,?,?,?,?)", [
                    (row["id"], pos, row["name"], row["kind"], *kept.get(row["id"], ("", None)))
                    for pos, row in enumerate(want["list"])])
            before = _seen(self.db)
            for row in want["set"]:
                if "name" in row:
                    self.db.execute("UPDATE app_moves SET name=? WHERE id=?", (row["name"], row["id"]))
                if "on" in row:
                    self.db.execute("UPDATE app_moves SET on_=? WHERE id=?", (int(row["on"]), row["id"]))
        self._tell(want["set"], before)
        return {"most": line_pet_act.OWN_MOST, "moves": _rows(self.db) or []}

    def _tell(self, changed, before):
        """他改了她哪個動作的名字、開關：真的有變的才記，讓她知道。"""
        now = _seen(self.db)
        for ident in dict.fromkeys(row["id"] for row in changed):
            (was, was_on), (name, on) = before.get(ident, now.get(ident, ("", None))), now.get(ident, ("", None))
            if name != was:
                his_acts.note(self.db, "", f"把{his_acts.ME}的動作「{was}」改叫「{name}」", self.clock(), tell=True)
            if on != was_on and on is not None:
                his_acts.note(self.db, "", f"把{his_acts.ME}的動作「{name}」{'打開' if on else '關掉'}了", self.clock(), tell=True)

    def _hourly(self, sender):
        """(這個小時最多幾次, 算不算上限)。他關了 self_act 是 0；上限要他自己在設定頁選過才算，沒選過只拿來決定什麼時候告訴她動了幾次。"""
        if line_pet_presence.setting(self.db, sender, "self_act") != "on":
            return 0, True
        his = line_inner.setting(self.db, sender, "pet_self_hourly", "") != ""
        return int(line_pet_presence.setting(self.db, sender, "self_hourly")), his

    def note(self, sender):
        """回話前給她的附註，一行一件：她現在怎麼樣、記號怎麼寫、挑得到什麼（xl-host 一段對話各說一次）。
        沒報過清單回 None（桌寵那份照舊），現在不能動回空字串。"""
        names = offered(self.db)
        if names is None:
            return None
        (usual, limit), now = self._hourly(sender), self.clock()
        room = self.budget.room(now, usual)
        if not names or not (room or usual and not limit):
            return ""
        done = ""
        if not room and now - self.told >= 3600:
            self.told, done = now, f"（這一小時你在他手機房間裡已經動了 {len(self.budget.times)} 次。）"
        return "\n".join(x for x in (self._body(names), done, NOTE.format(names="、".join(names))) if x)

    def _body(self, names):
        """她現在怎麼樣。上一個動作照她自己寫的樣子寫，還沒動過就是站著（同 line_pet_act.body）；現在挑不到的不寫。"""
        try:
            row = self.db.execute("SELECT id FROM app_moved").fetchone()
        except sqlite3.OperationalError:  # 還沒動過，沒有這張表
            row = None
        last = next((name for name, ident in names.items() if row and ident == MARK + row[0]), "")
        return BODY + (f"，上一個動作是〔動作：{last}〕。" if last else "，你站著。")

    def take(self, sender, anim):
        """她挑了 → 給手機的 {"id", "name"}。超過他自己設的上限就不帶，話照送。"""
        name = next((name for name, ident in (offered(self.db) or {}).items() if ident == anim), None)
        if name is None:
            return None
        usual, limit = self._hourly(sender)
        if not self.budget.take(self.clock(), usual if limit else NO_LIMIT):
            guard_events.note("app_act_hourly", "act", "block", "app.send")
            return None
        with self.db:
            _table(self.db)
            self.db.execute("DELETE FROM app_moved")
            self.db.execute("INSERT INTO app_moved VALUES (?)", (anim[len(MARK):],))
        return {"id": anim[len(MARK):], "name": name}
