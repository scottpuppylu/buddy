"""手機往上捲的舊對話（history）和搜尋（search）。只讀，資料就是封存庫（LineContext archive）。

抄誰：
- 找字用自己的 line_facts.search（她查舊對話同一支）；桌寵標記、不是他說的、機器人對話的認法照 line_pet_history、last_heard。
- 分頁照 Matrix 的 /messages 和 /context（https://spec.matrix.org/latest/client-server-api/#syncing 同一份規格）：
  游標是「時間＋列號」，往前往後都用比的，那一列後來不見了也接得上。

封存庫沒記是在哪裡說的。app_past 只多記編號（哪一則、從哪來、request_id），不存內容；以前的從還留著的編號補得出多少算多少。
"""
import logging
import re

import app_inbox
import last_heard
import line_facts
import line_pet_history
import line_topics
import xl_after
import xl_channel
from xl_app import ACT, TAP, VIEW, fail

LOG = logging.getLogger("xl_app")
MARK = line_pet_history.MARK
CHARS, NEAR = 240, 80        # 搜尋：那一段幾個字、前後各一則幾個字
SAME = 600                   # 她主動傳的：封存和收件匣差幾秒內、字一樣，就是同一則
RIDS = (("xl_after", "rid"), ("ob_work", "request_id"), ("ob_outbox", "request_id"), ("selfwork_log", "request_id"))
RID = re.compile(r"xlh-([a-z]+)-[\w.-]+")
DDL = ("CREATE TABLE IF NOT EXISTS app_past (msg_id TEXT PRIMARY KEY, channel TEXT NOT NULL, request_id TEXT NOT NULL)",
       "CREATE INDEX IF NOT EXISTS app_past_request ON app_past(request_id)")
# 看得到的：不是「【系統：…】」那種標記、不是深查子任務的對話、不是測試留下的（編號 assistant- 開頭）
SHOWN = ("a.content<>'' AND a.msg_id NOT LIKE 'assistant-%' AND NOT (a.role='user' AND ("
         + " OR ".join("a.content LIKE ?" for _ in last_heard.NOT_HIS) + ")) AND a.chat_id NOT IN (SELECT chat_id FROM "
         "chat_meta WHERE " + " OR ".join("title LIKE ?" for _ in last_heard.BOT_TITLES) + ")")
SHOWN_ARGS = (*last_heard.NOT_HIS, *last_heard.BOT_TITLES)
OLDER, NEWER = ("<", "DESC"), (">", "ASC")


# ---------- 從哪裡說的 ----------
def init(db):
    with db:
        for ddl in DDL:
            db.execute(ddl)


def _event(db, rid):
    """App 那輪的 request_id 換回手機用的那個編號（xl_channel.rid_of 的反方向）。"""
    ident = rid.removeprefix(f"{xl_channel.xl_host.REQUEST_PREFIX}app-")
    for (event,) in db.execute("SELECT event_id FROM jobs WHERE channel='app' AND (event_id=? OR event_id LIKE ? OR "
                               "event_id LIKE ? OR event_id LIKE ?)", (ident, TAP + "%", ACT + "%", VIEW + "%")).fetchall():
        if xl_channel.rid_of(event, "app") == rid:
            return event
    return ident


def note(db, rid, channel):
    """封存一輪的時候順手記：這兩則從哪來。"""
    init(db)
    ident = _event(db, rid) if channel == "app" else rid
    with db:
        db.executemany("INSERT OR REPLACE INTO app_past VALUES (?, ?, ?)",
                       [(msg_id, channel, ident) for msg_id in xl_after.message_ids(rid).values()])


def catch_up(db, archive):
    """以前沒記的，從還留著的 request_id 補（封存的編號是從它算出來的）。回補了幾輪。"""
    have = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    rids = {rid for table, name in RIDS if table in have
            for (rid,) in db.execute(f"SELECT DISTINCT {name} FROM {table} WHERE {name} LIKE 'xlh-%'").fetchall()}
    done = 0
    for rid in rids:
        found, answer = RID.fullmatch(rid), xl_after.message_ids(rid)["answer"]
        if (found and found[1] in xl_after.CHANNELS
                and not db.execute("SELECT 1 FROM app_past WHERE msg_id=?", (answer,)).fetchone()
                and archive.execute("SELECT 1 FROM archive WHERE msg_id=?", (answer,)).fetchone()):
            note(db, rid, found[1])
            done += 1
    return done


def words(text):
    """給他看的字：思考過程、桌寵和語音的標記拿掉。"""
    return line_topics.strip_markers(line_pet_history._text(text))


def _marker(text):
    """封存裡的「【系統：…】」：不是他說的，下一則是她自己開口。"""
    return text.startswith(tuple(each.rstrip("%") for each in last_heard.NOT_HIS))


def _spot(cursor):
    found = re.fullmatch(r"h(\d{1,12})\.(\d{1,18})", cursor or "")
    return (int(found[1]), int(found[2])) if found else None


class Past:
    """archive：封存庫的連線（context.db），還沒好回 None。inbox：手機的收件匣，只拿來對掉已經有的那幾則。"""

    def __init__(self, db, archive, inbox):
        self.db, self._archive, self.inbox, self._ready = db, archive, inbox, False

    def _open(self):
        archive = self._archive()
        if archive is None:
            raise LookupError("no archive")
        if not self._ready:
            init(self.db)
            LOG.info("app past: %d turns matched to a place", catch_up(self.db, archive))
            self._ready = True
        return archive

    # ---------- 一頁 ----------
    @staticmethod
    def _rows(archive, way, spot, limit, more="", args=()):
        """從 spot 往舊的或新的拿幾列（不含 spot 那一列）。"""
        sign, order = way
        where = f" AND (a.ts, a.rowid) {sign} (?, ?)" if spot else ""
        return archive.execute(
            f"SELECT a.msg_id, a.chat_id, a.role, a.content, a.ts, a.rowid FROM archive a WHERE {SHOWN}{where}{more} "
            f"ORDER BY a.ts {order}, a.rowid {order} LIMIT ?", (*SHOWN_ARGS, *(spot or ()), *args, limit)).fetchall()

    def history(self, want):
        archive, limit = self._open(), want["limit"]
        before, after = _spot(want["before"]), _spot(want["after"])
        if want["around"]:
            spot = self._find(archive, want["around"])
            if spot is None:
                return fail("not_found")
            older = self._rows(archive, OLDER, (spot[0], spot[1] + 1), limit // 2 + 1)[::-1]
            rows = older + self._rows(archive, NEWER, spot, limit - len(older))
        elif after:
            rows = self._rows(archive, NEWER, after, limit)
        else:
            rows = self._rows(archive, OLDER, before, limit)[::-1]
        if not rows:
            return {"items": [], "next": "", "more": False, "newer": "", "more_newer": False}
        ends = rows[0][4:6], rows[-1][4:6]
        items = [self._item(archive, row) for row in rows]
        return {"items": [item for item in items if item["text"]],
                "next": "h%d.%d" % ends[0], "more": bool(self._rows(archive, OLDER, ends[0], 1)),
                "newer": "h%d.%d" % ends[1], "more_newer": bool(self._rows(archive, NEWER, ends[1], 1))}

    def _from(self, archive, row):
        """(從哪來, request_id, 是不是她自己開口的)。沒記到的：桌寵說的有標記，其他就是不知道。"""
        msg_id, chat, role, content, ts, rowid = row
        known = self.db.execute("SELECT channel, request_id FROM app_past WHERE msg_id=?", (msg_id,)).fetchone()
        if known:
            return (*known, False)
        if role == "assistant":  # 她的回話沒有標記，看她在回哪一句
            said = archive.execute("SELECT content, role FROM archive WHERE chat_id=? AND (ts, rowid) < (?, ?) "
                                   "ORDER BY ts DESC, rowid DESC LIMIT 1", (chat, ts, rowid)).fetchone()
            content = said[0] if said and said[1] == "user" else ""
        return "pet" if content.startswith(MARK) else "", "", role == "assistant" and _marker(content)

    def _key(self, row, place, ident):
        if row[2] == "user":
            return "self:" + (ident.removeprefix(TAP) if place == "app" else row[0])
        if not ident:  # 她主動傳的沒有 request_id：手機裡有同一則，就用那一則的 key
            text = words(row[3])
            for key, piece in self.db.execute("SELECT key, text FROM app_inbox WHERE at BETWEEN ? AND ? AND role='her' AND "
                                              "type='message' AND room='chat' AND request_id='' ORDER BY seq",
                                              (row[4] - SAME, row[4] + SAME)).fetchall():
                if piece.strip() and text.startswith(piece.strip()):
                    return key
        return "past:" + row[0]

    def _item(self, archive, row):
        place, ident, first = self._from(archive, row)
        mine, text = row[2] == "user", words(row[3])
        return {"seq": None, "key": self._key(row, place, ident), "type": "message", "role": "me" if mine else "her",
                "kind": "self" if mine else "proactive" if first else "reply", "room": "chat", "from": place, "request_id": ident,
                "text": text, "format": "plain" if mine else app_inbox.written(text), "part": 0, "total": 1, "at": int(row[4]), "quote": None,
                "files": [], "actions": [], "card": None, "ref": None, "extra": {}, "past": True}

    # ---------- 跳到某一則 ----------
    def _find(self, archive, key):
        """key 是搜尋、歷史或手機泡泡的那個。回 (ts, rowid)，沒有回 None。"""
        def spot(msg_id):
            return archive.execute("SELECT a.ts, a.rowid FROM archive a WHERE a.msg_id=? AND " + SHOWN,
                                   (msg_id, *SHOWN_ARGS)).fetchone()

        mine, ident = key.startswith("self:"), key.partition(":")[2]
        found = None if key.startswith("past:") else self.inbox.find(key)
        tries = [ident] if key.startswith(("past:", "self:")) else []
        turns = (ident, TAP + ident) if mine else (found["request_id"],) if found and found["request_id"] else ()
        tries += [xl_after.message_ids(xl_channel.rid_of(turn, "app"))["user" if mine else "answer"] for turn in turns]
        for msg_id in tries:
            if spot(msg_id):
                return spot(msg_id)
        if not found:
            return None
        # 指令的答案、主動傳的沒有對得到的編號：跳到那個時候
        near = (self._rows(archive, OLDER, (int(found["at"]) + 2, 0), 1)
                or self._rows(archive, NEWER, (int(found["at"]), 0), 1))
        return near[0][4:6] if near else None

    # ---------- 搜尋 ----------
    def search(self, want):
        archive, limit, before = self._open(), want["limit"], _spot(want["before"])
        ask, rows, hits = max(50, limit * 2), [], {}
        while True:
            found = line_facts.search(archive, want["q"], ask, CHARS)
            full, last = len(found) < ask, found[-1]["ts"] if found else 0
            hits = {hit["msg_id"]: hit["text"] for hit in found if full or hit["ts"] > last}  # 最後那一秒可能沒拿完
            rows = self._some(archive, list(hits), before)
            if full or len(rows) > limit:
                break
            ask *= 4
        page = rows[:limit]
        items = []
        for row in page:
            place, ident, _first = self._from(archive, row)
            items.append({"key": self._key(row, place, ident), "role": "me" if row[2] == "user" else "her", "from": place,
                          "at": int(row[4]), "text": words(hits[row[0]])[:CHARS],
                          "context": {"before": self._near(archive, OLDER, row), "after": self._near(archive, NEWER, row)}})
        return {"items": items, "next": "h%d.%d" % page[-1][4:6] if page else "", "more": len(rows) > limit}

    def _some(self, archive, ids, before):
        rows = []
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            rows += self._rows(archive, OLDER, before, len(part), f" AND a.msg_id IN ({','.join('?' * len(part))})", part)
        return sorted(rows, key=lambda row: row[4:6], reverse=True)

    def _near(self, archive, way, row):
        return [{"role": "me" if role == "user" else "her", "text": words(text)[:NEAR]}
                for _id, _chat, role, text, _ts, _row in self._rows(archive, way, row[4:6], 1, " AND a.chat_id=?", (row[1],))]
