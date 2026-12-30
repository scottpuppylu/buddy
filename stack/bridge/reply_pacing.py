"""擬人送出節奏：等多久才回、偶爾只回一兩個字、引用回覆、被打斷時留到下一輪。

全部做成「一條時間線」，不是一項一項疊上去：
- 收集（生成前）：最後一則進來後等 settle 秒，沒有新的才開始想。settle 照 MaiBot 的分情境防抖
  （聊得熱多等、同一人接著傳再等）＋ 他傳訊息的節奏；他講完沒不從字猜（那時她還沒看到這句）；Discord 看到他在打字（typing 事件，zo-discord）就先等，10 秒沒動靜才繼續。
  上限：從第一則算最多等 max 秒、最多併幾則／1600 字（dafeiyu-qqbot）。
- 送出（生成後）：第一則最早在「讀完（已讀延遲，dsh-im-humanize：聊得熱就快）＋打完第一則（anima-bots 的打字
  時間）」之後送；模型已經花掉的時間直接抵掉，所以模型慢的時候不會再多等。
- 關掉時：每則各自回。
  預設都開。

Discord 和 App 的節奏設定在 discord_routes.SETTINGS 的 discord_rp_*；「引用回覆」和細部常數在這裡。出處見 stack/third_party/NOTICES.md。
這裡只放邏輯和設定讀寫；排隊、送訊息還是 app.py／transport.py 的事。
"""
import collections
import math
import random
import re
import time
from dataclasses import dataclass

SETTINGS = {
    # 引用回覆（MaiBot private_quote_probability）；Discord 用 message_reference
    "quote_reply": ("偶爾引用他那一則再回", ("on", "off"), "on"),
    "quote_level": ("引用回覆多常", ("normal", "often"), "normal"),
}
PROFILE_LABELS = {"fast": "快", "natural": "自然", "steady": "慢"}
LEVEL_LABELS = {"normal": "一般", "often": "常常"}

# MaiBot WAIT_PROFILES（秒）：(安靜時的新一輪, 聊得熱時的新一輪, 同一個人接著傳)；私聊用不到「別人插話」那格
PROFILES = {"fast": (1.0, 3.0, 1.0), "natural": (2.0, 5.0, 2.0), "steady": (4.0, 7.0, 4.0)}
ACTIVE_WINDOW = 30.0      # MaiBot QUIET_THRESHOLD：新一輪的前一則在 30 秒內＝聊得熱
RHYTHM_FACTOR, RHYTHM_CAP = 1.4, 2.5  # anima-bots：照他傳訊息的平均間隔 ×1.4，最多 base×2.5
TYPING_IDLE = 10.0        # zo-discord _TYPING_TIMEOUT：最後一次 typing 後 10 秒沒新的就不再等
TYPING_CAP_FACTOR = 2.0   # 自己加的：他一直在打字，最多等到 max×2（不然他打很久就一直不回）
MAX_CHARS = 1600          # dafeiyu-qqbot MAX_CHARS：合併到這麼長就不再等
POLL = 0.25               # 收集時多久看一次（新訊息、typing）
FLOOR_CAP = 15.0          # 送出前最多再等幾秒（讀＋打字扣掉模型時間後）

BASE_PROFILES = dict(PROFILES)  # 設定 pace_wait_scale 乘在這份上（PROFILES 是乘完的）

# 上面這些常數搬進設定（預設＝原本的值；出處見 NOTICES「reply_pacing 常數」）。
# 之後搬家只要帶走 TUNING 這張表和 tune()。
# 名稱: (標籤, 選項, 預設, 模組常數, 型別)
TUNING = {
    "pace_wait_scale": ("節奏：三種等的習慣（快／自然／慢）整體乘幾倍", ("0.5", "0.75", "1", "1.25", "1.5"), "1",
                        "PROFILES", float),
    "pace_active_window": ("節奏：前一則在幾秒內算「聊得熱」", ("15", "30", "45", "60"), "30", "ACTIVE_WINDOW", float),
    "pace_rhythm_factor": ("節奏：照你傳訊息的平均間隔乘幾倍", ("1", "1.2", "1.4", "1.8"), "1.4", "RHYTHM_FACTOR", float),
    "pace_rhythm_cap": ("節奏：照節奏最多等基本的幾倍", ("1.5", "2", "2.5", "3"), "2.5", "RHYTHM_CAP", float),
    "pace_typing_idle": ("節奏：你停止打字幾秒後就不再等", ("5", "8", "10", "15"), "10", "TYPING_IDLE", float),
    "pace_typing_cap": ("節奏：你一直在打字，最多等到上限的幾倍", ("1.5", "2", "3"), "2", "TYPING_CAP_FACTOR", float),
    "pace_max_chars": ("節奏：併到幾個字就不再等", ("800", "1200", "1600", "2400"), "1600", "MAX_CHARS", int),
    "pace_poll": ("節奏：等的時候多久看一次（秒）", ("0.1", "0.25", "0.5"), "0.25", "POLL", float),
    "pace_floor_cap": ("節奏：送出前最多再等幾秒（讀＋打字）", ("8", "10", "15", "20"), "15", "FLOOR_CAP", float),
}
TUNING_HINTS = {
    "pace_wait_scale": "安靜時、聊得熱時、同一人接著傳各等多久；1＝原本",
    "pace_active_window": "這麼久沒說話就當作安靜下來；也用來判斷「隔太久的兩則不併」",
    "pace_rhythm_factor": "他傳得慢就多等一點",
    "pace_rhythm_cap": "照節奏等最多到基本的幾倍",
    "pace_typing_idle": "Discord 看得到他在打字；停下來這麼久就當作打完了",
    "pace_typing_cap": "他打很久也不會一直不回",
    "pace_max_chars": "併起來超過這個字數就先回；連續幾則合併時也用這個",
    "pace_poll": "越小越即時、越耗一點點 CPU",
    "pace_floor_cap": "模型已經花掉的時間會抵掉；這是最多再等的上限",
}
SETTINGS.update({name: spec[:3] for name, spec in TUNING.items()})


def tune(db, sender):
    """把設定頁的節奏常數套到模組（plan() 每次讀；和 line_style.apply_guards 同一個做法）。讀不到就維持原值。"""
    values = {}
    for name, (_label, _choices, default, attr, cast) in TUNING.items():
        try:
            raw = setting(db, sender, name) if db is not None else default
            values[attr] = cast(float(raw)) if cast is int else cast(raw)
        except Exception:  # noqa: BLE001 - 設定壞了：照原值
            values[attr] = cast(float(default)) if cast is int else cast(default)
    scale = values.pop("PROFILES")
    globals()["PROFILES"] = {k: tuple(round(v * scale, 3) for v in waits) for k, waits in BASE_PROFILES.items()}
    globals().update(values)
    return values | {"PROFILES": PROFILES}


# dsh-im-humanize 已讀延遲（秒）：聊得熱就快
READ_MIN = 1.0
FAST_REPLY, FAST_WINDOW, MIN_WINDOW, FULL_WINDOW = 1.0, 60.0, 120.0, 300.0
# anima-bots 打字時間：每個字的「按鍵數」權重、上下限
TYPE_MIN, TYPE_MAX = 0.7, 9.0
_PUNCT = re.compile(r"[\s，。、！？!?,.;；:：~～…「」『』（）()\-—]")
_LATIN = re.compile(r"[A-Za-z0-9]")

CARRY_TTL = 15 * 60       # 被打斷沒說完的話留多久（15 分鐘後就不帶了）
# anima-bots interrupt note（簡轉繁台灣用語）
CARRY_NOTE = ("你剛才話說到一半，他又傳了訊息，你本來還想說：「{text}」。先回應他新傳的；沒說完的話還合適就自然地帶上，"
              "不合適就算了，別原樣重複。")

RNG = random.Random()
OUT_AT = {}               # (通道, 對象) → 她最後一次送完回覆的時間（time.time）。Discord 對象＝頻道 ID，App＝"app"，LINE＝sender
TYPING_AT = {}            # Discord 頻道 ID → 主人最後一次 typing 的時間
TURNS = {}                # (通道, event_id) → Turn：收集完的時間、讀的延遲、打字速度（送出時算第一則什麼時候送）
CARRY = {}                # (通道, sender) → (沒講完的句子, 時間)
HELD = collections.OrderedDict()  # event_id → 送第一則前等了幾秒（held／took）
TURN_KEEP = 200


@dataclass(frozen=True)
class Plan:
    """一個通道的節奏設定（讀設定頁來的）。"""
    quiet: float
    active: float
    same: float
    max_wait: float
    parts: int
    read_max: float
    cps: float
    typing_pause: bool = False


@dataclass(frozen=True)
class Turn:
    started_at: float     # 收集完、開始想的時間
    latest_at: float      # 最後一則進來的時間
    read: float           # 已讀延遲
    cps: float            # 打字速度


# ---------- 設定 ----------

def setting(db, sender, name):
    import line_inner  # noqa: PLC0415 - 共用 inner_settings 表
    spec = SETTINGS[name]
    try:
        value = str(line_inner.setting(db, sender, name, spec[2]))
    except Exception:  # noqa: BLE001 - 讀不到就用預設
        value = spec[2]
    return value if value in spec[1] else spec[2]


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip().strip('"')
    if value in ("True", "true"):
        value = "on"
    if value in ("False", "false"):
        value = "off"
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    label = SETTINGS[name][0]
    if value in ("on", "off"):
        return f"{label}：{'開' if value == 'on' else '關'}。"
    return f"{label}：{PROFILE_LABELS.get(value) or LEVEL_LABELS.get(value) or value}。"


def panel_state(db, sender):
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "tuning": list(TUNING), "tuning_hints": dict(TUNING_HINTS),
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items() if spec[1] != ("on", "off")},
        "names": PROFILE_LABELS | LEVEL_LABELS}


def plan(db, channel, sender):
    """這個通道的節奏開著（預設）就回 Plan，關著回 None。讀不到設定也回 None（照舊）。"""
    try:
        tune(db, sender)  # 節奏常數照設定頁
        if channel in ("discord", "app", "web"):  # App、聊天頁用 Discord 那一份節奏設定（同一個人、同一種聊天）
            import discord_routes  # noqa: PLC0415 - Discord 的設定在 discord_routes（設定頁 Discord 卡）
            get = lambda name: discord_routes.setting(db, sender, name)  # noqa: E731
            if get("discord_rp_timing") != "開":
                return None
            profile = {"快": "fast", "自然": "natural", "慢": "steady"}.get(get("discord_rp_profile"), "natural")
            return Plan(*PROFILES[profile], max_wait=float(get("discord_rp_max")), parts=int(get("discord_rp_parts")),
                        read_max=float(get("discord_rp_read_max")), cps=float(get("discord_rp_cps")),
                        typing_pause=get("discord_rp_typing_pause") == "開")
    except Exception:  # noqa: BLE001 - 設定壞了：照舊
        return None
    return None


# ---------- 收集：等他講完 ----------

def settle_wait(plan_, texts, times, previous_at=None):
    """最後一則進來後還要等幾秒（MaiBot 分情境＋他傳訊息的節奏）。只看時間，不看他寫了什麼。"""
    if len(texts) <= 1:
        hot = previous_at is not None and times and 0 <= times[0] - previous_at <= ACTIVE_WINDOW
        base = plan_.active if hot else plan_.quiet
    else:
        base = plan_.same
    wait = base
    gaps = [b - a for a, b in zip(times, times[1:]) if 0 < b - a < ACTIVE_WINDOW]
    if gaps:
        wait = max(wait, min(sum(gaps) / len(gaps) * RHYTHM_FACTOR, base * RHYTHM_CAP))
    return max(0.0, wait)


def note_typing(address, now=None):
    """Discord typing 事件（主人在這個頻道打字）。"""
    address = str(address or "")
    if address:
        TYPING_AT[address] = time.time() if now is None else now


def deadline(plan_, texts, times, previous_at=None, typing_at=None):
    """什麼時候不再等：最後一則＋settle，最多到第一則＋max；他還在打字就等到 typing 停 10 秒（最多 max×2）。"""
    if not times:
        return 0.0
    if len(texts) >= plan_.parts or sum(len(t) for t in texts) >= MAX_CHARS:
        return times[-1]  # 併滿了：馬上回
    end = min(times[-1] + settle_wait(plan_, texts, times, previous_at), times[0] + plan_.max_wait)
    if plan_.typing_pause and typing_at is not None and typing_at >= times[-1] - 0.5:
        end = max(end, min(typing_at + TYPING_IDLE, times[0] + plan_.max_wait * TYPING_CAP_FACTOR))
    return end


def _rows(db, job, is_fast, plain, status="queued"):
    """job 之後同一個人、同一個地方連續排隊的純文字（遇到指令、附件、快速道、按鈕就停）。
    「連續、都能併、相鄰不隔太久」只有一份規則：line_deliver.paste_run。
    status='xl'（交給大腦 xl-host 的那幾則）也撈出來、當邊界——它後面的不併進這一輪，
    順序才不會亂；它本身由大腦回，這裡不動它（不改狀態、不併、不算進這一輪的則數）。
    status="xl" 是大腦那邊（xl_channel）在收：反過來只併 xl 列，queued 列（指令、舊路徑的）當邊界。"""
    import line_deliver  # noqa: PLC0415

    rows = db.execute(
        "SELECT rowid AS rid, * FROM jobs WHERE channel=? AND sender=? AND status IN ('queued','xl') AND rowid>=? "
        "ORDER BY rowid", (job["channel"], job["sender"], job["rid"])).fetchall()

    def joinable(row):
        if row["status"] != status:
            return False  # 另一條路的列：停
        if job["channel"] == "discord" and (str(row["reply"] or "") != str(job["reply"] or "")
                                            or not str(row["event_id"] or "").startswith("m")):
            return False  # Discord：別的頻道（#設定）或按鈕，不併
        if job["channel"] == "app" and str(row["event_id"] or "").startswith(("approve:", "act:", "view:")):
            return False  # App 的按鈕、打開的卡，不併
        if job["channel"] == "web" and not str(row["event_id"] or "").startswith("m"):
            return False  # 聊天頁的按鈕，不併
        return bool(plain(row["prompt"])) and not is_fast(row["prompt"])

    # 排隊積壓：隔了 30 秒以上另外傳的不併（和 line_deliver.follow_ups 的 gap 同一個道理）
    return line_deliver.paste_run(rows, joinable, lambda row: float(row["received_at"]), ACTIVE_WINDOW) or [job]


def paste_floor(db, job, texts):
    """他貼的是長文（line_deliver.should_wait：分段貼上開著、夠長的純文字）：至少等 paste_wait 秒（設定頁「📨 送達」
    同一個值），和 LINE 的 gather_paste、xl-host 的 _gather 等一樣久。讀不到設定回 0（照節奏算）。"""
    import line_deliver  # noqa: PLC0415
    try:
        if texts and line_deliver.should_wait(db, job["sender"], texts[-1]):
            return line_deliver.paste_wait(db, job["sender"])
    except Exception:  # noqa: BLE001
        return 0.0
    return 0.0


def previous_at(db, job):
    """這一輪之前最後一句話（她回的、或他上一則）的時間；沒有回 None。"""
    key = (job["channel"], str(job["reply"] or "") if job["channel"] in ("discord", "app", "web") else job["sender"])
    times = [OUT_AT.get(key)]
    try:
        row = db.execute("SELECT MAX(received_at) FROM jobs WHERE channel=? AND sender=? AND rowid<?",
                         (job["channel"], job["sender"], job["rid"])).fetchone()
        times.append(row[0] if row else None)
    except Exception:  # noqa: BLE001
        pass
    times = [t for t in times if t is not None]
    return max(times) if times else None


def joined(rows):
    """幾則併成一則：一行一則。"""
    return "\n".join(str(row["prompt"] or "").strip() for row in rows) if len(rows) > 1 else str(rows[0]["prompt"] or "")


async def gather(db, job, is_fast, plan_, *, sleep=None, clock=time.time, plain=None, status="queued", watch=None):
    """照 plan 等他講完，把接著傳的幾則併成一則（一行一則）。回傳要處理的那一列；記下這一輪的 Turn（送出時用）。
    status：舊 worker 收 queued 的（預設）；大腦收 xl 的。
    watch(rows, left)：每看一次叫一次，現在收到哪幾則、還要等幾秒；不影響等多久。"""
    import asyncio  # noqa: PLC0415
    import line_deliver  # noqa: PLC0415 - 純文字判斷和 LINE 的分段貼上共用
    sleep = sleep or asyncio.sleep
    plain = plain or line_deliver.plain_text
    before = previous_at(db, job)
    address = str(job["reply"] or "") if job["channel"] in ("discord", "app", "web") else ""
    started = clock()
    cap = plan_.max_wait * TYPING_CAP_FACTOR  # deadline 最晚到第一則＋這麼久；第一則一定在開始等之前，所以不會更早截掉
    while True:
        rows = _rows(db, job, is_fast, plain, status)
        texts = [str(row["prompt"] or "") for row in rows]
        times = [float(row["received_at"]) for row in rows]
        end = deadline(plan_, texts, times, before, TYPING_AT.get(address) if address else None)
        floor = paste_floor(db, job, texts)
        if floor and end > times[-1]:  # 長文貼上：至少等 paste_wait（併滿了 end==最後一則，就不等）
            end = max(end, min(times[-1] + floor, times[0] + plan_.max_wait))  # 仍守上限
        # 「還要等幾秒」也只有一份：line_deliver.paste_left(latest, wait, started, now, cap)
        left = line_deliver.paste_left(times[-1], end - times[-1], started, clock(), cap)
        if watch is not None:
            watch(rows, left)
        if left <= 0:
            break
        await sleep(min(left, POLL))
    rows = _rows(db, job, is_fast, plain, status)
    latest = max(float(row["received_at"]) for row in rows)
    if len(rows) > 1:
        merged = joined(rows)
        last = rows[-1]
        with db:
            for row in rows[:-1]:
                db.execute("UPDATE jobs SET status='merged', prompt=NULL, reply=NULL WHERE channel=? AND event_id=?",
                           (row["channel"], row["event_id"]))
            db.execute("UPDATE jobs SET prompt=? WHERE channel=? AND event_id=?",
                       (merged, last["channel"], last["event_id"]))
        job = db.execute("SELECT rowid AS rid, * FROM jobs WHERE channel=? AND event_id=?",
                         (last["channel"], last["event_id"])).fetchone()
    idle = None if before is None else max(0.0, latest - before)
    read = read_delay(plan_, idle)
    if plan_.read_max > 0:  # 他把擬人節奏關掉（read_max=0）就不多等
        read += busy_read(db, clock())
    remember_turn(job["channel"], job["event_id"],
                  Turn(started_at=clock(), latest_at=latest, read=read, cps=plan_.cps))
    return job


BUSY_WINDOW = 30 * 60  # 她「現在在做」那句寫下後多久內算正在忙
BUSY_READ = 4.0        # 正在忙時已讀後多等幾秒（還是受 FLOOR_CAP 限制）


def busy_read(db, now):
    """回覆快慢跟著她的狀態。她剛寫了「現在在做什麼」（now_doing／閒置 session），
    就像手上有事，晚幾秒才看訊息；很久以前寫的、沒寫都不算。讀不到狀態就當沒在忙。"""
    try:
        import xl_idle  # noqa: PLC0415
        doing = xl_idle.current_doing(db) or {}
    except Exception:  # noqa: BLE001 - 狀態讀不到不能拖住回覆
        return 0.0
    if not str(doing.get("text") or "").strip():
        return 0.0
    return BUSY_READ if 0 <= now - float(doing.get("since") or 0) <= BUSY_WINDOW else 0.0


def remember_turn(channel, event_id, turn):
    TURNS[(channel, str(event_id))] = turn
    while len(TURNS) > TURN_KEEP:
        TURNS.pop(next(iter(TURNS)))


def take_turn(channel, event_id):
    return TURNS.pop((channel, str(event_id or "")), None)


# ---------- 送出：讀完＋打完第一則才送（模型時間抵掉） ----------

def read_delay(plan_, idle, rng=None):
    """dsh-im-humanize：上一輪結束後隔多久（idle 秒）。5 分鐘以上沒聊＝隨機 1～max；聊得熱就快。"""
    high = max(0.0, float(plan_.read_max))
    if high <= 0:
        return 0.0
    low = min(READ_MIN, high)
    if idle is None or idle >= FULL_WINDOW:
        return (rng or RNG).uniform(low, high)
    if idle >= MIN_WINDOW:
        return low
    fast = min(FAST_REPLY, low)
    if idle <= FAST_WINDOW:
        return fast
    return fast + (low - fast) * (idle - FAST_WINDOW) / (MIN_WINDOW - FAST_WINDOW)


def keystrokes(text):
    count = 0.0
    for char in str(text or ""):
        if char.isspace():
            continue
        if _PUNCT.match(char):
            count += 0.6
        elif _LATIN.match(char):
            count += 0.35
        elif ord(char) >= 0x1F000:
            count += 2.5  # emoji
        else:
            count += 1.0
    return count


def typing_time(text, cps, rng=None):
    """打完這一則要多久（0.7～9 秒，隨機 ×0.8～1.25）。"""
    cps = max(0.5, float(cps or 6))
    return max(TYPE_MIN, min(TYPE_MAX, keystrokes(text) / cps * (rng or RNG).uniform(0.8, 1.25)))


def first_at(turn, first_text, rng=None):
    """第一則最早什麼時候送：max(最後一則＋讀, 開始想) ＋ 打字時間。沒有 Turn（節奏關著）回 0。"""
    if turn is None:
        return 0.0
    start = max(turn.latest_at + turn.read, turn.started_at)
    return start + typing_time(first_text, turn.cps, rng)


def floor_wait(at, now=None, cap=None):
    """送第一則前還要等幾秒（模型已經花掉的時間抵掉）。cap 沒給就用設定 pace_floor_cap（FLOOR_CAP）。"""
    if not at:
        return 0.0
    cap = FLOOR_CAP if cap is None else cap
    return max(0.0, min(float(at) - (time.time() if now is None else now), cap))


def held(event_id, seconds):
    """送第一則之前真的等了幾秒（讀、打字；他插話會提早醒）。只給計時用（xl_times 的 paced），送的人用 took() 拿走。"""
    if event_id and seconds > 0:
        HELD[str(event_id)] = float(seconds)
        while len(HELD) > TURN_KEEP:
            HELD.popitem(last=False)


def took(event_id):
    return HELD.pop(str(event_id or ""), 0.0)


def note_out(channel, key, now=None):
    OUT_AT[(channel, str(key or ""))] = time.time() if now is None else now


# ---------- 被打斷：沒講完的留到下一輪 ----------

def carry_put(channel, sender, texts, now=None):
    texts = [str(t).strip() for t in texts or () if str(t or "").strip()]
    if texts:
        CARRY[(channel, sender)] = (texts, time.time() if now is None else now)


def carry_take(channel, sender, now=None):
    item = CARRY.pop((channel, sender), None)
    if not item:
        return []
    texts, at = item
    return texts if (time.time() if now is None else now) - at <= CARRY_TTL else []


def carry_note(texts):
    if not texts:
        return ""
    text = " / ".join(texts)
    if len(text) > 300:
        text = text[:300] + "…"
    return CARRY_NOTE.format(text=text)


def turn_note(channel, sender):
    """這一輪要加的附註：她上一句被他打斷、還沒說完的話（事實，給她自己決定要不要接）；沒有回空字串。"""
    return carry_note(carry_take(channel, sender)) if channel in ("discord", "app", "web") else ""


# ---------- 引用回覆 ----------

def quote_probability(previous_self, previous_seconds, previous_burst, text_length, target_distance, level="normal"):
    """MaiBot private_quote_probability（係數原樣）：私聊要不要引用他那一則。"""
    if level == "never":
        return 0.0
    z = -4.176576611204103
    if previous_self:
        z += -2.0390866101745555 if previous_seconds <= 3 else 0.407259409803155
    else:
        z += 0.6811570734750046 * math.log2(max(1, min(previous_burst, 16)))
    if text_length == 0:
        z -= 3.4527659205203576
    z += 0.521800209819322 * math.log2(min(target_distance + 1, 32))
    p = 1.0 / (1.0 + math.exp(-z))
    return min(1.0, p * (2.0 if level == "often" else 1.0))


def quote_features(db, job):
    """MaiBot 的特徵：(前一句是不是她說的, 前一句離這則幾秒, 他這一串連發了幾則, 這則字數, 這則後面又有幾則)。
    從 jobs 表（他傳的）和 OUT_AT（她最後一次回）算。"""
    channel, sender = job["channel"], job["sender"]
    out = OUT_AT.get((channel, str(job["reply"] or "") if channel in ("discord", "app", "web") else sender))
    target_at = float(job["received_at"])
    rows = db.execute("SELECT received_at FROM jobs WHERE channel=? AND sender=? AND rowid<? "
                      "ORDER BY rowid DESC LIMIT 16", (channel, sender, job["rid"])).fetchall()
    before = [float(row[0]) for row in rows if row[0] is not None and float(row[0]) <= target_at]
    if out is not None and out <= target_at and (not before or out >= before[0]):
        previous_self, seconds, burst = True, target_at - out, 1
    else:
        previous_self, seconds = False, (target_at - before[0]) if before else 0.0
        burst = 1 + sum(1 for at in before if out is None or at > out)  # 這一串（她上次回之後）連發幾則，含這則
    later = db.execute("SELECT COUNT(*) FROM jobs WHERE channel=? AND sender=? AND rowid>?",
                       (channel, sender, job["rid"])).fetchone()[0]
    lines = str(job["prompt"] or "").strip().splitlines()
    return previous_self, seconds, burst, len(lines[-1].strip()) if lines else 0, int(later or 0)


def should_quote(db, job, rng=None):
    """開了「引用回覆」才算；照 MaiBot 的公式擲一次。"""
    try:
        if setting(db, job["sender"], "quote_reply") != "on":
            return False
        level = setting(db, job["sender"], "quote_level")
        p = quote_probability(*quote_features(db, job), level=level)
    except Exception:  # noqa: BLE001 - 算不出來就不引用
        return False
    return (rng or RNG).random() < p
