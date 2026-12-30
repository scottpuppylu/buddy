"""桌寵上跟她說話走大腦（xl-host，channel="pet"），和 Discord 同一個會話。

ask() 把他在桌寵上說的話（打字、語音、右鍵選單）當一則收件送進 xl-host，再長輪詢 channel="pet" 的送出佇列，
只收這一則（request_id）的泡泡、每個泡泡回 ack ok=True，最後併成一段給桌寵放泡泡／念出來。
- 圖片（dsh-pet 對話框貼的、快捷鍵截圖，data URL）存成檔案放 runtime\\buddy-workspace\\pet-inbox\\，
  當附件 {name, mime, path} 給她（她用檔案工具自己看）。
- 桌寵專用的說話附註（打字 PET_TYPE_NOTE／語音 PET_VOICE_NOTE）、他現在畫面上的那一行、〔動作：〕附註放在 hint。
- standby 開著：回 SLEEP_TALK，不送 xl-host（不叫模型）。判斷不了當開著。
- 同一時間有兩則（dsh-pet 對話框＋快捷鍵）：拿到別則的泡泡先放著給那一則；沒人在等的（逾時以後才回來的舊回覆）
  記 not_sent，不放泡泡。

抄誰：xl_channel.XlChannel（Discord 的薄轉接層：receive → /outbox 長輪詢 → ack，request_id 對應）；
jidesann-source/dsh-wechat-bridge-enhanced lib/host.js 的 /outbox?wait=N＋ack 協定（MIT，見 xl_host 開頭）。
"""
import asyncio
import base64
import binascii
import logging
import os
import re
import secrets
import time
from pathlib import Path

from her_name import HER
import line_reachout
import xl_scene

LOG = logging.getLogger("xl_pet")
CHANNEL = "pet"
CHAT = "pet"
SLEEP_TALK = f"（呼……呼……{HER}睡得好熟）"  # 和 line_pet_worker.SLEEP_TALK 同一句（不 import 免得循環）
BUSY = "我手上的事有點多，等一下再跟我說一次？"  # xl-host 排滿（QueueFull）
ASK_TIMEOUT = 630.0  # 秒：大腦一回合最長 600 秒（dsh_service.OB_TURN_MAX_SECONDS）再留 30 秒；對話框等不到時桌寵會用泡泡補（show_later）
POLL = 20.0          # 每次長輪詢最多等幾秒（xl-host 上限 25）
IMAGE_MAX = 8        # xl-host 一則最多 8 個附件
IMAGE_BYTES = 12 * 1024 * 1024
INBOX = Path(os.environ.get("XL_PET_INBOX") or
             Path(__file__).resolve().parents[2] / "runtime" / "buddy-workspace" / "pet-inbox")
_DATA_URL = re.compile(r"^data:(image/[a-z0-9.+-]+);base64,(.+)$", re.I | re.S)
_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/gif": "gif", "image/webp": "webp",
        "image/bmp": "bmp"}

_WAITING = set()   # 正在等回覆的 request_id
_PARKED = {}       # request_id → 先拿到、還沒被那一則收走的泡泡
_CLOSED = set()    # 結束了沒有泡泡的 request_id（有人在等的才記）
_TAKE = {"lock": None}


def reset():
    """測試用：清掉等待中的狀態。"""
    _WAITING.clear()
    _PARKED.clear()
    _CLOSED.clear()
    _TAKE["lock"] = None


def new_id():
    return f"{int(time.time() * 1000)}-{secrets.token_hex(3)}"


MENU_FLAG = "這一則不是他打的字"  # xl_after 也靠這句認出右鍵選單
MENU_NOTE = MENU_FLAG + "：他在桌寵的右鍵選單點了一項。你的回話冒在他電腦桌面的泡泡裡。"


def build_hint(line="", voice=False, extra="", menu=False):
    """給 xl-host 的【現場】附註：怎麼來的（打字／語音／右鍵選單）、他現在畫面上的那一行、
    記號怎麼寫（選單沒有按鈕；用講的念出來，也沒有）。"""
    if menu:
        return "\n".join(x for x in (MENU_NOTE, str(line or "").strip()) if x)
    ways = (line_reachout.MARK_NOTE, "" if voice else xl_scene.CHOICE_WAY, str(extra or "").strip())
    return "\n".join(x for x in (line_reachout.pet_note(line, voice), *ways) if x)


def save_images(images, message_id, inbox=None):
    """data URL 圖片存成檔案；回附件清單 [{name, mime, path}]。不是 data URL、壞掉、太大的跳過。"""
    folder = Path(inbox or INBOX) / _safe(message_id)
    out = []
    for index, image in enumerate(images or ()):
        if len(out) >= IMAGE_MAX:
            break
        match = _DATA_URL.match(str(image or "").strip())
        if not match:
            continue
        mime = match.group(1).lower()
        try:
            data = base64.b64decode(match.group(2), validate=False)
        except (binascii.Error, ValueError):
            continue
        if not data or len(data) > IMAGE_BYTES:
            continue
        name = f"pet-{index + 1}.{_EXT.get(mime, 'img')}"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / name
            path.write_bytes(data)
        except OSError as exc:
            LOG.warning("pet image not saved (%s)", type(exc).__name__)
            continue
        out.append({"name": name, "mime": mime, "path": str(path)})
    return out


def _safe(value):
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value or "")).strip("-.")
    return text[:60] or "x"


def _standby(standby, sender):
    if standby is None:
        return False
    try:
        return bool(standby(sender))
    except Exception:  # noqa: BLE001  # 判斷不了就當開著（最保守）
        return True


def _lock():
    if _TAKE["lock"] is None:
        _TAKE["lock"] = asyncio.Lock()
    return _TAKE["lock"]


async def ask(host, sender, text, *, images=(), voice=False, hint="", extra="", standby=None,
              timeout=ASK_TIMEOUT, message_id=None, inbox=None, menu=False, long=False, shots=None,
              acts=None, authz=None, asks=None):
    """他在桌寵上說的一句 → 大腦的回覆（泡泡併成一段）。沒回、逾時回空字串。
    hint：他現在畫面上的那一行（併進桌寵說話附註）；extra：其他附註（〔動作：〕）；standby：(sender) → standby 開著嗎。
    menu：這則是右鍵選單的說明（不是他打的字）；long：app 還會帶，現在用不到。
    shots：(request_id, 附件) → 他自己貼的圖留一份，回完話記成她的筆記；沒給就不留。
    acts：她這句選的桌寵動作放進 acts["picked"]（沒選就不動它）。
    authz：這一輪的授權 {"block", "tail"}（line_authz.turn_grant）；asks：她列的〔待確認動作〕放進 asks["pending"]。"""
    if host is None or not sender:
        return ""
    if _standby(standby, sender):
        return SLEEP_TALK
    message_id = str(message_id or new_id())
    body = {"channel": CHANNEL, "chat": CHAT, "sender": str(sender), "message_id": message_id,
            "text": str(text or "").strip(), "hint": build_hint(hint, voice, extra, menu)}
    if authz:
        body["authz"] = authz
    attachments = save_images(images, message_id, inbox)
    if attachments:
        body["attachments"] = attachments
    if not body["text"] and not attachments:
        return ""
    try:
        got = await host.receive(body)
    except Exception as exc:  # noqa: BLE001 - 排滿（QueueFull）、xl-host 沒開（HostDown）：這一句先不回
        LOG.warning("pet ask not received (%s)", type(exc).__name__)
        return BUSY if type(exc).__name__ == "QueueFull" else ""
    rid = str((got or {}).get("request_id") or "")
    if not rid or got.get("cancelled") or got.get("duplicate"):
        return ""  # 快速回覆（fast）的泡泡一樣放在送出佇列，照常收
    if attachments and shots is not None:
        shots(rid, attachments)
    _WAITING.add(rid)
    try:
        return "\n".join(await _collect(host, rid, timeout, acts, asks))
    finally:
        _WAITING.discard(rid)
        _PARKED.pop(rid, None)
        _CLOSED.discard(rid)


async def _collect(host, rid, timeout, acts=None, asks=None):
    """收 rid 的泡泡：一個一個收（xl-host 上一則 ack 了才放下一則），收到最後一個或「結束沒泡泡」就停。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    texts = []
    while True:
        for item in _PARKED.pop(rid, []):
            if acts is not None and item.get("act"):
                acts["picked"] = item["act"]
            if asks is not None and item.get("pending"):
                asks["pending"] = item["pending"]
            done = await _take_one(host, item, texts)
            if done:
                return texts
        if rid in _CLOSED:
            return texts
        left = deadline - time.monotonic()
        if left <= 0:
            LOG.info("pet ask timed out (%d bubbles)", len(texts))
            return texts
        async with _lock():
            if _PARKED.get(rid) or rid in _CLOSED:
                continue
            try:
                items, closed = await host.take_channel(CHANNEL, min(left, POLL))
            except Exception as exc:  # noqa: BLE001 - xl-host 暫時連不上：等一下再拿，直到逾時
                LOG.warning("pet take failed (%s)", type(exc).__name__)
                items, closed = [], []
                await asyncio.sleep(min(1.0, max(0.0, left)))
            for item in items or ():
                other = str(item.get("request_id") or "")
                if other in _WAITING:
                    _PARKED.setdefault(other, []).append(item)
                else:  # 沒人在等（逾時後才回來的舊回覆、重開前的）：不放泡泡，記沒送
                    await _ack(host, item, False, "not_sent")
            for done_rid in closed or ():
                if done_rid in _WAITING:
                    _CLOSED.add(done_rid)
        if not items and not closed:
            await asyncio.sleep(0.05)  # 假的 host 立刻回空：別空轉


async def _take_one(host, item, texts):
    text = str(item.get("text") or "").strip()
    if text:
        texts.append(text)
    await _ack(host, item, True)
    return int(item.get("seq") or 0) >= int(item.get("total") or 1) - 1


async def _ack(host, item, ok, result=None):
    try:
        await host.ack(item["key"], ok, result)
    except Exception as exc:  # noqa: BLE001 - ack 失敗：xl-host 逾時會自己標 unknown
        LOG.warning("pet ack failed (%s)", type(exc).__name__)
