"""手機 App 的開關和設定。開關打開才 import xl_app_live（門口、通道、App 的 XlChannel）；關著全部不啟動，
沒裝門口要的套件也不影響 bridge。

抄誰：結構照 app.py 的 DISCORD／discord_start／discord_stop（自己的 repo）。
"""
import asyncio
import logging
import time
import uuid

import app_inbox
from her_name import HER
import line_menu

LOG = logging.getLogger("xl_app")
CHANNEL = "app"
RUN = {"live": None, "error": ""}  # 開著時是 xl_app_live.Live；開不起來時 error 是原因代號

SETTINGS = {
    "xl_app_on": ("手機 App", ("開", "關"), "關"),
    "xl_app_backup": ("App 沒收到時，幾分鐘後改由 Discord 補送", ("1", "3", "5", "10", "15", "30"), "5"),
    "xl_phone_lines": ("手機通知一次最多帶幾則給她", ("5", "12", "30"), "12"),
    "xl_phone_days": ("手機通知和用了什麼 App 留幾天", ("3", "7", "14", "30"), "7"),
}
HINTS = {
    "xl_app_on": f"打開後，{HER} App 才連得到這台電腦；關掉就停掉對外的連線，Discord 不受影響。"
                 "第一次用：在這台電腦開 http://127.0.0.1:15955 ，用手機掃 QR 配對。預設關，因為還沒配對手機",
    "xl_app_backup": "「主動訊息和通知送哪邊」選 App 時才用到：她主動說的話先送手機 App，過了這幾分鐘手機都沒收到，"
                     "同一則才由 Discord 補送一次。App 的連線斷掉時不等，直接走 Discord",
    "xl_phone_lines": "手機的通知會讓她知道，聊天和她自己醒來時各帶一次。同一個人連傳的算一則；超過的她用工具翻得到。調少省一點花費",
    "xl_phone_days": "她往回翻得到幾天內的通知全文、用了哪個 App 多久。過期就刪；每天一句的摘要會留在她的記憶裡",
}

HELP_FROM = "平常不用打指令：聊天室下方的選單、每則回覆下面的「☰ 功能」都點得到全部功能。"
HELP_TO = f"平常不用打指令：直接跟{HER}說就好；控制台和裡面的「全部功能」都點得到。設定頁也在控制台裡。"
HELP_OLD = f"這版 App 還沒有選單按鈕：直接打字跟{HER}說就好；要點按鈕到 Discord 的 #設定，要調設定開設定頁。"


def setting(db, sender, name):
    import line_inner  # noqa: PLC0415
    try:
        value = str(line_inner.setting(db, sender, name, SETTINGS[name][2]))
    except Exception:  # noqa: BLE001 - 讀不到就照預設
        return SETTINGS[name][2]
    return value if value in SETTINGS[name][1] else SETTINGS[name][2]


def set_option(db, sender, name, value):
    value = "" if value is None else str(value).strip()
    if name not in SETTINGS or value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    import line_inner  # noqa: PLC0415
    line_inner.set_setting(db, sender, name, value)
    return f"{SETTINGS[name][0]}：{value}。"


async def run(db, http, hooks, every=3.0):
    """bridge 開著就一直看開關：打開就起、關掉就停、停掉的那一件重開。App 出任何事都不影響別的通道。
    不放進 app.state.workers：App 掛掉不能讓 /health 回 503、讓看門狗重啟整個 bridge。"""
    retry = 0.0
    try:
        while True:
            try:
                owner, live = hooks["owner"](), RUN["live"]
                if not owner or setting(db, owner, "xl_app_on") != "開":
                    RUN["error"], retry = "", 0.0
                    if live is not None:
                        await live.stop()
                elif live is not None:
                    live.tend()
                elif time.monotonic() >= retry:
                    retry = time.monotonic() + 60
                    import xl_app_live  # noqa: PLC0415 - 開著才載入（要 jwcrypto、segno）
                    xl_app_live.Live(db, http, hooks).start()
                    RUN["error"] = ""
            except Exception as exc:  # noqa: BLE001
                RUN["error"] = f"{type(exc).__name__}: {getattr(exc, 'name', '') or ''}".rstrip(": ")
                LOG.warning("app channel step failed (%s)", RUN["error"])
            await asyncio.sleep(every)
    finally:
        if RUN["live"] is not None:
            await RUN["live"].stop(keep_tunnel=True)


def health():
    """/health 的 app 欄；關著回 None（/health 完全不變）。"""
    if RUN["live"] is not None:
        return RUN["live"].health()
    return {"enabled": True, "gateway": False, "tunnel": False, "phones": 0, "last_error": RUN["error"]} if RUN["error"] else None


def help_text(db):
    """/help：同一份說明，只把「按哪裡」換成 App 現在有的（手機還是舊版的話，照舊版的說）。"""
    said = HELP_TO if app_inbox.Inbox(db).all_can("card") else HELP_OLD
    return line_menu.help_text().replace(HELP_FROM, said).replace("回答下面的按鈕是建議追問，點一下就問。", "")


def restart_note(db, text):
    """bridge 重開時他有一則沒回成：直接寫進收件匣。"""
    app_inbox.Inbox(db).put("restart:" + uuid.uuid4().hex, text, kind="notice")


def handoff(db, job):
    """指令層沒接住的那一列交給大腦（app.discord_handoff 的 App 版）：列改回 'xl'，再走這條 XlChannel。"""
    live = RUN["live"]
    if live is None:
        LOG.warning("app hand-off skipped: app channel is not running")
        return False
    with db:
        moved = db.execute("UPDATE jobs SET status='xl' WHERE channel=? AND event_id=? AND status='running'",
                           (job["channel"], job["event_id"])).rowcount
    if not moved:
        return False
    live.forward(job)
    return True
