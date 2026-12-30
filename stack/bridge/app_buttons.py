"""App 按鈕的一次性代號。手機只拿到代號，要做什麼存在這張表，偽造或改過的都對不到。

抄誰：一次性、過期、同一個請求重送算同一次，照自己的 line_authz.PENDING（「照這樣做」）；這裡要重開還認得，所以放資料庫。
同意動電腦不走這裡，照舊是 line_authz 那一顆。
"""
import json
import secrets
import time

import guard_events
import ui_discord

TTL = {"say": 86400, "choice": 86400, "feedback": 30 * 86400}   # 其他的 10 分鐘
SHORT = 600
SAY = {"expired": "這顆按鈕過期了，重新整理再按一次。", "used": "這顆按過了。", "too_long": "字太多了，縮短一點再送。",
       "bad_request": "這顆現在不能這樣按。"}
PUBLIC = ("type", "label", "style", "confirm", "title", "hint", "max", "multiline", "view", "url", "state", "value")
AGAIN = ("command", "input", "select")   # 只有這幾種可以標 again（可以一直按）


class Refused(Exception):
    def __init__(self, why):
        super().__init__(why)
        self.why = why


class Buttons:
    def __init__(self, db, clock=time.time):
        self.db, self.clock = db, clock
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS app_buttons (token TEXT PRIMARY KEY, key TEXT NOT NULL, "
                       "type TEXT NOT NULL, do TEXT NOT NULL, expires REAL NOT NULL, used TEXT)")
            db.execute("CREATE INDEX IF NOT EXISTS app_buttons_used ON app_buttons (used)")
            db.execute("CREATE TABLE IF NOT EXISTS app_presses (id TEXT PRIMARY KEY, key TEXT NOT NULL, "
                       "type TEXT NOT NULL, at REAL NOT NULL)")  # 可以一直按的那幾顆，每次按記一列

    def mint(self, key, actions):
        """還沒有代號的按鈕（app_cards）→ 給手機的樣子。key＝按鈕所在那一則或那張卡。"""
        now, out = self.clock(), []
        with self.db:
            self.db.execute("DELETE FROM app_buttons WHERE expires<?", (now - 7 * 86400,))
            self.db.execute("DELETE FROM app_presses WHERE at<?", (now - 7 * 86400,))
            for action in actions or ():
                made = {name: action[name] for name in PUBLIC if name in action}
                if action["type"] in ("open", "link", "approve"):
                    out.append(action if action["type"] == "approve" else made)
                    continue
                options = action.get("options") or ()
                do = [option["do"] for option in options] if options else action["do"]
                # 會刪東西的，標了也不算：一定要一顆按一次
                again = action.get("again") is True and action["type"] in AGAIN and action.get("style") != "danger"
                if again:
                    made["again"] = True
                made["token"], until = secrets.token_urlsafe(12), int(now + TTL.get(action["type"], SHORT))
                made["expires_at"] = until
                if options:
                    made["options"] = [{"value": str(n), "label": option["label"], "chosen": bool(option.get("chosen"))}
                                       for n, option in enumerate(options)]
                self.db.execute("INSERT INTO app_buttons VALUES (?, ?, ?, ?, ?, NULL)", (
                    made["token"], key, action["type"],
                    json.dumps({"do": do, "max": action.get("max"), "again": again}, ensure_ascii=False), until))
                out.append(made)
        return out

    def card(self, key, card):
        """整張卡的按鈕都換成有代號的。"""
        return {**card, "sections": [{**part, "actions": self.mint(key, part["actions"])} for part in card["sections"]]}

    def press(self, token, ident, value=None):
        """按下去：對得到、沒過期、沒按過 → {"type", "do", "key"}；不行就丟 Refused。
        還沒記成按過：真的交出去了才叫 used()，忙的時候可以再按。"""
        row = self.db.execute("SELECT key, type, do, expires, used FROM app_buttons WHERE token=?", (token,)).fetchone()
        if not row or not row[4] and row[3] < self.clock():
            self._refuse("expired")
        key, kind, plan, _, used = row
        if used and used != ident:
            self._refuse("used")
        plan = json.loads(plan)
        do = plan["do"]
        if kind == "select":
            if not str(value or "").isascii() or not str(value or "").isdigit() or int(value) >= len(do):
                raise Refused("bad_request")
            do = do[int(value)]
        elif kind == "input":
            text = str(value or "").replace("\x01", "").strip()
            if not text:
                raise Refused("bad_request")
            if len(text) > (plan["max"] or 1000):
                raise Refused("too_long")
            modal = ui_discord.modal_action(do)
            do = ui_discord.modal_job(modal, text) if modal else do + text
        return {"type": kind, "do": do, "key": key}

    @staticmethod
    def _refuse(why):
        guard_events.note("app_button", why, "block", "app.action")
        raise Refused(why)

    def used(self, token, ident):
        """這一次交出去了。可以一直按的不算用掉，只記這次是哪一顆。"""
        key, kind, plan = self.db.execute("SELECT key, type, do FROM app_buttons WHERE token=?", (token,)).fetchone()
        with self.db:
            if json.loads(plan).get("again"):
                self.db.execute("INSERT OR IGNORE INTO app_presses VALUES (?, ?, ?, ?)", (ident, key, kind, self.clock()))
            else:
                self.db.execute("UPDATE app_buttons SET used=? WHERE token=? AND used IS NULL", (ident, token))

    def owner(self, ident):
        """這次按下去的是哪一則或哪張卡的按鈕：(key, type)；不是按鈕來的回 None。"""
        return self.db.execute("SELECT key, type FROM app_buttons WHERE used=? UNION ALL "
                               "SELECT key, type FROM app_presses WHERE id=?", (ident, ident)).fetchone()
