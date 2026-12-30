"""她在 IG／脆上自己的事：看他的限動和貼文、發限動和貼文、改自介和大頭貼。

- 要不要看、發什麼、改成什麼都是她那一輪叫工具 my_account 決定的；這裡不排時間、不催。
- 看他的：先用固定編號確認那一頁是他的才打開。看限動他會知道，看貼文不會；看到的寫成事實記進她現有的那份記憶（her_log）。
圖只收她工作資料夾裡的檔。
- 自介、大頭貼：改之前先把舊的存起來，存不起來就不改；改了留一列 social_mine、在 Discord 告訴他一聲，設定頁可以改回舊的。
- 做到一半程式停了的，下次起來照實說不確定有沒有成功，不再做一次。

抄誰：信箱和等結果是 social_scroll.ask；按按鈕是 social_hand.Phone。

對過真的頁面：發文入口、放圖的格子、粉絲名單、自介、換大頭貼、限動頁、脆的寫字格和發佈鈕都找得到。
IG 的電腦網頁沒有發限動的地方（「貼文」直接開「建立新貼文」，/create/story/ 會被轉回首頁）：每次照樣找，找不到就說沒有。
放圖之後的裁切、說明文字、分享那幾頁沒有看過（看就要放圖）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path

import social_cli
import social_dm
import social_feed
import social_pass

LOG = logging.getLogger("line.social_self")
WRITES = ("story", "post_own", "bio", "avatar")
MINE = ("his_story", "his_posts", *WRITES)              # 她的工具叫得到的
OPS = ("owner", "followers", "see_story", *WRITES)      # Backend 要的
SWITCH = {"messages": "ig_dm", "message": "ig_dm", "his_story": "ig_his", "his_posts": "ig_his", "see_story": "ig_his",
          "story": "ig_post", "post_own": "ig_post", "bio": "ig_profile", "avatar": "ig_profile"}
SWITCHES = ("ig_dm", "ig_his", "ig_post", "ig_profile")
IMAGE_MAX = 8 * 1024 * 1024
HEADS = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}
CAPTION_MAX = {"ig": 2200, "threads": 500}
BIO_MAX = 150
ASK_AGAIN_S = 6 * 3600                                  # 查不到他填的帳號，多久後再查一次

CREATE = ("新貼文", "建立", "貼文", "New post", "Create", "Post")   # 左邊選單；按了直接開「建立新貼文」對話框
STORY = ("限時動態", "限動", "Story")
NEXT = ("下一步", "Next")
CAPTION = ("撰寫說明文字", "Write a caption")
SHARE = {"post_own": ("分享", "Share"), "story": ("分享到限時動態", "新增到限時動態", "Add to your story", "Share to story", "分享", "Share")}
THREAD_NEW = ("新串文", "建立", "New thread", "Create")
THREAD_BOX = ("文字欄位空白", "Empty text field", "有什麼新鮮事", "What's new")
THREAD_POST = ("發佈", "Post")
BIO = ("個人簡介", "自我介紹", "Bio")
FANS = r"^\s*([\d,.]+\s*(?:萬|K|M)?)\s*(?:位)?\s*(?:粉絲|追蹤者|followers?)\s*$"   # 「2位粉絲」；連結是 #，只能照字認
SAVE = ("提交", "送出", "Submit")
PHOTO = ("變更相片", "更換相片", "變更大頭貼照", "Change photo", "Change profile photo")
VIEW = ("查看限時動態", "查看限動", "View story", "View Story")

TOOL = {
    "name": "my_account",
    "description": (
        "我自己的 IG 和脆帳號。his_story 看他的 IG 限動（他會知道我看過）、his_posts 看他的貼文（他不會知道）、post 發貼文、"
        "story 發限動（IG 的電腦網頁現在沒有這個入口，找不到會說）、"
        "bio 改自介、avatar 換大頭貼。要不要看、發什麼、改成什麼都隨我；看得到我貼文的只有他。按讚、收藏、滑動態用 scroll。"),
    "input_schema": {"type": "object", "required": ["do"], "additionalProperties": False, "properties": {
        "do": {"type": "string", "enum": ["his_story", "his_posts", "story", "post", "bio", "avatar"]},
        "on": {"type": "string", "enum": list(social_cli.NAMES), "description": "ig（沒寫就是它）或 threads；限動、自介、大頭貼只有 ig"},
        "text": {"type": "string", "description": "post 要寫的字、bio 的新自介"},
        "image": {"type": "string", "description": "我工作資料夾裡的圖檔（story、avatar 和 IG 的 post 一定要有；限動的字先寫在圖上）"},
        "account": {"type": "string", "description": "他不只一個帳號時，his_story、his_posts 想只看哪一個；沒寫就都看"},
        "why": {"type": "string", "description": "這時候心裡想的，想到才寫；會一起記在我的記憶裡"}}}}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS social_mine (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, platform TEXT NOT NULL, "
               "what TEXT NOT NULL, old TEXT NOT NULL DEFAULT '', new TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, why TEXT NOT NULL DEFAULT '', "
               "url TEXT NOT NULL DEFAULT '', who TEXT NOT NULL DEFAULT 'her')")


def switched_off(db, owner, what):
    """設定頁把這件事關著：一句話；開著或跟這幾個開關無關就空字串。"""
    import line_ownlife  # noqa: PLC0415
    key = SWITCH.get(what)
    if key is None or line_ownlife.is_on(db, owner, key):
        return ""
    label = next(title for name, title, _hint in line_ownlife.SWITCHES if name == key)
    return f"設定頁的「{label}」關著，所以沒有做"


def folder(name):
    return social_feed.base_dir() / name


# ---------- 在頁面上做（social_hand 叫的） ----------
async def do(backend, op, args):
    phone, platform = backend.phone, backend.platform
    if op == "owner":
        return await _owner(phone, platform, args["url"])
    if op == "followers":
        got = backend.fans = await _followers(phone, platform)
        return got
    if op == "see_story":
        backend.found = {"items": await _see_story(phone, platform, args["url"], args["user_id"])}
        return ""
    if op == "bio":
        return await _bio(phone, platform, args.get("text", ""), args["keep"])
    if op == "avatar":
        return await _avatar(phone, platform, args["image"], args["keep"])
    backend.found = {"url": await _publish(phone, platform, op, args.get("text", ""), args.get("image", ""))}
    return ""


async def _owner(phone, platform, url):
    """這個限動網址是誰的：去那個帳號的頁面讀編號（只看頁面，還沒打開限動）。"""
    name = str(url).split("/stories/", 1)[-1].strip("/").split("/")[0]
    await phone.leave()
    return await phone.user(platform, name) if name else ""


def story_items(blobs, number):
    """頁面上他的限動：[{"id", "at", "text", "images", "video"}]，舊的在前。"""
    out = {}
    for node in social_dm._nodes(blobs):  # noqa: SLF001
        items = social_dm._rows(node.get("items"))  # noqa: SLF001
        user = node.get("user") or node.get("owner")
        if not items or not isinstance(user, dict) or social_dm._number(user, "pk", "id") != number:  # noqa: SLF001
            continue
        for item in items:
            key = social_dm._number({"pk": str(item.get("pk") or item.get("id") or "").split("_")[0]}, "pk")  # noqa: SLF001
            if key and item.get("taken_at"):
                words = item.get("caption")
                words = str((words or {}).get("text") or "") if isinstance(words, dict) else str(words or "")
                out[key] = {"id": key, "at": float(item["taken_at"]), "text": words or str(item.get("accessibility_caption") or ""),
                            "images": social_dm._pictures(item), "video": bool(item.get("video_versions") or item.get("media_type") == 2)}  # noqa: SLF001
    return sorted(out.values(), key=lambda i: i["at"])


async def _see_story(phone, platform, url, number):
    if platform != "ig":
        raise social_cli.Sorry("脆沒有限動")
    name = str(url).split("/stories/", 1)[-1].strip("/").split("/")[0]
    await phone.enter(social_pass.Pass(platform, "story", (number,), name))
    _html, blobs = await phone.goto(platform, url)
    if "/stories/" not in await phone.browser.where():
        return []  # 沒有限動時網頁會自己回到他的頁面
    found = story_items(blobs, number)
    spot = await phone.browser.button(VIEW)
    if spot:  # 網頁先問「要查看嗎」：按了才算看過，他那邊才會顯示
        phone.browser.permit = social_pass.Look()
        try:
            await phone.tap(spot)
        except social_cli.Sorry:
            pass  # 被蓋住按不到：內容已經在頁面上，照樣給她
        finally:
            phone.browser.permit = None
        await asyncio.sleep(1)
        _html, blobs = await phone.here()
        found = story_items(blobs, number) or found
    if not found:
        raise social_cli.Sorry("他的限動打開了，但我讀不到裡面是什麼")
    return found


def fans_of(blobs, name):
    """追蹤她的人：{"people"（編號: 帳號名）, "count", "more"}。"""
    people, count, more = {}, None, False
    for node in social_dm._nodes(blobs):  # noqa: SLF001
        if str(node.get("username") or "").lower() == name.lower():
            edge = node.get("edge_followed_by")
            got = node.get("follower_count") if isinstance(node.get("follower_count"), int) else edge.get("count") if isinstance(edge, dict) else None
            count = got if isinstance(got, int) else count
        rows = social_dm._rows(node.get("users"))  # noqa: SLF001
        if rows and not {"thread_id", "thread_key"} & node.keys() and all("username" in r for r in rows):
            people |= {social_dm._number(r, "pk", "id"): str(r["username"]) for r in rows}  # noqa: SLF001
            more = more or bool(node.get("next_max_id") or node.get("has_more"))
    return {"people": people, "count": count, "more": more}


async def _followers(phone, platform):
    """追蹤她的人：{"ids", "people"（編號: 帳號名）, "complete"}。名單上的人數和她頁面寫的一樣多，才算看清楚。"""
    import social_hand  # noqa: PLC0415
    await phone.leave()
    html, blobs = await phone.goto(platform, social_feed.HOMES[platform])
    name = social_hand.who_am_i(platform, html, blobs)["name"]
    if not name:
        return {"ids": [], "people": {}, "complete": False}
    phone.stale()
    _html, blobs = await phone.goto(platform, social_hand.person_url(platform, name))
    spot = await phone.wait_for(lambda: phone.browser.button((), like=FANS, links=True), 6)
    said = re.match(FANS, spot["said"], re.I) if spot else None
    counts = {c for c in (fans_of(blobs, name)["count"], _whole(said.group(1)) if said else None) if c is not None}
    count = counts.pop() if len(counts) == 1 else None  # 資料和畫面說的不一樣多：不算看清楚
    if count == 0:
        return {"ids": [], "people": {}, "complete": True}
    seen = {"people": {}, "more": False}
    if spot:
        await phone.enter(social_pass.Pass(platform, "fans", name=name))
        phone.browser.permit = social_pass.Look()
        phone.last = []  # 只看點開之後才收到的：她頁面上本來就有「推薦給你」的名單
        try:
            await phone.tap(spot)

            async def listed():
                await phone.look()
                seen.update(fans_of(phone.last, name))
                return len(seen["people"]) >= (count or 1)
            await phone.wait_for(listed, 8)
        finally:
            phone.browser.permit = None
        await phone.leave()
    return {"ids": sorted(seen["people"]), "people": seen["people"], "complete": count is not None and len(seen["people"]) == count and not seen["more"]}


def _whole(said):
    """「1,234」→ 1234；「1.2萬」這種約略的回 None。"""
    text = str(said).replace(",", "").strip()
    return int(text) if text.isdigit() else None


async def _step(phone, words, seconds=6, *, links=False):
    spot = await phone.wait_for(lambda: phone.browser.button(words, links=links), seconds)
    if spot is None:
        raise social_cli.Sorry(f"網頁上找不到「{words[0]}」，沒有做成")
    await phone.tap(spot)


async def _write(phone, words, text):
    """在那一格打字，再讀回來對一次。"""
    box = await phone.wait_for(lambda: phone.browser.field(words), 6)
    if box is None:
        raise social_cli.Sorry("網頁上找不到寫字的地方，沒有做成")
    await phone.tap(box)
    await phone.browser.type(text, replace=bool(box["text"].strip()))
    now = await phone.browser.field(words) or await phone.browser.field()
    if now is None or social_pass.flat(now["text"]) != social_pass.flat(text):
        raise social_cli.Sorry("打進去的字和我寫的不一樣，沒有送")


async def _put(phone, image, *, dialog=False):
    if not await phone.wait_for(lambda: phone.browser.attach(image, dialog=dialog), 6):
        raise social_cli.Sorry("網頁上找不到放圖的地方，沒有做成")


async def _sent(phone, send):
    """按了最後那一下：等網站說收下。"""
    await phone.answered(send, 30)
    if not send.used:
        raise social_cli.Sorry("按了，但網頁沒有送出去（或送的和我寫的對不上，被擋下），所以沒有成功")
    if send.status is None:
        raise social_cli.Lost()
    if send.status >= 400 or phone.refused(send.body):
        raise social_cli.Sorry("網站沒有接受，沒有成功")


async def _publish(phone, platform, what, text, image):
    """發貼文、限動，回那一則的網址（網站沒說就空的）。"""
    await phone.leave()
    phone.stale()
    await phone.goto(platform, social_feed.HOMES[platform])
    send = phone.browser.permit = social_pass.Send(platform, what, text=text)
    try:
        if platform == "threads":
            if await phone.browser.field(THREAD_BOX) is None:
                await _step(phone, THREAD_NEW)
            await _write(phone, THREAD_BOX, text)
            if image:
                await _put(phone, image, dialog=True)
            await _step(phone, THREAD_POST, 15)
        else:
            await _step(phone, CREATE, links=True)
            if what == "story":
                spot = await phone.wait_for(lambda: phone.browser.button(STORY, menu=True), 3)
                if spot is None:
                    raise social_cli.Sorry("IG 的電腦網頁上找不到發限動的地方（按「貼文」只有「建立新貼文」），沒有做成；想給他看可以發成貼文")
                await phone.tap(spot)
            await _put(phone, image, dialog=True)
            if what == "post_own":
                for _ in range(3):  # 裁切、濾鏡兩頁，之後才是寫字的那頁
                    if await phone.browser.field(CAPTION) is not None:
                        break
                    await _step(phone, NEXT, 15)
                    await asyncio.sleep(0.3)
                if text:
                    await _write(phone, CAPTION, text)
            await _step(phone, SHARE[what], 15)
        await _sent(phone, send)
    finally:
        phone.browser.permit = None
        phone.stale()
    code = next((str(n["code"]) for n in social_dm._nodes(social_feed.json_blobs(send.body)) if n.get("code") and (n.get("pk") or n.get("id"))), "")  # noqa: SLF001
    return f"{social_feed.HOMES[platform]}{'p' if platform == 'ig' else 't'}/{code}/" if code and what == "post_own" else ""


async def _edit_page(phone, platform):
    if platform != "ig":
        raise social_cli.Sorry("脆的自介和大頭貼跟著 IG，在 IG 改")
    phone.stale()
    await phone.enter(social_pass.Pass(platform, "edit"))
    return await phone.goto(platform, "https://www.instagram.com/accounts/edit/")


async def _bio(phone, platform, text, keep):
    await _edit_page(phone, platform)
    box = await phone.wait_for(lambda: phone.browser.field(BIO), 6)
    if box is None:
        raise social_cli.Sorry("設定頁上找不到自介那一格，沒有改")
    if social_pass.flat(box["text"]) == social_pass.flat(text):
        raise social_cli.Sorry("自介本來就是這樣，不用改")
    keep(box["text"])  # 先存舊的；存不起來就丟例外、不改
    send = phone.browser.permit = social_pass.Send(platform, "bio", text=text)
    try:
        await _write(phone, BIO, text)
        await _step(phone, SAVE)
        await _sent(phone, send)
    finally:
        phone.browser.permit = None
        phone.stale()
    return ""


def picture_of(blobs, name):
    """她現在大頭貼的網址（挑最大的那個）。"""
    for node in social_dm._nodes(blobs):  # noqa: SLF001
        if str(node.get("username") or "").lower() == name.lower():
            big = node.get("hd_profile_pic_url_info")
            url = (big.get("url") if isinstance(big, dict) else "") or node.get("profile_pic_url_hd") or node.get("profile_pic_url")
            if isinstance(url, str) and url.startswith("https://"):
                return url
    return ""


async def _avatar(phone, platform, image, keep):
    import social_hand  # noqa: PLC0415
    import social_look  # noqa: PLC0415
    html, blobs = await _edit_page(phone, platform)
    name = social_hand.who_am_i(platform, html, blobs)["name"]
    url = picture_of(blobs, name) if name else ""
    if name and not url:
        _html, blobs = await phone.goto(platform, social_hand.person_url(platform, name))
        url = picture_of(blobs, name)
        phone.stale()
        await phone.goto(platform, "https://www.instagram.com/accounts/edit/")
    got = await asyncio.to_thread(social_look._fetch_all, [(0, url)]) if url else []  # noqa: SLF001
    if not got or not got[0]:
        raise social_cli.Sorry("現在的大頭貼存不下來，所以先不換（換了就改不回去）")
    keep(str(_store(got[0][1], "avatars")))
    send = phone.browser.permit = social_pass.Send(platform, "avatar")
    try:
        spot = await phone.wait_for(lambda: phone.browser.button(PHOTO), 6)
        if spot is not None:
            await phone.tap(spot)
        await _put(phone, image)
        await _sent(phone, send)
    finally:
        phone.browser.permit = None
        phone.stale()
    return ""


# ---------- 圖 ----------
def _suffix(data):
    return next((end for head, end in HEADS.items() if data.startswith(head)), "")


def _store(data, name):
    """照內容取名：同一張圖同一個檔。"""
    end = _suffix(data)
    if not end or len(data) > IMAGE_MAX:
        raise ValueError("not a picture")
    path = folder(name) / f"{hashlib.sha256(data).hexdigest()[:24]}{end}"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(data)
    return path


def take_picture(image, workspace):
    """她給的圖 → 複製到 bridge 讀得到的地方。只收她工作資料夾裡、真的是圖的檔。回 (路徑, 為什麼不行)。"""
    if not workspace:
        return "", "我的工作資料夾沒有設定，先放不了圖"
    root, path = Path(workspace).resolve(), Path(str(image))
    try:
        path = (path if path.is_absolute() else root / path).resolve(strict=True)
        path.relative_to(root)
    except (OSError, ValueError):
        return "", "圖要放在我自己的工作資料夾裡，這個路徑找不到"
    try:
        return str(_store(path.read_bytes(), "outgoing")), ""
    except (OSError, ValueError):
        return "", "這個檔不是 PNG、JPG、WebP，或超過 8 MB"


def _ours(image):
    """bridge 這邊再看一次：只送 outgoing、avatars 裡的檔。"""
    path = Path(str(image)).resolve()
    return path.is_file() and path.parent in (folder("outgoing").resolve(), folder("avatars").resolve())


# ---------- bridge：她叫的一步 ----------
async def serve(db, owner, phone, platform, what, args):
    """看他的、發自己的、改個人檔案。做了什麼在這裡就記下來，她那邊等不到結果也不會不見。"""
    import social_hand  # noqa: PLC0415
    init(db)
    args = {k: str(args.get(k) or "") for k in ("text", "image", "why", "back", "who", "side", "account")}
    if what in ("his_story", "his_posts"):
        return await _look_at_him(db, owner, phone, platform, what, args["account"].lstrip("@").lower())
    if args["image"] and not _ours(args["image"]):
        return social_cli.Shell._no("failed", "找不到那張圖")  # noqa: SLF001
    who = "him" if args["who"] == "him" else "her"
    with db:
        row = db.execute("INSERT INTO social_mine (at, platform, what, new, state, who) VALUES (?, ?, ?, ?, 'doing', ?)",
                         (time.time(), platform, what, args["image"] if what == "avatar" else args["text"], who)).lastrowid

    def keep(old):
        with db:
            db.execute("UPDATE social_mine SET old=? WHERE id=?", (old, row))
    more = {k: args[k] for k in ("text", "why") if args[k]} | ({"image": args["image"]} if args["image"] else {}) | (
        {"keep": keep} if what in social_cli.PROFILE else {})
    got = await social_hand.do(db, owner, phone, platform, what, more)
    state = "done" if got["ok"] else "unsure" if got["state"] == "unsure" else "failed"
    with db:
        db.execute("UPDATE social_mine SET state=?, why=?, url=? WHERE id=?", (state, got["why"], got.get("url") or "", row))
        if state == "done" and args["back"].isdigit():
            db.execute("UPDATE social_mine SET state='undone' WHERE id=?", (int(args["back"]),))
    if state != "failed":
        await _note(db, owner, row, platform, what, got, args, who, sure=got["ok"])
    return got


async def _look_at_him(db, owner, phone, platform, what, account=""):
    """他的限動或貼文；他有幾個帳號就都看（account 有寫就只看那個）。一個看不成，另一個照樣給她。"""
    import social_hand  # noqa: PLC0415
    names = list(social_dm.his(db, platform).values())
    if not names:
        return social_cli.Shell._no("failed", "還不知道他是哪個帳號：要他在設定頁填一次")  # noqa: SLF001
    names = [n for n in names if not account or n.lower() == account]
    if not names:
        return social_cli.Shell._no("failed", f"@{account} 不是他的帳號")  # noqa: SLF001
    kind, rows, missed, got = "items" if what == "his_story" else "posts", [], [], None
    for name in names:
        ask = ("see_story", {"url": f"https://www.instagram.com/stories/{name}/"}) if what == "his_story" else ("user_posts", {"name": name, "size": 6})
        one = await social_hand.do(db, owner, phone, platform, *ask)
        if one["ok"]:
            got = one
            rows += [{**r, "author": name} for r in one[kind]]
        elif one["state"] == "stopped":  # 網站要驗證：另一個也不去了
            return one
        else:
            missed.append(f"@{name}：{one['why']}")
            got = got or one
    return {**got, kind: rows, "missed": "；".join(missed)} if got["ok"] else {**got, "why": "；".join(missed)}


async def _note(db, owner, row, platform, what, got, args, who, *, sure):
    import her_log  # noqa: PLC0415
    shell = social_cli.Shell(platform, None)
    line = got.get("did") or shell.line(what, text=args["text"], why=args["why"])
    line += "" if sure else "（沒等到回應，不確定有沒有成功）"
    if who == "him":
        line = f"他在設定頁把我的 {social_cli.NAMES[platform]} {'自介' if what == 'bio' else '大頭貼'}改回舊的" + (f"：「{args['text']}」" if args["text"] else "")
    her_log.write(db, owner, "did", line, side=args["side"] or "wake", actor="him" if who == "him" else "her", at=time.time(), src_table="social",
                  src_id=f"mine:{row}", evidence=[("url", got["url"])] if got.get("url") else ())
    tell = social_dm.HOOKS.get("tell")
    if what in social_cli.PROFILE and who == "her" and tell:
        old = db.execute("SELECT old FROM social_mine WHERE id=?", (row,)).fetchone()[0]
        said = (f"我把 IG 的自介改成：「{args['text']}」（原本是：「{old}」）" if what == "bio" else "我換了 IG 的大頭貼")
        try:
            await tell(said + ("" if sure else "，但網站沒回應，不確定有沒有成功") + "。想改回舊的，設定頁「她自己的生活」按一下就好。")
        except Exception as exc:  # noqa: BLE001 - 通知沒送到不影響已經改好的
            LOG.warning("profile change not announced (%s)", type(exc).__name__)


async def meet(db, owner, phone):
    """他剛填了自己的帳號名：去那個人的頁面查一次固定編號，之後只比編號。做了回 True。"""
    import line_ownlife  # noqa: PLC0415
    import social_hand  # noqa: PLC0415
    social_dm.init(db)
    if not any(line_ownlife.is_on(db, owner, key) for key in SWITCHES):
        return False
    with db:
        db.execute("DELETE FROM social_his WHERE id='' AND at<?", (time.time() - ASK_AGAIN_S,))
    social_dm.adopt(db, owner)
    for platform in social_cli.NAMES:
        name = social_dm.unknown(db, owner, platform)
        if not name or social_hand.closed_because(db, owner, platform):
            continue
        was_open = phone.browser is not None
        await phone.leave()
        number = await phone.user(platform, name)
        with db:
            db.execute("INSERT OR REPLACE INTO social_his VALUES (?, ?, ?, ?, ?)", (platform, name, number, name, time.time()))
        if not was_open:
            await phone.close()
        return True
    return await _who_follows(db, owner, phone)


async def _who_follows(db, owner, phone):
    """他一個帳號都還沒填：看一次追蹤她的人有誰，設定頁列給他按「這是我」。做了回 True。"""
    import social_hand  # noqa: PLC0415
    last = db.execute("SELECT at FROM social_fans_at WHERE platform='ig'").fetchone()
    if social_dm.his_names(db, owner, "ig") or last and time.time() - last[0] < ASK_AGAIN_S or social_hand.closed_because(db, owner, "ig"):
        return False
    with db:
        db.execute("INSERT OR REPLACE INTO social_fans_at VALUES ('ig', ?)", (time.time(),))
    was_open = phone.browser is not None
    social_dm.met_fans(db, "ig", (await _followers(phone, "ig"))["people"])
    if not was_open:
        await phone.close()
    return True


# ---------- 她的工具 ----------
def use(db, owner, args, *, side, workspace="", sees=True, hurry=lambda: False, wait=None):
    """工具 my_account 的一步 → (文字, 圖, 有沒有做成)。"""
    import social_look  # noqa: PLC0415
    import social_scroll  # noqa: PLC0415
    step, on = str(args.get("do") or ""), args.get("on") if args.get("on") in social_cli.NAMES else "ig"
    what = "post_own" if step == "post" else step
    if what not in MINE:
        return "沒有這個動作：" + "、".join(TOOL["input_schema"]["properties"]["do"]["enum"]), [], False
    off = switched_off(db, owner, what)
    if off:
        return off, [], False
    text, why = str(args.get("text") or "").strip(), " ".join(str(args.get("why") or "").split())
    ask = {"account": str(args["account"])} if args.get("account") and what not in WRITES else {}
    if what in WRITES:
        problem, image = _check(what, on, text, args.get("image"), workspace)
        if problem:
            return problem, [], False
        ask = {k: v for k, v in (("text", text), ("image", image), ("why", why), ("side", side)) if v}
        ask = _waiting(db, on, what, ask)
    until = time.monotonic() + (social_scroll.WAIT_S[side] if wait is None else wait)
    got = social_scroll.ask(db, on, what, ask, until, hurry)
    if not got["ok"]:
        return got["why"], [], False
    if what in WRITES:
        return got["did"], [], True
    rows = got["items"] if what == "his_story" else got["posts"]
    said, images, ok = _his(db, owner, side, what, on, rows, why, sees, social_look)
    return said + (f"\n（沒看成的：{got['missed']}）" if got.get("missed") else ""), images, ok


def _waiting(db, on, what, ask):
    """同一個東西（字和圖一樣）已經排著或正在送：接著等那一次。why 寫得不一樣，不會變成發兩次。"""
    import social_scroll  # noqa: PLC0415
    social_scroll.init(db)
    for (want,) in db.execute("SELECT ask FROM social_steps WHERE at>?", (time.time() - social_scroll.GONE_S,)):
        one = json.loads(want)
        if (one["on"], one["do"]) == (on, what) and all((one["args"].get(k) or "") == ask.get(k, "") for k in ("text", "image")) and not one["args"].get("back"):
            return one["args"]
    return ask


def _check(what, on, text, image, workspace):
    """送之前先看她給的夠不夠：(哪裡不對, 圖的路徑)。"""
    if on == "threads" and what != "post_own":
        return "這個只有 IG 有", ""
    if what in ("story", "avatar") and not image:
        return "要給一張圖（image：我工作資料夾裡的檔）", ""
    if what == "post_own" and on == "ig" and not image:
        return "IG 的貼文一定要有圖；只想寫字可以發在脆", ""
    if what == "story" and text:
        return "限動網頁上加不了字：把字寫在圖上，text 留空", ""
    if what == "post_own" and on == "threads" and not text:
        return "要寫什麼？把字放在 text", ""
    most = BIO_MAX if what == "bio" else CAPTION_MAX[on]
    if len(text) > most:
        return f"太長了：{len(text)} 字，最多 {most} 字", ""
    if not image or what == "bio":
        return "", ""
    path, problem = take_picture(image, workspace)
    return problem, path


def _his(db, owner, side, what, on, rows, why, sees, look):
    """他的限動或貼文：看到的寫給她，也記進她的記憶。"""
    import her_log  # noqa: PLC0415
    where = f"{social_cli.NAMES[on]}{'限動' if what == 'his_story' else '貼文'}"
    known = "看限動他會知道" if what == "his_story" else "看貼文他不會知道"
    if not rows:
        return f"他現在沒有{where}", [], True
    jobs = [(i, r["images"][0]) for i, r in enumerate(rows) if r.get("images")][:look.IMAGES_ONCE] if sees else []
    found = {i: got for (i, _u), got in zip(jobs, look._fetch_all(jobs), strict=True) if got}  # noqa: SLF001
    lines, several = [], len({r.get("author") for r in rows}) > 1
    for i, r in enumerate(rows):
        when = time.strftime("%m/%d %H:%M", time.localtime(r["at"])) if r.get("at") else r.get("time") or ""
        kind = "影片" if r.get("video") or r.get("has_video") else "圖" if r.get("images") else ""
        mark = f"　[{kind}{'附在後面' if i in found else '，這裡沒帶出來'}]" if kind else ""
        lines.append(f"{i + 1}. {'@' + r['author'] + '　' if several else ''}{when}　{r.get('text') or '（沒有文字）'}{mark}" + (f"　{r['url']}" if r.get("url") else ""))
    short = "；".join(social_cli._short(r.get("text"), 40) for r in rows[:3])  # noqa: SLF001
    key = hashlib.sha256("|".join(str(r.get("id") or r.get("url")) for r in rows).encode()).hexdigest()[:16]
    her_log.write(db, owner, "saw", f"我看了他的{where} {len(rows)} 則：{short}" + ("（他會知道我看過）" if what == "his_story" else "")
                  + (f"。那時候想：{why}" if why else ""), side=side, actor="her", at=time.time(), src_table="social",
                  src_id=f"{what}:{key}", evidence=[("url", r["url"]) for r in rows[:1] if r.get("url")])
    return f"他的{where}（{known}）：\n" + "\n".join(lines), [found[i] for i in sorted(found)], True


# ---------- 事實、設定頁 ----------
def interrupted(db):
    """程式重開：做到一半的發文、改自介說不準有沒有成功。"""
    init(db)
    with db:
        return db.execute("UPDATE social_mine SET state='unsure', why='做到一半程式重開了' WHERE state='doing'").rowcount


def lines(db, owner, now):
    """醒來和聊天看得到的：她有哪些可以用、最近發了什麼。只有事實。"""
    import line_ownlife  # noqa: PLC0415
    init(db)
    can = [words for key, words in (("ig_his", "看他的限動、貼文"), ("ig_post", "發限動、貼文"), ("ig_profile", "改自介、大頭貼")) if line_ownlife.is_on(db, owner, key)]
    out = [f"我自己的 IG、脆帳號：{'；'.join(can)}（my_account，要不要用隨我）"] if can and social_dm.his(db, "ig") else []
    rows = db.execute("SELECT at, platform, what, new, state, why FROM social_mine WHERE at>? AND who='her' ORDER BY at DESC LIMIT 3", (now - 86400,)).fetchall()
    for at, on, what, new, state, why in reversed(rows):
        said = f"：「{social_cli._short(new, 40)}」" if new and what in ("post_own", "bio") else ""  # noqa: SLF001
        end = {"done": "", "undone": "（他後來改回舊的了）", "unsure": "（不確定有沒有成功）"}.get(state, f"（沒有成功：{why}）")
        out.append(f"{time.strftime('%m/%d %H:%M', time.localtime(at))} 我在{social_cli.NAMES[on]}{social_cli.DID[what]}{said}{end}")
    return out + (social_dm.facts(db, now) if line_ownlife.is_on(db, owner, "ig_dm") else [])


def panel(db, owner):
    """設定頁：認出他了沒、上次看私訊、改過的自介和大頭貼（可以改回去的有 back）。"""
    init(db)
    social_dm.init(db)
    social_dm.adopt(db, owner)
    who = []
    for on, name in social_cli.NAMES.items():
        met = {r[0]: (r[1], r[2]) for r in db.execute("SELECT asked, id, name FROM social_his WHERE platform=?", (on,))}
        want = social_dm.his_names(db, owner, on)
        yes, lost = [f"@{met[n][1]}" for n in want if met.get(n, ("",))[0]], [f"@{n}" for n in want if n in met and not met[n][0]]
        later = [f"@{n}" for n in want if n not in met]
        said = [*([f"認得你了（{'、'.join(yes)}）"] if yes else []), *([f"查不到 {'、'.join(lost)}，6 小時後再查一次"] if lost else []),
                *([f"{'、'.join(later)} 她下次打開瀏覽器時會去查"] if later else [])]
        if said:
            who.append(f"{name}：{'，'.join(said)}")
    known = social_dm.his(db, "ig")
    fans = [{"id": r[0], "name": r[1]} for r in db.execute("SELECT id, name FROM social_fans WHERE platform='ig' ORDER BY rowid") if r[0] not in known]
    look = db.execute("SELECT at, others, why FROM ig_dm_looks WHERE platform='ig'").fetchone()
    seen = f"上次看私訊 {time.strftime('%m-%d %H:%M', time.localtime(look[0]))}，別人的有 {look[1]} 串（沒有打開）" + (f"；{look[2]}" if look[2] else "") if look else ""
    rows = db.execute("SELECT id, at, what, old, new, state FROM social_mine WHERE what IN ('bio', 'avatar') AND who='her' AND state IN ('done', 'unsure', 'undone') "
                      "ORDER BY id DESC LIMIT 6").fetchall()
    changes = [{"id": r[0], "at": time.strftime("%m-%d %H:%M", time.localtime(r[1])),
                "text": f"自介：「{r[4]}」，原本是「{r[3]}」" if r[2] == "bio" else "換了大頭貼", "back": r[5] != "undone",
                "note": {"undone": "已經改回舊的", "unsure": "不確定有沒有成功"}.get(r[5], "")} for r in rows]
    return {"who": who, "mail": seen, "changes": changes, "fans": fans}


def put_back(db, number):
    """他在設定頁按「改回舊的」：排給 bridge 做。回一句話。"""
    import social_scroll  # noqa: PLC0415
    init(db)
    social_scroll.init(db)
    row = db.execute("SELECT platform, what, old FROM social_mine WHERE id=? AND what IN ('bio', 'avatar') AND state<>'undone'",
                     (int(number) if str(number).isdigit() else 0,)).fetchone()
    if row is None:
        return "這一筆已經改回去了，或找不到"
    on, what, old = row
    args = {"image" if what == "avatar" else "text": old, "back": str(number), "who": "him"}
    want = json.dumps({"on": on, "do": what, "args": args}, ensure_ascii=False, sort_keys=True)
    with db:
        if db.execute("SELECT 1 FROM social_steps WHERE ask=? AND state<>'done'", (want,)).fetchone() is None:
            db.execute("INSERT INTO social_steps (at, ask) VALUES (?, ?)", (time.time(), want))
    return "好，等她的瀏覽器有空就改回去（她會知道是你改的）"


def sweep(now=None):
    """發出去用過的圖放 7 天就刪；舊大頭貼一直留著。"""
    now, box = time.time() if now is None else now, folder("outgoing")
    for path in box.glob("*") if box.is_dir() else ():
        try:
            if now - path.stat().st_mtime > 7 * 86400:
                path.unlink()
        except OSError:
            pass
