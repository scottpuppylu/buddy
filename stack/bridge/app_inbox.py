"""夥伴 App 的收件匣。她的泡泡先寫進這裡，寫成功才算送出；手機說收到（ack）之前不刪。

抄誰：
- 自己的 discord_outbox.py：先存再送、CREATE TABLE IF NOT EXISTS、每次寫入一個 `with db:` 交易；
  standby 開著時主動訊息先等、關掉再送。
- Matrix `/sync`（https://spec.matrix.org/latest/client-server-api/#syncing ）：client 帶上次的位置，
  回應給下一個位置（last_seq＝next_batch），一次拿不完就說還有（more＝limited）。
- 不用套件的原因：persist-queue、litequeue 是「一個人拿走就沒了」的工作佇列；這裡要每支手機各有自己的位置、
  可以重拿，還要和 jobs 在同一個資料庫。

表都在 bridge 自己的資料庫。呼叫的都在同一個事件迴圈（門口也跑在裡面）。
"""
import json
import re
import secrets
import time

import pet_ask

PAGE = 50
PAGE_CHARS = 200_000    # 一頁的字數上限（至少給一則）
KEEP = 30 * 86400       # 手機都收到以後再留多久
QUOTE_CHARS = 300

# 每筆多帶的欄位（type、room 以外的都收在 more 這一欄），和沒帶時的預設。格式見 APP1_PROTOCOL.md。
MORE = {"from": "app", "format": "plain", "quote": None, "files": [], "card": None, "ref": None, "map": None, "act": None, "extra": {}}
QUIET = ("retract", "react", "card_update", "action_done", "presence", "read")  # 手機沒說會處理就不送的事件
FILES_LINE = "還有 {n} 個檔案，這版 App 還收不了。"
MINE_LINE = "（傳了 {n} 個檔案）"

# 她用了 Markdown 的樣子。只有手機會畫的才算；顏文字的 ` 和 *、井字標籤、單獨一行的「- 」都不算。
MARKDOWN = re.compile(r"""
      ^```.*?^```                                     # 程式碼
    | \*\*(?=[^\s*])[^*\n]*(?<=\S)\*\*                # **重點**
    | (?<!`)`(?=[\w./~$<-])[^`\n]*(?<=\S)`(?!`)       # `指令`
    | ^\#{1,4}[ ]\S | ^>[ ](?!<)\S                    # 標題、引用
    | ^\|?[ ]*:?-{3,}:?[ ]*\|                         # 表格
    | \[[^\]\n]+\]\(https?://                         # 連結
    | (?:^[ ]{0,3}(?:[-*+]|\d{1,2}[.)])[ ]+\S[^\n]*(?:\n+|\Z)){2}   # 清單，兩項以上
    """, re.M | re.S | re.X)


def written(text):
    """她這段字要用哪種 format 送：plain 或 md。"""
    return "md" if MARKDOWN.search(text or "") else "plain"


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _fit_files(item, can):
    """這支手機收不了的檔拿掉，照實說有幾個。語音是她那句話的聲音，字已經有了，收不了就不提。"""
    left = [file for file in item["files"] if file["kind"] in can]
    lost = sum(file["kind"] not in can and file["kind"] != "voice" for file in item["files"])
    item["files"] = left
    if not lost or item["role"] == "me" and item["text"]:
        return
    line = (MINE_LINE if item["role"] == "me" else FILES_LINE).format(n=lost)
    if not left and not item["text"] and item["role"] != "me":
        item["kind"] = "notice"
    item["text"] = f"{item['text']}\n{line}".strip()


def _item(row, can):
    """資料庫的一列 → 給這支手機的一筆；它不會處理的回 None。"""
    seq, key, role, kind, request_id, text, part, total, actions, at, type_, room, more = row
    if type_ in QUIET and type_ not in can or room != "chat" and room not in can:
        return None
    if type_ == "edit" and "edit" not in can:
        type_ = "message"  # 不會改訊息的手機：答案當成新的一則，不能漏
    actions = json.loads(actions)
    choices = [action["label"] for action in actions if action["type"] == "choice"]
    if choices and "choice" not in can:
        text = pet_ask.with_choices(text, choices)  # 沒有選項按鈕的手機：照字列出來
    item = {"seq": seq, "key": key, "type": type_, "role": role, "kind": kind, "room": room, "request_id": request_id,
            "text": text, "part": part, "total": total, "at": int(at), **MORE, **json.loads(more),
            "actions": [action for action in actions if action["type"] == "approve" or action["type"] in can]}
    if "card" not in can:
        item["card"] = None
    if type_ == "card_update" and (item["card"] or {}).get("kind") == "link" and "link_card" not in can:
        return None
    for name in ("map", "act"):
        if name not in can:
            item[name] = None
    if item["files"]:
        _fit_files(item, can)
    if type_ == "message" and not (item["text"] or item["files"] or item["card"]):
        return None
    return item


class Inbox:
    def __init__(self, db, clock=time.time):
        self.db, self.clock = db, clock
        self.version = 0  # 有新東西就加一；門口等訊息時看這個，不用一直查資料庫
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS app_inbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                       "key TEXT NOT NULL UNIQUE, role TEXT NOT NULL, kind TEXT NOT NULL, request_id TEXT NOT NULL, "
                       "text TEXT NOT NULL, part INTEGER NOT NULL, total INTEGER NOT NULL, actions TEXT NOT NULL, "
                       "at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS app_cursor (device TEXT PRIMARY KEY, acked INTEGER NOT NULL, "
                       "read INTEGER NOT NULL, addr_n INTEGER NOT NULL DEFAULT 0)")
            db.execute("CREATE TABLE IF NOT EXISTS app_in (id TEXT PRIMARY KEY, seq INTEGER, at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS app_waiting (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                       "key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS app_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO app_meta VALUES ('box', ?)", (secrets.token_urlsafe(8),))
            for table, name, kind in (("app_inbox", "type", "TEXT NOT NULL DEFAULT 'message'"),
                                      ("app_inbox", "room", "TEXT NOT NULL DEFAULT 'chat'"),
                                      ("app_inbox", "more", "TEXT NOT NULL DEFAULT '{}'"),
                                      ("app_waiting", "room", "TEXT NOT NULL DEFAULT 'chat'"),
                                      ("app_waiting", "more", "TEXT NOT NULL DEFAULT '{}'")):
                if name not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        self.box = self._meta("box")

    def _meta(self, name, default=None):
        row = self.db.execute("SELECT value FROM app_meta WHERE name=?", (name,)).fetchone()
        return row[0] if row else default

    def _set_meta(self, name, value):
        self.db.execute("INSERT INTO app_meta VALUES (?, ?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                        (name, str(value)))

    def _one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()[0]

    def first_time(self, device, ident):
        """這支手機的這一批（guard 的 id）是不是第一次收到。手機收到回覆才會換下一批，所以每支只記最後一個。"""
        name = "guard:" + device
        if self._meta(name) == ident:
            return False
        with self.db:
            self._set_meta(name, ident)
        return True

    # --- 寫 ---
    def _insert(self, key, text, *, role, kind, request_id, part, total, actions, at, type="message", room="chat",
                more=None):
        self.db.execute("INSERT INTO app_inbox (key, role, kind, request_id, text, part, total, actions, at, type, room, "
                        "more) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(key) DO NOTHING",
                        (key, role, kind, request_id, text, part, total, _json(list(actions)), at, type, room,
                         _json({name: value for name, value in (more or {}).items() if value != MORE.get(name)})))
        return self._one("SELECT seq FROM app_inbox WHERE key=?", (key,))

    def put(self, key, text, *, role="her", kind="reply", request_id="", part=0, total=1, actions=(), at=None,
            type="message", room="chat", **more):
        """存一則，回 seq。同一個 key 只存一筆（回原本的 seq）。寫不進去就丟例外：呼叫的人不能當成送出了。
        more：MORE 裡的欄位。presence 只有最新一筆有用，舊的先拿掉。"""
        with self.db:
            if type == "presence":
                self.db.execute("DELETE FROM app_inbox WHERE type='presence' AND key<>?", (key,))
            seq = self._insert(key, text, role=role, kind=kind, request_id=request_id, part=part, total=total,
                               actions=actions, at=self.clock() if at is None else at, type=type, room=room, more=more)
        self.version += 1
        return seq

    def has(self, key):
        """這個 key 寫過了沒（不管哪一種）。"""
        return bool(self.db.execute("SELECT 1 FROM app_inbox WHERE key=?", (str(key),)).fetchone())

    def find(self, key):
        """這個 key 現在的樣子（被 edit 過就是改後的字）：{"role", "text", "at", "request_id", "room"}，沒有或收掉了回 None。引用、表情用。"""
        row = self.db.execute("SELECT role, text, at, request_id, room, json_extract(more, '$.files') FROM app_inbox "
                              "WHERE key=? AND type='message'",
                              (str(key),)).fetchone()
        if not row:
            return None
        text = row[1]
        for kind, newer in self.db.execute("SELECT type, text FROM app_inbox WHERE seq>(SELECT seq FROM app_inbox WHERE "
                                           "key=?) AND type IN ('edit', 'retract') AND json_extract(more, '$.ref')=? "
                                           "ORDER BY seq", (str(key), str(key))).fetchall():
            if kind == "retract":
                return None
            text = newer
        if not text and row[5]:  # 只有檔案的那一則：說是哪些檔
            text = "（" + "、".join(file["name"] for file in json.loads(row[5])) + "）"
        return {"role": row[0], "text": text, "at": row[2], "request_id": row[3], "room": row[4]}

    def quote(self, key):
        """引用欄位的樣子；查不到回 None。"""
        found = self.find(key) if key else None
        return {"key": key, "role": found["role"], "text": found["text"][:QUOTE_CHARS]} if found else None

    def accepted(self, ident):
        """這個手機 id 收過沒。收過回 (True, seq)，seq 可能是 None。"""
        row = self.db.execute("SELECT seq FROM app_in WHERE id=?", (ident,)).fetchone()
        return (True, row[0]) if row else (False, None)

    def accept(self, ident, text=None, **more):
        """記下收過這個 id；text 有給就同時存一筆「他自己傳的」（兩件事同一個交易）。回 seq 或 None。"""
        seq = None
        with self.db:
            if text is not None:
                seq = self._insert("self:" + ident, text, role="me", kind="self", request_id="", part=0, total=1,
                                   actions=(), at=self.clock(), more=more)
            self.db.execute("INSERT OR IGNORE INTO app_in VALUES (?, ?, ?)", (ident, seq, self.clock()))
        self.version += 1
        return seq

    # --- standby 開著時等著的主動訊息 ---
    def wait(self, key, kind, text, room="chat", **more):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO app_waiting (key, kind, text, at, room, more) VALUES (?, ?, ?, ?, ?, ?)",
                            (key, kind, text, self.clock(), room, _json(more)))

    def waiting(self):
        return self._one("SELECT count(*) FROM app_waiting")

    def release(self):
        """等著的照順序放進收件匣，回幾則。"""
        rows = self.db.execute("SELECT id, key, kind, text, at, room, more FROM app_waiting ORDER BY id").fetchall()
        with self.db:
            for ident, key, kind, text, at, room, more in rows:
                self._insert(key, text, role="her", kind=kind, request_id="", part=0, total=1, actions=(), at=at,
                             room=room, more=json.loads(more))
                self.db.execute("DELETE FROM app_waiting WHERE id=?", (ident,))
        if rows:
            self.version += 1
        return len(rows)

    # --- 拿 ---
    def newest(self):
        return self._one("SELECT coalesce(max(seq), 0) FROM app_inbox")

    def acked(self, device):
        row = self.db.execute("SELECT acked FROM app_cursor WHERE device=?", (device,)).fetchone()
        return row[0] if row else 0

    def start(self, device, box, after):
        """這次從哪裡開始拿。收件匣重建過、或資料庫還原成舊備份（手機的位置比最新的還大）時，
        從這支手機確認過的地方重拿；重複的手機會用 key 去掉，不會漏。"""
        if box == self.box and 0 <= after <= max(self.newest(), int(self._meta("acked_high", 0))):
            return after
        return min(self.acked(device), self.newest()) if box == self.box else self.acked(device)

    def page(self, after, can=None):
        """回 (items, more, 下一個位置)。can：這支手機說它會處理什麼；沒說（舊手機）就只給一般訊息和同意鈕。
        手機不會處理的略過，位置照樣往前。"""
        can = frozenset(can or ())
        items, size = [], 0
        while True:
            rows = self.db.execute("SELECT seq, key, role, kind, request_id, text, part, total, actions, at, type, room, "
                                   "more FROM app_inbox WHERE seq>? ORDER BY seq LIMIT ?", (after, PAGE + 1)).fetchall()
            for row in rows[:PAGE]:
                item = _item(row, can)
                size += len(row[5]) + len(row[12]) if item else 0
                if items and (size > PAGE_CHARS or len(items) >= PAGE):
                    return items, True, after
                after = row[0]
                if item:
                    items.append(item)
            if len(rows) <= PAGE:
                return items, False, after

    def has_token(self, seq, token):
        """那一則真的有這顆按鈕。"""
        row = self.db.execute("SELECT actions FROM app_inbox WHERE seq=?", (seq,)).fetchone()
        return bool(row) and any(action.get("token") == token for action in json.loads(row[0]))

    # --- 每支手機會處理什麼 ---
    def can(self, device, words=None):
        """記下（words 有給）或讀出這支手機的能力。沒帶過就是空的。"""
        name = "can:" + device
        if words is not None:
            value = " ".join(sorted(words))
            if self._meta(name) != value:
                with self.db:
                    self._set_meta(name, value)
        return frozenset((self._meta(name) or "").split())

    def all_can(self, word):
        """每一支配對過的手機都會處理這個。一支都沒有回 False。"""
        phones = [row[0] for row in self.db.execute("SELECT device FROM app_cursor").fetchall()]
        return bool(phones) and all(word in self.can(phone) for phone in phones)

    def any_can(self, word):
        """有一支配對過的手機會處理這個。"""
        return any(word in self.can(row[0]) for row in self.db.execute("SELECT device FROM app_cursor").fetchall())

    # --- 收到 ---
    def ack(self, device, box, upto, read=0):
        """只往前不往後，也不能確認還沒發生的。box 不對就不動，回 False。"""
        if box != self.box:
            return False
        newest = self.newest()
        upto, read = min(upto, newest), min(read, newest)
        with self.db:
            self.db.execute("INSERT INTO app_cursor (device, acked, read) VALUES (?, ?, ?) ON CONFLICT(device) DO UPDATE SET "
                            "acked=max(acked, excluded.acked), read=max(read, excluded.read)", (device, upto, read))
            self._set_meta("acked_high", max(upto, int(self._meta("acked_high", 0))))
        return True

    def join(self, device):
        """新配對的手機從哪裡開始：之前的手機都收過的不再送，沒人收到的照送。"""
        start = int(self._meta("acked_high", 0))
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO app_cursor VALUES (?, ?, ?, ?)",  # QR 裡就是現在的網址
                            (device, start, start, int(self._meta("addr_n", 0))))
        return self.acked(device)

    def keep_only(self, devices):
        """移除的手機不再擋清理。"""
        devices = set(devices)
        with self.db:
            for (device,) in self.db.execute("SELECT device FROM app_cursor").fetchall():
                if device not in devices:
                    self.db.execute("DELETE FROM app_cursor WHERE device=?", (device,))
            self._settled()

    def prune(self):
        """每一支手機都確認收到、而且放超過 KEEP 的才刪。沒有手機就不刪。"""
        low = self.db.execute("SELECT min(acked) FROM app_cursor").fetchone()[0]
        if low is None:
            return 0
        with self.db:
            return self.db.execute("DELETE FROM app_inbox WHERE seq<=? AND at<?", (low, self.clock() - KEEP)).rowcount

    # --- 現在的網址 ---
    def address(self):
        url = self._meta("addr_url")
        return {"url": url, "n": int(self._meta("addr_n", 0))} if url else None

    def heard(self, device, number):
        """這支手機知道第幾號網址。比這裡的還大＝資料庫還原成舊備份：接著它的往上加，不然之後的新網址手機都不會收。"""
        row = self.db.execute("SELECT addr_n FROM app_cursor WHERE device=?", (device,)).fetchone()
        ours = int(self._meta("addr_n", 0))
        if row and row[0] < number or number > ours:
            with self.db:
                self.db.execute("UPDATE app_cursor SET addr_n=max(addr_n, ?) WHERE device=?", (number, device))
                self._set_meta("addr_n", max(ours, number))
                self._settled()

    def unaware(self):
        """還不知道現在網址的手機。"""
        return [row[0] for row in self.db.execute("SELECT device FROM app_cursor WHERE addr_n<? ORDER BY device",
                                                  (int(self._meta("addr_n", 0)),)).fetchall()]

    def told(self, number=None, waits=None):
        """最近在 Discord 說的是第幾號網址。給 number＝剛說了一次，waits 是說完之後的 waits()。"""
        if number is not None:
            with self.db:
                self._set_meta("addr_told", number)
                self._set_meta("addr_waits", json.dumps(waits or {}))
        return int(self._meta("addr_told", 0))

    def waits(self):
        """還沒接回來的手機 → [第一次, 最近一次] 在 Discord 說的時間。存在資料庫，重開接著算；接回來或解除配對就清掉那一支。"""
        return json.loads(self._meta("addr_waits", "{}"))

    def _settled(self):
        waits, away = self.waits(), self.unaware()
        if waits.keys() - set(away):
            self._set_meta("addr_waits", json.dumps({device: waits[device] for device in away if device in waits}))

    def told_messages(self, messages=None):
        """在 Discord 的那則 [[頻道, 訊息], …]：貼新的時候要刪掉的。"""
        if messages is not None:
            with self.db:
                self._set_meta("addr_messages", json.dumps(messages))
        return json.loads(self._meta("addr_messages", "[]"))

    def set_address(self, url):
        """換網址，號碼加一；一樣的網址不動。回 address()。"""
        if (self.address() or {}).get("url") != url:
            with self.db:
                self._set_meta("addr_n", int(self._meta("addr_n", 0)) + 1)
                self._set_meta("addr_url", url)
            self.version += 1
        return self.address()
