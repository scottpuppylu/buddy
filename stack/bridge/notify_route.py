"""主動訊息、提醒、系統通知送哪邊（Discord＋App／Discord／App）。

- 設定「主動訊息和通知送哪邊」存在 inner_settings（discord_routes.SETTINGS 的 notify_channel），
  沒設定過就是「Discord＋App」。App 沒開時和「Discord」一樣。App 那一份在 xl_app_say。
- LINE 整個關掉了：以前存過「LINE」「兩邊都送」的當成 Discord，照樣送得到。
- 分頻道：她主動說的話（提醒、早報、到價、紀念日、記憶回顧、主動找你）→ #夥伴；
  系統通知（花費 80%、健康／看門狗、備份、評測退步、週報）→ #設定（照通知保留天數自動刪）。
- Discord 沒開、沒有 bot token、還沒配對、或那個頻道沒登記：呼叫端放進 discord_outbox 重試，
  用完存 Discord 暫存區，不會不見（原因看 discord_problem）。桌寵同意按鈕（app.pet_approval_discord）一樣。
語音（speak_local）也可以
  當附件上傳。
- 提醒到點在 Discord 響（不管在哪裡設的）；冷卻和每天上限在 line_deliver.proactive_log。
- standby 開著：在送出前就 hold（Care.notice／proactive；她醒來主動傳的 say_to_him 走 line_idle，一樣）。
這個模組不 import discord（只用 transport 的 REST）。
"""
import asyncio
import logging
import time

import discord_confirm
import discord_routes
import line_deliver
import line_guard
import transport

LOG = logging.getLogger("buddy.notify")
SETTING = "notify_channel"
DISCORD = "Discord"
APP, WITH_APP = "App", "Discord＋App"   # 先送 App、沒收到才 Discord 補送／兩邊都寫
CHOICES = (WITH_APP, DISCORD, APP)
DEFAULT = WITH_APP
ROLE_CHANNEL = {"chat": "chat", "settings": "settings"}  # chat → #夥伴；settings → #設定
SPLIT_KINDS = ("reachout", "occasion")  # 她自己寫的閒聊：照聊天分段和節奏一則一則送


def preference(db, principal):
    """設定頁選的；沒設定過、讀不到照預設，存著舊的 LINE 選項當 Discord（discord_routes.RENAMED）。"""
    return discord_routes.setting(db, principal, SETTING)


def discord_problem(db, principal, role, discord_channel):
    """Discord 這一類訊息為什麼送不了（給 log 看，不含任何 ID）；能送回 ""。"""
    if discord_channel is None:
        return "discord_off"
    if not getattr(discord_channel, "token", ""):
        return "no_bot_token"
    if not principal:
        return "no_owner"
    try:
        if not transport.discord_enabled(db):
            return "discord_disabled"
        if not any(name == "discord" for name, _, _ in transport.addresses(db, principal)):
            return "not_paired"
        target = discord_routes.channel_of(db, principal, ROLE_CHANNEL.get(role, "chat"))
    except Exception as exc:  # noqa: BLE001
        return f"lookup_failed:{type(exc).__name__}"
    return "" if str(target or "").isdecimal() else f"no_{ROLE_CHANNEL.get(role, 'chat')}_channel"


def discord_target(db, principal, role, discord_channel):
    """這一類訊息在 Discord 要送去哪個頻道 ID；不能送（沒開、沒 token、沒配對、沒登記）回 ""。"""
    if discord_channel is None or not getattr(discord_channel, "token", "") or not principal:
        return ""
    try:
        if not transport.discord_enabled(db):
            return ""
        if not any(name == "discord" for name, _, _ in transport.addresses(db, principal)):
            return ""
        target = discord_routes.channel_of(db, principal, ROLE_CHANNEL.get(role, "chat"))
    except Exception:  # noqa: BLE001 - 查不到就當不能送
        return ""
    return target if str(target or "").isdecimal() else ""


def bubbles(db, principal, text):
    """閒聊類主動訊息照聊天分段（設定頁的則數、分段方式）；分不出兩則就原樣。"""
    try:
        parts = int(line_deliver.setting(db, principal, "chat_parts"))
        if line_deliver.setting(db, principal, "chat_split_mode") == "self":
            pieces = line_deliver.self_bubbles(text, min(parts, 5))
        else:
            pieces = line_deliver.chat_bubbles(text, parts)
    except Exception:  # noqa: BLE001 - 切不了就一則
        return text
    return transport.Bubbles(pieces) if len(pieces) > 1 else text


def _has_media(text):
    import line_chart  # noqa: PLC0415 - 只有真的帶圖才載入
    return bool(line_chart.BLOCK_RE.search(text) or line_chart.IMAGE_RE.search(text))


def _draw_here(text):
    """在 to_thread 裡跑，回 (正文, ["/chart/<token>.png"…])。"""
    import line_chart  # noqa: PLC0415
    return line_chart.take(text)


async def media(text):
    """主動訊息裡的 ```chart 區塊、[[圖片:檔名]] → (正文, [圖片附件…])。
    DiscordTransport 用代號 /chart/<token>.png 找到本機檔直接上傳。
    畫不出來就只回正文（標記一律拿掉，不會把 JSON 原樣送出去）。"""
    if not text or not _has_media(text):
        return text, []
    try:
        body, urls = await asyncio.to_thread(_draw_here, text)
    except Exception as exc:  # noqa: BLE001 - 畫圖出錯：照送文字
        LOG.warning("proactive chart failed (%s)", type(exc).__name__)
        import line_chart  # noqa: PLC0415
        body, _ = line_chart.extract(text)
        return line_chart.IMAGE_RE.sub("", body).strip(), []
    return body, [transport.Attachment("image", url) for url in urls]


async def speak_local(engine, text):
    """主動訊息要附語音時用：語音存成本機 /voice/<token>.m4a，
    回傳 Attachment（DiscordTransport 直接上傳本機檔）；做不出來回 None。"""
    if engine is None or not text:
        return None
    try:
        made = await engine.speak(text)
    except Exception as exc:  # noqa: BLE001 - 語音做不出來就只送文字
        LOG.warning("proactive voice failed (%s)", type(exc).__name__)
        made = None
    if not made:
        return None
    return transport.Attachment("audio", made[0], int(made[1] or 0))


async def send_discord(db, http, discord_channel, principal, role, text, *, kind="", tp=None, buttons=(),
                       attachments=()):
    """送一則主動訊息到 Discord。回 True＝送出了；不能送（沒登記等）回 False；HTTP 錯誤會 raise
    （排程和桌寵同意按鈕都放進 discord_outbox 重試）。
    主動訊息沒有 received_at：用開始送的時間（之後主人又傳訊息，剩下的泡泡就不再等）。
    系統通知（#設定）照「通知保留天數」記進清理表；文案拿掉 LINE 專屬說法（discord_routes.copy）。
    文字裡的圖表／圖片標記畫成檔案上傳；attachments（例如 speak_local 的語音）一起上傳。"""
    discord_confirm.wrap(None)  # 上一則沒結論的紀錄不算到這一則頭上
    target = discord_target(db, principal, role, discord_channel)
    if not target:
        return False
    text = line_guard.redact_outgoing(str(text or ""))  # 推播不經過一般回覆的遮罩，這裡自己遮金鑰／個資
    text, images = await media(text)
    attachments = [*(attachments or ()), *images]
    payload, pace = text, None
    if role == "settings":
        payload = discord_routes.copy(text)
    elif kind in SPLIT_KINDS:
        payload = bubbles(db, principal, text)
        if isinstance(payload, transport.Bubbles):
            pace = discord_routes.pacing(db, principal)
    tp = tp or transport.DiscordTransport(discord_channel)
    job = {"reply": target, "sender": principal, "received_at": time.time()}
    # 沒回應時先查頻道有沒有那一則，不直接當成沒送到
    sent = await tp.send(discord_confirm.wrap(http), job, payload, discord_routes.TITLE, pace=pace, buttons=buttons,
                         attachments=attachments)
    if not sent:
        return False
    if role == "settings":
        for message_id in getattr(sent, "ids", ()):
            discord_routes.record(db, target, message_id, "notice")
    return True
