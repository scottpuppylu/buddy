"""測試入口：一個指令對大腦送假訊息、拿回覆、驗格式；不用真的 Discord。

用法（在 stack/bridge 底下）：
  python -X utf8 xl_test_inbound.py                 # 預設 --fake：本機起 xl-host＋假大腦，整條路走一遍（離線、不花錢）
  python -X utf8 xl_test_inbound.py --dsh           # 要有金鑰：xl-host 在本機起，大腦用 DSH 服務 /task（profile main）
  python -X utf8 xl_test_inbound.py --url http://127.0.0.1:15950 --token-file runtime/xl-host/host-token.txt
                                                    # 打已經在跑的 xl-host 的 /test-inbound
選項：--text "…"、--channel discord|line|pet、--author owner|other、--full（--dsh 也走 /receive→/outbox→/ack）、
      --out 檔案（結果 JSON 另存；預設只印）。

走的路（--fake 和 --dsh --full）：
  1. POST /test-inbound：大腦回覆 → 泡泡 → 格式檢查（不寫送出帳、不進佇列）。
  2. POST /receive → 背景大腦 → GET /outbox?wait=… 拿泡泡（假薄轉接層）→ POST /outbox/ack ok:true →
     檢查送出帳（ob_outbox）每個泡泡都是 sent、目標就是發話的聊天室。
  3. 只有 --channel discord：Discord「輸入中…」。真的 discord_gateway.Gateway.on_message →
     app.enqueue → xl_channel（HTTP 打本機這個 xl-host）→ 真的 app.discord_xl_send → 假 Discord（httpx.MockTransport，
     不連線）。檢查：先打 POST /typing 才送訊息、送完續打會停、job 標 done；同一則再轉發一次（xl-host 已經送過）
     續打也會停、job 標 done。
資料庫一律用系統暫存區的新 sqlite，跑完刪掉；不碰線上 DB。結束碼 0＝全部通過。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import xl_host
import xl_sqlite

DEFAULT_TEXT = "今天好累，陪我聊一下"
OWNER = "owner-test-id"
OTHER = "someone-else-id"
FAKE_OWNER = "998877665544332211"     # 假的 Discord 使用者 id（只在假線路裡）
FAKE_CHAT = "111111111111111111"   # 假頻道
FAKE_TOKEN = "fake-discord-token"  # 假 bot token（假線路不看）
TYPING_EVERY = 0.05                # 檢查用：續打間隔調小，不用等 8 秒
TYPING_SETTLE = 0.6                # 收尾後再看這麼久，續打要已經停了
DUPLICATE_WAIT = 5.0               # 同一則再轉發：xl-host 一回 duplicate 就該收尾，最多等這麼久


def _call(base, token, method, path, body=None, timeout=60):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    request = urllib.request.Request(base + path, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}


def check_test_inbound(base, token, text, channel, author):
    code, body = _call(base, token, "POST", "/test-inbound",
                       {"channel": channel, "chat": "test-chat", "sender": "test", "message_id": f"m{time.time_ns()}",
                        "text": text, "author": author}, timeout=600)
    problems = [] if code == 200 else [f"/test-inbound 回 {code}"]
    problems += body.get("problems") or []
    return {"step": "test-inbound", "ok": not problems, "problems": problems, "bubbles": body.get("bubbles") or [],
            "seconds": body.get("seconds"), "model": body.get("model"), "usage": body.get("usage") or {}}


def check_flow(base, token, db, text, channel, sender, *, deadline_s=120):
    """假薄轉接層：/receive → 等 /outbox → 每個泡泡 ack ok → 看送出帳。"""
    chat = f"{channel}-room-1"
    message_id = f"m{time.time_ns()}"
    code, got = _call(base, token, "POST", "/receive", {"channel": channel, "chat": chat, "sender": sender,
                                                         "message_id": message_id, "text": text})
    if code != 200:
        return {"step": "flow", "ok": False, "problems": [f"/receive 回 {code}"]}
    rid = got["request_id"]
    bubbles, problems = [], []
    end = time.monotonic() + deadline_s
    total = None
    while time.monotonic() < end and (total is None or len(bubbles) < total):
        code, out = _call(base, token, "GET", f"/outbox?channel={channel}&wait=5", timeout=30)
        for item in out.get("items") or []:
            if item["request_id"] != rid:
                problems.append(f"拿到別輪的泡泡 {item['request_id']}")
            if item["target"] != chat or item["channel"] != channel:
                problems.append(f"泡泡要送去 {item['channel']}/{item['target']}，應該是 {channel}/{chat}")
            bubbles.append(item["text"])
            total = item["total"]
            _call(base, token, "POST", "/outbox/ack", {"key": item["key"], "ok": True})
    if total is None:
        problems.append("等不到泡泡（大腦沒回或失敗）")
    problems += xl_host.check_bubbles(bubbles, channel) if bubbles else []
    states = []
    if db is not None:
        states = [row[0] for row in db.execute("SELECT state FROM ob_outbox WHERE request_id=? ORDER BY seq", (rid,))]
        if not states or any(state != "sent" for state in states):
            problems.append(f"送出帳不是全部 sent：{states}")
    return {"step": "flow", "ok": not problems, "problems": problems, "bubbles": bubbles, "ledger": states,
            "author": got.get("author")}


def fake_discord_message(text, message_id, *, author=FAKE_OWNER, chat=FAKE_CHAT):
    """discord.py Message 的最小形狀（Gateway.on_message 用到的欄位）。"""
    import datetime  # noqa: PLC0415
    import types  # noqa: PLC0415
    ns = types.SimpleNamespace
    return ns(id=int(message_id), author=ns(id=int(author), bot=False), content=text, channel=ns(id=int(chat)),
              type=ns(value=0), webhook_id=None, created_at=datetime.datetime.now(datetime.timezone.utc),
              attachments=[])


def check_typing(base, token_path, text, folder, *, deadline_s=60):
    """bridge 這半邊在這個行程裡跑（DB 在 folder），
    xl-host 走 HTTP（base）；Discord 是假線路。回一個 step（problems 空＝通過）。"""
    import asyncio  # noqa: PLC0415
    import os  # noqa: PLC0415

    import httpx  # noqa: PLC0415

    old = os.environ.get("DB_PATH")
    os.environ["DB_PATH"] = str(Path(folder) / "bridge.sqlite3")
    try:
        import app  # noqa: PLC0415 - bridge 本體很大，只有這一步要
        import discord_gateway  # noqa: PLC0415
        import transport  # noqa: PLC0415
        import xl_channel  # noqa: PLC0415
        db = app.open_db()
    finally:
        if old is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = old
    transport.migrate(db, {})
    with db:
        db.execute("INSERT OR REPLACE INTO owners VALUES ('line', ?)", (OWNER,))
    transport.link(db, OWNER, "discord", FAKE_OWNER)
    import discord_routes  # noqa: PLC0415
    for name in ("discord_rp_timing", "discord_pace"):  # 這一步只看「輸入中」：等他講完、分段慢慢送先關，跑得快
        discord_routes.set_setting(db, OWNER, name, "關")
    message_id = str(int(time.time() * 1000) % 10**12 + 10**12)
    event_id = f"m{message_id}"
    wire, t0 = [], time.monotonic()

    def handler(request):
        path = request.url.path
        wire.append({"t": round(time.monotonic() - t0, 3), "method": request.method, "host": request.url.host,
                     "path": path})
        if path.endswith("/typing"):
            return httpx.Response(204)
        if path.endswith("/messages"):
            return httpx.Response(200, json={"id": str(900000000000000000 + len(wire)), "channel_id": FAKE_CHAT})
        return httpx.Response(200, json={})

    def status():
        row = db.execute("SELECT status FROM jobs WHERE channel='discord' AND event_id=?", (event_id,)).fetchone()
        return row[0] if row else None

    async def settle(gateway, wait):
        """等 job 結束（最多 wait 秒），再看 TYPING_SETTLE 秒：續打要已經停、之後不再打。"""
        end = time.monotonic() + wait
        while time.monotonic() < end and status() in ("xl", "xlhold", "queued", "running", None):
            await gateway.xl.pump_once(1)
        await asyncio.sleep(TYPING_SETTLE)
        typed = sum(1 for r in wire if r["path"].endswith("/typing"))
        left = sum(1 for task in gateway.keepers if not task.done())
        await asyncio.sleep(TYPING_SETTLE)
        typed_after = sum(1 for r in wire if r["path"].endswith("/typing"))
        return {"job_status": status(), "keepers_left": left, "typing_after_done": typed_after - typed}

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            host = xl_channel.HttpHost(url=base, token_path=token_path)
            hooks = {"xl_send": app.discord_xl_send, "xl_host": host, "fast": app.is_fast, "hold": lambda *a: None}
            gateway = discord_gateway.Gateway(db, {"line": app.Channel("line", "", "", "", ""),
                                                   "discord": app.Channel("discord", "", FAKE_TOKEN, "", "")},
                                              app.enqueue, http, hooks=hooks)
            gateway.typing_floor = TYPING_EVERY
            gateway.typing_plan = lambda principal: (TYPING_EVERY, 30.0)
            try:
                await gateway.on_message(fake_discord_message(text, message_id))
                await asyncio.gather(*gateway.background)
                first = await settle(gateway, deadline_s)
                # 同一則再轉發一次（bridge 沒記到 done、xl-host 已經送過）：續打也要停
                with db:
                    db.execute("UPDATE jobs SET status='xl' WHERE channel='discord' AND event_id=?", (event_id,))
                transport.note_incoming(FAKE_CHAT, time.time())  # 和 on_message 一樣：他又說話了，「輸入中」可以再打
                gateway.typing(gateway.channel_for(OWNER), FAKE_CHAT, event_id)
                again = await gateway.xl.forward({"event_id": event_id, "sender": OWNER, "prompt": text,
                                                  "reply": FAKE_CHAT, "received_at": time.time()})
                await asyncio.gather(*gateway.background)
                second = {"result": again, **(await settle(gateway, DUPLICATE_WAIT))}
                return first, second
            finally:
                for task in list(gateway.keepers) + list(gateway.background):
                    task.cancel()
                await asyncio.sleep(0)

    transport.forget_sent()
    try:
        first, second = asyncio.run(scenario())
    finally:
        transport.forget_sent()
        db.close()
    typing = [r for r in wire if r["path"].endswith("/typing")]
    posts = [r for r in wire if r["method"] == "POST" and r["path"].endswith("/messages")]
    before = bool(typing and posts and typing[0]["t"] <= posts[0]["t"])
    problems = []
    if not typing:
        problems.append("沒有打「輸入中」（POST /typing）")
    if not posts:
        problems.append("沒有送出任何訊息")
    if typing and posts and not before:
        problems.append("第一個「輸入中」晚於第一則訊息")
    for label, got in (("回完", first), ("同一則再轉發", second)):
        if got["job_status"] != "done":
            problems.append(f"{label}後 job 停在 {got['job_status']}，不是 done")
        if got["keepers_left"] or got["typing_after_done"]:
            problems.append(f"{label}後「輸入中」還在續打（{got['keepers_left']} 個續打、"
                            f"之後又打了 {got['typing_after_done']} 次）")
    if second["result"] != "duplicate":
        problems.append(f"同一則再轉發，xl-host 沒認出是重送（{second['result']}）")
    if any(r["host"] != "discord.com" for r in wire):
        problems.append("有 request 不是打 discord.com（假線路外）")
    return {"step": "typing", "ok": not problems, "problems": problems, "typing_count": len(typing),
            "message_posts": len(posts), "typing_before_message": before, **first, "duplicate": second,
            "hosts": sorted({r["host"] for r in wire})}


def run_local(brain, args):
    tmp = Path(tempfile.mkdtemp(prefix="xl-test-inbound-"))
    db = xl_sqlite.connect(str(tmp / "outbox.sqlite"))   # Host 的幾條執行緒共用，要跟正式的一樣上鎖
    if isinstance(brain, xl_host.EchoBrain):  # 假大腦會把【生活】格原樣回出來，離線檢查只看收發
        import xl_life  # noqa: PLC0415
        xl_life.set_option(db, OWNER, "life_on", "off")
    host = xl_host.Host(brain, db=db, owner_ids=[OWNER]).start()
    token = xl_host.load_or_create_token(tmp / "token.txt")
    server = xl_host.make_server(host, token, 0)
    import threading  # noqa: PLC0415
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        steps = [check_test_inbound(base, token, args.text, args.channel, args.author)]
        if args.fake or args.full:
            sender = OWNER if args.author == "owner" else OTHER
            steps.append(check_flow(base, token, db, args.text, args.channel, sender))
            if args.channel == "discord" and args.author == "owner":
                steps.append(check_typing(base, tmp / "token.txt", args.text, tmp))
        return steps
    finally:
        server.shutdown()
        server.server_close()
        host.stop()
        db.close()
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="xl-host test entry")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fake", action="store_true", help="offline: fake brain (default)")
    mode.add_argument("--dsh", action="store_true", help="real brain via DSH /task (needs Claude key)")
    mode.add_argument("--url", help="running xl-host base url")
    parser.add_argument("--dsh-url", default="http://127.0.0.1:18792")
    parser.add_argument("--token-file", default=str(xl_host.TOKEN_PATH))
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--channel", choices=xl_host.CHANNELS, default="discord")
    parser.add_argument("--author", choices=("owner", "other"), default="owner")
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if not (args.dsh or args.url):
        args.fake = True
    if args.url:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
        steps = [check_test_inbound(args.url.rstrip("/"), token, args.text, args.channel, args.author)]
    elif args.dsh:
        steps = run_local(xl_host.DshTaskBrain(args.dsh_url), args)
    else:
        brain = xl_host.EchoBrain(fn=lambda turn: f"收到：{turn['prompt'].rpartition('【這句】')[2].strip()}\n\n我在這裡，慢慢說。")  # 只念他那句，不照念整份現場
        steps = run_local(brain, args)
    result = {"ok": all(step["ok"] for step in steps), "mode": "url" if args.url else ("dsh" if args.dsh else "fake"),
              "steps": steps}
    text = json.dumps(result, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
