"""夥伴控制面板的「她現在」狀態：心情、各部分燈號、今天花了多少、正在跑的工作、最近發生的事。

全部在伺服器端讀好，給 GET /panel/api/status（首頁每 30 秒輪詢）和 /panel/api/state 的 status 欄位。

原則：
- 每一項各自包起來，讀失敗就回灰燈「讀不到」，不讓整頁打不開。

- 「最近發生的事」只有事件種類和時間；例外只有她自己主動傳給你的那句（reachout_log），那句是原文。
- 會連外的（DeepSeek 餘額）快取 10 分鐘，失敗也快取，避免一直打。
- 花費：專案沒有價目表，價錢放在「系統和花費」讓主人自己填（存 care_marks，跟其他設定一樣）；沒填就只顯示 tokens。
"""
import asyncio
import inspect
import json
import logging
import math
import os
import re
import time

from her_name import HER
import line_care
import line_deliver
import line_evals
import line_memory_backup
import line_mood
import line_pet_presence
import line_spend
import line_voice
import ob_brain
import claude_search

LOG = logging.getLogger("line_control_status")
CHANNEL = "line"
CACHE_SECONDS = 600      # 連外查詢（餘額）最多 10 分鐘一次
STALE_WATCHDOG = 15 * 60  # 看門狗每 5 分鐘寫一行；超過 15 分鐘沒寫就提醒
RESTART_BAD = 3           # 一小時內重開 3 次以上算紅燈（跟 line_care.WATCHDOG_RESTARTS 一樣）
UNKNOWN = "讀不到"

_CACHE = {}  # name -> (查的時間, 值)


def reset_cache():
    _CACHE.clear()


async def cached(name, factory, timeout=15):
    """連外查詢：10 分鐘內用上次的結果（失敗也算一次），同時間只會有一個人真的去查。"""
    now = time.time()
    if name in _CACHE and now - _CACHE[name][0] < CACHE_SECONDS:
        return _CACHE[name][1]
    previous = _CACHE.get(name, (0, None))[1]
    _CACHE[name] = (now, previous)  # 先佔位：同時進來的請求直接用舊值，不重複打
    try:
        value = await asyncio.wait_for(factory(), timeout)
    except Exception as exc:  # noqa: BLE001 - 查不到就顯示讀不到
        LOG.info("status %s skipped (%s)", name, type(exc).__name__)
        value = None
    _CACHE[name] = (time.time(), value)
    return value


async def safe(fn, fallback=None):
    try:
        value = fn()
        if inspect.isawaitable(value):
            value = await value
        return value
    except Exception as exc:  # noqa: BLE001 - 一項壞了不能拖垮整頁
        LOG.info("status part failed (%s)", type(exc).__name__)
        return fallback


def light(key, name, level, text):
    return {"key": key, "name": name, "level": level, "text": text}


def unknown(key, name):
    return {"key": key, "name": name, "level": "off", "text": UNKNOWN, "unknown": True}


def ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 90:
        return "剛剛"
    if seconds < 3600:
        return f"{seconds // 60} 分鐘前"
    if seconds < 86400:
        return f"{seconds // 3600} 小時前"
    return f"{seconds // 86400} 天前"


def clock(ts, now=None):
    """今天的只寫時間，其他天加日期。"""
    now = now or time.time()
    local, today = time.localtime(ts), time.localtime(now)
    if local[:3] == today[:3]:
        return time.strftime("%H:%M", local)
    return time.strftime("%m/%d %H:%M", local)


def day_start(now):
    local = time.localtime(now)
    return time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1))


# ---------- 看門狗 log ----------

_WD_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) (.*)$")
ROUTINE = ("none", "autostart(webhook-check)")


def watchdog_lines(path, limit=400):
    """看門狗 log 最後幾百行：[(時間, {欄位: 值})]。只讀檔尾 64KB。"""
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        handle.seek(max(0, size - 65536))
        text = handle.read().decode("utf-8-sig", errors="replace")
    out = []
    for line in text.splitlines()[-limit:]:
        match = _WD_LINE.match(line.strip())
        if not match:
            continue
        try:
            when = time.mktime(time.strptime(match[1], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            continue
        fields = dict(part.split("=", 1) for part in match[2].split() if "=" in part)
        out.append((when, fields))
    return out


def watchdog_view(path, now):
    lines = watchdog_lines(path)
    if not lines:
        return None
    at, fields = lines[-1]
    restarts = [when for when, f in lines
                if f.get("action") and f["action"] not in ROUTINE and not f["action"].startswith("skipped")
                and 0 <= now - when <= 86400]
    return {"at": at, "age": now - at, "fields": fields, "restarts": restarts}


def wd_field(wd, name):
    """看門狗最新一行的某欄（太舊就不算）。"""
    if not wd or wd["age"] > STALE_WATCHDOG:
        return None
    return wd["fields"].get(name)


# ---------- 燈號 ----------

RELAY = "訊息收發"


def light_line(db, sender, src, now):
    """每個通道的收訊和背景工作；整個橋接的背景工作停了才是紅燈（那時 Discord 也收不到）。"""
    workers = src.get("workers")
    if workers is None:
        return unknown("line", RELAY)
    if any(task.done() for task in workers):
        return light("line", RELAY, "bad", "背景工作停了（Discord 也收不到），要重開才會好")
    queued = db.execute("SELECT COUNT(*) FROM jobs WHERE channel IN ('discord', 'line', 'app', 'ig', 'web') "
                        "AND status IN ('queued','running')").fetchone()[0]
    row = db.execute("SELECT MAX(received_at) FROM jobs WHERE channel IN ('discord', 'line', 'app', 'ig', 'web') AND sender=?",
                     (sender,)).fetchone()
    last = row[0] if row else None
    text = "正常" + (f"，{ago(now - last)}收過你的訊息" if last else "")
    if queued:
        text = f"正常，正在處理 {queued} 則"
    return light("line", RELAY, "ok", text)


async def model_label(src):
    """她聊天真正用的模型：DSH main profile 的 ProfileSpec.model（以前讀 model_preferences，那張表管不到她）。"""
    dsh = src.get("dsh")
    spec = await asyncio.wait_for(dsh.profile("main"), 5) if dsh is not None else None
    name = str((spec or {}).get("model") or "") if isinstance(spec, dict) else ""
    return ob_brain.MODELS.get(name, {}).get("name") or name  # 和選單、首頁同一個名字，不顯示代號


async def brain_back(src):
    """每 10 分鐘那次檢查剛好沒回應（多半是剛打開、她還在啟動）：畫這盞燈時再問一次，好了就不留著舊的黃燈。"""
    http = src.get("http")
    return http is not None and await line_care.brain_ok(http)


async def light_brain(db, webui, sender, src, wd, now):
    if not webui:
        return light("brain", "她的大腦", "bad", "模型沒有設定")
    care = getattr(src.get("scheduler"), "care", None)
    bad = getattr(care, "_health_bad", {}) or {}
    # 她的大腦是 xl-host（15950）。自己探測的次數＋看門狗的 xlhost 欄；off＝看門狗沒在管，不算壞。
    host, state = wd_field(wd, "xlhost"), wd_field(wd, "xlhost-health") or ""
    if bad.get(line_care.BRAIN, 0) >= 2 or host not in (None, "OK", "STARTING", "off"):
        return light("brain", "她的大腦", "bad", "她的大腦（xl-host）連不上，她回不了話（先「關掉夥伴」再「打開夥伴」）")
    if host == "STARTING":
        return light("brain", "她的大腦", "warn", "正在啟動")
    if state.startswith("stuck"):
        return light("brain", "她的大腦", "warn", "有一則想太久卡住了（先「關掉夥伴」再「打開夥伴」）")
    try:
        model = await model_label(src) or "已連上"
    except Exception:  # noqa: BLE001 - 讀不到模型名不影響這盞燈
        model = "已連上"
    if bad.get(line_care.BRAIN, 0) == 1 and not await brain_back(src):
        return light("brain", "她的大腦", "warn", "剛剛有一次沒回應")
    trouble = [k for k, (at, _) in dict(claude_search.TROUBLE).items() if now - at < 3600]
    if trouble:
        return light("brain", "她的大腦", "warn", f"{model}・查資料暫時有點問題")
    return light("brain", "她的大腦", "ok", model)


def light_memory(webui, now):
    context = getattr(webui, "context", None) if webui else None
    if context is None:
        return light("memory", "記憶庫", "bad", "記憶庫沒連上")
    row = context.db.execute("SELECT day, ts FROM nightly_runs ORDER BY ts DESC LIMIT 1").fetchone()
    if not row:
        return light("memory", "記憶庫", "ok", "正常・還沒有每晚整理紀錄")
    if now - float(row[1]) > 2 * 86400:
        return light("memory", "記憶庫", "warn", f"每晚整理停了（上次 {row[0]}）")
    return light("memory", "記憶庫", "ok", f"正常・{ago(now - float(row[1]))}整理過")


async def light_dsh(src, wd):
    dsh = src.get("dsh")
    if dsh is None:
        return light("dsh", "工作助手", "off", "沒有設定（只能聊天）")
    health = await asyncio.wait_for(dsh.health(), 5)
    if not isinstance(health, dict):
        flag = wd_field(wd, "dsh")
        return light("dsh", "工作助手", "bad", "DSH 沒有回應" + ("（先「關掉夥伴」再「打開夥伴」）" if flag else ""))
    if health.get("busy"):
        return light("dsh", "工作助手", "ok", "正在幫你做事")
    if health.get("starting"):
        return light("dsh", "工作助手", "warn", "正在啟動")
    if health.get("error"):
        return light("dsh", "工作助手", "warn", "上次出錯，下次會重試")
    return light("dsh", "工作助手", "ok", "DSH 待命中")


PET_STATE = {"active": "在電腦前", "nearby": "在旁邊（不確定）", "away": "不在電腦前"}
PET_MANUAL = {"here": "你說在用電腦", "away": "你說離開一下", "dnd": "勿擾"}


async def light_pet(src):
    runtime = src.get("pet")
    if runtime is None:
        return light("pet", "桌寵", "off", "背景工作沒開")
    health = runtime.health()
    if not health.get("on"):
        return light("pet", "桌寵", "off", "總開關關著")
    if health.get("reachable"):
        if health.get("reason") == "off":
            return light("pet", "桌寵", "ok", "睡著（你按了結束用電腦）")
        return light("pet", "桌寵", "ok", "醒著")
    running = src.get("pet_running")
    if running is not None:
        is_running = await asyncio.wait_for(asyncio.to_thread(running), 5)
        if is_running:
            return light("pet", "桌寵", "warn", "開著，還沒連上")
    return light("pet", "桌寵", "off", "沒開")


async def light_voice(db, sender, src):
    mode = line_voice.mode(db, CHANNEL, sender)
    if mode == "off":
        return light("voice", "語音", "off", "關著（只回文字）")
    engine = src.get("voice_engine")
    if engine is None:
        return light("voice", "語音", "off", "語音功能沒開")
    pending = (src.get("voice_pending") or {}).get(sender) or {}
    task = pending.get("task")
    if task is not None and not task.done():
        return light("voice", "語音", "ok", "正在錄語音")
    alive = await asyncio.wait_for(engine.alive(), 5)
    label = line_voice.LABELS[mode]
    if alive:
        return light("voice", "語音", "ok", f"聲音準備好了・{label}")
    return light("voice", "語音", "ok", f"待命・{label}")


DOOR = "手機設定頁連線"


def light_tunnel(src):
    """手機開設定頁用的臨時連線（panel_tunnel）：平常關著是正常的，灰燈。"""
    state = src.get("panel_tunnel")
    if state == "open":
        return light("tunnel", DOOR, "ok", "開著，沒人用一陣子會自己關")
    if state == "failed":
        return light("tunnel", DOOR, "warn", "上次開不起來，再按一次「⚙️ 設定頁」試試")
    return light("tunnel", DOOR, "off", "關著；在 Discord 按「⚙️ 設定頁」才開")


def light_watchdog(wd, now):
    if wd is None:
        return light("watchdog", "自動修復", "off", "這一版不會自己重開；壞了先「關掉夥伴」再「打開夥伴」")
    hour = [t for t in wd["restarts"] if now - t <= 3600]
    if len(hour) >= RESTART_BAD:
        return light("watchdog", "自動修復", "bad", f"一小時內重開 {len(hour)} 次，可能一直壞")
    if wd["age"] > STALE_WATCHDOG:
        return light("watchdog", "自動修復", "warn", f"看門狗 {int(wd['age'] // 60)} 分鐘沒動靜")
    return light("watchdog", "自動修復", "ok", f"24 小時內重開 {len(wd['restarts'])} 次")


# ---------- 心情和「你現在」 ----------

MOOD_LOOK = {
    "平靜": ("😌", "很平靜"), "開心": ("😊", "心情不錯"), "得意": ("😏", "有點得意"), "調皮": ("😜", "想調皮"),
    "害羞": ("☺️", "有點害羞"), "溫柔": ("🥰", "很溫柔"), "驚訝": ("😮", "有點驚訝"), "思考": ("🤔", "在想事情"),
    "擔心他": ("🥺", "在擔心你"), "賭氣": ("😤", "在賭氣"), "有點悶": ("😔", "有點悶"), "睏": ("😪", "有點睏"),
}


def mood_view(db, sender, now):
    """首頁：她心裡還沒收尾的事有幾件、最近一次動靜多久前；不放內容、沒有標籤和數值。
    表情是她自己記在事件上的 pet_face（MOOD_LOOK 只拿來挑 emoji，對不到就 🙂；她沒寫就沒有）。"""
    opened = line_mood.health(db, sender)
    face = line_mood.pet_view(db, sender, now).get("category")
    count = opened["open_events"]
    emoji = MOOD_LOOK.get(face, ("🙂", face))[0] if face else ""
    return {"on": bool(sender), "emoji": emoji, "open": count,
            "headline": f"{HER}心裡有 {count} 件還沒收尾的事" if count else f"{HER}心裡沒有掛著的事",
            "since": ago(now - opened["updated_at"]) if opened["updated_at"] else None}


def facts(db, sender, src, now):
    """你現在／她看不看電腦／桌寵／今天冒泡：只看設定和判斷結果，不看程式名稱、視窗標題。"""
    runtime = src.get("pet")
    setting = lambda name: line_pet_presence.setting(db, sender, name)  # noqa: E731
    out = []
    health = runtime.health() if runtime is not None else None
    if health:
        manual = health.get("manual") or {}
        mode = manual.get("mode") or "auto"
        if setting("using") == "off":
            you = "她不看（你按了結束用電腦）"
        elif mode in PET_MANUAL:
            left = manual.get("minutes_left")
            you = PET_MANUAL[mode] + (f"（還剩 {left} 分）" if left else "")
        else:
            you = PET_STATE.get(health.get("state"), "不確定") + "（她自己判斷）"
    else:
        you = UNKNOWN
    out.append(["你現在", you])
    hushed = line_deliver.standby_on(sender)  # 這時桌寵在睡、什麼都不讀（line_pet_worker.hushed）
    if setting("using") == "off":
        looking = "不看（什麼都不讀）"
    elif hushed:
        looking = "先不看（這段先不要記）"
    elif setting("apps") == "on":
        looking = "有在看（只在這台電腦判斷，不存）"
    else:
        looking = "只看你在不在"
    out.append(["她看不看電腦", looking])
    if health is None:
        out.append(["桌寵", "背景工作沒開"])
    elif not health.get("on"):
        out.append(["桌寵", "總開關關著"])
    else:
        out.append(["桌寵", "沒連上" if not health.get("reachable") else "在睡" if hushed else "醒著"])
    if runtime is not None:
        count = runtime.today(now).get("count", 0)
        out.append(["今天她主動冒泡", f"{count} 次" if setting("bubble") == "on" else "泡泡關著"])
    else:
        out.append(["今天她主動冒泡", UNKNOWN])
    return out


# ---------- 花費 ----------

GROUPS = (  # (顯示名稱, 用途)。
    ("回你訊息", ("ob-chat", "ob-recall", "ob-sub", "ob-est", "ob-backup", "route",
                "chat", "relay", "ack", "pick", "gap", "recheck", "tone")),
    ("她自己的生活", ("ownlife_idle", "ownlife_read", "ownlife_post", "ownlife_life", "ownlife_decide")),
    ("桌寵", ("pet", "pet_chat")),
    ("心情和記性", ("mood", "self", "mood+self", "xl_mind_extract")),
    ("主動找你", ("reachout", "occasion")),
    ("記憶整理", ("memory", "nightly")),
    ("查資料", ("search", "ob-deep", "research", "deep")),
    ("電腦工作", ("dsh",)),  # DSH 回覆的用量
    ("語音", ("voice",)),
)


def rate(db):
    try:
        value = float(line_care.mark(db, "cost_rate") or 0)
    except ValueError:
        return 0.0
    return value if math.isfinite(value) and value > 0 else 0.0


def usage_rows(context, since):
    """[(模型, 用途, 次數, 輸入, 快取, 輸出)]。"""
    return context.db.execute(
        "SELECT model, purpose, COUNT(*), COALESCE(SUM(prompt),0), COALESCE(SUM(cached),0), "
        "COALESCE(SUM(completion),0) FROM usage WHERE ts >= ? GROUP BY model, purpose", (int(since),)).fetchall()


def money(context, since, now):
    """(美元, 沒算進金額的 tokens)。價目表、分帳戶、每步計價、離峰折扣都用 line_spend 那一套，和「本月花費」同一本帳；
算不出是哪個帳戶的模型只記 tokens。"""
    db = context.db
    table, mapping = line_spend.prices(db), line_spend.model_map(db)
    usd, unpriced, priced = 0.0, 0, False
    for model, purpose, prompt, cached, completion, writes, _task, steps, ts in line_spend._usage_steps(
            db, since, now + 60):
        acct = line_spend.account(model, mapping, purpose)
        if not acct:
            unpriced += int(prompt or 0) + int(completion or 0)
            continue
        priced = True
        usd += line_spend.row_usd(line_spend.price_of(table, model, acct), prompt, cached, completion, writes,
                                  steps, model) * line_spend.time_rate(acct, ts, model)
    return (usd if priced else None), unpriced


def summarize(rows, cost, fx, replies=0):
    """replies：她傳了幾則（封存庫數的，和週報同一個數法）；用量表數的是叫模型幾次，不是幾則。"""
    tokens = sum(r[3] + r[5] for r in rows)
    usd, unpriced = cost
    return {"tokens": tokens, "replies": replies or 0, "usd": None if usd is None else round(usd, 4),
            "twd": None if usd is None or not fx else round(usd * fx, 2), "unpriced_tokens": unpriced}


def bars(rows):
    total = sum(r[3] + r[5] for r in rows) or 0
    if not total:
        return []
    out, used = [], 0
    for label, purposes in GROUPS:
        tokens = sum(r[3] + r[5] for r in rows if r[1] in purposes)
        used += tokens
        if tokens:
            out.append([label, round(tokens * 100 / total), tokens])
    if total - used:
        out.append(["其他", round((total - used) * 100 / total), total - used])
    return sorted(out, key=lambda row: -row[2])


def spend(db, webui, now):
    context = getattr(webui, "context", None) if webui else None
    fx = rate(db)
    out = {"rate": fx or None, "today": None, "month": None, "bars": []}
    if context is None:
        return out
    day, month = day_start(now), now - 30 * 86400
    today = usage_rows(context, day)
    out["today"] = summarize(today, money(context, day, now), fx, line_care.weekly_replies(context.db, day))
    out["month"] = summarize(usage_rows(context, month), money(context, month, now), fx, line_care.weekly_replies(context.db, month))
    out["bars"] = bars(today)
    return out


def cost_act(db, op, value):
    """系統和花費的匯率（不經 line_web_panel.act；價目表在「本月花費」，歸 line_spend）。回傳一句話；不是這裡的動作回 None。"""
    if op == "cost_rate":
        try:
            number = float(str(value).strip() or 0)
        except ValueError:
            return "匯率要是數字，例：32.5"
        if not math.isfinite(number) or number < 0 or number > 1000:
            return "匯率格式不對，例：32.5（0＝只顯示美元）"
        line_care.mark(db, "cost_rate", f"{number:g}")
        return f"匯率改成 1 美元＝{number:g} 元。" if number else "只顯示美元了。"
    return None


# ---------- 餘額 ----------

async def balance(webui, src):
    http = src.get("http")
    if not webui or http is None:
        return None
    if not line_care.deepseek_key(webui):
        return "沒有用"  # 沒存 DeepSeek 金鑰：不是壞掉
    return await cached("deepseek_balance", lambda: line_care.deepseek_balance(webui, http)) or None


# ---------- 正在跑的工作、金鑰 ----------

def jobs(db, sender, src, now):
    """只說在做什麼，不放題目或訊息內容。"""
    out = []
    task = (src.get("deep_job") or {}).get("task")
    if task is not None and not task.done():
        out.append("深度研究進行中")
    stage = line_deliver.STAGE.get(sender)
    if stage and now - stage[1] < 600:
        out.append("正在" + line_deliver.STAGES.get(stage[0], "處理你的訊息"))
    pending = (src.get("voice_pending") or {}).get(sender) or {}
    if pending.get("task") is not None and not pending["task"].done():
        out.append("正在錄語音")
    if line_evals.busy():
        out.append("品質評測執行中")
    queued = db.execute("SELECT COUNT(*) FROM jobs WHERE channel=? AND status='queued'", (CHANNEL,)).fetchone()[0]
    if queued:
        out.append(f"還有 {queued} 則訊息在排隊")
    return out


def key_days(db, sender, now):
    import line_web_panel
    row = db.execute("SELECT created_at FROM panel_keys WHERE sender=?", (sender,)).fetchone()
    if not row:
        return None
    return max(0, math.ceil(line_web_panel.KEY_DAYS - (now - float(row[0])) / 86400))


# ---------- 最近發生的事 ----------

MEM_OPS = {"add": "新增", "update": "修改", "delete": "刪除"}
MEM_SOURCES = {"review": "聊天中記下", "consolidate": "自動整理", "panel": "設定頁", "undo": "還原"}


def timeline(db, webui, sender, src, wd, now, limit=14):
    """[{ts, time, kind, text}]，新的在前。只放種類和時間；例外只有她主動傳的那句，那句是原文。"""
    items = []

    def add(ts, kind, text):
        if ts and now - ts <= 7 * 86400:
            items.append({"ts": ts, "time": clock(ts, now), "kind": kind, "text": text})

    def part(fn):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - 某一種事件讀不到就略過
            LOG.info("timeline part failed (%s)", type(exc).__name__)

    context = getattr(webui, "context", None) if webui else None

    def memory_events():
        groups = {}
        for event in context.memory_events(40):
            key = (time.strftime("%Y%m%d%H", time.localtime(event["ts"])), event["op"], event["source"])
            groups.setdefault(key, [event["ts"], 0])[1] += 1
        for (_, op, source), (ts, count) in groups.items():
            add(ts, "memory", f"記憶{MEM_OPS.get(op, '變更')} {count} 筆（{MEM_SOURCES.get(source, '其他')}）")

    def nightly():
        for day, ts in context.db.execute("SELECT day, ts FROM nightly_runs ORDER BY ts DESC LIMIT 3").fetchall():
            add(float(ts), "nightly", "每晚記憶整理完成")

    def mood():  # 她記下一件事、她改了一件事的收尾（沒有標籤和數值）
        line_mood.init(db)
        rows = db.execute("SELECT l.at, l.kind, l.closure_after, e.what FROM mood_event_log l JOIN mood_events e "
                          "ON e.id=l.event_id WHERE e.sender=? AND l.kind IN ('open', 'closure') "
                          "ORDER BY l.id DESC LIMIT 8", (sender,)).fetchall()
        for at, kind, closure, what in rows:
            title = " ".join(str(what).split())[:30]
            add(float(at), "mood", f"她心裡記了一件事：「{title}」" if kind == "open"
                else f"她覺得「{title}」這件事{closure}")

    def reachouts():
        rows = db.execute("SELECT at, text FROM reachout_log WHERE channel=? AND sender=? AND text<>'' "
                          "ORDER BY id DESC LIMIT 3", (CHANNEL, sender)).fetchall()
        for at, text in rows:
            said = " ".join(str(text).split())
            add(float(at), "reachout", "她主動傳給你：「" + (said[:60] + "…" if len(said) > 60 else said) + "」")

    def bubbles():
        runtime = src.get("pet")
        if runtime is None:
            return
        stats = runtime.today(now)
        if stats.get("count") and isinstance(stats.get("last"), (int, float)):
            add(float(stats["last"]), "pet", f"桌寵今天冒了 {stats['count']} 次泡泡")

    def backups():
        for path in line_memory_backup._files(line_memory_backup.FOLDER)[-2:]:
            add(path.stat().st_mtime, "backup", "自動備份記憶")

    def evals():
        for row in line_evals.history(db)[-2:]:
            ts = time.mktime(time.strptime(row["at"], "%Y-%m-%d %H:%M"))
            add(ts, "eval", "品質評測跑完" + ("（有掉分）" if row.get("problems") else ""))

    def restarts():
        if wd:
            for ts in wd["restarts"]:
                add(ts, "watchdog", "看門狗自動重開了服務")

    if context is not None:
        part(memory_events)
        part(nightly)
    for fn in (mood, reachouts, bubbles, backups, evals, restarts):
        part(fn)
    items.sort(key=lambda item: -item["ts"])
    return items[:limit]


# ---------- 全部 ----------

async def collect(db, webui, sender, src=None, now=None):
    """控制面板首頁需要的狀態。src：app.py 給的執行中物件（workers、scheduler、dsh、pet、…）。"""
    src = src or {}
    now = now or time.time()
    wd = await safe(lambda: watchdog_view(src.get("watchdog_log") or line_care.WATCHDOG_LOG, now))
    lights = [
        await safe(lambda: light_line(db, sender, src, now), unknown("line", RELAY)),
        await safe(lambda: light_brain(db, webui, sender, src, wd, now), unknown("brain", "她的大腦")),
        await safe(lambda: light_memory(webui, now), unknown("memory", "記憶庫")),
        await safe(lambda: light_dsh(src, wd), unknown("dsh", "工作助手")),
        await safe(lambda: light_pet(src), unknown("pet", "桌寵")),
        await safe(lambda: light_voice(db, sender, src), unknown("voice", "語音")),
        await safe(lambda: light_tunnel(src), unknown("tunnel", DOOR)),
        await safe(lambda: light_watchdog(wd, now), unknown("watchdog", "自動修復")),
    ]
    money_view = await safe(lambda: spend(db, webui, now), {"prices": {}, "rate": None, "today": None,
                                                            "month": None, "bars": [], "models": []})
    money_view["balance"] = await safe(lambda: balance(webui, src))
    return {
        "at": int(now),
        "checked": time.strftime("%H:%M:%S", time.localtime(now)),
        "mood": await safe(lambda: mood_view(db, sender, now)),
        "facts": await safe(lambda: facts(db, sender, src, now), [["你現在", UNKNOWN]]),
        "lights": lights,
        "spend": money_view,
        "jobs": await safe(lambda: jobs(db, sender, src, now), []),
        "timeline": await safe(lambda: timeline(db, webui, sender, src, wd, now), []),
        "key_days": await safe(lambda: key_days(db, sender, now)),
        "remote": bool(src.get("tunneled")),
        "watchdog": None if not wd else {"at": clock(wd["at"], now), "fields": {
            k: v for k, v in wd["fields"].items() if k in ("bridge", "dsh", "xlhost", "xlhost-health")}},
    }
