"""她主動找你閒聊時，想用說的就在 Discord（或手機 App）那則附一段她的語音（文字照送，語音是附件）。

傳訊息可以用語音，比例不要太高；桌寵不要突然出聲，會嚇到人。
- 哪一則要用說的由她自己選（傳話時 voice＝true）；以前是擲骰子，拿掉了。
- 只有閒聊類主動訊息（kind＝reachout）會附；提醒、排程通知、工作結果、系統通知一律不附。
- 頻率低：預設一天最多 1 則、10～22 點；都在設定頁「她自己的生活」（line_ownlife 的 hb_voice_*）。
- 只走 Discord 和手機 App：這一輪能送的通道兩個都沒有就不做（LINE 那一路一個字都不變）；standby 開著時不做。
- 他在玩遊戲時不附：「🎮 我在玩遊戲」（line_gpu_flag 旗標檔）或桌寵偵測到全螢幕（Scheduler.fullscreen，app 接上）。
- 語音名額：設定頁「每天最多念幾則語音」（pet_voice_daily，LINE 和桌寵合計）滿了就不附。
- 合成失敗（或超過 VOICE_WAIT 秒）就只送文字、不重試語音；重試佇列（discord_outbox）本來就只存文字。
- 語音只當附件送（notify_route.speak_local），**不在電腦上播放**：桌寵不會因為這個出聲。
抄誰（只學做法）：AstrBot TTS 合成失敗改送文字（AGPL，只學）；
minedalang/dafeiyu 主動出聲遇全螢幕視同免打擾、不排隊不補播（MIT，只學，沒抄程式）；
mochi-fish/dsh-fish、dsh-dafeiyu-life 的「每天上限＋白天時段、失敗不重試」（MIT，只學）。
"""
import asyncio
import logging


LOG = logging.getLogger("line_proactive_voice")  # line_ 開頭：app.wire_loggers 會接進 line-app.log
CHAT_KINDS = ("reachout",)  # 閒聊類主動訊息（心跳、舊版主動找你）；提醒、通知、occasion 不在裡面
VOICE_WAIT = 90  # 秒：語音合成最多等多久，等不到就只送文字
KEEP_DAYS = 30
WHERE = {"discord", "app", "web"}  # 放得了語音的地方
SKIP = {"not-chat": "不是閒聊", "no-discord": "這則不送 Discord 和 App", "off": "設定關著", "standby": "現在不送",
        "gaming": "他在玩遊戲", "hours": "時段外", "daily": "今天的語音則數到了", "voice-limit": "語音名額用完",
        "not-asked": "她沒選用說的", "no-engine": "語音沒開", "failed": "合成失敗，只送文字"}


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS proactive_voice_log (sender TEXT NOT NULL, at REAL NOT NULL, "
               "outcome TEXT NOT NULL)")


def log(db, sender, at, outcome):
    """outcome：sent（附了語音、送出了）／failed（合成失敗，只送文字）。不記內容。"""
    init(db)
    with db:
        db.execute("DELETE FROM proactive_voice_log WHERE at<?", (at - KEEP_DAYS * 86400,))
        db.execute("INSERT INTO proactive_voice_log VALUES (?, ?, ?)", (sender, at, outcome))


def _day_start(now):
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def sent_today(db, sender, now):
    init(db)
    return db.execute("SELECT count(*) FROM proactive_voice_log WHERE sender=? AND outcome='sent' AND at>=?",
                      (sender, _day_start(now))).fetchone()[0]


def config(db, owner):
    import line_ownlife  # noqa: PLC0415
    return {"on": line_ownlife.is_on(db, owner, "hb_voice"), "max": int(line_ownlife.get(db, owner, "hb_voice_max")),
            "start": int(line_ownlife.get(db, owner, "hb_voice_start")),
            "end": int(line_ownlife.get(db, owner, "hb_voice_end"))}


def in_hours(hour, start, end):
    """start 點到 end 點之間（end 可以是 24；start > end 表示跨午夜；一樣＝整天都不附）。"""
    if start == end:
        return False
    return start <= hour < end if start < end else hour >= start or hour < end


def gaming(fullscreen=None):
    """他在玩遊戲嗎：🎮 旗標檔（設定頁／Discord 按鈕），或桌寵看到前景是全螢幕。判斷不了當作在玩（寧可不附）。"""
    try:
        import line_gpu_flag  # noqa: PLC0415
        if line_gpu_flag.gaming():
            return True
        return bool(fullscreen()) if callable(fullscreen) else False
    except Exception:  # noqa: BLE001
        return True


def voice_room(db, owner, now):
    """設定頁「每天最多念幾則語音」（LINE 和桌寵合計，0＝不限）還有沒有名額。讀不到就當有。"""
    try:
        import line_fish  # noqa: PLC0415
        import line_pet_presence  # noqa: PLC0415
        limit = int(line_pet_presence.setting(db, owner, "voice_daily") or 0)
        if not limit:
            return True
        day = line_fish.today(db, now.timestamp())
        return day["tts"]["count"] + day["asr"]["count"] < limit
    except Exception:  # noqa: BLE001
        return True


def decide(db, owner, now, kind, where, *, want=False, fullscreen=None):
    """(要不要附語音, 原因代碼)。want＝她選了用說的；其他都是硬條件，全部本機判斷、不叫模型。
    她傳話的當下也用這支先問一次，附不了就讓她知道原因（SKIP）。"""
    if not want:
        return False, "not-asked"
    if kind not in CHAT_KINDS:
        return False, "not-chat"
    if not WHERE & set(where or ()):
        return False, "no-discord"
    try:
        cfg = config(db, owner)
    except Exception:  # noqa: BLE001 - 設定讀不到就不附
        return False, "off"
    if not cfg["on"] or cfg["max"] <= 0:
        return False, "off"
    import line_deliver  # noqa: PLC0415
    if line_deliver.standby_on(owner):
        return False, "standby"
    if gaming(fullscreen):
        return False, "gaming"
    if not in_hours(now.hour, cfg["start"], cfg["end"]):
        return False, "hours"
    if sent_today(db, owner, now) >= cfg["max"]:
        return False, "daily"
    if not voice_room(db, owner, now):
        return False, "voice-limit"
    return True, ""


def engine_of(scheduler):
    """Scheduler.voice：() → line_voice.Voice 或 None（app 接上；沒接就沒有語音）。"""
    voice = getattr(scheduler, "voice", None)
    try:
        return voice() if callable(voice) and not hasattr(voice, "speak") else voice
    except Exception:  # noqa: BLE001
        return None


async def attach(scheduler, db, owner, text, now, kind, where, *, want=False):
    """她選了用說的就合成一段，回 [Attachment]；不附或合成失敗回 []（只送文字，不重試語音）。"""
    engine = engine_of(scheduler)
    if engine is None:  # 語音沒開（或沒接上）：什麼都不判斷
        return []
    ok, why = decide(db, owner, now, kind, where, want=want, fullscreen=getattr(scheduler, "fullscreen", None))
    if not ok:
        if why not in ("not-asked", "not-chat", "no-discord", "off"):
            LOG.info("proactive voice skipped (%s)", why)
        return []
    import notify_route  # noqa: PLC0415
    try:
        made = await asyncio.wait_for(notify_route.speak_local(engine, text), VOICE_WAIT)
    except (asyncio.TimeoutError, Exception) as exc:  # noqa: BLE001 - 語音做不出來就只送文字
        LOG.warning("proactive voice failed (%s)", type(exc).__name__)
        made = None
    if made is None:
        log(db, owner, now.timestamp(), "failed")
        return []
    return [made]


def sent(db, owner, now, attachments, channels):
    """送完：語音真的跟著 Discord 或 App 那則送出（或排進重試）才算今天的一則。"""
    if attachments and WHERE & set(channels or ()):
        log(db, owner, now.timestamp(), "sent")

