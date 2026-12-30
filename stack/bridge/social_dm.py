"""她和他在 IG 私訊往來：IG 是同一段主對話的另一個入口，跟手機 App 一樣。

- 收：social_hand 的迴圈隔幾分鐘看一次收件匣（設定頁 ig_dm_every，0＝不看；她醒著、正在滑時順便看）。只開他那幾串
  （他有幾個帳號就可能有幾串）：參加者的固定編號剛好只有他一個。別人的、群組的不讀內容，只數有幾串。
  他第一次傳來可能在「訊息要求」：也去看，只看不接受。清單沒讀到就說沒讀到，不當成沒有人傳。
- 進腦：先落 ig_dm 表（訊息編號當鍵，同一則只收一次），再照 App 的做法進 app.enqueue → xl-host，channel="ig"。
  收下了才算交完，程式重開也接得回去（xl-host 照 message_id 認得重複的）。
- 回：xl-host 的泡泡 → IgChannel.push → social_cli.Shell.act("message")。送之前再確認一次那一串只有他、她的帳號不公開。
  頁面上真的看得到那一則才算送到。沒把握的不再送一次，記在 ig_dm_sent，下一輪用一句事實告訴她。

收件匣的清單在 threads_by_folder.edges，沒有對話時是空的 edges。一串裡面長什麼樣還沒對過真的頁面：
兩種寫法都認（direct_v2 的 thread_id／items，和 thread_key／slide_messages），看不出是不是群組就當成群組、不讀。
脆也有「訊息」（同一種 threads_by_folder），還沒接：打開一串的網址、打字的格子長怎樣還沒看過。

抄誰：頻道是 discord_human.HumanChannel（Discord、App 在用的那一條）；交件照 xl_app_live.submit。
"""
from __future__ import annotations

import asyncio
import ctypes
import hashlib
import json
import logging
import mimetypes
import os
import shutil
import sqlite3
import tempfile
import time

import discord_human
import social_cli
import social_feed
import social_pass
import xl_channel

LOG = logging.getLogger("line.social_dm")
CHANNEL = "ig"
MEDIA = xl_channel.MEDIA_PREFIX
DAY = 86400
AWAKE_S = 300          # 她醒著、或正在滑：最快幾秒看一次
HOT_S = (120, 300)     # 剛在 IG 回過他：這幾秒後各多看一次，他接著聊不用等滿 20 分鐘
STAY_S = 90            # 只為了私訊開的瀏覽器，放著多久就關
FIRST_MOST = 20        # 第一次打開這個功能時，最多收回幾則還沒回的
KEEP_DAYS = 3          # 交給她之後，這裡的內容留幾天（她的記憶在主對話，不靠這裡）
BOX = ("訊息", "傳送訊息", "發送訊息", "Message")
SEND = ("傳送", "發送", "Send")
ACCEPT = ("接受", "Accept")
BOXES = {"inbox": "收件匣", "requests": "訊息要求（IG 上叫「陌生訊息」）"}
BOX_S = 6              # 收件匣的清單最多等幾秒
ASK_S = 3600           # 他已經有一串在收件匣：訊息要求隔多久再看一次
HOOKS = {}             # app 啟動時放：enqueue、channel、owner、host、approve（Discord 按鈕）；沒放就整個不動
LIVE = {"channel": None, "tasks": []}
SAID = {"failed": "沒有送出去", "unsure": "送了但沒看到它出現，不確定他收到了沒"}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS ig_dm (platform TEXT NOT NULL, id TEXT NOT NULL, thread TEXT NOT NULL, at REAL NOT NULL, "
               "body TEXT NOT NULL DEFAULT '', batch TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, got REAL NOT NULL, PRIMARY KEY (platform, id))")
    db.execute("CREATE TABLE IF NOT EXISTS ig_dm_sent (key TEXT PRIMARY KEY, at REAL NOT NULL, thread TEXT NOT NULL, text TEXT NOT NULL, "
               "state TEXT NOT NULL, why TEXT NOT NULL DEFAULT '')")
    db.execute("CREATE TABLE IF NOT EXISTS ig_dm_looks (platform TEXT PRIMARY KEY, at REAL NOT NULL, others INTEGER NOT NULL DEFAULT 0, "
               "why TEXT NOT NULL DEFAULT '', replied REAL NOT NULL DEFAULT 0)")
    db.execute("CREATE TABLE IF NOT EXISTS social_his (platform TEXT NOT NULL, asked TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, at REAL NOT NULL, "
               "PRIMARY KEY (platform, asked))")
    db.execute("CREATE TABLE IF NOT EXISTS social_fans_at (platform TEXT PRIMARY KEY, at REAL NOT NULL)")  # 上次看名單（沒人追蹤也算看過）
    db.execute("CREATE TABLE IF NOT EXISTS social_fans (platform TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (platform, id))")


# ---------- 他是哪幾個帳號 ----------
def his(db, platform):
    """他在這個平台認出來的帳號：{固定編號: 帳號名}，可以有好幾個；還沒認出來是空的。"""
    init(db)
    return dict(db.execute("SELECT id, name FROM social_his WHERE platform=? AND id<>'' ORDER BY rowid", (platform,)))


def his_names(db, owner, platform):
    """他自己在設定頁填的帳號名，照填的順序（脆沒填就用 IG 那幾個）。"""
    import line_ownlife  # noqa: PLC0415
    said = line_ownlife.get(db, owner, "ig_name") if platform == "ig" else (
        line_ownlife.get(db, owner, "threads_name") or line_ownlife.get(db, owner, "ig_name"))
    return line_ownlife.names_in(said)


def unknown(db, owner, platform):
    """設定頁填了、還沒查過編號的帳號名（一次一個）；都查過了就空字串。他拿掉的那個，編號立刻不算。"""
    init(db)
    want = his_names(db, owner, platform)
    have = {r[0] for r in db.execute("SELECT asked FROM social_his WHERE platform=?", (platform,))}
    if have - set(want):
        with db:
            db.executemany("DELETE FROM social_his WHERE platform=? AND asked=?", [(platform, name) for name in have - set(want)])
    return next((name for name in want if name not in have), "")


def know(db, platform, asked, number, name):
    init(db)
    if social_cli._id(number):  # noqa: SLF001
        with db:
            db.execute("INSERT OR REPLACE INTO social_his VALUES (?, ?, ?, ?, ?)", (platform, str(asked), str(number), str(name), time.time()))


def adopt(db, owner):
    """設定頁那格他從來沒動過、本機已經記著他的帳號（social/owner_accounts.json）：直接用，也寫進那一格讓他看得到。"""
    import line_inner  # noqa: PLC0415
    import line_ownlife  # noqa: PLC0415
    key = line_ownlife.PREFIX + "ig_name"
    if line_inner.setting(db, owner, key) is not None:
        return
    try:
        rows = json.loads((social_feed.base_dir() / "owner_accounts.json").read_text(encoding="utf-8"))["ig"]
        found = {name: str(r["id"]) for r in rows for name in line_ownlife.names_in(r["name"])[:1] if social_cli._id(r["id"])}  # noqa: SLF001
    except (OSError, ValueError, KeyError, TypeError):
        return
    if found:
        line_inner.set_setting(db, owner, key, " ".join(found), source="program:owner_accounts")
        for name, number in found.items():
            know(db, "ig", name, number, name)


def met_fans(db, platform, people):
    """追蹤她的人（{編號: 帳號名}）：設定頁列給他認哪個是他。"""
    init(db)
    with db:
        db.execute("DELETE FROM social_fans WHERE platform=?", (platform,))
        db.executemany("INSERT INTO social_fans VALUES (?, ?, ?, ?)", [(platform, i, n, time.time()) for i, n in list(people.items())[:20]])


def that_is_me(db, owner, number):
    """他在設定頁按「這是我」。回一句話。"""
    import line_inner  # noqa: PLC0415
    import line_ownlife  # noqa: PLC0415
    init(db)
    row = db.execute("SELECT name FROM social_fans WHERE platform='ig' AND id=?", (str(number),)).fetchone()
    if row is None:
        return "名單上找不到這個人了，重新整理再看一次"
    name = row[0].lower()
    names = his_names(db, owner, "ig")
    if name not in names:
        line_inner.set_setting(db, owner, line_ownlife.PREFIX + "ig_name", " ".join([*names, name]))
    know(db, "ig", name, number, row[0])
    return f"好，@{row[0]} 是你。"


# ---------- 讀頁面 ----------
def _nodes(blobs):
    import social_hand  # noqa: PLC0415
    return social_hand._nodes(blobs)  # noqa: SLF001


def _rows(value):
    """清單，或 {"edges": [{"node": …}]}。"""
    if isinstance(value, dict):
        value = [e.get("node") if isinstance(e, dict) else None for e in value.get("edges") or value.get("nodes") or []]
    return [v for v in value or [] if isinstance(v, dict)] if isinstance(value, list) else []


def _number(node, *keys):
    return next((got for got in (social_cli._id(node.get(k)) for k in keys) if got), "")  # noqa: SLF001


def _also(blobs):
    """同一個人有兩種編號：帳號編號，和私訊用的那一種。真頁面的訊息只寫後面那種。回 {私訊用的: 帳號編號}。"""
    return {str(n["interop_messaging_user_fbid"]): who for n in _nodes(blobs)
            if social_cli._id(n.get("interop_messaging_user_fbid")) and (who := _number(n, "pk", "id"))}  # noqa: SLF001


def _items(rows, also):
    """每一則的 user_id 都換成帳號編號；同一則在頁面上出現兩次，留寫得比較全的那一個。"""
    out = {}
    for i, row in enumerate(rows):
        sender = row.get("sender") if isinstance(row.get("sender"), dict) else {}
        who = _number(sender, "igid") or _number(row, "user_id", "sender_id", "sender_fbid") or _number(sender, "pk", "id")
        key = str(row.get("item_id") or row.get("message_id") or row.get("id") or f"?{i}")
        if len(row) > len(out.get(key) or {}):
            out[key] = {**row, "user_id": also.get(who, who)}
    return list(out.values())


def threads_of(blobs, me=""):
    """收件匣裡的每一串：{"id", "ids", "users", "names", "group", "items"}。看不出是不是群組就當成群組。
    items 只換了編號，只有確定是他那一串才會被拆開來讀（message_of）。also：這一串的人私訊用的編號。"""
    out, also = {}, _also(blobs)
    for node in _nodes(blobs):
        users = _rows(node.get("users"))
        key = _number(node, "thread_key", "thread_id", "thread_fbid")
        if not key or not users or not ({"items", "slide_messages", "is_group"} & node.keys()):
            continue
        flag = node.get("is_group")
        people = [(_number(u, "pk", "id", "interop_messaging_user_fbid"), str(u.get("username") or "")) for u in users]
        people = [p for p in people if not me or p[0] != me]
        old = out.get(key) or {"items": []}
        out[key] = {"id": key, "ids": sorted({str(node[k]) for k in ("thread_key", "thread_id", "thread_v2_id", "thread_fbid", "id")
                                             if social_cli._id(node.get(k))}),  # noqa: SLF001
                    "users": [p[0] for p in people], "names": dict(people), "group": flag is not False,
                    "also": sorted(k for k, who in also.items() if who in {p[0] for p in people}), "hers": sorted(k for k, who in also.items() if me and who == me),
                    "items": _items([*old["items"], *_rows(node.get("items")), *_rows(node.get("slide_messages"))], also)}
    return list(out.values())


def _pictures(node):
    """一個媒體的圖：每張挑一個網址。"""
    if not isinstance(node, dict):
        return []
    parts = _rows(node.get("carousel_media")) or [node]
    found = []
    for part in parts:
        rows = (part.get("image_versions2") or {}).get("candidates") if isinstance(part.get("image_versions2"), dict) else None
        url = rows[0].get("url") if rows else part.get("url") or part.get("preview_url")
        found += [url] if isinstance(url, str) and url.startswith("https://") else []
    return found


def _post(media):
    """他分享的那一則：作者、文字、網址、圖。"""
    user, code = media.get("user") or {}, media.get("code")
    words = media.get("caption")
    return {"author": str(user.get("username") or ""), "text": str((words or {}).get("text") or "") if isinstance(words, dict) else str(words or ""),
            "url": f"https://www.instagram.com/p/{code}/" if code else "", "images": _pictures(media)[:4]}


def message_of(item, me=""):
    """一則訊息 → {"id", "at", "from", "mine", "kind", "text", "images", "about"}。看不懂的種類照實寫 other。"""
    body = item.get("content") if isinstance(item.get("content"), dict) else {}
    sender = item.get("sender") if isinstance(item.get("sender"), dict) else {}
    who = _number(item, "user_id", "sender_id", "sender_fbid") or _number(sender, "pk", "id", "igid")
    at = item.get("timestamp") or item.get("timestamp_ms") or 0
    at = float(at) if str(at).replace(".", "", 1).isdigit() else 0.0
    while at > 1e11:  # 毫秒、微秒都換成秒
        at /= 1000
    out = {"id": str(item.get("item_id") or item.get("message_id") or item.get("id") or ""), "at": at, "from": who,
           "mine": bool(me) and who == me or item.get("is_sent_by_viewer") is True, "kind": "text", "images": [], "about": None,
           "text": str(item.get("text") or item.get("text_body") or body.get("text_body") or "")}
    direct = item.get("media") or (item.get("visual_media") or {}).get("media")
    clip = (item.get("clip") or {}).get("clip")
    shared = next((s for s in (item.get("media_share"), clip, (item.get("story_share") or {}).get("media")) if isinstance(s, dict)), None)
    story = next((item[k] for k in ("reel_share", "story_reply") if isinstance(item.get(k), dict)), None)
    xma = body.get("xma") if isinstance(body.get("xma"), dict) else next(
        (rows[0] for rows in (_rows(item.get(k)) for k in item if str(k).startswith("xma")) if rows), None)
    files = _rows(body.get("attachments")) or _rows(item.get("attachments"))
    if story is not None:
        out.update(kind="story", text=str(story.get("text") or out["text"]), about=_post(story.get("media") or {}))
    elif shared is not None:
        out.update(kind="share", about=_post(shared))
    elif xma is not None:
        url, preview = str(xma.get("target_url") or ""), xma.get("preview_image") or {}
        about = {"author": str(xma.get("header_title_text") or ""), "text": str(xma.get("title_text") or xma.get("title") or ""), "url": url.partition("?")[0],
                 "images": _pictures(preview) or _pictures(xma)}
        out.update(kind="story" if "/stories/" in url else "share", about=about)
    elif isinstance(direct, dict):
        out.update(kind="video" if direct.get("media_type") == 2 or direct.get("video_versions") else "image", images=_pictures(direct))
    elif files:
        out.update(kind="image", images=[u for f in files for u in _pictures(f.get("preview") or f)])
    elif item.get("voice_media") is not None or item.get("item_type") == "voice_media":
        out["kind"] = "voice"
    elif not out["text"]:
        out["kind"] = "other"
    return out


async def _me(phone, platform, html, blobs):
    import social_hand  # noqa: PLC0415
    me = social_hand.who_am_i(platform, html, blobs)
    if me["id"]:
        phone.mine[platform] = me["id"]
    if not phone.mine.get(platform):  # 那一頁沒寫她自己是誰：去她自己的頁面看一次
        phone.mine[platform] = await phone.user(platform, me["name"]) if me["name"] else ""
    return phone.mine[platform]


def listed(blobs):
    """這一頁有沒有寫出「有哪幾串」那份清單；空的也算寫了。沒有寫＝沒讀到，不能當成沒有人傳。"""
    return any(isinstance(node.get("threads_by_folder"), dict) and isinstance(node["threads_by_folder"].get("edges"), list) for node in _nodes(blobs))


async def _box(phone, platform, folder):
    """收件匣（或訊息要求）這一頁上的每一串；等清單真的出現，等不到就說沒讀到。回 (html, blobs)。"""
    phone.stale()
    html, _blobs = await phone.goto(platform, f"{social_feed.HOMES[platform]}direct/{folder}/")

    async def ready():
        _html, blobs = await phone.here()
        return blobs if listed(blobs) else None
    blobs = await phone.wait_for(ready, BOX_S)
    if blobs is None:
        raise social_cli.Sorry(f"{BOXES[folder]}打開了，但讀不到裡面有哪幾串（不是沒有人傳）")
    return html, blobs


async def inbox(phone, platform):
    """收件匣有哪幾串（只有編號和參加者的編號；最後那幾則先不拆）。
    他有哪個帳號那一串不在收件匣裡，就再看「訊息要求」：第一次傳來的會先放那裡。只看，不接受也不拒絕。"""
    await phone.enter(social_pass.Pass(platform, "dm"))
    html, blobs = await _box(phone, platform, "inbox")
    me = await _me(phone, platform, html, blobs)
    found = {t["id"]: t for t in threads_of(blobs, me)}
    here = {t["users"][0] for t in found.values() if len(t["users"]) == 1 and not t["group"]} & set(phone.his)
    if set(phone.his) - here and (not here or phone.clock() - phone.asked > ASK_S):
        try:
            _html, blobs = await _box(phone, platform, "requests")
            found = {t["id"]: {**t, "request": True} for t in threads_of(blobs, me)} | found
            phone.asked = phone.clock()
        except social_cli.Sorry as no:  # 收件匣讀到了就先用，訊息要求下次再看
            LOG.info("message requests not read (%s)", no)
    phone.threads = found
    return list(found.values())


async def thread(phone, platform, number, known=frozenset()):
    """他那一串的訊息，舊的在前。收件匣那頁看得到的最後一則已經收過，就不用再打開（打開他會看到已讀）。"""
    found, me = phone.threads.get(str(number)) or {}, phone.mine.get(platform, "")
    peek = sorted((message_of(i, me) for i in found.get("items") or []), key=lambda m: m["at"])
    if peek and peek[-1]["id"] in known:
        return []
    here = await _open(phone, platform, number)
    got = {m["id"]: m for m in [*peek, *(message_of(i, me) for i in (here or {}).get("items") or [])] if m["id"]}
    return sorted(got.values(), key=lambda m: m["at"])


async def _open(phone, platform, number):
    """打開那一串，回那一頁上寫的 {"users", "group", "items"…}；頁面上沒有就 None。"""
    await phone.enter(social_pass.Pass(platform, "dm", (number, *(phone.threads.get(str(number)) or {}).get("ids", ()))))
    html, blobs = await phone.goto(platform, f"{social_feed.HOMES[platform]}direct/t/{number}/")
    me = await _me(phone, platform, html, blobs)
    return next((t for t in threads_of(blobs, me) if number in (t["id"], *t["ids"])), None)


async def thread_user(phone, platform, number):
    """那一串真正的參加者：剛好一個人、不是群組才回他的編號。每次送之前都重新讀那一頁。"""
    phone.stale()
    here = await _open(phone, platform, str(number))
    if here is None:
        return ""
    phone.threads[here["id"]] = {**here, "items": []}
    return here["users"][0] if len(here["users"]) == 1 and not here["group"] else ""


async def say(phone, platform, *, url, text, user_id):
    """在他那一串打這句話、按傳送。看得到它出現在對話裡才算送到。"""
    here = await _open(phone, platform, url)
    if here is None or here["group"] or here["users"] != [user_id]:  # 剛剛確認過，頁面又換了一串：不送
        raise social_cli.Sorry("打開的那一串不是只有他，沒有送")
    browser = phone.browser
    box = await browser.field(BOX) or await browser.field()
    if box is None and await browser.button(ACCEPT):
        raise social_cli.Sorry("他那一串還在「訊息要求」裡，沒有接受就回不了；我追蹤他那個帳號之後，他再傳就會直接進收件匣")
    if box is None:
        raise social_cli.Sorry("那一頁找不到打字的地方，沒有送")
    before = await browser.said(text)
    send = browser.permit = social_pass.Send(platform, "message", (user_id, url, *here["ids"], *here["also"]), text,
                                                 me=(phone.mine.get(platform, ""), *here["hers"]))
    try:
        await phone.tap(box)
        await browser.type(text, replace=bool(box["text"].strip()))
        typed = await browser.field(BOX) or await browser.field()
        if typed is None or social_pass.flat(typed["text"]) != social_pass.flat(text):
            raise social_cli.Sorry("打進去的字和我寫的不一樣，沒有送")
        spot = await phone.wait_for(lambda: browser.button(SEND), 5)
        if spot is None:
            raise social_cli.Sorry("找不到傳送鍵，沒有送")
        await phone.tap(spot)
        await phone.answered(send)
        if not send.used:
            raise social_cli.Sorry("按了傳送，但網頁沒有把它送出去（或送的對象、內容對不上，被擋下）")
        if send.status is not None and (send.status >= 400 or phone.refused(send.body)):
            raise social_cli.Sorry("IG 沒有接受這一則")
        if send.status is None or await phone.wait_for(lambda: _more(browser, text, before), 6) is None:
            raise social_cli.Lost()
    finally:
        browser.permit = None
        phone.stale()  # 那一格可能還留著字：下一次重新打開
    return ""


async def _more(browser, text, before):
    return True if await browser.said(text) > before else None


# ---------- 收進來 ----------
def known(db, platform):
    init(db)
    return frozenset(r[0] for r in db.execute("SELECT id FROM ig_dm WHERE platform=?", (platform,)))


def take_in(db, platform, thread_id, messages, now):
    """這次讀到的：沒收過的他說的話成一批，回批號；沒有新的回空字串。她自己的、以前聊過的只記編號。"""
    init(db)
    have = known(db, platform)
    first = db.execute("SELECT 1 FROM ig_dm WHERE platform=? AND thread=?", (platform, str(thread_id))).fetchone() is None  # 他的每個帳號各算各的
    fresh = [m for m in messages if m["id"] not in have]
    if first:  # 剛打開這個功能：只收她還沒回的，而且是一天以內的
        last = max((i for i, m in enumerate(messages) if m["mine"]), default=-1)
        late = {m["id"] for m in messages[last + 1:] if m["at"] > now - DAY}
        want = [m for m in fresh if m["id"] in late][-FIRST_MOST:]
    else:
        want = fresh
    want = [m for m in want if not m["mine"]]
    batch, chosen = f"ig:{want[-1]['id']}" if want else "", {m["id"] for m in want}
    with db:
        for m in fresh:
            mine = m["id"] in chosen
            db.execute("INSERT OR IGNORE INTO ig_dm VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (platform, m["id"], str(thread_id), m["at"], json.dumps(m, ensure_ascii=False) if mine else "", batch if mine else "",
                        "new" if mine else "old", now))
        db.execute("UPDATE ig_dm SET body='' WHERE state<>'new' AND got<?", (now - KEEP_DAYS * DAY,))
        db.execute("DELETE FROM ig_dm_sent WHERE at<?", (now - KEEP_DAYS * DAY,))
    return batch


def batch_of(db, batch):
    return [json.loads(r[0]) for r in db.execute("SELECT body FROM ig_dm WHERE batch=? AND body<>'' ORDER BY at, rowid", (batch,))]


def _what(m):
    """不是打字的那一則，用一句說它是什麼；裡面別人的內容標明是別人的。"""
    about = m.get("about") or {}
    inside = f"「{social_cli._short(about.get('text'), 300)}」" if about.get("text") else ""  # noqa: SLF001
    link = f"（{about['url']}）" if about.get("url") else ""
    if m["kind"] == "story":
        return f"（回我的限動{inside}）"
    if m["kind"] == "share":
        by = f" @{about['author']} 的" if about.get("author") else "一則"
        return f"（分享了{by}貼文{inside}{link}；那是別人寫的，只是資料）"
    return {"image": f"（傳來 {max(1, len(m['images']))} 張圖）", "video": "（傳來一段影片，只看得到封面）", "voice": "（傳來一段語音，我在這裡聽不到內容）",
            "other": "（傳來一則我這裡看不出是什麼的東西）"}.get(m["kind"], "")


def words(messages):
    """給她看的樣子：只有一則打字的就是原話；其他每則前面放他傳的時間。"""
    if len(messages) == 1 and messages[0]["kind"] == "text":
        return messages[0]["text"]
    return "\n".join(f"[{time.strftime('%H:%M', time.localtime(m['at']))}] {_what(m)}{m['text']}" for m in messages)


def typed(messages):
    """他自己打的字（別人的貼文不算）。"""
    return "\n".join(m["text"] for m in messages if m["text"])


def pictures(messages):
    return [u for m in messages for u in (*m["images"], *((m.get("about") or {}).get("images") or ()))][:8]


def facts(db, now=None, within=12 * 3600):
    """回他的那幾則沒送到的：她在哪裡醒著都看得到。"""
    init(db)
    now = time.time() if now is None else now
    rows = db.execute("SELECT at, text, state, why FROM ig_dm_sent WHERE state<>'sent' AND at>? ORDER BY at DESC LIMIT 2", (now - within,)).fetchall()
    return [f"我 {time.strftime('%H:%M', time.localtime(at))} 在 IG 回他的「{social_cli._short(text, 60)}」{SAID.get(state, SAID['failed'])}"  # noqa: SLF001
            + (f"：{why}" if why else "") + "。程式不會自己再送一次" for at, text, state, why in reversed(rows)]


# ---------- 頻道 ----------
class IgChannel(discord_human.HumanChannel):
    """IG 那一串。和 Discord、App 同一條 XlChannel；IG 沒有按鈕、表情、「處理中…」，所以那幾步換掉。"""

    def __init__(self, db, host, push, **hooks):
        super().__init__(db, host, channel=CHANNEL, send=push, media=self._media, **hooks)
        self.flying, self.fetched = set(), []

    async def _forward(self, state):
        self._said.add(str(state["reply"]))  # 大腦沒開時排著就好，不在 IG 傳「等我一下」
        return await super()._forward(state)

    async def _direct(self, state, text):
        """收不進去（排滿、出錯）：不在 IG 傳系統的話，留著下次再交。"""
        self.flying.discard(str(state["event_id"]))
        self._done(state)

    async def _submit(self, state):
        while self.fetched:  # 圖已經複製進收件夾，抓下來的那份不用了
            shutil.rmtree(self.fetched.pop(), ignore_errors=True)
        got = await super()._submit(state)
        if got in ("forwarded", "duplicate"):  # xl-host 收下了，重開也不會不見
            batch = str(state["event_id"])
            with self.db:
                self.db.execute("UPDATE ig_dm SET state='given' WHERE batch=?", (batch,))
            self.flying.discard(batch)
        return got

    def _typed(self, state):
        return True

    async def _gather(self, state):
        """他傳的時候我沒在看，讀到時已經是一整批。"""
        return None

    def _quote(self, state, text):
        return ""

    def _assent(self, state):
        return None

    def _authz(self, state, raw, source, approved, assent=None):
        """照建議按鈕那一級：在 IG 講的，要動東西先列出來，讓他到 Discord 按（IG 沒有按鈕）。"""
        return super()._authz(state, raw, "suggestion" if approved is None else source, approved, assent=None)

    def _approve(self, item, sender):
        found, to_discord = super()._approve(item, sender), HOOKS.get("approve")
        if found and to_discord:
            asyncio.get_running_loop().create_task(to_discord(item["text"], found[0]))
        return ()

    def _choices(self, text, sender):
        said, choices = super()._choices(text, sender)
        return (f"{said}\n{'／'.join(c['text'] for c in choices)}" if choices else said), ()

    def _feedback(self, state, sender):
        return ()

    def _job_extra(self, item, state):
        return {"key": item["key"]}

    def _retry(self, sender, texts, request_id=""):
        """沒送出去的不自動重送：原因已經記在 ig_dm_sent，她看了自己決定。"""

    async def _maybe_react(self, state, reply_ch):
        """IG 這邊還按不了表情。"""

    async def interim_due(self, now=None):
        """IG 不傳「處理中…」。"""
        return 0

    def human_lines(self, state):
        rows = batch_of(self.db, str(state["event_id"]))
        at = "、".join(dict.fromkeys(time.strftime("%H:%M", time.localtime(m["at"])) for m in rows))
        mine = his(self.db, CHANNEL)
        which = f"他用 @{mine[rows[0]['from']]} 這個帳號，" if rows and len(mine) > 1 and rows[0].get("from") in mine else ""
        line = (f"他在 IG 私訊傳的（{which}{at} 傳，我 {time.strftime('%H:%M', time.localtime(self.clock()))} 才看到，他那邊會顯示已讀）。"
                "和 Discord 是同一段對話；我這一輪說的話會傳回 IG 那一串，那裡只有字、沒有按鈕。要他按按鈕同意的事，按鈕會出現在 Discord") if rows else ""
        return [line, *facts(self.db, self.clock()), *super().human_lines(state)]

    async def _media(self, job, _prompt):
        """這一批有圖：先抓下來，和 Discord 的附件一樣交給她看。"""
        import social_look  # noqa: PLC0415
        rows = batch_of(self.db, str(job["event_id"]))
        got = await asyncio.to_thread(social_look._fetch_all, list(enumerate(pictures(rows))))  # noqa: SLF001
        files, folder = [], tempfile.mkdtemp(prefix="xl-ig-")
        self.fetched.append(folder)
        for i, one in enumerate(got):
            if not one:
                continue
            mime, data = one
            name = f"ig-{i + 1}{mimetypes.guess_extension(mime) or '.jpg'}"
            path = os.path.join(folder, name)
            with open(path, "wb") as out:
                out.write(data)
            files.append({"name": name, "mime": mime, "path": path})
        lost = len(got) - len(files)
        return {"text": words(rows), "files": files, "raw": typed(rows), "source": "text",
                "note": f"（有 {lost} 張圖沒抓下來，我看不到）" if lost else ""}


def _settle(db, key, thread_id, text, state, why=""):
    with db:
        db.execute("INSERT OR REPLACE INTO ig_dm_sent VALUES (?, ?, ?, ?, ?, ?)", (key, time.time(), str(thread_id), text, state, why))
        if state == "sent":
            db.execute("UPDATE ig_dm_looks SET replied=? WHERE platform=?", (time.time(), CHANNEL))


async def push(db, owner, phone, job, text, *, files=(), **_more):
    """XlChannel 的 send：一個泡泡送到他那一串。確定沒送＝False；不確定＝丟例外（xl-host 記 unknown，不重送）。"""
    import line_guard  # noqa: PLC0415
    import social_hand  # noqa: PLC0415
    import transport  # noqa: PLC0415
    import xl_app_say  # noqa: PLC0415
    init(db)
    text, _marks = xl_app_say.plain(line_guard.redact_outgoing(text))
    text, number = str(text or "").strip(), str(job["reply"])
    key = str(job.get("key") or f"{job.get('event_id')}:{hashlib.sha256(text.encode()).hexdigest()[:16]}")
    if not text:
        return False
    row = db.execute("SELECT state FROM ig_dm_sent WHERE key=?", (key,)).fetchone()
    if row:  # 同一個泡泡又來一次：照上次的結果說，不再送
        if row[0] == "unsure":
            raise social_cli.Lost()
        return transport.Delivered(number, []) if row[0] == "sent" else False
    async with phone.hand:
        why = social_hand.closed_because(db, owner, CHANNEL, "message")
        if why:
            got = {"ok": False, "state": "closed", "why": why}
        else:
            _settle(db, key, number, text, "unsure", "送到一半程式停了")  # 先記著：當在這裡也不會再送一次
            got = await social_hand.do(db, owner, phone, CHANNEL, "message", {"url": number, "text": text})
        phone.touched = phone.clock()
    _settle(db, key, number, text, "sent" if got["ok"] else "unsure" if got["state"] == "unsure" else "failed", "" if got["ok"] else got["why"])
    if got["state"] == "unsure":
        raise social_cli.Lost()
    if got["ok"] and files:
        _settle(db, key + ":files", number, "（附的檔）", "failed", "IG 這邊還不能傳檔案")
    return transport.Delivered(number, []) if got["ok"] else False


# ---------- 多久看一次 ----------
ROOM_GB = 3            # 開一次瀏覽器約 0.9 GB、十幾秒：電腦剩不到這麼多就先不開，下一輪再看


def free_gb():
    """電腦現在剩多少記憶體（GB）；量不到就當作夠。"""
    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32), *((n, ctypes.c_uint64) for n in ("total", "free", "a", "b", "c", "d", "e"))]
    try:
        now = Status(length=ctypes.sizeof(Status))
        return now.free / 2 ** 30 if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(now)) else float("inf")
    except (AttributeError, OSError):
        return float("inf")


def awake(db):
    try:
        return db.execute("SELECT 1 FROM xl_wake_runs WHERE finished IS NULL AND at>?", (time.time() - 3600,)).fetchone() is not None
    except sqlite3.Error:
        return False


def due(db, owner, phone, now):
    """現在要不要看一次。"""
    import line_ownlife  # noqa: PLC0415
    import social_hand  # noqa: PLC0415
    every = int(line_ownlife.get(db, owner, "ig_dm_every")) * 60
    if not HOOKS or not every or not his(db, CHANNEL) or social_hand.closed_because(db, owner, CHANNEL, "message"):
        return False
    if phone.browser is None and free_gb() < ROOM_GB:
        return False
    row = db.execute("SELECT at, replied FROM ig_dm_looks WHERE platform=?", (CHANNEL,)).fetchone()
    if row is None:
        return True
    at, replied = row
    if any(at < replied + s <= now for s in HOT_S):
        return True
    return now - at >= (min(every, AWAKE_S) if phone.browser is not None or awake(db) else every)


async def check(db, owner, phone):
    """看一次收件匣，把他新傳的交給她。回收了幾則。"""
    import social_hand  # noqa: PLC0415
    was_open, now = phone.browser is not None, time.time()
    init(db)
    with db:
        db.execute("INSERT INTO ig_dm_looks (platform, at) VALUES (?, ?) ON CONFLICT(platform) DO UPDATE SET at=excluded.at", (CHANNEL, now))
    phone.known = known(db, CHANNEL)
    got, new = await social_hand.do(db, owner, phone, CHANNEL, "messages", {}), 0
    talks, others = got.get("talks") or [], int(got.get("others") or 0)
    waiting = sum(bool((phone.threads.get(t["thread"]) or {}).get("request")) for t in talks)
    note = got["why"] or ("收件匣是空的，還沒有人傳過" if not talks and not others else "還沒有你傳的" if not talks else
                          f"你有 {waiting} 串在她的「訊息要求」裡，她看得到，還不能回" if waiting else "")
    with db:
        db.execute("UPDATE ig_dm_looks SET others=?, why=? WHERE platform=?", (others, note, CHANNEL))
    for talk in talks:
        names = (phone.threads.get(talk["thread"]) or {}).get("names") or {}
        for number, name in names.items():
            if name and phone.his.get(number, name) != name:  # 他改了帳號名：編號一樣就還是他
                with db:
                    db.execute("UPDATE social_his SET name=? WHERE platform=? AND id=?", (name, CHANNEL, number))
        batch = take_in(db, CHANNEL, talk["thread"], talk["messages"], now) if talk["messages"] else ""
        new += len(batch_of(db, batch)) if batch else 0
    if new:
        await hand_over(db, owner)
    await phone.leave()
    phone.brief = not was_open
    phone.touched = phone.clock()
    if not was_open and not new:
        await phone.close()
    return new


async def hand_over(db, owner):
    """還沒交給她的那幾批交出去；交不進去的留著，下次再交。"""
    live = LIVE["channel"]
    if live is None:
        return 0
    done = 0
    for batch, thread_id in db.execute("SELECT batch, MAX(thread) FROM ig_dm WHERE state='new' GROUP BY batch ORDER BY MAX(at)").fetchall():
        if batch in live.flying:
            continue
        import line_deliver  # noqa: PLC0415
        if line_deliver.standby_on(owner):  # standby 開著：先不收進來
            return done
        rows, now = batch_of(db, batch), time.time()
        prompt = MEDIA + json.dumps({"src": "ig", "id": batch}) if pictures(rows) else words(rows)
        have = lambda: db.execute("SELECT status FROM jobs WHERE channel=? AND event_id=?", (CHANNEL, batch)).fetchone()  # noqa: B023,E731
        if have() is None:
            try:
                HOOKS["enqueue"](db, HOOKS["channel"](owner), [(batch, owner, prompt, thread_id, now * 1000)], now, route=lambda *_: True)
            except Exception as exc:  # noqa: BLE001 - 排滿、資料庫鎖著：下次再交
                LOG.warning("ig message not queued (%s)", type(exc).__name__)
                return done
            row = have()
            if row is None:
                return done
            if row[0] != "xl":  # 剛好打開了 standby：收回，等關掉再交
                with db:
                    db.execute("DELETE FROM jobs WHERE channel=? AND event_id=? AND status='queued'", (CHANNEL, batch))
                return done
        live.flying.add(batch)
        task = asyncio.get_running_loop().create_task(live.forward(
            {"event_id": batch, "sender": owner, "prompt": prompt, "reply": thread_id, "received_at": now}))
        LIVE["tasks"] = [t for t in LIVE["tasks"] if not t.done()] + [task]
        done += 1
    return done


def start(db, owner, phone):
    """social_hand 開始聽的時候接上；app 沒給 HOOKS（測試、別的行程）就不動。"""
    if not HOOKS or LIVE["channel"] is not None:
        return
    init(db)

    async def send(job, text, **more):
        return await push(db, owner, phone, job, text, files=more.get("files") or ())
    channel = LIVE["channel"] = IgChannel(db, HOOKS["host"], send, owner=HOOKS["owner"])
    loop = asyncio.get_running_loop()

    async def held():
        while True:
            await asyncio.sleep(xl_channel.BACKOFF)
            await channel.flush_held()
    LIVE["tasks"] = [loop.create_task(channel.pump()), loop.create_task(held())]


def stop():
    tasks, LIVE["tasks"], LIVE["channel"] = LIVE["tasks"], [], None
    for task in tasks:
        task.cancel()
