"""第一次設定頁：名字、怎麼叫他、她是什麼樣的人、用哪一家的模型。連同電腦上的聊天頁一起掛上去。

放了個性範本（stack/personas/，xl_persona.PICKS）才開；沒有這個資料夾，路由、背景工作、讀人設的地方都和沒有這支一樣。

存在哪裡：全部在 runtime/，更新程式不會蓋掉。名字、稱呼、模型在 options.json（她的三個行程都讀得到），個性在 runtime/persona.md。
名字和人設在行程啟動時讀一次，所以最好在她啟動之前填（這支可以自己先開一個小伺服器）；她已經在跑就要重開。
沒有 Discord 也要有「主人」和鑰匙，由這支在本機建（prepare、link）；之後配對 Discord、App 都接到同一個主人。

給 Line.ps1 叫的：
  python first_setup.py first --keys anthropic,deepseek   打開設定頁。她沒在跑就由這支先頂著，存好才結束
  python first_setup.py talk                              打開聊天頁。她還沒開好就等
  python first_setup.py check                             填過了嗎（結束碼 0＝填過、1＝還沒）
--keys 只說「有哪幾家的金鑰」，不傳金鑰。結束碼：0 好了、2 這一份沒有這個功能、3 沒存就關了、4 等不到她、5 開不起來。
"""
import argparse
import asyncio
import hashlib
import json
import logging
import os
import re
import socket
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser

from starlette.applications import Starlette
from starlette.requests import ClientDisconnect
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

import guard_events
import her_name
from her_word import say
import ob_brain
import ob_options
import pause_notes
import schedule_host
import web_pages
import xl_persona

LOG = logging.getLogger("first_setup")
ON = xl_persona.PICKS.is_dir()
SECTION = "你的個性"
TEXT_MAX = 1500                 # 和她自己改一節的上限一樣（persona_section_max 的預設）
BODY_MAX = 200_000
PORT = 15960                    # 她還沒啟動時，設定頁先開在這裡
IDLE = 300                      # 頁面關掉多久算不填了（開著的時候每 30 秒報一次）
LOCAL = ("127.0.0.1", "localhost", "testserver")   # testserver：程式內測試用的名字，瀏覽器不會送
STATE = {"keys": None, "running": False, "began": None, "saved": False, "seen": 0.0}
FIRST_PAGE = TALK_PAGE = None


# ---------- 主人、大腦 ----------
def prepare(db, keys):
    """她啟動時叫一次：沒有主人就在本機建一個；只有一家的金鑰就用那一家。keys：{"anthropic": bool, "deepseek": bool}。"""
    if not ON:
        return
    owner_of(db)
    STATE.update(keys=keys, running=True, began=_filled(db))
    match_brain(keys)


def owner_of(db):
    found = schedule_host.owner(db)
    if found:
        return found
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS owners (channel TEXT PRIMARY KEY, sender TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO owners VALUES ('line', ?)", (f"U{uuid.uuid4().hex}",))
    return schedule_host.owner(db)


def match_brain(keys):
    """只有一家有金鑰、而現在選的是另一家：換成有金鑰的那一家。兩家都有、都沒有、不知道就不動。"""
    have = [name for name, there in (keys or {}).items() if there]
    if len(have) == 1 and ob_brain.MODELS[ob_brain.effective()[0]]["key"] != have[0]:
        LOG.info("brain: %s", ob_brain.choose(next(name for name, row in ob_brain.MODELS.items() if row["key"] == have[0]), keys=keys))


# ---------- 讀 ----------
def picks():
    """個性範本：檔案第一行是標題，其餘是內容。"""
    out = []
    for path in sorted(xl_persona.PICKS.glob("*.md")):
        title, _, text = path.read_text(encoding="utf-8").replace("\r\n", "\n").partition("\n")
        out.append({"id": path.stem, "title": title.lstrip("# ").strip(), "text": text.strip()})
    return out


def _inside(body):
    """一節裡面標題以外的字，沒填的格子不算。"""
    return "\n".join(line for line in body.replace("\r\n", "\n").split("\n")[1:] if her_name.BLANK not in line).strip()


def _hers(db):
    return _inside(xl_persona.hers(db, SECTION))


def personality(db):
    """她現在的個性那一段：她自己改過就是她寫的，沒有就是這一頁存的。"""
    rows = xl_persona.split_sections(xl_persona._read(xl_persona.persona_file()))  # noqa: SLF001
    return _hers(db) or next((_inside(body) for _key, title, body in rows if title == SECTION), "")


def _filled(db):
    return her_name.load()[0], her_name.call(), personality(db), her_name.word(), her_name.about()


def state(db):
    saved, keys = ob_options._read(), STATE["keys"]  # noqa: SLF001
    brain = ob_brain.panel_state(keys)
    name = saved.get("her_name")
    return {"name": "" if her_name.problem(name) else name, "name_max": her_name.LONGEST, "name_range": her_name.RANGE,
            "word": her_name.word(), "words": list(her_name.WORDS), "about": her_name.about(), "about_max": her_name.ABOUT_MAX,
            "call": her_name.call(), "text": personality(db), "text_max": TEXT_MAX, "hers": bool(_hers(db)), "picks": picks(),
            "keys": keys, "model": brain["model"], "model_name": ob_brain.MODELS[brain["model"]]["name"],
            "models": [{"id": row["id"], "name": row["name"], "cost": row["cost"]} for row in brain["models"]],
            "done": bool(saved.get("first_setup")), "running": STATE["running"],
            "restart": STATE["running"] and STATE["began"] != _filled(db)}


# ---------- 存 ----------
def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _clean(text):
    """「#」開頭會變成另一節、「〔填：」會被當成沒填：拿掉這兩種記號，其他照他寫的。"""
    text = str(text or "").replace("\r\n", "\n").replace(her_name.BLANK, "〔")
    return re.sub(r"(?m)^#+[ \t]*", "", text).strip()


def _write_persona(text):
    """把個性那一節換成 text，其他節照原本的（以前存過的、或範本），寫進 runtime/persona.md。"""
    rows = xl_persona.split_sections(xl_persona._read(xl_persona.persona_file()).replace("\r\n", "\n"))  # noqa: SLF001
    new = f"## {SECTION}\n\n{text or '- ' + her_name.BLANK + '個性〕'}\n"
    if any(title == SECTION for _key, title, _body in rows):
        body = "\n\n".join((new if title == SECTION else body).strip() for _key, title, body in rows)
    else:
        body = "\n\n".join([*(body.strip() for _key, _title, body in rows), new.strip()])
    path = xl_persona.MINE
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(body + "\n", encoding="utf-8", newline="\n")
    os.replace(temp, path)


def save(db, body):
    """全部看過沒問題才開始寫。她自己改過的那一段不蓋：先回她寫了什麼，他說要換（replace＝那一段的指紋）才換。"""
    name, call, text = (str(body.get(key) or "") for key in ("name", "call", "text"))
    name, call, text, model = name.strip(), call.strip(), _clean(text), str(body.get("model") or "")
    word, about = str(body.get("word") or her_name.word()), " ".join(str(body.get("about", her_name.about()) or "").split())
    before = state(db)
    why = (her_name.problem(name) if name or before["name"] else "") or (her_name.problem(call, "稱呼", 1) if call else "")
    if why:
        return {"say": why + "還沒有存。"}
    if len(text) > TEXT_MAX:
        return {"say": say(f"「她是什麼樣的人」太長了，最多 {TEXT_MAX} 個字。還沒有存。")}
    if len(about) > her_name.ABOUT_MAX:
        return {"say": f"「關於你」太長了，最多 {her_name.ABOUT_MAX} 個字。還沒有存。"}
    if word not in her_name.WORDS:
        return {"say": "沒有這個稱呼。還沒有存。"}
    if model and model not in ob_brain.MODELS:
        return {"say": "沒有這個模型。還沒有存。"}
    hers, change = _hers(db), text != before["text"]
    if change and hers and body.get("replace") != _sha(hers):
        return {"hers": hers, "sha": _sha(hers)}
    try:
        if change:
            _write_persona(text)
            if hers:
                xl_persona.let_go(db, SECTION)
            xl_persona.sync_file(db)
    except (OSError, sqlite3.Error) as exc:
        LOG.warning("persona not saved (%s)", type(exc).__name__)
        return {"say": "個性沒有存成功，其他的也還沒有存。再按一次。"}
    if name and name != before["name"]:
        her_name.set_name(name)
    if name:  # 剛好取成預設那個名字時，set_name 當成沒改、不會存
        ob_options._write("her_name", name)  # noqa: SLF001
    problem = ob_options._write("your_name", call) or ob_options._write("her_word", word) or ob_options._write("about_you", about) or ob_options._write("first_setup", round(time.time()))  # noqa: SLF001
    if model and model != before["model"]:
        ob_brain.choose(model, keys=STATE["keys"])
    now = state(db)
    if problem or now["name"] != name or now["call"] != call or (now["word"], now["about"]) != (word, about) or model and now["model"] != model:
        return {"say": "有一部分沒有存成功，再按一次。"}
    STATE["saved"] = True
    return {"saved": True, "state": now}


# ---------- 誰可以用 ----------
def outside(request):
    """不是從這台電腦的瀏覽器直接打開的（手機的臨時連線、別的網站把網域指過來）。"""
    host = (request.headers.get("host") or "").lower()
    return host.rsplit(":", 1)[0] not in LOCAL or any(name in request.headers for name in ("cf-ray", "cf-connecting-ip"))


def refused(request, db):
    """動作不能做的原因；可以就回空字串。每一種都留一筆紀錄。"""
    import line_web_panel  # noqa: PLC0415 - 只有真的有人來才載入
    why = ""
    if outside(request):
        why = "outside"
    elif request.headers.get("origin", "").lower() != "http://" + request.headers.get("host", "").lower():  # 別的網站的頁面
        why = "origin"
    elif not (sender := line_web_panel.sender_for(db, request.headers.get("x-panel-key"))) or sender != schedule_host.owner(db):
        why = "key"
    if why:
        guard_events.note("WEB_LOCAL", why, "block", "first_setup")
    return why


async def _raw(request, most):
    """送來的內容；超過 most 就不收，回 None。"""
    raw = bytearray()
    async for part in request.stream():
        raw += part
        if len(raw) > most:
            return None
    return bytes(raw)


async def _body(request):
    raw = await _raw(request, BODY_MAX)
    try:
        body = None if raw is None else json.loads(raw or b"{}")
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


def _answer(status, body):
    return JSONResponse(body, status, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


async def _api(request, run):
    db = request.app.state.db
    why = refused(request, db)
    if why:
        return _answer(404 if why == "outside" else 403, {})
    try:
        body = await _body(request)
    except ClientDisconnect:
        return Response(status_code=400)
    STATE["seen"] = time.monotonic()
    return _answer(400, {}) if body is None else _answer(*await run(db, request.path_params["name"], body))


async def first_api(request):
    async def run(db, name, body):
        if name == "save":
            return 200, save(db, body)
        return (200, state(db)) if name == "state" else (200, {}) if name == "ping" else (404, {})
    return await _api(request, run)


async def talk_api(request):
    import web_chat  # noqa: PLC0415

    async def run(_db, name, body):
        return await web_chat.act(name, body, request.is_disconnected) if name in ("open", "older", "new", "seen", "send", "tap", "menu", "react", "pause") else (404, {})
    return await _api(request, run)


async def talk_put(request):
    """他傳一個檔：內容就是整個檔，檔名和種類在標頭。"""
    import web_chat  # noqa: PLC0415
    why = refused(request, request.app.state.db)
    if why:
        return _answer(404 if why == "outside" else 403, {})
    try:
        data = await _raw(request, web_chat.FILE_MAX)
    except ClientDisconnect:
        return Response(status_code=400)
    head = request.headers
    return _answer(*await web_chat.put(head.get("x-id", ""), urllib.parse.unquote(head.get("x-name", "")[:4000]), head.get("x-type", ""), data))


async def talk_get(request):
    """一個檔的內容。一律叫瀏覽器存檔、不猜種類；頁面自己拿去顯示圖。"""
    import web_chat  # noqa: PLC0415
    why = refused(request, request.app.state.db)
    got = None if why else await web_chat.get(request.path_params["ident"])
    if got is None:
        return _answer(404 if why in ("", "outside") else 403, {})
    return Response(got[0], media_type=got[1], headers={"Content-Disposition": "attachment", "Cache-Control": "no-store",
                                                       "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"})


async def first_page(request):
    return _page(request, FIRST_PAGE)


async def talk_page(request):
    return _page(request, TALK_PAGE)


def _page(request, made):
    """只是殼，沒有鑰匙什麼都看不到。"""
    return Response(status_code=404) if outside(request) else HTMLResponse(made[0], headers=made[1])


def routes(talk=True):
    global FIRST_PAGE, TALK_PAGE
    FIRST_PAGE = FIRST_PAGE or web_pages.made(web_pages.FIRST)
    out = [Route("/first", first_page, methods=["GET"]), Route("/first/api/{name}", first_api, methods=["POST"])]
    if talk:
        import web_chat  # noqa: PLC0415
        TALK_PAGE = TALK_PAGE or web_pages.made(web_pages.TALK, web_pages.BLOBS, MAX=web_chat.TEXT_MAX, FILES=web_chat.FILES_MAX,
                                                BYTES=web_chat.FILE_MAX, PAUSE=pause_notes.LABEL, ABOUT=pause_notes.ABOUT)
        out += [Route("/talk", talk_page, methods=["GET"]), Route("/talk/api/{name}", talk_api, methods=["POST"]),
                Route("/talk/put", talk_put, methods=["POST"]), Route("/talk/file/{ident}", talk_get, methods=["POST"])]
    return out


# ---------- Line.ps1 叫的 ----------
def link(db, base, page):
    """帶鑰匙的網址。鑰匙和設定頁同一把，在本機建，不用先配對 Discord。"""
    import line_web_panel  # noqa: PLC0415
    line_web_panel.init(db)
    return f"{base}/{page}#k={line_web_panel.key_for(db, owner_of(db))}"


def up(base):
    """她在跑了嗎（回什麼狀態都算在跑，503 是還在忙）。"""
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"{base}/health", timeout=3) as answer:
            return json.loads(answer.read()).get("service") == "bridge"
    except urllib.error.HTTPError:
        return True
    except (OSError, ValueError):
        return False


def show(url, browser=True):
    if not (browser and webbrowser.open(url)):
        print("用瀏覽器打開這個網址（裡面有鑰匙，不要給別人）：\n" + url, flush=True)


async def _alone(db, port, browser):
    """她還沒啟動：先由這支把設定頁開起來，存好、或頁面關掉一陣子就結束。"""
    import uvicorn  # noqa: PLC0415
    app = Starlette(routes=routes(talk=False))
    app.state.db = db
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind(("127.0.0.1", port))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False, lifespan="off", server_header=False,
                                               timeout_graceful_shutdown=2))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        STATE["seen"] = time.monotonic()
        show(link(db, f"http://127.0.0.1:{port}", "first"), browser)
        while not STATE["saved"] and not task.done() and time.monotonic() - STATE["seen"] < IDLE:
            await asyncio.sleep(0.3)
        await asyncio.sleep(1)  # 讓「存好了」先送回頁面
        server.should_exit = True
        await task
    return 0 if STATE["saved"] else 3


def main(argv=None):
    parser = argparse.ArgumentParser(description="打開第一次設定頁或聊天頁")
    parser.add_argument("page", nargs="?", default="first", choices=("first", "talk", "check"))
    parser.add_argument("--keys", help="有哪幾家的金鑰：anthropic,deepseek（只說有沒有；都沒有就給空字串）")
    parser.add_argument("--db", default=os.environ.get("DB_PATH") or str(xl_persona.ROOT / "runtime" / "phone" / "line.sqlite3"))
    parser.add_argument("--base", default="http://127.0.0.1:18791", help=say("她的服務在哪裡"))
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--wait", type=float, default=120, help=say("打開聊天頁時最多等她幾秒"))
    parser.add_argument("--no-browser", action="store_true", help="只印網址")
    args = parser.parse_args(argv)
    if not ON:
        print("這一份沒有第一次設定頁。")
        return 2
    if args.page == "check":
        return 0 if ob_options._read().get("first_setup") else 1  # noqa: SLF001
    import line_sqlite  # noqa: PLC0415
    os.makedirs(os.path.dirname(os.path.abspath(args.db)), exist_ok=True)
    db = line_sqlite.connect(args.db)
    db.row_factory = sqlite3.Row
    try:
        running, until = up(args.base), time.monotonic() + args.wait
        while args.page == "talk" and not running and time.monotonic() < until:
            time.sleep(1)
            running = up(args.base)
        if running:
            show(link(db, args.base, args.page), not args.no_browser)
            return 0
        if args.page == "talk":
            print(say("她還沒有開好，等一下再試。"))
            return 4
        if args.keys is not None:
            STATE["keys"] = {name: name in args.keys.split(",") for name in ob_brain.KEY_NAMES}
            match_brain(STATE["keys"])
        code = asyncio.run(_alone(db, args.port, not args.no_browser))
        print("設定存好了。" if code == 0 else "沒有存就關掉了。之後可以再打開。", flush=True)
        return code
    except OSError as exc:
        print(f"設定頁開不起來（{type(exc).__name__}）。重開機再試一次。")
        return 5
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
