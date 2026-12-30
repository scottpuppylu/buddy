"""Discord 頻道分工：#夥伴（chat）、#設定（settings）。

- 頻道 ID 只存在 DB（discord_routes 表），用設定頁登記或修改；程式和測試都不寫死任何真的 ID。
- route_for(kind)：chat 回原頻道；settings／notice 送 #設定，#設定 沒登記就退回原頻道（附一行說明）。
- #設定 的清理：
  1. 狀態欄、設定卡：各一則、釘選、原地編輯（discord_pins 表），永遠不刪；被刪掉了就重發、重新釘選。
  2. 他打的 /pair：處理完馬上刪（含配對碼），刪不掉只記 log，不重試。
  3. 短回覆（確認句）：預設 10 分鐘後刪（設定頁「短回覆保留分鐘」，0＝不刪）。
  4. 通知（工作完成、出錯）、指令卡：預設 3 天後刪（設定頁「通知保留天數」，0＝不刪）；
     同一種錯誤 1 小時內又發生就編輯原本那則（「又發生 N 次，最後一次 HH:MM」），保留時間從最後一次更新算。
  只刪 discord_cleanup 表裡記過 ID 的訊息（不掃頻道歷史），只刪 #設定 的，釘選的不刪；
  429 照 retry_after（transport.request 處理），404 當作已刪、清掉記錄。旗標關著時清理工作不啟動。
- 這個模組不 import discord（只用 transport 的 REST）。
"""
import datetime
import hmac
import logging
import re
import sqlite3
import time

from her_name import fill, HER
import transport

LOG = logging.getLogger("buddy.discord")
ROLES = ("chat", "settings")
PIN_KINDS = ("status", "settings", "console")
# 控制台和之後多的：舊的 discord_pins 有 CHECK 只收 status／settings，各自另開一張
PIN_TABLES = {"console": "discord_console_pins", "mood": "discord_card_pins"}
CARD_KINDS = ("mood",)      # 不釘選、但再按一次要原地更新同一張的卡（心情和狀態卡）
ALERT_KEEP = 60 * 60        # 被拒的警示：沒再成功過就一直掛；同一種提醒一小時內不重發
PIN_FORBIDDEN = (f"⚠️ 上面這張卡沒釘上：{HER}沒有「釘選訊息」權限（Discord 把它從「管理訊息」拆出來了）。"
                 f"請手動釘選它，或在伺服器設定給{HER}的身分組開「釘選訊息」。")
ALERTS = {}                 # 名稱 → 最後一次發生的時間（/health discord.alert 用；成功一次就收掉）
TIERS = ("short", "notice")
FALLBACK_NOTE = "（#設定 還沒設定，先放這裡）"
MOVED = "已放到 #設定 ↗"
MERGE_WINDOW = 60 * 60       # 同一種錯誤 1 小時內再發生：編輯原本那則
CLEAN_EVERY = 60 * 60        # 清理工作大約每小時一次
TAIPEI = datetime.timezone(datetime.timedelta(hours=8))
# 設定頁的兩個項目（存在 inner_settings，和其他設定同一張表）：(標籤, 選項, 預設)
# 文案（不帶 LINE 字眼；說明一律指向 #設定 的按鈕，指令只當備用、不寫出來）
TITLE = "私人助理・Discord"
INTERIM = "處理中…"
DEEP_DONE = "深度研究做完了，答案在原本的頻道。"
DEEP_FAILED = "深度研究沒做完（出錯了），可以再問一次。"
FAILED = "剛剛有一則沒做完（出錯了），已經在原頻道回了說明。"
DSH_DONE = "交辦的電腦工作她回你了，結果在原本的頻道。"
PAIR_CARD = f"要把你的 Discord 帳號登記成{HER}的主人嗎？請伺服器擁有者按下面的按鈕（5 分鐘內有效，只能按一次）。"
PAIR_BUTTON = "確認配對"
PAIR_DONE = "配對完成。"
PAIR_EXPIRED = "這張配對卡已失效。要配對請在設定頁再按一次「配對 Discord」。"
PAIR_PREFIX = "pair:"
PAIR_TTL = 5 * 60
SETTINGS = {
    "discord_short_minutes": ("#設定 短回覆保留分鐘（0＝不刪）", ("0", "5", "10", "30", "60"), "10"),
    "discord_notice_days": ("#設定 通知保留天數（0＝不刪）", ("0", "1", "3", "7", "14"), "3"),
    # 分段節奏：泡泡一則一則送，中間顯示「輸入中…」（LINE 一次送完，不受影響）
    "discord_pace": ("聊天分段慢慢送（中間顯示「輸入中…」）", ("開", "關"), "開"),
    "discord_pace_ms": ("分段：每個字等幾毫秒", ("30", "45", "60", "80", "100"), "60"),
    "discord_pace_min": ("分段：每則最少等幾秒", ("0.5", "0.8", "1", "1.5", "2"), "0.8"),
    "discord_pace_max": ("分段：每則最多等幾秒", ("2", "3", "4", "5", "6"), "4"),
    "discord_pace_total": ("分段：一次回覆最多一共等幾秒", ("5", "8", "10", "15", "20"), "10"),
    "discord_pace_jitter": ("分段：每則等待上下浮動幾 %（0＝每則一樣）", ("0", "5", "10", "15", "20", "30"), "10"),
    # 手機按「⚙️ 設定頁」才臨時開對外連線（panel_tunnel），沒人用就關
    "discord_panel_idle": ("手機開的設定頁，幾分鐘沒用就關掉連線", ("10", "30", "60", "120"), "30"),
    # 主動訊息、提醒、系統通知送哪邊（notify_route）
    # Discord 和手機 App 都送；App 沒開時和「Discord」一樣
    "notify_channel": ("主動訊息和通知送哪邊", ("Discord＋App", "Discord", "App"), "Discord＋App"),
    # Discord 的「輸入中…」約 10 秒就消失，答案還沒好就每隔幾秒續打一次，送出、出錯或到上限就停
    "discord_typing_every": ("輸入中：每隔幾秒續打一次", ("5", "6", "8", "9"), "8"),
    "discord_typing_max": ("輸入中：最多持續幾分鐘（0＝只打一次）", ("0", "5", "10", "15", "30"), "15"),
    # 數字的意思和 LINE 那組一樣（reply_pacing.SETTINGS 的 line_*）
    "discord_rp_timing": ("擬人節奏：等你講完再回", ("開", "關"), "開"),
    "discord_rp_profile": ("擬人節奏：等的習慣", ("快", "自然", "慢"), "自然"),
    "discord_rp_max": ("擬人節奏：連發最多等幾秒", ("6", "8", "10", "12", "15"), "10"),
    "discord_rp_parts": ("擬人節奏：最多合併幾則", ("3", "4", "6", "8"), "6"),
    "discord_rp_read_max": ("擬人節奏：已讀後最多等幾秒才回（聊得熱就快）", ("0", "2", "4", "6", "8"), "6"),
    "discord_rp_cps": ("擬人節奏：打字速度（每秒幾個字）", ("4", "6", "8", "10", "15"), "6"),
    "discord_rp_typing_pause": ("擬人節奏：看到你在打字就先等", ("開", "關"), "開"),
    "discord_rp_carry": ("被打斷時沒講完的留到下一輪", ("開", "關"), "開"),
    "discord_rp_typing_clean": ("最後一則送出後不留「輸入中」", ("開", "關"), "開"),
    "discord_rp_voice": ("語音用 Discord 原生語音訊息（失敗退回 m4a）", ("開", "關"), "開"),
    "discord_react": ("Discord：她可以自己選表情按在你的訊息上", ("開", "關"), "開"),
}
PACE_SETTINGS = ("discord_pace", "discord_pace_ms", "discord_pace_min", "discord_pace_max", "discord_pace_total",
                 "discord_pace_jitter")

SCHEMA = (
    f"""CREATE TABLE IF NOT EXISTS discord_routes (
        principal TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ({', '.join(f"'{role}'" for role in ROLES)})),
        channel_id TEXT NOT NULL,
        guild_id TEXT NOT NULL DEFAULT '',
        updated_at REAL NOT NULL,
        PRIMARY KEY (principal, role))""",
    """CREATE TABLE IF NOT EXISTS discord_pins (
        principal TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('status', 'settings')),
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (principal, kind))""",
    """CREATE TABLE IF NOT EXISTS discord_console_pins (
        principal TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('console')),
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (principal, kind))""",
    """CREATE TABLE IF NOT EXISTS discord_card_pins (
        principal TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('mood')),
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (principal, kind))""",
    """CREATE TABLE IF NOT EXISTS discord_webhooks (
        principal TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        webhook_id TEXT NOT NULL,
        token TEXT NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (principal, channel_id))""",
    """CREATE TABLE IF NOT EXISTS discord_cleanup (
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        tier TEXT NOT NULL CHECK (tier IN ('short', 'notice')),
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        dedupe TEXT NOT NULL DEFAULT '',
        count INTEGER NOT NULL DEFAULT 1,
        body TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (channel_id, message_id))""",
    """CREATE TABLE IF NOT EXISTS discord_pair_offers (
        nonce TEXT PRIMARY KEY,
        principal TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        guild_id TEXT NOT NULL,
        message_id TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        used INTEGER NOT NULL DEFAULT 0)""",
)


def migrate(db):
    with db:
        for statement in SCHEMA:
            db.execute(statement)


def snowflake(value):
    """Discord ID：17～20 位數字；其他一律不收。"""
    value = str(value or "").strip()
    return value if value.isdecimal() and 17 <= len(value) <= 20 else ""


# ---------- 頻道登記 ----------

def set_route(db, principal, role, channel_id, guild_id="", *, now=None):
    """登記某個角色的頻道。回傳錯誤字串或 ""。"""
    if role not in ROLES or not principal:
        return "不認得這個頻道角色。"
    channel_id, guild_id = snowflake(channel_id), snowflake(guild_id) if guild_id else ""
    if not channel_id:
        return "頻道 ID 要是 17～20 位數字（在 Discord 對頻道按右鍵「複製頻道 ID」）。"
    others = {r: v["channel_id"] for r, v in routes(db, principal).items() if r != role}
    migrate(db)
    with db:
        db.execute("""INSERT INTO discord_routes VALUES (?, ?, ?, ?, ?) ON CONFLICT(principal, role)
                      DO UPDATE SET channel_id=excluded.channel_id, guild_id=excluded.guild_id,
                      updated_at=excluded.updated_at""",
                   (principal, role, channel_id, guild_id, time.time() if now is None else now))
    return ""


def remove_route(db, principal, role):
    try:
        with db:
            db.execute("DELETE FROM discord_routes WHERE principal=? AND role=?", (principal, role))
    except sqlite3.Error:
        pass


def routes(db, principal):
    """{role: {"channel_id", "guild_id"}}；表還沒建就是空的。"""
    try:
        rows = db.execute("SELECT role, channel_id, guild_id FROM discord_routes WHERE principal=?",
                          (principal,)).fetchall()
    except sqlite3.Error:
        return {}
    return {row[0]: {"channel_id": row[1], "guild_id": row[2]} for row in rows}


def channel_of(db, principal, role):
    return (routes(db, principal).get(role) or {}).get("channel_id", "")


def learn_guild(db, principal, channel_id, guild_id):
    """收到登記過的頻道訊息時順便記下伺服器 ID（跳轉連結要用）；沒登記的頻道不記。"""
    guild_id = snowflake(guild_id)
    if not guild_id:
        return
    try:
        with db:
            db.execute("UPDATE discord_routes SET guild_id=? WHERE principal=? AND channel_id=? AND guild_id<>?",
                       (guild_id, principal, str(channel_id), guild_id))
    except sqlite3.Error:
        pass


def route_for(db, principal, kind, origin):
    """要送去哪個頻道：(channel_id, fallback)。
    chat → 原頻道（在哪說就回哪）。settings／notice → #設定；在 #設定 裡說的就留在 #設定；
    #設定 沒登記 → 退回原頻道（卡片、短回覆、通知都一樣），fallback=True（呼叫的人附一行 FALLBACK_NOTE）。"""
    origin = str(origin or "")
    if kind == "chat":
        return origin, False
    settings = (routes(db, principal).get("settings") or {}).get("channel_id", "")
    if settings:
        return settings, False
    return origin, True


def jump_link(db, principal, channel_id, message_id):
    """訊息跳轉連結；不知道伺服器 ID（DM 或還沒學到）就回空字串。"""
    guild = next((info["guild_id"] for info in routes(db, principal).values()
                  if info["channel_id"] == str(channel_id) and info["guild_id"]), "")
    if not guild or not str(message_id or "").isdecimal():
        return ""
    return f"https://discord.com/channels/{guild}/{channel_id}/{message_id}"


def channel_link(db, principal, channel_id):
    """頻道連結；不知道伺服器 ID（私訊、還沒學到）用 @me。不是頻道 ID 回空字串。"""
    if not str(channel_id or "").isdecimal():
        return ""
    guild = next((info["guild_id"] for info in routes(db, principal).values()
                  if info["channel_id"] == str(channel_id) and info["guild_id"]), "") or "@me"
    return f"https://discord.com/channels/{guild}/{channel_id}"


# ---------- 保留設定（設定頁） ----------

# 以前存過、現在選不到的值 → 現在的意思
RENAMED = {("notify_channel", "LINE"): "Discord", ("notify_channel", "兩邊都送"): "Discord"}


def setting(db, principal, name):
    import line_inner  # noqa: PLC0415 - 共用 inner_settings 表
    spec = SETTINGS[name]
    try:
        value = str(line_inner.setting(db, principal, name, spec[2]))
    except Exception:  # noqa: BLE001 - 讀不到就用預設
        value = spec[2]
    value = RENAMED.get((name, value), value)
    return value if value in spec[1] else spec[2]


def set_setting(db, principal, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = str(value if value is not None else "").strip().strip('"')
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, principal, name, value)
    return f"{SETTINGS[name][0].split('（')[0]}：{value}。"


def pacing(db, principal):
    """設定頁的分段節奏 → transport.Pacing；「關」回 None（泡泡照一則接一則馬上送）。讀不到就用預設。"""
    if setting(db, principal, "discord_pace") != "開":
        return None
    low = float(setting(db, principal, "discord_pace_min"))
    return transport.Pacing(ms_per_char=float(setting(db, principal, "discord_pace_ms")), min_s=low,
                            max_s=max(low, float(setting(db, principal, "discord_pace_max"))),
                            total_s=float(setting(db, principal, "discord_pace_total")),
                            jitter=float(setting(db, principal, "discord_pace_jitter")) / 100.0)


def typing_plan(db, principal):
    """(續打間隔秒, 最多持續秒)。讀不到就用預設（8 秒、15 分鐘）；0 分鐘＝只打一次。"""
    return (float(setting(db, principal, "discord_typing_every")),
            float(setting(db, principal, "discord_typing_max")) * 60)


def panel_settings(db, principal):
    return {name: setting(db, principal, name) for name in SETTINGS} | {
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items()}}


# ---------- 她按的表情 ----------
# 按不按、按哪個由她自己在回覆裡選（xl_react＋discord_human.HumanChannel）。原本看關鍵字、擲骰子、
# 冷卻和每日上限的規則已刪。
def is_excluded_reaction_room(db, principal, channel_id):
    """排除不該按表情的頻道：#設定，或 standby 開著的時候。"""
    cid = str(channel_id or "")
    who = str(principal or "")
    if not cid or not who:
        return True
    try:
        if db is not None:
            for kind in ROLES[1:]:
                room = channel_of(db, who, kind)
                if room and str(room) == cid:
                    return True
    except Exception:  # noqa: BLE001
        return True
    try:
        import line_deliver  # noqa: PLC0415
        if line_deliver.standby_on(who):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


# ---------- 清理記錄 ----------

def record(db, channel_id, message_id, tier, now=None, *, dedupe="", body=""):
    """記下 #設定 裡一則要自動刪的訊息（送出或收到時就記）。tier：short／notice。"""
    if tier not in TIERS or not str(message_id or "").isdecimal() or not str(channel_id or "").isdecimal():
        return
    now = time.time() if now is None else now
    migrate(db)
    with db:
        db.execute("""INSERT INTO discord_cleanup VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                      ON CONFLICT(channel_id, message_id) DO UPDATE SET tier=excluded.tier,
                      updated_at=excluded.updated_at""",
                   (str(channel_id), str(message_id), tier, now, now, dedupe, body[:1900]))


def recent_notice(db, channel_id, dedupe, now=None):
    """同一種錯誤 1 小時內已經發過：回 (message_id, count, body)；沒有回 None。"""
    if not dedupe:
        return None
    now = time.time() if now is None else now
    try:
        row = db.execute("""SELECT message_id, count, body FROM discord_cleanup WHERE channel_id=? AND dedupe=?
                            AND updated_at>=? ORDER BY updated_at DESC LIMIT 1""",
                         (str(channel_id), dedupe, now - MERGE_WINDOW)).fetchone()
    except sqlite3.Error:
        return None
    return (row[0], row[1], row[2]) if row else None


def bump(db, channel_id, message_id, now=None):
    now = time.time() if now is None else now
    with db:
        db.execute("UPDATE discord_cleanup SET count=count+1, updated_at=? WHERE channel_id=? AND message_id=?",
                   (now, str(channel_id), str(message_id)))


def forget(db, channel_id, message_id):
    try:
        with db:
            db.execute("DELETE FROM discord_cleanup WHERE channel_id=? AND message_id=?",
                       (str(channel_id), str(message_id)))
    except sqlite3.Error:
        pass


def merged_text(body, count, now):
    stamp = datetime.datetime.fromtimestamp(now, TAIPEI).strftime("%H:%M")
    return f"{body}\n（又發生 {count - 1} 次，最後一次 {stamp}）"


def pinned_ids(db, principal):
    try:
        out = {row[0] for row in db.execute("SELECT message_id FROM discord_pins WHERE principal=?", (principal,))}
    except sqlite3.Error:
        return set()
    try:
        out |= {row[0] for row in db.execute("SELECT message_id FROM discord_console_pins WHERE principal=?",
                                             (principal,))}
    except sqlite3.Error:
        pass  # 還沒有控制台的表（舊 DB、沒 migrate）：只看原本那張
    return out


def due(db, principal, now=None):
    """到期要刪的記錄：[(channel_id, message_id)]。只看 #設定 那個頻道；釘選的不算；0＝那一級不刪。"""
    now = time.time() if now is None else now
    settings = channel_of(db, principal, "settings")
    if not settings:
        return []
    keep = pinned_ids(db, principal)
    limits = {"short": int(setting(db, principal, "discord_short_minutes")) * 60,
              "notice": int(setting(db, principal, "discord_notice_days")) * 86400}
    out = []
    try:
        rows = db.execute("SELECT channel_id, message_id, tier, updated_at FROM discord_cleanup WHERE channel_id=?",
                          (settings,)).fetchall()
    except sqlite3.Error:
        return []
    for channel_id, message_id, tier, updated_at in rows:
        limit = limits.get(tier, 0)
        if limit > 0 and updated_at <= now - limit and message_id not in keep:
            out.append((channel_id, message_id))
    return out


async def delete_message(tp, http, channel_id, message_id):
    """刪一則；回傳 HTTP 狀態碼（429 已在 transport.request 照 retry_after 等過）。"""
    url = f"{transport.DISCORD_API}/channels/{channel_id}/messages/{message_id}"
    response = await tp.request(http, "DELETE", url, timeout=15)
    return response.status_code


async def live_pins(tp, http, channel_id):
    """Discord 上這個頻道現在釘選的訊息 ID（含他手動釘的）；讀不到回 None。
    GET /channels/{id}/pins 回訊息陣列；新版 /messages/pins 的 {"items":[{"message":…}]} 也認。"""
    url = f"{transport.DISCORD_API}/channels/{channel_id}/pins"
    try:
        response = await tp.request(http, "GET", url, timeout=15)
        if response.status_code >= 300:
            return None
        data = response.json()
    except Exception:  # noqa: BLE001 - 連不上、不是 JSON：當讀不到
        return None
    if isinstance(data, dict):  # 新版 GET /channels/{id}/messages/pins 的格式；沒有 items 就當讀不到
        if not isinstance(data.get("items"), list) or data.get("has_more"):
            return None  # 只拿到一部分釘選：不確定哪些被釘，整輪跳過
        data = [item.get("message") for item in data["items"] if isinstance(item, dict)]
    if not isinstance(data, list):
        return None
    return {str(item.get("id")) for item in data if isinstance(item, dict) and item.get("id")}


async def cleanup(db, http, tp, principal, now=None):
    """跑一次清理：到期的刪掉；成功或 404（已經不在）清掉記錄；403（沒權限）也清掉免得每小時重試；
    其他錯誤留著下一輪再試。回傳刪掉（含已不在）的則數。"""
    if not tp.enabled:
        return 0
    items = due(db, principal, now)
    if not items:
        return 0
    pinned = {}
    for channel_id in {channel for channel, _ in items}:
        pinned[channel_id] = await live_pins(tp, http, channel_id)
        if pinned[channel_id] is None:  # 讀不到 Discord 上的釘選：整輪跳過（寧可不刪，也不刪到他手動釘的）
            LOG.info("discord cleanup round skipped (pins unreadable)")
            return 0
    removed = 0
    for channel_id, message_id in items:
        if message_id in pinned[channel_id]:
            continue  # 他手動釘選的：不刪，記錄留著（取消釘選後照原本的時間清）
        try:
            code = await delete_message(tp, http, channel_id, message_id)
        except Exception as exc:  # noqa: BLE001 - 連不上：下一輪再試
            LOG.info("discord cleanup skipped (%s)", type(exc).__name__)
            continue
        if code < 300 or code in (403, 404):
            forget(db, channel_id, message_id)
            removed += code != 403
        else:
            LOG.info("discord cleanup kept (%s)", code)
    return removed


async def delete_now(tp, http, channel_id, message_id):
    """/pair 那則：處理完馬上刪一次；刪不掉只記 log，不重試、不進清理表。"""
    if not tp.enabled or not str(message_id or "").isdecimal() or not str(channel_id or "").isdecimal():
        return False
    try:
        code = await delete_message(tp, http, channel_id, message_id)
    except Exception as exc:  # noqa: BLE001
        LOG.info("discord pair message not deleted (%s)", type(exc).__name__)
        return False
    if code >= 300 and code != 404:
        LOG.info("discord pair message not deleted (%s)", code)
        return False
    return True


# ---------- 釘選的狀態欄、設定卡 ----------

def _pins(kind):
    return PIN_TABLES.get(kind, "discord_pins")


def pin_of(db, principal, kind):
    try:
        row = db.execute(f"SELECT channel_id, message_id FROM {_pins(kind)} WHERE principal=? AND kind=?",
                         (principal, kind)).fetchone()
    except sqlite3.Error:
        return None
    return (row[0], row[1]) if row else None


def pin_age(db, principal, kind, now=None):
    """釘選訊息多久沒改了（秒）；沒有記錄回 None。"""
    now = time.time() if now is None else now
    try:
        row = db.execute(f"SELECT updated_at FROM {_pins(kind)} WHERE principal=? AND kind=?",
                         (principal, kind)).fetchone()
    except sqlite3.Error:
        return None
    return now - float(row[0]) if row and row[0] is not None else None


def save_pin(db, principal, kind, channel_id, message_id, now=None):
    migrate(db)
    with db:
        db.execute(f"""INSERT INTO {_pins(kind)} VALUES (?, ?, ?, ?, ?) ON CONFLICT(principal, kind)
                      DO UPDATE SET channel_id=excluded.channel_id, message_id=excluded.message_id,
                      updated_at=excluded.updated_at""",
                   (principal, kind, str(channel_id), str(message_id), time.time() if now is None else now))


def alert(name, now=None):
    """記一個要讓人看到的 Discord 問題（例如 403 被拒）；回傳這一小時內是不是第一次（要不要發提醒）。"""
    now = time.time() if now is None else now
    first = now - ALERTS.get(name, float("-inf")) > ALERT_KEEP
    ALERTS[name] = now
    return first


def clear_alert(name):
    ALERTS.pop(name, None)


def alerts():
    """/health 用：目前掛著的警示名稱（排序過）。"""
    return sorted(ALERTS)


async def upsert_card(db, http, tp, principal, kind, channel_id, payload, now=None):
    """心情和狀態卡這種不釘選的卡，記下訊息 ID，再按就原地編輯（PATCH）；不見了（404）或換了頻道才重發。
    被拒（403 之類）不再默默只記 info：記 warning、掛 /health 警示。回傳 (訊息 ID, 是不是新發的)；失敗回 ("", False)。"""
    if kind not in CARD_KINDS or not tp.enabled or not str(channel_id or "").isdecimal():
        return "", False
    current = pin_of(db, principal, kind)
    if current and current[0] == str(channel_id):
        response = await tp.patch_message(http, channel_id, current[1], payload)
        if response.status_code < 300:
            save_pin(db, principal, kind, channel_id, current[1], now)
            clear_alert("card_rejected")
            return current[1], False
        if response.status_code != 404:
            LOG.warning("discord %s card edit rejected (%s)", kind, response.status_code)
            alert("card_rejected", now)
            return "", False
    response = await tp.post_message(http, channel_id, payload)
    if response.status_code >= 300:
        LOG.warning("discord %s card post rejected (%s)", kind, response.status_code)
        alert("card_rejected", now)
        return "", False
    message_id = tp.message_id(response)
    if not message_id:
        return "", False
    save_pin(db, principal, kind, channel_id, message_id, now)
    clear_alert("card_rejected")
    return message_id, True


async def upsert_pin(db, http, tp, principal, kind, channel_id, body, title, *, buttons=(), now=None,
                     embed=False, selects=()):
    """狀態欄／設定卡／控制台：已經有就原地編輯（PATCH）；不見了（404）或換了頻道就重發一則、釘選、更新 DB。
    embed／selects：卡片畫成 embed，模型清單這類放 select menu。回傳訊息 ID（失敗回空字串）。"""
    if kind not in PIN_KINDS or not tp.enabled or not str(channel_id or "").isdecimal():
        return ""
    parts = tp.messages(body, title, buttons=buttons, embed=embed, selects=selects)
    payload = dict(parts[0][0])
    if len(parts) > 1:  # 太長被切成幾則：釘選只能一則，文字用第一則、按鈕接最後一則的
        payload["content"] = (payload.get("content") or "").rstrip() + "\n…"
        payload["components"] = parts[-1][0].get("components") or []
    payload.setdefault("content", "")
    payload.setdefault("components", [])
    current = pin_of(db, principal, kind)
    if current and current[0] == str(channel_id):
        response = await tp.patch_message(http, channel_id, current[1], payload)
        if response.status_code < 300:
            transport._remember(current[1], str(channel_id), payload.get("components"), True)
            save_pin(db, principal, kind, channel_id, current[1], now)  # 記下更新時間（設定卡閒置判斷用）
            return current[1]
        if response.status_code != 404:
            LOG.warning("discord pin edit rejected (%s)", response.status_code)
            alert("pin_rejected", now)
            return ""
    response = await tp.post_message(http, channel_id, payload)
    if response.status_code >= 300:
        LOG.warning("discord pin post rejected (%s)", response.status_code)
        alert("pin_rejected", now)
        return ""
    message_id = tp.message_id(response)
    if not message_id:
        return ""
    transport._remember(message_id, str(channel_id), payload.get("components"), True)
    pinned = await tp.request(http, "PUT", f"{transport.DISCORD_API}/channels/{channel_id}/pins/{message_id}",
                              timeout=15)
    if pinned.status_code >= 300:
        # 釘不上（403＝沒有「釘選訊息」權限）以前只記 info，他不會知道要手動釘：發一句提醒、掛警示
        LOG.warning("discord pin rejected (%s)", pinned.status_code)
        if alert("pin_forbidden" if pinned.status_code == 403 else "pin_rejected", now):
            note = await tp.post_message(http, channel_id, {"content": PIN_FORBIDDEN if pinned.status_code == 403 else
                                                            f"⚠️ 上面這張卡沒釘上（{pinned.status_code}），請手動釘選它。",
                                                            "allowed_mentions": {"parse": []}})
            if note.status_code < 300:
                record(db, channel_id, tp.message_id(note), "notice", now)
    else:
        clear_alert("pin_forbidden")
        clear_alert("pin_rejected")
    save_pin(db, principal, kind, channel_id, message_id, now)
    return message_id


def principals(db):
    """登記過頻道的主人（清理工作、釘選卡更新用）。"""
    try:
        return [row[0] for row in db.execute("SELECT DISTINCT principal FROM discord_routes ORDER BY principal")]
    except sqlite3.Error:
        return []


# ---------- 文案 ----------

COPY = (  # (舊, 新)：Discord 收到的字換成 #設定 按鈕的說法
    ("聊天室下方的選單", "#設定 的按鈕"),
    ("「☰ 功能」", "#設定 的按鈕"),
)
def command_names():
    """line_menu 真的有的指令名（白名單、主選單那些），長的在前（/models 先於 /model）。"""
    import line_menu  # noqa: PLC0415
    names = {str(command).split()[0] for command in
             tuple(line_menu.CONTROL_COMMANDS) + tuple(line_menu.PANEL_COMMANDS)
             if str(command).startswith("/")}
    return sorted(names, key=lambda name: (-len(name), name))


def command_hints():
    """「傳 /指令」的提示改成按鈕。只認 line_menu 有的指令名，後面不能緊接字母、數字、/、.、-
    （「/usr/bin/python3」「/models.json」這類不會被改）。只套系統固定文案，不套模型、DSH 的答案。"""
    def hint(names):
        alternatives = "|".join(re.escape(name) for name in names)
        return re.compile(rf"(?:請)?(?:傳|打|輸入) (?:{alternatives})(?![\w/.-])(?: [^。\n）]*)?")
    names = command_names()
    return ((hint([name for name in names if name in ("/models", "/model")]), "按 #設定 的「她的大腦」"),
            (hint(names), "按 #設定 的按鈕"))


COMMAND_HINTS = command_hints()


def copy(text):
    """送到 Discord 的系統固定文案（卡片、說明、設定的短回覆）：把「傳 /指令」換成按鈕說法。
    模型和 DSH 的答案不經過這裡（不然答案裡的路徑、程式碼會被改掉）。不是字串就原樣回。"""
    if not isinstance(text, str) or not text:
        return text
    out = text
    for old, new in COPY:
        out = out.replace(old, new)
    for pattern, new in COMMAND_HINTS:
        out = pattern.sub(new, out)
    if out == text:
        return text  # 沒改：保留原本的字串子類別（Suggested 等帶著按鈕、泡泡設定）
    try:
        clone = type(text)(out)
        clone.__dict__.update(getattr(text, "__dict__", {}))
        return clone
    except Exception:  # noqa: BLE001 - 子類別建不出來就給一般字串
        return out


def help_text():
    """Discord 的使用說明：同一份 LINE 說明，入口改成 #設定 的按鈕，不提指令。"""
    import line_menu  # noqa: PLC0415
    text = line_menu.help_text()
    text = text.replace("平常不用打指令：聊天室下方的選單、每則回覆下面的「☰ 功能」都點得到全部功能。",
                        "平常不用打指令：全部功能都在 #設定 的按鈕上（釘選的那張卡）。")
    text = re.sub(r"原本的指令（[^）]*）都保留當備用。", "", text)
    return copy(text).rstrip()


# ---------- 按鈕配對（設定頁「配對 Discord」→ #設定 的「確認配對」卡） ----------

def save_offer(db, nonce, principal, channel_id, guild_id, message_id="", now=None):
    """記下一張配對卡；同時把同一個主人還沒用掉的舊卡作廢（一次只有一張有效）。"""
    migrate(db)
    now = time.time() if now is None else now
    with db:
        db.execute("UPDATE discord_pair_offers SET used=1 WHERE principal=? AND used=0", (principal,))
        db.execute("INSERT INTO discord_pair_offers VALUES (?, ?, ?, ?, ?, ?, 0)",
                   (nonce, principal, str(channel_id), str(guild_id), str(message_id), now))


def offer_message(db, nonce, message_id):
    with db:
        db.execute("UPDATE discord_pair_offers SET message_id=? WHERE nonce=?", (str(message_id), nonce))


def clear_offers(db):
    try:
        with db:
            db.execute("UPDATE discord_pair_offers SET used=1 WHERE used=0")
    except sqlite3.Error:
        pass


def open_offer(db, now=None):
    """還有效（沒用掉、沒過期）的配對卡：(channel_id, message_id) 或 None。"""
    now = time.time() if now is None else now
    try:
        row = db.execute("""SELECT channel_id, message_id FROM discord_pair_offers WHERE used=0 AND created_at>?
                            ORDER BY created_at DESC LIMIT 1""", (now - PAIR_TTL,)).fetchone()
    except sqlite3.Error:
        return None
    return (row[0], row[1]) if row else None


def claim_offer(db, message_id, nonce, channel_id, guild_id, now=None, *, consume=True):
    """按了「確認配對」：回 ok／expired／used／wrong／none。consume=False 只檢查、不把卡用掉
    （先確認按的人是伺服器擁有者，再 consume=True 真的認領）。
    wrong：nonce 對不上（compare_digest）、不在登記的 #設定、不在同一個伺服器 → 呼叫的人不回應。
    expired／used：卡片原地改成「已失效」。ok：這次按下的人成為主人（同一張卡只會成功一次）。"""
    now = time.time() if now is None else now
    try:
        row = db.execute("""SELECT nonce, principal, channel_id, guild_id, created_at, used
                            FROM discord_pair_offers WHERE message_id=? AND message_id<>''""",
                         (str(message_id or ""),)).fetchone()
    except sqlite3.Error:
        return "none", None
    if not row:
        return "none", None
    saved, principal, channel, guild, created_at, used = row
    if not hmac.compare_digest(str(nonce or "").encode(), saved.encode()):
        return "wrong", None
    settings = routes(db, principal).get("settings") or {}
    if str(channel_id) != channel or settings.get("channel_id") != channel:
        return "wrong", None
    if not guild or str(guild_id or "") != guild:
        return "wrong", None
    if used:
        return "used", None
    if now - created_at > PAIR_TTL:
        with db:
            db.execute("UPDATE discord_pair_offers SET used=1 WHERE nonce=?", (saved,))
        return "expired", None
    if not consume:
        return "ok", principal
    with db:
        taken = db.execute("UPDATE discord_pair_offers SET used=1 WHERE nonce=? AND used=0", (saved,)).rowcount
    return ("ok", principal) if taken == 1 else ("used", None)


# ---------- 記憶面板 ----------
# 和網頁設定頁、桌寵設定窗口（右鍵「記憶管理」）同一組動作，但 Discord 不開 memory_del（見下）：memory_edit／
# memory_invalid／memory_undo／memory_held_keep／memory_held_drop／remember，真的做一律走 line_web_panel.act
# （app.discord_memory），這裡只解析按鈕指令、畫卡片。修改、失效、丟掉、還原先問一次（照網頁的 data-ask 文字）。
# 「記住」原本就有（#設定 控制台「🧠 記住」跳輸入框 → /memory remember），這裡不重做。
# 「刪除」（memory_del → app.forget → line_memory._write delete，reason deleted:panel）
# 14 天後夜間 line_nightly.purge_trash 會真的清掉原文；所以 Discord 不開刪除，
# 只給「失效」（invalid:panel：原文留著、不會被清、可從變更紀錄還原）。打 /memory del 會看到說明卡。
MEMORY_OPS = {"edit": "memory_edit", "invalid": "memory_invalid", "undo": "memory_undo",
              "keep": "memory_held_keep", "drop": "memory_held_drop"}
MEMORY_OFF = ("del",)  # 認得、但 Discord 不做
MEMORY_ASK = {"invalid": f"標成失效？{HER}不會再當成現在的事，問以前的事時才會想起（原文留著，可以還原）。",
              "drop": "丟掉這條待確認的記憶？", "undo": "確定還原這筆變更？",
              "edit": "確定把這條記憶改成新的內容？（舊的內容會留在「最近的記憶變更」，可以還原）"}
MEMORY_VIEWS = {"manage": "manage", "管理": "manage", "forget": "manage", "忘記": "manage", "刪除": "manage",
                "pick": "pick", "held": "held", "hpick": "hpick", "changes": "changes"}
MEMORY_OK = "ok"
MEMORY_ROWS = 25  # Discord 一個 select 最多 25 個選項
MEMORY_HOME = "/memory manage"


def memory_step(argument):
    """「/memory <動作> <編號> [ok｜新的內容｜ok 新的內容]」→ {sub, ident, rest, ok}；
    不是面板動作回 None（交回原本的 memory_panel）。修改的確認按鈕送「edit <編號> ok <新的內容>」。"""
    sub, _, tail = str(argument or "").strip().partition(" ")
    sub = MEMORY_VIEWS.get(sub.casefold(), sub.casefold())
    if sub not in MEMORY_OPS and sub not in MEMORY_OFF and sub not in MEMORY_VIEWS.values():
        return None
    ident, _, rest = tail.strip().partition(" ")
    rest = rest.strip()
    if sub == "edit":
        head, _, body = rest.partition(" ")
        if head == MEMORY_OK and body.strip():
            return {"sub": sub, "ident": ident, "rest": body.strip(), "ok": True}
        return {"sub": sub, "ident": ident, "rest": rest, "ok": False}
    return {"sub": sub, "ident": ident, "rest": rest, "ok": rest == MEMORY_OK}


def _clip(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _memory_card(title, lines=(), rows=(), buttons=()):
    """LINE flex 樣子的卡（Discord 由 transport.card_parts／card_select 畫成 embed＋select＋按鈕）。"""
    import line_menu  # noqa: PLC0415
    body = [{"type": "text", "text": title, "size": "lg", "weight": "bold", "wrap": True}]
    body += [{"type": "text", "text": str(line), "size": "sm", "wrap": True} for line in lines if line]
    for label, command in list(rows)[:MEMORY_ROWS]:
        body.append({"type": "box", "layout": "vertical", "action": line_menu.postback("選這條", command),
                     "contents": [{"type": "text", "text": _clip(label, 95), "size": "sm", "wrap": True}]})
    bubble = {"type": "bubble", "body": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": body}}
    if buttons:
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
            {"type": "button", "height": "sm", "style": "secondary", "action": line_menu.postback(label, command)}
            for label, command in buttons]}
    return {"type": "flex", "altText": title, "contents": bubble}


def _find_memory(items, ident):
    """編號（前 8 碼）→ 那條記憶；找不到或撞號回 None。"""
    ident = str(ident or "").strip()
    found = [item for item in items if ident and str(item.get("id") or "").startswith(ident)]
    return found[0] if len(found) == 1 else None


def _find_by_id(rows, ident):
    return next((row for row in rows if str(row.get("id")) == str(ident or "").strip()), None)


def memory_plan(step, data):
    """step（memory_step）＋資料（items＝line_memview.view 的 items、held、events＝memory_events）→
    ("show", 卡片) 或 ("do", line_web_panel 的 op, value)。只看資料、不寫任何東西。"""
    items, held, events = data.get("items") or [], data.get("held") or [], data.get("events") or []
    undoable = [event for event in events if event.get("undo")]
    sub, ident = step["sub"], step["ident"]
    back = ("↩ 記憶管理", MEMORY_HOME)
    if sub == "manage":
        rows = [(item.get("text"), f"/memory pick {str(item.get('id'))[:8]}") for item in items[:MEMORY_ROWS]]
        return "show", _memory_card(
            "🛠 記憶管理", [f"共 {len(items)} 條；下拉選一條就能修改或標失效。" if items else "還沒有記憶。"],
            rows, [(f"待確認（{len(held)}）", "/memory held"), (f"最近變更（{len(undoable)}）", "/memory changes"),
                   ("🧠 記住內容", "/memory remember")])
    if sub in ("pick", "edit", "invalid", "del"):
        item = _find_memory(items, ident)
        if not item:
            return "show", _memory_card("找不到這條記憶", ["可能已經刪掉或改過了。"], buttons=[back])
        short = str(item.get("id"))[:8]
        if sub == "pick":
            meta = "・".join(x for x in (item.get("kind"), item.get("since") and f"記於 {item['since']}") if x)
            return "show", _memory_card("這條記憶", [item.get("text"), meta], buttons=[
                ("✏️ 修改", f"/memory edit {short}"), ("失效", f"/memory invalid {short}"), back])
        if sub == "del":  # Discord 不刪，改給失效
            return "show", _memory_card("Discord 不提供刪除", [
                item.get("text"), f"刪除 14 天後原文會被清掉；改用「失效」：{HER}不再當成現在的事，原文留著，隨時可以還原。"],
                buttons=[("失效", f"/memory invalid {short}"), back])
        if sub == "edit":
            if not step["rest"]:
                return "show", _memory_card("修改這條記憶", [
                    item.get("text"), f"把新的內容接在後面送出，例如：/memory edit {short} 我不吃香菜"],
                    buttons=[back])
            if not step["ok"]:  # 和刪除／失效一樣先問一次
                return "show", _memory_card(MEMORY_ASK["edit"], [f"原本：{item.get('text')}", f"改成：{step['rest']}"],
                                            buttons=[("確定", f"/memory edit {short} {MEMORY_OK} {step['rest']}"),
                                                     ("取消", f"/memory pick {short}")])
            return "do", MEMORY_OPS["edit"], {"id": item["id"], "text": step["rest"]}
        if not step["ok"]:
            return "show", _memory_card(MEMORY_ASK[sub], [item.get("text")], buttons=[
                ("確定", f"/memory {sub} {short} {MEMORY_OK}"), ("取消", f"/memory pick {short}")])
        return "do", MEMORY_OPS[sub], item["id"]
    if sub == "held":
        rows = [(f"{row.get('text')}（{row.get('reason')}）", f"/memory hpick {row.get('id')}") for row in held]
        return "show", _memory_card("待確認的新記憶", [f"{len(held)} 條；選一條看了再決定記下或丟掉。" if held else "沒有"],
                                    rows, [back])
    if sub in ("hpick", "keep", "drop"):
        row = _find_by_id(held, ident)
        if not row:
            return "show", _memory_card("找不到這條", ["可能已經處理過了。"], buttons=[back])
        if sub == "hpick":
            quote = f"他說：「{row.get('quote')}」" if row.get("quote") else ""
            return "show", _memory_card("待確認的新記憶", [
                row.get("text"), f"{row.get('reason')}・{row.get('at') or ''}", quote], buttons=[
                ("記下", f"/memory keep {row['id']}"), ("丟掉", f"/memory drop {row['id']}"), back])
        if sub == "drop" and not step["ok"]:
            return "show", _memory_card(MEMORY_ASK["drop"], [row.get("text")], buttons=[
                ("確定", f"/memory drop {row['id']} {MEMORY_OK}"), ("取消", f"/memory hpick {row['id']}")])
        return "do", MEMORY_OPS[sub], row["id"]
    if sub == "changes":
        rows = [(f"{event.get('when')}・{event.get('label')}：{event.get('text')}", f"/memory undo {event.get('id')}")
                for event in undoable]
        return "show", _memory_card("最近的記憶變更（可還原）", [] if rows else ["沒有可以還原的變更。"], rows, [back])
    # sub == "undo"
    event = _find_by_id(undoable, ident)
    if not event:
        return "show", _memory_card("找不到這筆變更", ["可能已經還原過了。"], buttons=[back])
    if not step["ok"]:
        return "show", _memory_card(MEMORY_ASK["undo"], [f"{event.get('label')}：{event.get('text')}"], buttons=[
            ("確定", f"/memory undo {event['id']} {MEMORY_OK}"), ("取消", "/memory changes")])
    return "do", MEMORY_OPS["undo"], int(event["id"])


def memory_done(result):
    """動作做完：結果一句＋回記憶管理的按鈕。"""
    return _memory_card("🛠 記憶管理", [result if isinstance(result, str) and result else "做好了。"],
                        buttons=[("↩ 記憶管理", MEMORY_HOME)])


def memory_entry(card):
    """原本的 /memory 卡（line_menu.memory_card）在 Discord 多一顆「🛠 管理記憶」；LINE 不加（LINE 不提供刪除）。"""
    import copy as copy_  # noqa: PLC0415
    import line_menu  # noqa: PLC0415
    if not isinstance(card, dict):
        return card
    out = copy_.deepcopy(card)
    footer = (out.get("contents") or {}).get("footer")
    if isinstance(footer, dict) and isinstance(footer.get("contents"), list):
        footer["contents"].append({"type": "button", "height": "sm", "style": "secondary",
                                   "action": line_menu.postback("🛠 管理記憶", MEMORY_HOME)})
    return out

