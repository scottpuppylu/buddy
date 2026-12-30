"""假伺服器的歷史、搜尋、設定頁、我們的事、月曆。資料全是編的。格式見 APP1_PROTOCOL.md。

時間從啟動那天往回推，所以「上個月」永遠有東西；其他每次都一樣，測試可以直接數。
"""
import base64
import hashlib
import struct
import time
import zlib
from datetime import datetime, timedelta, timezone

from xl_app import fail

TAIPEI = timezone(timedelta(hours=8))
TURNS = 65                       # 他一句、她一整輪回話，算兩筆，共 130 筆
FROM = ("discord", "app", "pet", "")   # 空的＝很早以前的，不知道在哪裡說的
TALK = (("晚餐吃什麼好", "拉麵吧，你昨天才說想喝湯。\n\n記得加蛋。"), ("今天好累", "先去躺一下，東西我幫你記著。"),
        ("備份放哪裡", "放在電腦上的備份資料夾，每天一份。"), ("那隻貓後來呢", "還在那個路口，又更胖了。"),
        ("幫我想個檔名", "就叫 final_final 吧（開玩笑的）。"))
PRESETS = {"human": ("更像真人", {"dlv_chat_split": "on", "rp_quote_reply": "on"}),
           "careful": ("省著用", {"dlv_proactive_daily": "1", "spend_cap_claude": "20"})}
DO = {"backup_now": "備份做好了。", "memory_invalid": "這條記憶先當作不算，隨時可以還原。"}

PAGE = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>設定</title><style>
body{font:16px/1.6 sans-serif;margin:16px}button{font:inherit;padding:8px 14px;margin:4px}.row{margin:10px 0}
.why{color:#777;font-size:14px}</style></head><body><h2 id="title"></h2><div id="tabs"></div><div id="list"></div><p id="said"></p><script>
const wait={};let n=0,S=null,L={},tab="home";
function call(op,body){return new Promise(done=>{wait[++n]=done;XlApp.postMessage(JSON.stringify({id:n,op,body:body||{}}))})}
window.xlReceive=m=>{if(m.id in wait){wait[m.id](m.answer);delete wait[m.id]}else if(m.tab){tab=m.tab;draw()}};
const $=id=>document.getElementById(id);
function el(tag,text,fn){const e=document.createElement(tag);e.textContent=text;if(fn)e.addEventListener("click",fn);return e}
const NAMES={home:"總覽",chat:"聊天",mem:"記憶",sys:"系統"};
const ROWS={home:[["work","工作模式"],["xl_app_on","小星 App"],["pet_s_titles","看視窗標題"]],
 chat:[["dlv_chat_split","分段說話"],["rp_quote_reply","引用你的話"],["dlv_proactive_daily","一天主動幾次"]],
 mem:[["memory_invalid","讓一條記憶失效"],["memory_del","永久刪除記憶"]],sys:[["backup_now","現在備份"],["mirror_path","備份放哪裡"],["spend_cap_claude","Claude 每月上限"]]};
async function act(op,value){const r=await call("panel_act",{op,value});if(r.ok){S=r.data.state||S;$("said").textContent=r.data.notice||r.data.preview||""}
 else $("said").textContent=r.say;draw()}
function draw(){$("title").textContent="設定（假的）・"+NAMES[tab];$("tabs").replaceChildren(...Object.keys(NAMES).map(t=>el("button",NAMES[t],()=>{tab=t;draw()})),
  el("button","她的小日記",()=>call("open",{page:"diary"})));
 $("list").replaceChildren(...(S?ROWS[tab]:[]).map(([op,name])=>{const row=el("div",name+"："),now=S.settings[op],lock=L[op],b=el("button",now===undefined?"按一下":now,
   ()=>act(op,now==="on"?"off":now==="off"?"on":now===undefined?"":now));
  b.dataset.op=op;b.disabled=!!lock&&(lock.rule==="locked"||lock.rule==="off_only"&&now!=="on");row.className="row";row.append(b);
  if(lock){const why=el("div",lock.say);why.className="why";row.append(why)}return row}))}
call("panel_state").then(r=>{if(r.ok){S=r.data;L=r.locks}else $("said").textContent=r.say;draw()});
</script></body></html>"""
DIARY = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>小日記</title></head><body><h2>她的小日記（假的）</h2>
<div id="days"></div><p id="text" style="white-space:pre-wrap"></p><script>
const wait={};let n=0;
function call(op,body){return new Promise(done=>{wait[++n]=done;XlApp.postMessage(JSON.stringify({id:n,op,body:body||{}}))})}
window.xlReceive=m=>{if(m.id in wait){wait[m.id](m.answer);delete wait[m.id]}};
async function load(day){const r=await call("panel_diary",{day:day||"",version:null}),text=document.getElementById("text");
 if(!r.ok){text.textContent=r.say;return}
 text.textContent=r.data.entry?r.data.entry.text:"這一天沒有日記。";
 document.getElementById("days").replaceChildren(...r.data.days.map(d=>{const b=document.createElement("button");b.textContent=d.day;b.onclick=()=>load(d.day);return b}))}
load();</script></body></html>"""


def picture(red, green, blue, side=96):
    """一張單色的小 PNG，試下載和顯示用。"""
    def part(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
    rows = (b"\x00" + bytes((red, green, blue)) * side) * side
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b""))


class Pages:
    """XlApp 的 asks：每一個方法收 xl_app.asked() 整理過的內容。"""

    def __init__(self, inbox, now=None):
        self.inbox, self.start = inbox, now or time.time()
        self.settings = {"work": "off", "xl_app_on": "on", "pet_s_titles": "on", "pet_s_voice_on": "off", "authz_gate": "on",
                         "dlv_chat_split": "on", "rp_quote_reply": "off", "dlv_proactive_daily": "3",
                         "spend_cap_claude": "80", "spend_price_haiku": "1", "mirror_path": "E:/backup"}
        self.done = []   # 真的做了的設定頁動作，測試數這裡
        self.blobs = {}
        today = datetime.fromtimestamp(self.start, TAIPEI)
        self.diary = [{"id": n + 1, "day": self._day(today, back), "at": self.start - back * 86400, "text": text}
                      for n, (back, text) in enumerate(((40, "搬到新的資料夾，有點不習慣。"), (3, "今天沒什麼事。"),
                                                        (3, "今天沒什麼事。\n補一句：貓又更胖了。"), (1, "他說要幫我畫一張畫像。")))]
        self.photos = {self._day(today, 40): [self._photo("舊書桌", 120, 90, 60)],
                       self._day(today, 1): [self._photo("很胖的貓", 230, 160, 80), self._photo("晚霞", 220, 90, 120)]}
        self.things = [{"id": n + 1, "at": self.start - (60 - n) * 86400, "text": f"第 {n + 1} 件我們的事：一起看完了一部片"}
                       for n in range(60)]
        self.asks = {name: getattr(self, name) for name in ("history", "search", "panel_page", "panel_state", "panel_status",
                                                            "panel_act", "panel_diary", "panel_pet_chats", "bond", "calendar")}

    @staticmethod
    def _day(today, back):
        return (today - timedelta(days=back)).strftime("%Y-%m-%d")

    def _photo(self, name, *color):
        data = picture(*color)
        digest = hashlib.sha256(data).hexdigest()
        ident = "f_" + digest[:24]
        self.blobs[ident] = data
        return {"id": ident, "kind": "image", "name": name + ".png", "mime": "image/png", "size": len(data), "sha256": digest,
                "w": 96, "h": 96, **self.thumb(picture(*color, side=32))}

    def thumb(self, data):
        """一張小圖：編號、自己的 sha256 和大小。"""
        digest = hashlib.sha256(data).hexdigest()
        self.blobs["f_t" + digest[:24]] = data
        return {"thumb": "f_t" + digest[:24], "thumb_sha256": digest, "thumb_size": len(data)}

    def blob(self, ident):
        data = self.blobs.get(ident)
        return data and {"ok": True, "id": ident, "part": 0, "parts": 1, "size": len(data),
                         "sha256": hashlib.sha256(data).hexdigest(), "data": base64.b64encode(data).decode()}

    # --- 歷史和搜尋 ---
    def archive(self):
        """舊的 130 筆，後面接這次聊的（她一輪的好幾個泡泡在封存庫是一筆），由舊到新。"""
        rows = []
        for n in range(TURNS):
            said, reply = TALK[n % len(TALK)]
            at, where = self.start - (TURNS - n) * 7200, FROM[3] if n < 10 else FROM[n % 3]
            rows += [self._past(f"self:old-{n}", "me", "self", "", f"{said}（第 {n + 1} 次）", at, where),
                     self._past(f"past:old-{n}", "her", "reply", f"old-{n}", reply, at + 20, where)]
        turns = {}
        for key, role, kind, rid, text, at in self.inbox.db.execute(
                "SELECT key, role, kind, request_id, text, at FROM app_inbox WHERE type='message' AND room='chat' "
                "AND text<>'' AND kind<>'notice' ORDER BY seq").fetchall():
            if role == "me" or rid not in turns or not rid:
                row = self._past(key if role == "me" else "past:" + (rid or key), role, kind, rid, text, at, "app")
                rows.append(row)
                if role == "her":
                    turns[rid] = row
            else:
                turns[rid]["text"] += "\n\n" + text
        return rows

    @staticmethod
    def _past(key, role, kind, rid, text, at, where):
        return {"seq": None, "key": key, "type": "message", "role": role, "kind": kind, "room": "chat", "from": where,
                "request_id": rid, "text": text, "format": "plain", "part": 0, "total": 1, "at": int(at), "quote": None,
                "files": [], "actions": [], "card": None, "ref": None, "extra": {}, "past": True}

    @staticmethod
    def _mark(cursor, rows):
        """游標就是第幾筆；看不懂的當成最新。"""
        return min(int(cursor[1:]), len(rows)) if cursor[:1] == "h" and cursor[1:].isascii() and cursor[1:].isdigit() else len(rows)

    def history(self, want):
        rows, limit = self.archive(), want["limit"]
        if want["around"]:
            at = next((n for n, row in enumerate(rows) if row["key"] == want["around"]), None)
            if at is None:  # 手機裡的泡泡：用它的 request_id 找她那一輪
                found = self.inbox.find(want["around"])
                rid = found and found["request_id"]
                at = next((n for n, row in enumerate(rows) if rid and row["key"] == "past:" + rid), None)
            if at is None:
                return fail("not_found")
            first = max(0, at - limit // 2)
        elif want["after"]:
            first = self._mark(want["after"], rows)
        else:
            first = max(0, self._mark(want["before"], rows) - limit)
            limit = min(limit, self._mark(want["before"], rows) - first)
        last = min(len(rows), first + limit)
        return {"items": rows[first:last], "next": f"h{first}", "more": first > 0,
                "newer": f"h{last}", "more_newer": last < len(rows)}

    def search(self, want):
        rows, q = self.archive(), want["q"].casefold()
        hits, found = self._mark(want["before"], rows), []
        while hits > 0 and len(found) < want["limit"]:
            hits -= 1
            if q in rows[hits]["text"].casefold():
                found.append(hits)
        return {"items": [{**{name: rows[n][name] for name in ("key", "role", "from", "at")}, "text": rows[n]["text"][:240],
                           "context": {"before": self._near(rows[max(0, n - 1):n]), "after": self._near(rows[n + 1:n + 2])}}
                          for n in found],
                "next": f"h{hits}", "more": any(q in row["text"].casefold() for row in rows[:hits])}

    @staticmethod
    def _near(rows):
        return [{"role": row["role"], "text": row["text"][:80]} for row in rows]

    # --- 設定頁 ---
    def panel_page(self, want):
        html = DIARY if want["name"] == "diary" else PAGE
        version = hashlib.sha256(html.encode()).hexdigest()[:16]
        return {"version": version, **({} if want["have"] == version else {"html": html})}

    def state(self):
        """正式的是一大包、鍵不一樣；這裡只放假的那一頁要用的。"""
        return {"settings": dict(self.settings)}

    def panel_state(self, _want):
        return {"data": self.state()}

    def panel_status(self, _want):
        return {"data": {"at": "12:00", "checked": "12:00", "mood": {"emoji": "🙂", "headline": "平常", "level_text": "一點點",
                                                                      "since": "10 分鐘前開始"},
                         "facts": [["現在", "在滑脆"]], "lights": [{"name": "大腦", "text": "正常", "level": "ok"}],
                         "spend": {"claude": 12.3, "cap": 80}, "jobs": [], "timeline": []}}

    def panel_act(self, want):
        op, value = want["op"], str(want["value"] if want["value"] is not None else "")
        if op == "preset_apply":
            name, rows = PRESETS.get(value, ("", {}))
            if not rows:
                return fail("not_found")
            self.settings.update(rows)
            said = f"「{name}」套用好了。"
        elif op == "morning_now":
            self.done.append(op)
            return {"data": {"state": self.state(), "preview": "早安。今天 18 到 24 度，會下一點雨。"}}
        elif op in DO:
            said = DO[op]
        elif op in self.settings:
            self.settings[op] = value
            said = "改好了。"
        else:
            return fail("not_found")
        self.done.append(op)
        return {"data": {"state": self.state(), "notice": said}}

    def panel_diary(self, want):
        days = sorted({row["day"] for row in self.diary}, reverse=True)
        day = want["day"] or days[0]
        versions = [row for row in self.diary if row["day"] == day]
        entry = next((row for row in versions if row["id"] == want["version"]), None) if want["version"] else \
            versions[-1] if versions else None
        return {"data": {"ok": True, "day": day, "entry": entry, "versions": [{"id": row["id"], "at": row["at"]} for row in versions],
                         "days": [{"day": one, "versions": sum(row["day"] == one for row in self.diary),
                                   "at": max(row["at"] for row in self.diary if row["day"] == one)} for one in days]}}

    def panel_pet_chats(self, want):
        items = [{"at": self.start - n * 600, "said": "" if n % 5 == 4 else "戳你", "reply": "幹嘛啦", "auto": n % 5 == 4}
                 for n in range(40)]
        items = [item for item in items if want["bubbles"] or not item["auto"]]
        return {"data": {"ok": True, "items": items[:want["n"]], "counts": {"chats": 32, "bubbles": 8}}}

    # --- 我們的事、月曆 ---
    def bond(self, want):
        below = int(want["before"][1:]) if want["before"][:1] == "b" and want["before"][1:].isdecimal() else len(self.things) + 1
        rows = [row for row in reversed(self.things) if row["id"] < below]
        page = rows[:want["limit"]]
        return {"items": page, "next": f"b{page[-1]['id']}" if page else "", "more": len(rows) > len(page)}

    def calendar(self, want):
        def on(at):
            return datetime.fromtimestamp(at, TAIPEI).strftime("%Y-%m-%d")
        if want["day"]:
            entry = self.panel_diary({"day": want["day"], "version": None})["data"]["entry"]
            return {"day": want["day"], "diary": entry and {"at": entry["at"], "text": entry["text"]},
                    "photos": self.photos.get(want["day"], []),
                    "things": [row for row in self.things if on(row["at"]) == want["day"]]}
        days = {}
        for name, found in (("diary", [row["day"] for row in self.diary]), ("things", [on(row["at"]) for row in self.things]),
                            ("photos", [day for day, items in self.photos.items() for _ in items])):
            for day in found:
                one = days.setdefault(day, {"day": day, "diary": False, "photos": 0, "things": 0})
                one[name] = True if name == "diary" else one[name] + 1
        return {"month": want["month"], "first": min(days)[:7],
                "days": [days[day] for day in sorted(days) if day.startswith(want["month"])]}
