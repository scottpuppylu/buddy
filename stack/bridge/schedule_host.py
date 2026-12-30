"""排程宿主：背景排程不再掛在 LINE 通道底下，LINE 拿掉、只剩 Discord 也照樣跑。

- 宿主只有一個：lifespan 一定建一個（不靠 Open WebUI）line_schedule.Scheduler（不看 LINE token、也不是每個通道各一個），
  所以 LINE 和 Discord 都在時不會兩份排程各推一次。
- 主人身分（owner）：先找 Discord 主人（transports 表 channel='discord' 對到的 principal），沒有再找 LINE 主人
  （LINE_OWNER 設定值，再來 owners 表）。現有資料的 principal 就是 LINE 主人 ID（transport.migrate），
  所以兩邊找到的是同一個人、讀到的是同一份設定（inner_settings／care_settings 都存 channel='line'、sender=principal）。
- 推播：沿用 notify_route（主動訊息 → #夥伴、系統通知 → #設定；送不出去進 discord_outbox 重試）。
抄誰：OpenClaw cron 的做法（排程放在閘道程序裡、只有一個送出點；沒指定通道時用唯一能送的那個；
送不到就記下來、不改送別處）——只學做法（MIT）。程式是夥伴自己的 line_schedule／line_care 原樣搬。
"""
import logging
import os
import sqlite3

LOG = logging.getLogger("buddy.schedule_host")


def _discord_owner(db):
    """Discord 主人：transports 裡 Discord 身分對到的 principal。不只一個時，優先選 owners 表裡也有的那個，再來最新登記的。"""
    try:
        rows = db.execute("SELECT principal FROM transports WHERE channel='discord' "
                          "ORDER BY preferred DESC, added_at DESC").fetchall()
    except sqlite3.Error:  # 還沒 migrate（沒有 transports 表）
        return None
    found = [row[0] for row in rows if row[0]]
    if not found:
        return None
    if len(set(found)) > 1:
        try:
            owners = {row[0] for row in db.execute("SELECT sender FROM owners").fetchall()}
        except sqlite3.Error:
            owners = set()
        for principal in found:
            if principal in owners:
                return principal
    return found[0]


def _line_owner(db, line_channel=None):
    owner = getattr(line_channel, "owner", "") if line_channel is not None else ""
    if owner:
        return owner
    try:
        row = db.execute("SELECT sender FROM owners WHERE channel='line'").fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row and row[0] else None


def owner(db, line_channel=None):
    """排程、提醒、通知、改檔備份清理用的主人身分（principal）：先 Discord 主人，沒有再 LINE 主人；都沒有回 None。"""
    try:
        return _discord_owner(db) or _line_owner(db, line_channel)
    except Exception as exc:  # noqa: BLE001 - 查不到就當還沒有主人（這一輪什麼都不送）
        LOG.warning("schedule owner lookup failed (%s)", type(exc).__name__)
        return None


def start(app, db, http, channels, webui, dsh_url, *, hold, discord, run=True, voice=None, fullscreen=None):
    """建立唯一的排程宿主（不看 LINE token）。回傳要放進 lifespan workers 的 task 清單。
    webui：功能宿主 xl_base.Host。以前 webui=None 就整個不建。
    hold：app.hold_answer；discord：() → Discord 通道物件或 None（設定頁開關 Discord 不用重建排程）。
    voice：() → 語音引擎或 None；fullscreen：() → 他在玩全螢幕遊戲嗎（主動閒聊偶爾附語音用）。"""
    if webui is None:  # 呼叫端沒給宿主：自己建一個（模型呼叫走 xl_quick 直連）
        import xl_base  # noqa: PLC0415
        webui = xl_base.Host(http)
        LOG.info("schedule host: no host given, starting on a bare one")
    import asyncio  # noqa: PLC0415
    import line_evals  # noqa: PLC0415
    import line_ownlife  # noqa: PLC0415
    import line_schedule  # noqa: PLC0415
    import social_feed  # noqa: PLC0415
    scheduler = line_schedule.Scheduler(db, http, channels.get("line"), webui, hold, dsh_url=dsh_url, discord=discord)
    scheduler.voice, scheduler.fullscreen = voice, fullscreen
    line_evals.ENABLED = os.getenv("LINE_EVALS", "1") != "0"  # 每週品質評測（設定頁可關）
    line_ownlife.ENABLED = os.getenv("LINE_OWNLIFE", "1") != "0"  # 她自己的生活（設定頁可關）
    social_feed.ENABLED = os.getenv("LINE_SOCIAL_FEED", "1") != "0"  # 登入滑 IG／Threads（設定頁「來源：登入滑」預設關）
    app.state.scheduler = scheduler  # 控制面板、健康檢查用
    import last_heard  # noqa: PLC0415
    # 心跳、主動找你的「他回了沒」也看 Open WebUI 封存（網頁、桌寵說的話），只對主人
    last_heard.configure(archive=lambda: getattr(getattr(webui, "context", None), "db", None),
                         owner=lambda: owner(db, channels.get("line")), db=db)
    return [asyncio.create_task(scheduler.run())] if run else []
