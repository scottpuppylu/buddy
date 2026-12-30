"""Discord 送不出去不丟。

排程的主動訊息、通知送 Discord 失敗時，那則不會默默消失：
1. 送失敗 → 放進 discord_outbox，照設定頁「Discord 送不出去重試幾次」「重試間隔幾分鐘」重試（排程每 30 秒看一次）。
   不退回 LINE。重試次數設 0＝不重試，直接存起來。
2. 重試用完還是送不出去 → 改存暫存區（held_parts，channel='discord'），他點「看結果」拿得到。
3. 自動帶出：暫存區裡 Discord 的答案，他下次在 Discord 說話、她回完之後，排程自動補送到 #夥伴
   （開頭「（先前沒送到的）」），不用點「看結果」——跟 LINE 下次回覆自動附上暫存一樣。送成功才刪，送失敗放回。
standby 開著時：主動訊息（有 kind 的）的重試先等、自動帶出也先等，關掉以後再送。

抄誰：
- discord.py HTTPClient.request：5xx／連線錯誤重試、每次多等一點，429 照 retry_after 等——學「有限次數、
  隔一段時間再試」的做法（MIT）。我們的重試在排程裡跑（不卡住送出的那一刻），次數和間隔做成設定。
- Transactional outbox（microservices.io 的 outbox 模式）：要送的先寫進資料表、送成功才刪，斷線重開也不丟——學「先存再送」。
- 夥伴自己的 LINE 暫存（app.hold_answer／claim_held／drop_held）：重試用完的去處、帶出時的認領和放回都照它。

那一列的 kind 是 "pet_approval:<碼>"（不另外加欄位）；重試送到時：
- 還是同一個請求、沒過期 → 照原文送，附原本那顆「✅ 照這樣做」（line_authz.token_button）；
- 已經過期、按過了、或被新的請求取代 → 改送一句 PET_EXPIRED，不放可按的按鈕。
重試用完存暫存區時也照這個規則挑要存的字（過期就存那句話）。
"""
import logging
import sqlite3
import time
import types

import discord_confirm  # 沒回應的那一則，重試前先查有沒有送到
import line_authz
import line_deliver
import line_outbox
import guard_events
import transport
import xl_work  # 大腦交辦工作的回覆（kind xlwork:<request_id>）送到／存起來時更新狀態

LOG = logging.getLogger("buddy.discord_outbox")
CARRY_HEAD = "（先前沒送到的）\n"
CLAIM_STALE = 300  # 跟 app.CLAIM_STALE 一樣：標成正在送超過 5 分鐘就當沒人在送
BATCH = 20
PET_KIND = "pet_approval"
PET_EXPIRED = "剛剛那個請求已經過期了，要做的話再跟我說一次。"


def init(db):
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS discord_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                   "sender TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, "
                   "created_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL)")


def retries(db, sender):
    return int(line_deliver.setting(db, sender, "dc_retry"))


def gap(db, sender):
    return int(line_deliver.setting(db, sender, "dc_retry_gap")) * 60


def queue(sched, sender, role, text, kind="", now=None, *, lost=None, rest=None, ob_key=""):
    """Discord 剛送失敗的一則：放進重試佇列；設定是不重試就直接存進暫存區。
    lost：其實不知道送到沒的那一則（discord_confirm），省略＝剛剛那次送出留下的；重試前會先查。
    這種就算設定是不重試也先排著：直接存暫存區、之後自動帶出，等於可能送兩次。"""
    now = time.time() if now is None else now
    if lost is None:
        lost = discord_confirm.take_lost()
        if lost is not None:
            text, rest = discord_confirm.remaining(text, lost)
    if lost is None and retries(sched.db, sender) <= 0:
        sched.hold(sched.db, "discord", sender, text)
        _work(sched.db, kind, held=True)
        LOG.info("discord send failed, held (no retry)")
        return
    init(sched.db)
    with sched.db:
        row = sched.db.execute("INSERT INTO discord_outbox (sender, role, kind, text, created_at, attempts, next_at) "
                               "VALUES (?, ?, ?, ?, ?, 0, ?)",
                               (sender, role, kind or "", text, now, now + gap(sched.db, sender)))
        if lost is not None:
            discord_confirm.mark(sched.db, row.lastrowid, lost, rest or "", ob_key)
    LOG.info("discord send failed, queued for retry")


def queue_pet(db, hold, sender, text, action, now=None):
    """桌寵同意按鈕送不了 Discord（設定是只送 Discord）→ 放進重試佇列，不碰 LINE。
    hold：app.hold_answer（設定是不重試時直接存 Discord 暫存區，跟排程同一個去處）。
    按鈕本身不存，只記碼；重試時再看那個請求還在不在、過期了沒。"""
    kind = f"{PET_KIND}:{line_authz.action_token(action)}"
    queue(types.SimpleNamespace(db=db, hold=hold), sender, "chat", text, kind, now)


def _work(db, kind, **result):
    """xlwork 那一列的結果回寫交辦狀態（xl_work.on_retry）；壞掉不能擋住重試。"""
    if not xl_work.is_kind(kind):
        return
    try:
        xl_work.on_retry(db, kind, **result)
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_work retry note skipped (%s)", type(exc).__name__)


def is_pet(kind):
    return str(kind or "").partition(":")[0] == PET_KIND


def pet_payload(sender, kind, text, now=None):
    """重試補送桌寵同意按鈕：回 (要送的字, 按鈕)。請求還有效 → 原文＋原本那顆按鈕；
    過期／按過／被新的取代 → (PET_EXPIRED, ())，不送可按的按鈕。"""
    action = line_authz.token_button(sender, str(kind or "").partition(":")[2], now)
    if action:
        return text, (transport.Button.from_line(action),)
    return PET_EXPIRED, ()


def pending(db, sender=None):
    init(db)
    if sender is None:
        return db.execute("SELECT count(*) FROM discord_outbox").fetchone()[0]
    return db.execute("SELECT count(*) FROM discord_outbox WHERE sender=?", (sender,)).fetchone()[0]


async def _settle(sched, ident, sender, kind, now):
    """這一列當初沒有結論 → 先查頻道。回 None＝可以照常送；"sent"＝早就送到了；
    "rest"＝那一則送到了，後面的還沒（文字已換成後面的）；"wait"＝還是查不到，這次不送。"""
    lost = discord_confirm.marked(sched.db, ident)
    if lost is None:
        return None
    verdict = await discord_confirm.look_again(getattr(sched, "http", None), sched.discord_channel(), lost)
    if verdict == discord_confirm.UNSURE:
        with sched.db:
            if now - lost["since"] < discord_confirm.KEEP:
                sched.db.execute("UPDATE discord_outbox SET next_at=? WHERE id=?", (now + gap(sched.db, sender), ident))
            else:
                sched.db.execute("DELETE FROM discord_outbox WHERE id=?", (ident,))
                discord_confirm.unmark(sched.db, ident)
                LOG.warning("discord message still unsure after a day; not sent again")
                guard_events.note("discord_unsure", "gave_up", where="discord_outbox")
        return "wait"
    with sched.db:
        discord_confirm.unmark(sched.db, ident)
        if verdict == discord_confirm.MISSING:
            return None
        if lost["rest"]:
            sched.db.execute("UPDATE discord_outbox SET text=? WHERE id=?", (lost["rest"], ident))
        else:
            sched.db.execute("DELETE FROM discord_outbox WHERE id=?", (ident,))
    if lost["ob_key"]:
        line_outbox.mark(lost["ob_key"], "sent", db=sched.db)  # 她的【現場】不再說「不確定送到沒」
    LOG.info("discord message had arrived; not sent again")
    if lost["rest"]:
        return "rest"
    _work(sched.db, kind, sent=True)
    return "sent"


async def flush(sched, now=None):
    """到時間的重試送一次。成功就刪；失敗加一次，用完就改存暫存區。回傳 (送出, 改存) 則數。"""
    now = time.time() if now is None else now
    init(sched.db)
    rows = sched.db.execute("SELECT id, sender, role, kind, text, attempts FROM discord_outbox WHERE next_at<=? "
                            "ORDER BY id LIMIT ?", (now, BATCH)).fetchall()
    sent = held = 0
    for ident, sender, role, kind, text, attempts in rows:
        if kind and not xl_work.is_kind(kind) and line_deliver.standby_on(sender):
            continue  # standby 開著：主動訊息先不送，也不算一次重試（xlwork 是回他的話，和原本 chat 一樣照送）
        settled = await _settle(sched, ident, sender, kind, now)
        if settled in ("sent", "wait"):
            sent += settled == "sent"
            continue
        if settled == "rest":
            text = sched.db.execute("SELECT text FROM discord_outbox WHERE id=?", (ident,)).fetchone()[0]
        elif retries(sched.db, sender) <= 0:  # 設定是不重試：確定沒送到了，存起來等他來
            with sched.db:
                sched.db.execute("DELETE FROM discord_outbox WHERE id=?", (ident,))
            sched.hold(sched.db, "discord", sender, text)
            _work(sched.db, kind, held=True)
            held += 1
            continue
        if is_pet(kind):  # 桌寵同意按鈕：還有效才附按鈕，過期改說一句
            text, buttons = pet_payload(sender, kind, text, now)
            ok = await sched._discord(sender, role, text, kind, buttons=buttons)  # noqa: SLF001
        else:
            ok = await sched._discord(sender, role, text, kind)  # noqa: SLF001 - 排程自己的送出點
        if ok:
            with sched.db:
                sched.db.execute("DELETE FROM discord_outbox WHERE id=?", (ident,))
            _work(sched.db, kind, sent=True)
            sent += 1
            continue
        attempts += 1
        lost = discord_confirm.take_lost()
        if lost is not None:  # 這次重試又沒有結論：記下來，下次先查；不存暫存區（存了會自動帶出＝可能送兩次）
            left, rest = discord_confirm.remaining(text, lost)
            with sched.db:
                sched.db.execute("UPDATE discord_outbox SET text=?, attempts=?, next_at=? WHERE id=?",
                                 (left, attempts, now + gap(sched.db, sender), ident))
                discord_confirm.mark(sched.db, ident, lost, rest)
            continue
        if attempts >= retries(sched.db, sender):
            with sched.db:
                sched.db.execute("DELETE FROM discord_outbox WHERE id=?", (ident,))
            sched.hold(sched.db, "discord", sender, text)
            _work(sched.db, kind, held=True)
            held += 1
            LOG.warning("discord retry used up, held for later")
            continue
        with sched.db:
            sched.db.execute("UPDATE discord_outbox SET attempts=?, next_at=? WHERE id=?",
                             (attempts, now + gap(sched.db, sender), ident))
    return sent, held


def _held_rows(db, sender, now):
    return db.execute("SELECT id, text, created_at FROM held_parts WHERE channel='discord' AND sender=? "
                      "AND (claimed IS NULL OR claimed<?) ORDER BY seq, id", (sender, now - CLAIM_STALE)).fetchall()


XL_BUSY_WINDOW = 3600  # 秒；xl 列超過這麼久還沒回完就不再當成「正在回」


def _spoke_after(db, sender, since, channel="discord"):
    """他在 since 之後在 Discord（只有聊天頁的人看聊天頁）說過話，而且那則已經回完（沒有還在排隊或正在回的）。"""
    row = db.execute("SELECT max(received_at) FROM jobs WHERE sender=? AND channel=?", (sender, channel)).fetchone()
    if not row or not row[0] or row[0] <= since:
        return False
    # 交給收發站（xl-host）還沒回完的是 status='xl'，也算正在回。只看一小時內的，
    # 免得 xl-host 掛掉留下的列永遠擋住補送（bridge 重開也會把殘留的 xl 列標成 done）。
    busy = db.execute("SELECT 1 FROM jobs WHERE sender=? AND (status IN ('queued', 'running') "
                      "OR (status IN ('xl', 'xlhold') AND received_at>?)) LIMIT 1",
                      (sender, time.time() - XL_BUSY_WINDOW)).fetchone()
    return not busy


async def carry(sched, now=None):
    """Discord 的暫存答案：他之後在 Discord 說過話（而且她回完了）就自動補送，不用點「看結果」。回傳送出則數。"""
    now = time.time() if now is None else now
    try:
        senders = [row[0] for row in sched.db.execute(
            "SELECT DISTINCT sender FROM held_parts WHERE channel='discord'").fetchall()]
    except sqlite3.Error:  # 還沒有 held_parts 表
        return 0
    sent = 0
    for sender in senders:
        if line_deliver.standby_on(sender):
            continue
        rows = _held_rows(sched.db, sender, now)
        only = getattr(sched, "page_only", None)
        page = bool(rows and only and only(sender))  # 只有電腦上的聊天頁
        if not rows or not _spoke_after(sched.db, sender, min(row[2] for row in rows), "web" if page else "discord"):
            continue
        ids = [row[0] for row in rows]
        marks = ",".join("?" * len(ids))
        with sched.db:  # 先認領（「看結果」同時按也不會送兩次）
            claimed = sched.db.execute(
                f"UPDATE held_parts SET claimed=? WHERE id IN ({marks}) AND (claimed IS NULL OR claimed<?)",
                (now, *ids, now - CLAIM_STALE)).rowcount
        if claimed != len(ids):
            with sched.db:
                sched.db.execute(f"UPDATE held_parts SET claimed=NULL WHERE id IN ({marks}) AND claimed=?", (*ids, now))
            continue
        text = CARRY_HEAD + "\n\n——\n".join(row[1] for row in rows)
        if page:
            import line_schedule  # noqa: PLC0415 - 它也載入這支
            ok = bool(await line_schedule._hand(sched, sender, "chat", text))  # noqa: SLF001
        else:
            ok = await sched._discord(sender, "chat", text)  # noqa: SLF001
        with sched.db:
            if ok:
                sched.db.execute(f"DELETE FROM held_parts WHERE id IN ({marks})", ids)
            else:
                sched.db.execute(f"UPDATE held_parts SET claimed=NULL WHERE id IN ({marks})", ids)
        if ok:
            sent += 1
    return sent


async def tick(sched, now=None):
    """排程每輪叫一次：先重試，再帶出暫存。"""
    await flush(sched, now)
    await carry(sched, now)
