"""她寄給他的明信片。

誰做的：寄不寄、寫什麼、配哪張圖，都由她本人決定（聊天中或自己醒著時叫 send_card，用設定頁選的模型）。
程式不提醒她寫、不排時間、不給範本，也沒有每天幾張。在哪裡調：設定頁「她自己的生活 → 寄明信片」；手機 App 關著時沒有這個工具。
怎麼送：排進 xl_idle_acts，由 line_idle._card 走她主動說話的同一條路（standby 開著時不送、遊戲中等他玩完、金鑰遮掉）。
圖只能是她看過的：剛滑到而且點開看過的貼文圖、他傳給她的圖、她自己工作資料夾裡的圖。存一份在資料庫旁邊的 postcards，手機隨時拿得到。

抄誰：DSH Go 的明信片（postcard.dart、porch_page.dart，AGPL-3.0）只取「一張卡＝日期、來源、內文、圖，收在信箱裡慢慢翻」的樣子；
它的內容是串門報告，串門和連外都不要。工具的樣子照 xl_map，圖片的欄位照 app_ours。
"""
import hashlib
import logging
import os
import sqlite3
import time
from pathlib import Path

import guard_events
import his_acts
import xl_app_run
import xl_idle

LOG = logging.getLogger("xl_postcard")
TOOL, KIND = "send_card", "postcard"
TEXT_MAX, ABOUT_MAX = 1000, 60
IMAGE_MAX = 8_000_000    # Discord 一個附件的大小上限以內
ENDINGS = {"image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif", "image/webp": ".webp"}
COLS = "id, made, sent, text, about, name, mime, size, sha256, w, h, kept, read"

SPEC = {
    "name": TOOL,
    "description": ("寄一張明信片給他：滑到、讀到、想起什麼，想讓他也看看的時候用。要不要寄、寫什麼、配不配圖都是我決定。"
                    "會送到他的手機和 Discord，也收在他手機的手帳裡，之後他還翻得到。"
                    "圖從我看過的裡面挑一張：剛滑到、點開看過的貼文用 feed_n；他傳給我的圖、我工作資料夾裡的圖用 file。只寫字也可以。"),
    "inputSchema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "卡片上寫的話"},
        "about": {"type": "string", "description": "從哪來的，幾個字，像「滑脆看到的」（選填）"},
        "feed_n": {"type": "integer", "description": "feed_look 裡那一則的編號"},
        "feed_pic": {"type": "integer", "description": "那一則的第幾張圖，沒寫就是第 1 張"},
        "file": {"type": "string", "description": "圖檔的路徑（my_log 的 kind=shot 查得到他傳過的圖）"},
        "why": {"type": "string", "description": "為什麼想寄（選填）；之後他問起我想得起來"}},
        "required": ["text"], "additionalProperties": False}}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_postcards (id INTEGER PRIMARY KEY AUTOINCREMENT, made REAL NOT NULL, sent REAL, "
               "text TEXT NOT NULL, about TEXT NOT NULL DEFAULT '', name TEXT, mime TEXT, size INTEGER, sha256 TEXT, w INTEGER, "
               "h INTEGER, kept INTEGER NOT NULL DEFAULT 0, read INTEGER NOT NULL DEFAULT 0)")


def usable(db, owner):
    """App 開著、他沒把明信片關掉。"""
    import line_ownlife  # noqa: PLC0415
    return bool(owner) and xl_app_run.setting(db, owner, "xl_app_on") == "開" and line_ownlife.is_on(db, owner, "card_on")


def folder(db):
    return Path((db.execute("PRAGMA database_list").fetchone() or ("", "", ""))[2]).resolve().parent / "postcards"


# ---------- 她挑的圖 ----------
def _feed(db, n, pic):
    """滑到的那一則的圖 → (內容, "") 或 (None, 說給她聽的原因)。要她點開看過的。"""
    import social_look  # noqa: PLC0415
    data = social_look.waiting(db)
    if data is None:
        return None, "現在沒有開著的畫面，拿不到那張圖。只寄字也可以。"
    post = next((each for each in data["posts"] if each["n"] == n), None)
    if post is None:
        return None, f"沒有第 {n} 則，這次是 1 到 {len(data['posts'])}。"
    seen = (data["opened"].get(str(n)) or {}).get("seen") or []
    if not 1 <= pic <= len(seen):
        return None, (f"第 {n} 則我看到的圖有 {len(seen)} 張，沒有第 {pic} 張。" if seen else f"第 {n} 則的圖我還沒看過，先用 feed_look 點開。")
    got = (social_look.FETCH or social_look.fetch_image)(post["images"][seen[pic - 1]])
    return (got[1], "") if got else (None, "那張圖現在拿不到了。只寄字，或換一張。")


def _file(db, path, workspace):
    """他傳給她、還留著的圖，或她工作資料夾裡的檔。別的路徑不收：那些她不一定看過，也可能是他的東西。"""
    path = str(path).strip().strip('"')
    if path.replace("/", "\\").startswith("\\\\"):   # 網路上的電腦：連去看一眼就會把登入資料送出去
        return None, "圖要是他傳給我的，或在我自己的工作資料夾裡。"
    real = os.path.realpath(path)
    try:
        shots = {os.path.normcase(os.path.realpath(row[0])) for row in
                 db.execute("SELECT path FROM ownlife_shots WHERE status<>'deleted'")}
    except sqlite3.OperationalError:   # 還沒收過圖
        shots = set()
    import line_authz  # noqa: PLC0415
    mine = Path(real).is_relative_to(os.path.realpath(workspace or line_authz.WORKSPACE))
    if not mine and os.path.normcase(real) not in shots:
        return None, "圖要是他傳給我的，或在我自己的工作資料夾裡。"
    try:
        if os.path.getsize(real) > IMAGE_MAX:
            return None, f"這張圖太大了，{IMAGE_MAX // 1_000_000} MB 以內才寄得了。"
        return Path(real).read_bytes(), ""
    except OSError:
        return None, "找不到這張圖。"


def _mime(data):
    from app_links import PICTURES  # noqa: PLC0415
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return next((mime for head, mime in PICTURES if data.startswith(head)), "")


def _keep(db, data):
    """圖存一份 → 欄位；看不懂的回 None。"""
    from app_ours import picture_size  # noqa: PLC0415
    mime, digest = _mime(data), hashlib.sha256(data).hexdigest()
    if not mime:
        return None
    path = folder(db) / (digest + ENDINGS[mime])
    path.parent.mkdir(exist_ok=True)
    if not path.is_file():
        part = path.with_suffix(".part")
        part.write_bytes(data)
        os.replace(part, path)
    wide, high = picture_size(path)
    return {"name": path.name, "mime": mime, "size": len(data), "sha256": digest, "w": wide, "h": high} if wide else None


# ---------- 她寄 ----------
def tool(db, owner, args, *, session="chat", workspace=""):
    """→ (說給她聽的話, 是不是失敗)。這裡只排著，送出去在 line_idle。"""
    if not usable(db, owner):
        return "明信片現在寄不了：手機 App 或明信片的開關是關著的。", True
    import line_reachout  # noqa: PLC0415
    if line_reachout.setting(db, owner, "reachout") == "off":   # 送出那時也會擋；先跟她說實話，不要讓她以為寄了
        return "他把「主動找你」關了，明信片現在寄不出去。", True
    text, about = str(args.get("text") or "").strip(), " ".join(str(args.get("about") or "").split())
    if not text:
        return "卡片上要寫什麼？", True
    if len(text) > TEXT_MAX or len(about) > ABOUT_MAX:
        return f"太長了，卡片寫 {TEXT_MAX} 字以內，從哪來的寫 {ABOUT_MAX} 字以內。", True
    n, path, picture = args.get("feed_n"), args.get("file"), {}
    if n is not None and path:
        return "一張明信片配一張圖，feed_n 和 file 選一個。", True
    if n is not None or path:
        data, why = _file(db, path, workspace) if path else _feed(db, int(n), int(args.get("feed_pic") or 1))
        picture = _keep(db, data) if data else None
        if picture is None:
            return f"還沒寄：{why or '這個檔不是看得懂的圖（JPG、PNG、GIF、WebP）。'}", True
    init(db)
    names = ("name", "mime", "size", "sha256", "w", "h")
    with db:
        card = db.execute(f"INSERT INTO xl_postcards (made, text, about, {', '.join(names)}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (time.time(), text, about, *(picture.get(name) for name in names))).lastrowid
    xl_idle.queue_act(db, "card", {"card": card, "text": text, "why": str(args.get("why") or "")[:160]}, session=session)
    return "寫好了，馬上寄出去（他在玩遊戲的話會等他玩完）。", False


def blocked_standby(where):
    guard_events.note("postcard_standby", "standby_mode", "block", where)


# ---------- 寄出去 ----------
def get(db, ident):
    """一張（dict）；沒有回 None。"""
    try:
        row = db.execute(f"SELECT {COLS} FROM xl_postcards WHERE id=?", (int(ident),)).fetchone()
    except (sqlite3.OperationalError, TypeError, ValueError, OverflowError):
        return None
    return dict(zip(COLS.split(", "), row)) if row else None


def of(db, kind):
    """這一則是不是明信片（送出時的 kind 是 "postcard:編號"，補送、重試也認得）→ 那一張或 None。"""
    name, _, ident = str(kind or "").partition(":")
    return get(db, ident) if name == KIND else None


def mark(db, ident, at):
    """寄出去的時間；沒送成再改回 None。清單只列寄出去的。"""
    with db:
        db.execute("UPDATE xl_postcards SET sent=? WHERE id=?", (at, ident))


def told(card):
    """她自己記得的樣子：寫了什麼、從哪來、有沒有附圖。"""
    more = "，".join(part for part in (card["about"], "附了一張圖" if card["name"] else "") if part)
    return card["text"] + (f"（{more}）" if more else "")


def clean(db, card, tidy):
    """字和來源過一次遮金鑰，存的也換成遮過的。"""
    text, about = tidy(card["text"]), tidy(card["about"])
    if (text, about) == (card["text"], card["about"]):
        return card
    with db:
        db.execute("UPDATE xl_postcards SET text=?, about=? WHERE id=?", (text, about, card["id"]))
    return {**card, "text": text, "about": about}


def _path(db, card):
    path = folder(db) / card["name"] if card["name"] else None
    return path if path and path.is_file() else None


def attachments(db, kind):
    """Discord 要上傳的圖；不是明信片、沒圖回 ()。"""
    card = of(db, kind)
    path = card and _path(db, card)
    if not path:
        return ()
    import transport  # noqa: PLC0415
    return (transport.Attachment("file", "", name=f"postcard{path.suffix}", mime=card["mime"], data=path.read_bytes()),)


def _image(db, card):
    if not _path(db, card):
        return None
    from app_ours import NO_THUMB  # noqa: PLC0415
    return {"id": f"f_c{card['id']}_{card['sha256'][:16]}", "kind": "image", "name": f"postcard{Path(card['name']).suffix}",
            "mime": card["mime"], "size": card["size"], "sha256": card["sha256"], "w": card["w"], "h": card["h"], **NO_THUMB}


def message(db, card):
    """App 聊天裡那一則另外帶的東西。"""
    image = _image(db, card)
    return {"extra": {"postcard": {"id": str(card["id"]), "about": card["about"]}}, **({"files": [image]} if image else {})}


# ---------- 手帳頁 ----------
class Album:
    """手機來問的 postcards、postcard_act；還有明信片的圖（blob_get）。"""

    def __init__(self, live):
        self.live, self.db, self.covered = live, live.db, False
        init(self.db)

    def asks(self):
        return {"postcards": self.page, "postcard_act": self.act}

    def _standby(self):
        """standby 開著：手帳先收起來；開著的這段時間只記一次。"""
        on = self.live.app.standby_now()
        if on and not self.covered:
            guard_events.note("app_standby", "postcards", "block", "app.postcards")
        self.covered = on
        return on

    async def page(self, want):
        if self._standby():
            return {"items": [], "next": "", "more": False, "unread": 0}
        before = int(want["before"]) if want["before"].isdecimal() and len(want["before"]) < 19 else 2 ** 63 - 1
        rows = self.db.execute(f"SELECT {COLS} FROM xl_postcards WHERE sent IS NOT NULL AND id<?{' AND kept=1' if want['kept'] else ''} "
                               "ORDER BY id DESC LIMIT ?", (before, want["limit"] + 1)).fetchall()
        cards = [dict(zip(COLS.split(", "), row)) for row in rows[:want["limit"]]]
        more = len(rows) > len(cards)
        return {"items": [{"id": str(card["id"]), "at": int(card["sent"]), "text": card["text"], "about": card["about"],
                           "image": _image(self.db, card), "kept": bool(card["kept"]), "read": bool(card["read"])} for card in cards],
                "next": str(cards[-1]["id"]) if more else "", "more": more,
                "unread": self.db.execute("SELECT count(*) FROM xl_postcards WHERE sent IS NOT NULL AND read=0").fetchone()[0]}

    async def act(self, want):
        import app_facts  # noqa: PLC0415
        import xl_app  # noqa: PLC0415
        if self._standby():
            return xl_app.fail("standby", "現在先不動這裡的事。")
        card = get(self.db, want["card"])
        if card is None or card["sent"] is None:
            return xl_app.fail("not_found")
        op = want["op"]
        with self.db:
            self.db.execute("UPDATE xl_postcards SET " + {"keep": "kept=1, read=1", "unkeep": "kept=0", "read": "read=1"}[op]
                            + " WHERE id=?", (card["id"],))
        if op in ("read", "keep") and not card["read"]:
            his_acts.note(self.db, "", f"看了{his_acts.ME}寄的明信片「{his_acts.clip(card['text'], 30)}」", time.time(), tell=op == "read")
        if op != "read" and (op == "keep") != bool(card["kept"]):   # 真的有變才讓她知道
            app_facts.card(self.db, card["id"], card["text"], op == "keep", time.time())
        return {"say": {"keep": "收進手帳了。", "unkeep": "從收藏拿掉了。"}.get(op, "")}

    def file(self, ident):
        """編號 → (路徑, 大小, sha256)；不是明信片的圖回 None。"""
        number, _, digest = ident[3:].partition("_") if isinstance(ident, str) and ident.startswith("f_c") else ("", "", "")
        card = get(self.db, number) if number.isdecimal() and digest else None
        path = card and card["sent"] is not None and card["sha256"] and card["sha256"][:16] == digest and _path(self.db, card)
        return (path, card["size"], card["sha256"]) if path else None
