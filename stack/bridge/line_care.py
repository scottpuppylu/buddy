"""夥伴的主動關心：到價通知、生日／紀念日、每月記了他什麼（這兩項只讓她知道，不替她說）、服務健康警示、每週用量報告。

全部掛在 line_schedule.Scheduler 的 tick 上，推播一樣走它的額度控管（不夠就暫存）。
每一項都可以用「/通知」開關。
"""
import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

import build_info
from her_name import HER
import line_deliver
import line_memory
import xl_app_say
import xl_quick
import line_phrases
import pause_notes
import web_boost
from web_boost import TAIPEI, WEEKDAYS

LOG = logging.getLogger("line_care")
ALERT_EVERY = 5 * 60
HEALTH_EVERY = 10 * 60
MONTH_S = 31 * 86400
SPEND_EVERY = 10 * 60  # 本月花費 80% 提醒多久檢查一次
WATCHDOG_LOG = os.path.join(os.path.dirname(os.path.abspath(os.environ.get("DB_PATH", "bridge.sqlite3"))),
                            "watchdog.log")
WATCHDOG_RESTARTS = 3
BRAIN, DSH = f"{HER}的大腦（xl-host）", "DSH"
HEALTH_HINT = {  # 各自壞掉會怎樣、通常怎麼好（Open WebUI 退場，大腦改看 xl-host）
    BRAIN: "她現在回不了話。先「關掉夥伴」再「打開夥伴」就會重開；還是不行就把電腦重開。",
    DSH: "她暫時做不了電腦上的工作。先「關掉夥伴」再「打開夥伴」就會重開；還是不行就把電腦重開。"}
_WATCHDOG_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) .*action=(\S+)")


PLANNED_LOG = "planned_restarts.log"  # 跟 watchdog.log 同一個資料夾；更新版本時 redeploy 寫一行時間
PLANNED_BEFORE, PLANNED_AFTER = 60, 300  # 記下的時間前 1 分鐘到後 5 分鐘內的重啟，是更新、不是壞掉


def planned_restarts(path):
    """更新版本的時間（秒）。檔案不在、讀不到、哪一行壞掉，就當沒有那一筆（照舊全算）。"""
    out = []
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            lines = handle.readlines()[-200:]
    except OSError:
        return out
    for line in lines:
        try:
            out.append(time.mktime(time.strptime(line.strip(), "%Y-%m-%d %H:%M:%S")))
        except (ValueError, OverflowError):
            continue
    return out


def watchdog_restarts(path, now_ts, window=3600):
    """看門狗 log 裡最近 window 秒內「真的有重啟東西」的時間清單（例行的 webhook 測試、沒事、跳過、更新版本都不算）。"""
    out = []
    planned = planned_restarts(os.path.join(os.path.dirname(path), PLANNED_LOG))
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            lines = handle.readlines()[-200:]
    except OSError:
        return out
    for line in lines:
        match = _WATCHDOG_LINE.match(line.strip())
        if not match:
            continue
        action = match[2]
        if action in ("none", "autostart(webhook-check)") or action.startswith("skipped"):
            continue
        when = time.mktime(time.strptime(match[1], "%Y-%m-%d %H:%M:%S"))
        if 0 <= now_ts - when <= window and not any(-PLANNED_BEFORE <= when - at <= PLANNED_AFTER for at in planned):
            out.append(match[1][11:16])
    return out


XLHOST_ALERT_TEXT = {"finish_error": "有一則回覆在送出前整理失敗（finish_error），她可能有一句沒送到你那邊"}
_XLHOST_ALERT = re.compile(r"\bxlhost-health=[a-z-]*\(alert:([a-z_,]+)\)")


def xlhost_alerts(path, now_ts, window=3600):
    """看門狗 log 最近 window 秒內 xl-host /health 帶出的 alert（finish_error 這類）。
    回 {種類: 最近一次 HH:MM}。只認看門狗寫的 `xlhost-health=…(alert:…)`。"""
    out = {}
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            lines = handle.readlines()[-200:]
    except OSError:
        return out
    for line in lines:
        head = _WATCHDOG_LINE.match(line.strip())
        if not head:
            continue
        when = time.mktime(time.strptime(head[1], "%Y-%m-%d %H:%M:%S"))
        if not 0 <= now_ts - when <= window:
            continue
        for kinds in _XLHOST_ALERT.findall(line):
            for kind in filter(None, kinds.split(",")):
                out[kind] = head[1][11:16]
    return out
SWITCHES = {"到價": "alerts", "生日": "birthday", "記憶回顧": "review", "健康警示": "health", "週報": "weekly"}
if (Path(__file__).resolve().parents[1] / "evals").is_dir():  # 有放考題（stack/evals）才會有這種通知
    SWITCHES["評測退步"] = "evals"
NOTIFY_COMMANDS = ("/通知", "/notify")
CANCEL_ALERT = re.compile(r"^(取消|刪除)到價\s*#?(\d+)$")
LIST_ALERT = re.compile(r"^(我的到價|到價清單|到價通知)[？?]?$")


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS price_alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL,
            sender TEXT NOT NULL, symbol TEXT NOT NULL, label TEXT NOT NULL, op TEXT NOT NULL, target REAL NOT NULL,
            created_at REAL NOT NULL, done INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS care_settings (channel TEXT NOT NULL, sender TEXT NOT NULL, name TEXT NOT NULL,
            enabled INTEGER NOT NULL, PRIMARY KEY(channel, sender, name));
        CREATE TABLE IF NOT EXISTS care_marks (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)


def enabled(db, channel, sender, name):
    row = db.execute("SELECT enabled FROM care_settings WHERE channel=? AND sender=? AND name=?",
                     (channel, sender, name)).fetchone()
    return True if row is None else bool(row["enabled"])  # 預設全開；推播額度另外把關


def mark(db, name, value=None):
    if value is None:
        row = db.execute("SELECT value FROM care_marks WHERE name=?", (name,)).fetchone()
        return row["value"] if row else ""
    with db:
        db.execute("INSERT OR REPLACE INTO care_marks VALUES (?, ?)", (name, str(value)))
    return value


def clip(text, limit):
    """太長就切在 limit 內最後一個句讀，沒有就硬切加「…」。"""
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = max(head.rfind(mark) for mark in "。；，、")
    return (head[:cut] if cut >= limit // 2 else head) + "…"


# ---------- 指令 ----------

def is_care_command(text):
    text = (text or "").strip()
    head = text.split(maxsplit=1)[0].lower() if text else ""
    return head in NOTIFY_COMMANDS or bool(CANCEL_ALERT.match(text)) or bool(LIST_ALERT.match(text))


async def handle(db, webui, channel, sender, text):
    text = (text or "").strip()
    head, _, rest = text.partition(" ")
    if head.lower() in NOTIFY_COMMANDS:
        return notify_command(db, channel, sender, rest.strip())
    cancel = CANCEL_ALERT.match(text)
    if cancel:
        with db:
            changed = db.execute("UPDATE price_alerts SET done=1 WHERE id=? AND channel=? AND sender=? AND done=0",
                                 (int(cancel[2]), channel, sender)).rowcount
        return f"到價 #{cancel[2]} 取消了 👌" if changed else f"找不到到價 #{cancel[2]}，傳「我的到價」看看編號？"
    if LIST_ALERT.match(text):
        rows = db.execute("SELECT * FROM price_alerts WHERE channel=? AND sender=? AND done=0 ORDER BY id",
                          (channel, sender)).fetchall()
        if not rows:
            return f"目前沒有到價通知。想設就跟{HER}說，例如「台積電漲到 2400 通知我」。"
        return "你的到價通知：\n" + "\n".join(
            f"#{r['id']} {r['label']} {'≥' if r['op'] == 'above' else '≤'} {r['target']:g}" for r in rows
        ) + "\n\n傳「取消到價 編號」可以刪掉。"
    return None


# 查價和設到價共用（面板的表單、她的 reminder 工具都走這裡）。說話要不要設，由她聽了自己叫工具
ALERT_LOOKUP = 12.0  # 秒：認股名＋查報價合計；DSH 的工具逾時是 15 秒
SIDES = {"above": "漲到", "below": "跌到"}


def alert_line(row):
    """存進去的樣子。P 是和時間提醒的編號分開用的，數字和他打「取消到價 編號」同一個。"""
    return f"到價 #P{row['id']} {row['label']} {SIDES[row['op']]} {row['target']:g}"


async def _resolve(booster, what):
    """(代號, 名稱, 報價)；認不得＝(None, what, None)。"""
    what = what.strip(" 的")
    symbol, label = None, what
    for name, code in web_boost.CURRENCIES.items():
        if name in what:
            symbol, label = (f"{code}-USD" if code == "BTC" else f"{code}TWD=X"), name
            break
    if not symbol:
        found = await booster.symbols(what)
        if found:
            symbol = found[0]
            names = {v: k for k, v in (await booster.stock_names()).items() if not k.isdigit()}
            label = names.get(symbol) or symbol
    return symbol, label, await booster.quote(symbol) if symbol else None


def _store_alert(db, channel, sender, symbol, label, op, target):
    with db:
        rid = db.execute(
            "INSERT INTO price_alerts (channel, sender, symbol, label, op, target, created_at) VALUES (?,?,?,?,?,?,?)",
            (channel, sender, symbol, label, op, target, time.time())).lastrowid
    return {"id": rid, "label": label, "op": op, "target": target}


async def add_alert(db, webui, channel, sender, what, side, target):
    """設定面板的表單。認不得股票或貨幣回 None。"""
    if line_deliver.standby_on(sender):
        return pause_notes.HOLD
    booster = getattr(webui, "booster", None) or web_boost.WebBoost(getattr(webui, "http", None))
    symbol, label, quote = await _resolve(booster, what)
    if not symbol:
        return None
    if not quote:
        return f"現在查不到 {label} 的報價，等一下再試？"
    op = side or ("above" if target >= quote["price"] else "below")
    row = _store_alert(db, channel, sender, symbol, label, op, target)
    return (f"好，{label} {SIDES[op]} {target:g} 就通知你（現在 {quote['price']:g}）。#{row['id']}\n"
            "大約每 5 分鐘看一次，報價可能延遲 15 到 20 分鐘。傳「我的到價」看清單。")


def alert_rows(db, owner):
    """他還沒到的到價，不管當初是用哪個身分設的。"""
    import line_cooldown  # noqa: PLC0415
    senders = line_cooldown.senders_for(db, owner)
    return [dict(r) for r in db.execute(f"SELECT * FROM price_alerts WHERE done=0 AND sender IN "
                                        f"({','.join('?' * len(senders))}) ORDER BY id", senders)]


_PRICE = re.compile(r"^(>=?|<=?|≥|≤)?\s*(\d+(?:\.\d+)?)$")


def is_alert(args):
    """reminder 工具這一次說的是到價（有 price，或編號是 P 開頭），不是時間到的提醒。"""
    return args.get("price") not in (None, "") or str(args.get("id") or "").strip().lstrip("#").upper().startswith("P")


async def alert_tool(db, owner, args, booster):
    """她的 reminder 工具裡到價那種：設、改、取消、列出到價提醒；形狀和 line_schedule.remind_tool 一樣，回 (文字, 有沒有錯)。"""
    action, what = args.get("action"), str(args.get("text") or "").strip()
    rows = alert_rows(db, owner)
    listing = "\n".join(map(alert_line, rows)) or "（目前沒有到價提醒）"
    if action == "list":
        return listing, False
    row = None
    if action in ("change", "cancel"):
        row = next((r for r in rows if str(r["id"]) == str(args.get("id") or "").strip().lstrip("#Pp")), None)
        if row is None:
            return f"沒有這個編號的到價提醒（或已經通知過了），什麼都沒動。目前的：\n{listing}", True
    if action == "cancel":
        with db:
            db.execute("UPDATE price_alerts SET done=1 WHERE id=?", (row["id"],))
        return f"取消了：{alert_line(row)}", False
    said = _PRICE.match(str(args.get("price") or "").replace(",", "").strip())
    side = {">": "above", "≥": "above", "<": "below", "≤": "below"}.get(((said and said[1]) or "")[:1])
    target = float(said[2]) if said else row["target"] if row and not args.get("price") else 0
    if not target or not (what or row):
        return "到價要有 text（股票或貨幣名）和 price（「>=2400」「<=0.2」），沒存。", True
    try:
        if what or not row:
            symbol, label, quote = await asyncio.wait_for(_resolve(booster, what), ALERT_LOOKUP)
        else:
            symbol, label = row["symbol"], row["label"]
            quote = await asyncio.wait_for(booster.quote(symbol), ALERT_LOOKUP)
    except (asyncio.TimeoutError, httpx.HTTPError, ValueError) as exc:
        return f"報價現在查不到（{type(exc).__name__}），沒存。", True
    if not symbol:
        return f"認不得「{what}」是哪個股票、指數或貨幣，沒存；用全名或代號再試。", True
    if not quote:
        return f"現在查不到 {label} 的報價，沒存。", True
    op = side or (row["op"] if row and not said else "above" if target >= quote["price"] else "below")
    now = f"（現在 {quote['price']:g} {quote.get('currency') or ''}".rstrip()
    if quote["price"] >= target if op == "above" else quote["price"] <= target:
        now += "，已經到了，幾分鐘內就會通知他"
    now += "；約每 5 分鐘看一次，報價可能慢 15～20 分鐘，通知一次就結束）"
    if not enabled(db, "line", owner, "alerts"):
        now += "\n他把「到價」通知關掉了，開之前不會傳（他可以打「/通知 到價 開」）。"
    if action == "add":
        same = next((r for r in rows if (r["symbol"], r["op"], r["target"]) == (symbol, op, target)), None)
        if same:
            return f"本來就有一模一樣的，沒有再加：{alert_line(same)}{now}", False
        return f"設好了：{alert_line(_store_alert(db, 'line', owner, symbol, label, op, target))}{now}", False
    with db:
        done = db.execute("UPDATE price_alerts SET symbol=?, label=?, op=?, target=? WHERE id=? AND done=0",
                          (symbol, label, op, target, row["id"])).rowcount
    if not done:
        return "這個剛剛到價通知了，沒改到；list 看現在的樣子。", True
    return f"改好了：{alert_line({**row, 'label': label, 'op': op, 'target': target})}{now}\n原本是：{alert_line(row)}", False


def notify_command(db, channel, sender, rest):
    parts = rest.split()
    if len(parts) == 2 and parts[0] in SWITCHES and parts[1] in ("開", "關", "on", "off"):
        with db:
            db.execute("INSERT OR REPLACE INTO care_settings VALUES (?, ?, ?, ?)",
                       (channel, sender, SWITCHES[parts[0]], int(parts[1] in ("開", "on"))))
        return f"{parts[0]}{'打開' if parts[1] in ('開', 'on') else '關掉'}了。"
    lines = [f"{label}：{'開' if enabled(db, channel, sender, key) else '關'}" for label, key in SWITCHES.items()]
    return (f"{HER}的主動通知（送到哪邊看設定頁「主動訊息和通知送哪邊」）：\n" + "\n".join(lines)
            + "\n\n開關：/通知 週報 關、/通知 生日 開\n"
              f"到價：跟{HER}說「台積電漲到 2400 通知我」；生日、紀念日：跟{HER}說「記住我生日是 3 月 14 日」。")


# ---------- 定時工作 ----------

class Care:
    def __init__(self, scheduler):
        self.s = scheduler
        self.db = scheduler.db
        self._last_alert = 0.0
        self._last_health = 0.0
        self._health_bad = {}
        self._last_spend = 0.0
        self._daily = None  # 背景的每日工作（備份、夜間整理…）

    def owner(self):
        """和通道無關的主人（先 Discord 主人，沒有再 LINE 主人；schedule_host.owner）。
        現有資料兩邊是同一個 principal，所以設定、提醒、開關讀到的都和以前同一份。"""
        import schedule_host  # noqa: PLC0415
        return schedule_host.owner(self.db, getattr(self.s, "channel", None))

    async def tick(self, now):
        if time.time() - self._last_alert >= ALERT_EVERY:
            self._last_alert = time.time()
            await self.price_alerts()
        if time.time() - self._last_health >= HEALTH_EVERY:
            self._last_health = time.time()
            await self.health(now)
        owner = self.owner()
        if getattr(self.s, "webui", None):
            self.start_daily(owner, now)
        if not owner:
            return
        if time.time() - self._last_spend >= SPEND_EVERY:
            self._last_spend = time.time()
            await self.spend_warn(owner, now)
        await self.backup_warn(owner)
        try:  # 每週一次的品質評測（設定頁可關、可選星期幾）；在背景跑，不擋其他排程
            import line_evals  # noqa: PLC0415 - line_evals 引用 line_care
            line_evals.maybe_run(self.s, owner, now)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("weekly eval not started (%s)", type(exc).__name__)
        today = f"{now:%Y-%m-%d}"
        if mark(self.db, "occasions") != today:
            mark(self.db, "occasions", today)
            if enabled(self.db, "line", owner, "birthday"):
                await self._job("care:occasions", lambda: self.occasions(owner, now))
        month = f"{now:%Y-%m}"
        if now.day == 1 and now.hour >= 20 and mark(self.db, "review") != month:
            mark(self.db, "review", month)
            if enabled(self.db, "line", owner, "review"):
                await self._job("care:review", lambda: self.memory_review(owner))
        week = f"{now:%G-W%V}"
        if now.weekday() == 6 and now.hour >= 20 and mark(self.db, "weekly") != week:
            mark(self.db, "weekly", week)
            if enabled(self.db, "line", owner, "weekly"):
                await self.weekly(owner, now)

    async def _job(self, name, factory):
        """要讀全部記憶或打模型的那幾項（今天是什麼日子、月回顧）各放自己的 task：
        一天／一個月一次由上面的 mark 管（等於 coalesce），慢的不拖延價格提醒和健康檢查。"""
        import line_schedule  # noqa: PLC0415 - 互相引用
        if isinstance(getattr(self.s, "lanes", None), line_schedule.Lanes):  # 測試用的假排程沒有：照舊直接做
            return await self.s.job(name, factory)
        return await factory()

    def start_daily(self, owner, now):
        """備份、夜間整理：第一次補日記可能跑十分鐘以上，放背景做，
        不擋到期的提醒和早報。上一輪還沒做完就不再開一份。"""
        if self._daily is not None and not self._daily.done():
            return
        self._daily = asyncio.create_task(self.daily(owner, now))

    def stop_daily(self):
        if self._daily is not None and not self._daily.done():
            self._daily.cancel()

    async def daily(self, owner, now):
        try:
            import line_memory_backup  # noqa: PLC0415 - 互相引用 line_care
            await line_memory_backup.daily(self.s, owner, now)
        except Exception as exc:  # noqa: BLE001 - 備份失敗明天再試，不影響其他排程
            LOG.warning("memory backup failed (%s)", type(exc).__name__)
        if self.db is not None and now.hour >= 4 and mark(self.db, "selfmem") != now.strftime("%Y-%m-%d"):
            try:  # 她自己做過、說過的事寫進他用的同一個記憶庫（line/self），之後撈相關、整併都含她的
                import line_selfmem  # noqa: PLC0415
                await line_selfmem.sync(self.s.webui, self.db, owner, now.timestamp())
                mark(self.db, "selfmem", now.strftime("%Y-%m-%d"))
            except Exception as exc:  # noqa: BLE001 - 明天再寫，不影響其他排程
                LOG.warning("selfmem sync failed (%s)", type(exc).__name__)
        context = getattr(self.s.webui, "context", None)
        force = False
        if context is not None and hasattr(context, "take_manual_nightly"):
            try:  # 面板按「現在跑一次夜間整理」或本機觸發檔
                force = bool(context.take_manual_nightly())
            except Exception as exc:  # noqa: BLE001
                LOG.warning("manual nightly flag unreadable (%s)", type(exc).__name__)
        if context is not None and hasattr(context, "nightly") and (now.hour >= 4 or force):
            try:  # 每天一次：昨天的對話摘要、補記憶重要度（便宜模型，約一兩次呼叫）
                await (context.nightly(self.s.webui, force=True) if force else context.nightly(self.s.webui))
            except Exception as exc:  # noqa: BLE001
                LOG.warning("nightly memory work failed (%s)", type(exc).__name__)

    def spend_db(self):
        """封存資料庫（本月花費、每月上限都記在它的 meta 表）。"""
        return getattr(getattr(getattr(self.s, "webui", None), "context", None), "db", None)

    async def spend_warn(self, owner, now):
        """本月花費到 80%：每個帳戶每個月提醒一次（固定文字，只有數字；standby 開著先存起來；送哪邊照設定）。"""
        try:
            import line_spend  # noqa: PLC0415
            texts = line_spend.warn_due(self.spend_db(), now)
        except Exception as exc:  # noqa: BLE001 - 算不出來下次再算
            LOG.warning("spend check failed (%s)", type(exc).__name__)
            return
        for text in texts:
            await self.notice(owner, text)

    async def backup_warn(self, owner):
        """主腦沒額度、帳單或金鑰有問題而改用備援：這段期間跟他說一次。"""
        try:
            import xl_guard  # noqa: PLC0415
            text = xl_guard.notice_due(self.db) if enabled(self.db, "line", owner, "health") else ""
        except Exception as exc:  # noqa: BLE001 - 讀不到下次再看
            LOG.warning("backup notice check failed (%s)", type(exc).__name__)
            return
        if text:
            await self.notice(owner, text)
        await self.brain_warn(owner)

    async def brain_warn(self, owner):
        """他換的模型不能用、已經退回上一個：同一次選擇只說一次。"""
        try:
            import ob_brain  # noqa: PLC0415
            news = ob_brain.failed_news(mark(self.db, "brain_told"))
            if news:
                mark(self.db, "brain_told", news[0])
        except Exception as exc:  # noqa: BLE001 - 讀不到下次再看
            LOG.warning("brain notice check failed (%s)", type(exc).__name__)
            return
        if news:
            await self.notice(owner, news[1])

    def spend_stopped(self, work, model, now):
        """本月花費到上限：這個背景工作的模型呼叫先停（記 skipped:spend_cap 次數）。"""
        try:
            import line_spend  # noqa: PLC0415
            db = self.spend_db()
            if line_spend.stopped(db, model, now):
                line_spend.note_skip(db, work, now)
                return True
        except Exception as exc:  # noqa: BLE001
            LOG.warning("spend gate failed (%s)", type(exc).__name__)
        return False

    async def price_alerts(self):
        rows = self.db.execute("SELECT * FROM price_alerts WHERE done=0").fetchall()
        if not rows:
            return
        booster = getattr(self.s.webui, "booster", None) or web_boost.WebBoost(self.s.http)
        quotes = {}
        for row in rows:
            if not enabled(self.db, row["channel"], row["sender"], "alerts"):
                continue
            if row["symbol"] not in quotes:
                try:
                    quotes[row["symbol"]] = await booster.quote(row["symbol"])
                except (httpx.HTTPError, ValueError) as exc:
                    LOG.warning("alert quote failed (%s)", type(exc).__name__)
                    quotes[row["symbol"]] = None
            q = quotes[row["symbol"]]
            if not q:
                continue
            hit = q["price"] >= row["target"] if row["op"] == "above" else q["price"] <= row["target"]
            if not hit:
                continue
            with self.db:  # AND done=0：查報價的這幾秒他可能剛取消，取消了就不送
                marked = self.db.execute("UPDATE price_alerts SET done=1 WHERE id=? AND done=0",
                                         (row["id"],)).rowcount
            if not marked:
                continue
            verb = "漲到" if row["op"] == "above" else "跌到"
            said = line_phrases.phrase(
                self.db, row["sender"], "price", label=row["label"], verb=verb, target=f"{row['target']:g}",
                price=f"{q['price']:g}", currency=q["currency"], when=f"{q['when']:%m/%d %H:%M}")
            try:
                await self.send(row["channel"], row["sender"], said)
            except BaseException:  # 沒送出去：改回未完成，下一輪再送
                with self.db:
                    self.db.execute("UPDATE price_alerts SET done=0 WHERE id=?", (row["id"],))
                raise
            import line_reachout  # noqa: PLC0415
            line_reachout.said(self.db, row["sender"], said, "said:price")

    async def occasions(self, owner, now):
        """今天是她記過、標成每年都有的日子（生日、紀念日）：把這件事放進她的事實（醒來和聊天都看得到），要不要說、怎麼說她自己決定。"""
        import line_facts  # noqa: PLC0415
        import xl_bond  # noqa: PLC0415
        import xl_idle  # noqa: PLC0415 - 互相引用
        today = now.date()
        said = [r["text"] for r in xl_bond.rows(self.db, owner) if r["yearly"] and xl_bond.his_day(r, today) == today]
        facts = getattr(getattr(self.s.webui, "context", None), "db", None)
        if facts is not None:  # 每五輪整理的那本：她標 yearly 的
            meta = {k: {"day": v["event_date"], "yearly": 1} for k, v in line_facts.meta(facts).items() if v["fact_kind"] == "yearly"}
            if meta:
                said += [m.get("content") or "" for m in await line_memory.read_memories(self.s.webui) or []
                         if m.get("id") in meta and xl_bond.his_day(meta[m["id"]], today) == today]
        xl_idle.set_occasions(self.db, list(dict.fromkeys(text for text in said if text)), now.timestamp())

    async def memory_review(self, owner):
        """每月 1 日：這一個月記了他什麼，當成事實放到她眼前；要不要跟他對、怎麼說由她。"""
        memories = await line_memory.read_memories(self.s.webui)
        if not memories:
            return
        picked = [m for m in memories if (m.get("path") or "").endswith(("preferences", "profile"))] or memories
        import line_cooldown  # noqa: PLC0415  # 他說不用管或已結束／取消的事，回顧也先跳過
        import line_topics  # noqa: PLC0415
        picked = [
            m for m in picked
            if not line_cooldown.blocks(self.db, owner, m.get("content") or "")
            and not line_topics.blocks(self.db, owner, m.get("content") or "")
        ]
        if not picked:
            return
        since = time.time() - MONTH_S
        when = lambda m: float(m.get("updated_at") or m.get("created_at") or 0)  # noqa: E731
        picked = sorted((m for m in picked if when(m) > since), key=when, reverse=True)
        if not picked:
            return
        import xl_idle  # noqa: PLC0415
        xl_idle.leave_fact(self.db, "month_kept", f"這一個月我記下、改過他的事 {len(picked)} 件，最近的是："
                           + "；".join(clip((m.get("content") or "").strip(), 60) for m in picked[:5]))

    async def proactive(self, owner, text, kind):
        """程式自己送的祝賀：跟「主動找你」過同一關（line_deliver.allow_proactive）。被擋就不推播、改存起來，他下次傳訊息或點「看結果」時一起送（不會整則消失）。
        提到他說不用管的事（line_cooldown）：這次不送。"""
        import line_cooldown  # noqa: PLC0415
        import line_topics  # noqa: PLC0415
        if line_cooldown.blocks(self.db, owner, text) or line_topics.blocks(self.db, owner, text):
            LOG.info("%s skipped (he said to leave the topic alone or topic closed)", kind)
            return
        allowed, why = line_deliver.allow_proactive(self.db, owner)
        if not allowed:
            LOG.info("%s held instead of pushed (%s)", kind, why)
            self.s.hold(self.db, "discord", owner, text)
            return
        sent = await self.send("line", owner, text, kind=kind)  # 冷卻、每天上限兩邊共用這一份（送哪邊都只記一次）
        line_deliver.record_proactive(self.db, owner, kind, channel=_first(sent))  # 記實際送出的通道
        import line_reachout  # noqa: PLC0415 - 她說過的話：大腦下一輪帶進會話
        line_reachout.said(self.db, owner, text, "said:care")

    async def notice(self, owner, text):
        """系統通知（週報、看門狗、服務掛掉／恢復）：standby 開著時先存起來，關掉以後再一起看。"""
        if line_deliver.standby_on(owner):
            self.s.hold(self.db, "discord", owner, text)
            xl_app_say.system(self.db, owner, text)  # App 那份也先等，關掉 standby 才出現
            return
        await self.send("line", owner, text, role="settings")

    async def send(self, channel, owner, text, *, role="chat", kind=""):
        """照「主動訊息和通知送哪邊」送（Scheduler.route）。chat → #夥伴；settings → #設定。
        排程沒有 route（測試的假排程）就照原本的 deliver。"""
        route = getattr(self.s, "route", None)
        if route is None:
            return await self.s.deliver(channel, owner, text)
        return await route(channel, owner, text, role=role, kind=kind)

    async def watchdog_alert(self, now):
        """看門狗（每 5 分鐘）一小時內重啟服務 3 次以上就推一則 LINE；同一件事 6 小時內只講一次。"""
        owner = self.owner()
        if not owner or not enabled(self.db, "line", owner, "health"):
            return
        restarts = watchdog_restarts(WATCHDOG_LOG, now.timestamp())
        if len(restarts) < WATCHDOG_RESTARTS:
            return
        if time.time() - float(mark(self.db, "watchdog_alert") or 0) < 6 * 3600:
            return
        mark(self.db, "watchdog_alert", str(time.time()))
        await self.notice(owner, (
            f"🔧 這一小時看門狗重新啟動了 {len(restarts)} 次服務（最近一次 {restarts[-1]}），"
            f"系統可能不太穩。現在看起來有恢復；如果{HER}回話怪怪的，重開電腦通常會好。"))

    async def xlhost_alert(self, now):
        """xl-host /health 的 alert（例如 finish_error）原本只記在看門狗 log。
        照「健康警示」同一條路講一次；同一側同一種 6 小時內只講一次。不帶任何對話內容。"""
        owner = self.owner()
        if not owner or not enabled(self.db, "line", owner, "health"):
            return
        for kind, at in sorted(xlhost_alerts(WATCHDOG_LOG, now.timestamp()).items()):
            key = f"xlhost_alert:{kind}"
            if time.time() - float(mark(self.db, key) or 0) < 6 * 3600:
                continue
            mark(self.db, key, str(time.time()))
            what = XLHOST_ALERT_TEXT.get(kind, f"回報了問題（{kind}）")
            await self.notice(owner, f"⚠️ {HER}那邊 {at} 前後{what}。"
                              "如果你在等她回話，可以再傳一次；一直出現的話看一下紀錄檔。")

    async def health(self, now):
        try:
            await self.watchdog_alert(now)
            await self.xlhost_alert(now)
        except (OSError, ValueError) as exc:
            LOG.warning("watchdog alert check failed (%s)", type(exc).__name__)
        checks = {BRAIN: None}
        if getattr(self.s, "dsh_url", None):
            checks[DSH] = self.s.dsh_url.rstrip("/") + "/health"
        owner = self.owner()
        for name, url in checks.items():
            try:
                if url is None:
                    good = await brain_ok(self.s.http)
                else:
                    response = await self.s.http.get(url, timeout=8)
                    good = 200 <= response.status_code < 400  # 404／401 代表網址或服務不對，不算健康
                    if name == DSH and good:
                        plugins_note(response)
            except httpx.HTTPError:
                good = False
            bad = self._health_bad.get(name, 0)
            if good:
                if bad >= 2 and owner and enabled(self.db, "line", owner, "health"):
                    await self.notice(owner, f"✅ {name} 恢復正常了（{now:%H:%M}）。")
                self._health_bad[name] = 0
                continue
            self._health_bad[name] = bad + 1
            if bad + 1 == 2 and owner and enabled(self.db, "line", owner, "health"):
                await self.notice(owner, f"⚠️ {name} 連續 20 分鐘連不上（{now:%H:%M}），{HEALTH_HINT[name]}")

    async def weekly(self, owner, now):
        since = (now - timedelta(days=7)).timestamp()
        lines = [f"📊 {HER}週報（{(now - timedelta(days=6)):%m/%d}～{now:%m/%d}）"]
        total = weekly_replies(self.spend_db(), since)
        if total is not None:
            lines.append(f"這週一共回了 {total} 則。")
        balance = await self.deepseek_balance()
        if balance:
            lines.append(f"備援帳戶餘額（DeepSeek）：{balance}。")  # DeepSeek 只剩主腦失敗時的備援
        reminders = self.db.execute("SELECT count(*) FROM reminders WHERE done=0").fetchone()[0]
        alerts = self.db.execute("SELECT count(*) FROM price_alerts WHERE done=0").fetchone()[0]
        lines.append(f"還在排隊的提醒 {reminders} 個、到價通知 {alerts} 個。")
        try:  # 她看了什麼、主動說了幾則、忍住幾次、各花多少、抽查筆記網址（設定頁可關）
            import line_ownlife  # noqa: PLC0415
            life = await line_ownlife.weekly_lines(self.db, owner, self.spend_db(), now)
            lines.extend(life)
            if life:
                lines.append("")
        except Exception as exc:  # noqa: BLE001 - 這段出錯不要讓整份週報送不出去
            LOG.warning("weekly ownlife section failed (%s)", type(exc).__name__)
        lines.append("不想收週報就傳「/通知 週報 關」。")
        await self.notice(owner, "\n".join(lines))

    async def deepseek_balance(self):
        return await deepseek_balance(self.s.webui, self.s.http)


def plugins_note(response):
    """DSH 服務說哪個外掛和設定不合：記著給 bridge 的 /health，有變才寫一次日誌。只警告，不影響「連不連得上」的判斷。"""
    try:
        alert = [str(item)[:120] for item in (response.json().get("plugins_alert") or [])][:20]
    except (ValueError, AttributeError, TypeError):
        return
    if alert and alert != build_info.PLUGINS["alert"]:
        LOG.warning("plugins differ from the settings: %s", ", ".join(alert))
    build_info.PLUGINS["alert"] = alert


async def brain_ok(http):
    """她的大腦（xl-host，127.0.0.1:15950）在不在。走 bridge 送訊息給她的同一支連線（同一把 token）：
    連不上、token 不在、401／5xx 都算不在，因為那時他的訊息也一樣送不進去。"""
    import xl_channel  # noqa: PLC0415 - 只有健康檢查用得到
    try:
        return (await xl_channel.HttpHost(http)._call("GET", "/health", timeout=8)).get("ok") is True
    except (xl_channel.HostDown, httpx.HTTPError, ValueError):
        return False


def weekly_replies(archive, since):
    """since（epoch 秒）以後她回了幾則（不分 LINE／Discord）。數一般聊天的封存庫。
    不數 jobs：那張表只留 3 天。沒有封存庫或讀不到回 None（週報就不寫這行，不寫成 0）。"""
    if archive is None:
        return None
    try:
        return archive.execute("SELECT count(*) FROM archive WHERE role='assistant' AND ts>=?", (since,)).fetchone()[0]
    except Exception as exc:  # noqa: BLE001 - 少這一行不影響週報
        LOG.warning("weekly reply count failed (%s)", type(exc).__name__)
        return None


def deepseek_key(webui):
    direct = xl_quick.direct_of(webui)
    return (direct._keys if direct is not None else xl_quick._KEYS).get("deepseek") or ""


async def deepseek_balance(webui, http):
    """DeepSeek 備援帳戶餘額（只讀）。金鑰用背景整理直連那一把（Line.ps1 從 line.clixml 給的 XL_QUICK_DEEPSEEK_KEY，不再問 Open WebUI）；沒有金鑰或查不到就略過。週報和桌寵右鍵共用。"""
    key = deepseek_key(webui)
    if not key:
        return ""
    try:
        response = await http.get("https://api.deepseek.com/user/balance",
                                  headers={"Authorization": f"Bearer {key}"}, timeout=10)
        infos = response.json().get("balance_infos") or []
    except Exception as exc:  # noqa: BLE001 - 餘額只是附加資訊
        LOG.info("deepseek balance skipped (%s)", type(exc).__name__)
        return ""
    return "、".join(f"{i.get('total_balance')} {i.get('currency')}" for i in infos if i.get("total_balance"))


def _first(sent):
    """route 回的實際通道（tuple）取第一個；假排程回 None、暫存回 () 都當 LINE（跟以前一樣）。"""
    return sent[0] if isinstance(sent, tuple) and sent else "line"
