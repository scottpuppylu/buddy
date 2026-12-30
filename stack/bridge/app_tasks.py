"""

正在做和等著做的問 xl-host（xl_tasks，真的在跑的那份佇列）；做完、沒做成、取消的看工作帳（xl_work），他當時怎麼說的看封存庫、手機的收件匣和 selfwork_log。
不另開一本帳。她自己惦記的事（mind_note）不在這裡。格式見 APP1_PROTOCOL.md「交代的事」；頁面分區照 DSH Go 的 companion_tasks_page.dart。
"""
import asyncio
import json
import logging
import sqlite3
import time

import app_facts
import app_past
import discord_media
import guard_events
import his_acts
import xl_after
import xl_app
import xl_channel
import xl_tasks
import xl_work

LOG = logging.getLogger("buddy.app_tasks")
RUNNING, UNSENT, ASKING, AGAIN = "還沒拿到結果，可能還在跑", "結果還沒送到你那邊", "在等你回", "已經再說一次了"
SAY = {"approved": "這件要先問過你才能做，直接跟她說一聲，她會再問你一次。", "gone": "當時的話不在了，再跟她說一次就好。",
       "files": "當時附的檔案這次沒有帶上，只把話再說了一次。", "busy": "她現在連不上，等一下再試。",
       "used": "這件剛剛已經結束了。", "stopped": "好，叫它停了。"}


ASKED = {"asked": "她回你了，最後問了一句", "answered": "你回她了，後面的在聊天裡"}   # 她沒說做完沒有的，只寫發生了什麼


def _flat(text):
    return " ".join(str(text or "").split())


def _approved(text):
    return text.startswith(xl_tasks.APPROVED)


def shown(text):
    """給他看的那句。按「照這樣做」的那種，原文是給她看的指示，換成他按的是哪幾件。"""
    if not _approved(text):
        return text[:xl_tasks.ASK_MAX]
    things = [part.partition(" 做完跟我說結果")[0].replace("｜", " ") for part in _flat(text).split(" - ")[1:]]
    return ("你按了「照這樣做」：" + "、".join(things))[:xl_tasks.ASK_MAX]


class Ask:
    """他當時怎麼說的。整句在封存庫（回完才有）和手機的收件匣；工作帳那邊最多 200 字，是連發併完的樣子，拿來對是不是同一件。"""

    def __init__(self, db, archive, kept):
        self.db, self.archive, self.kept = db, archive, kept   # kept(檔案編號)：還在不在這台電腦上

    def _one(self, db, sql, *args):
        try:
            found = db.execute(sql, args).fetchone() if db is not None else None
        except sqlite3.Error:   # 還沒有這張表
            return None
        return found

    def _found(self, row):
        """(他說的, 是不是整句, 附的檔)。"""
        rid = row["request_id"]
        log = self._one(self.db, "SELECT ask FROM selfwork_log WHERE request_id=?", rid)
        log = str(log[0] or "") if log else xl_work.dropped_ask(row)
        ident = rid.removeprefix(xl_channel.xl_host.REQUEST_PREFIX + "app-").removeprefix(xl_app.TAP[:-1] + "-")   # rid_of 的反方向
        mine = row["channel"] == "app" and self._one(self.db, "SELECT text, more FROM app_inbox WHERE key=?", "self:" + ident)
        text, files = (mine[0], json.loads(mine[1]).get("files") or []) if mine else ("", [])
        if files:
            return text, True, files
        past = self._one(self.archive, "SELECT content FROM archive WHERE msg_id=?", xl_after.message_ids(rid)["user"])
        if past and past[0]:
            return app_past.words(past[0]), True, []
        cut = log.endswith("…") or len(log) >= xl_tasks.ASK_MAX
        if text and (not log or _flat(text).startswith(log.removesuffix("…")) if cut or not log else _flat(text) == log):
            return text, True, []
        return log, bool(log) and not cut, []

    def text(self, row):
        return shown(self._found(row)[0])

    def again(self, row):
        """再說一次要送的：(送進聊天的那一筆, 他看到自己說的, 附的檔, 補一句)；不行就 (None, 原因, [], "")。"""
        text, whole, files = self._found(row)
        if _approved(text):   # 重送會被當成他又同意了一次
            return None, "approved", [], ""
        if files and all(self.kept(file["id"]) for file in files):
            return discord_media.MEDIA_PREFIX + json.dumps({"src": "app", "caption": text, "items": [
                {"file": file["id"], **{name: file[name] for name in ("name", "mime", "size")}} for file in files]},
                ensure_ascii=False), text, files, ""
        return (text, text, [], SAY["files"] if files else "") if text and whole else (None, "gone", [], "")


def state_of(row):
    """工作帳的一列 → (分區, 原因)。"""
    reason, status = str(row["reason"] or ""), row["status"]
    if row["delivery"] == "cancelled" or status == "cancelled":
        return "cancelled", ""
    if row["outcome"] == "done":
        return "done", ASKED.get(reason, "") if status == "done" or row["delivery"] in ("waiting", "sending") else UNSENT
    if status == "partial":
        return "partial", xl_work._limit_reason(row).strip("（）")  # noqa: SLF001
    if status == "pending":
        return ("asking", ASKING) if reason == "waiting" else ("partial", RUNNING)
    return "failed", xl_work.FAIL_WORDS.get(reason, "出錯了")


def _again(db, old="", new=""):
    """這件已經再說過一次 → 新的那件的編號；沒有就空字串。new：反過來問它是不是「再說一次」那一則。"""
    try:
        found = db.execute("SELECT new, old FROM app_again WHERE " + ("new=?" if new else "old=?"), (new or old,)).fetchone()
    except sqlite3.Error:   # 還沒再說過
        return ""
    return found[bool(new)] if found else ""


def repeated(db, rid):
    """這一則是他按「再說一次」送的，不是他當場打的字（權限照按鈕算，xl_app_live）。"""
    return bool(_again(db, new=rid))


class Tasks:
    """掛在 xl_app_live.Live 上。"""

    def __init__(self, live):
        self.live, self.db, self.covered = live, live.db, False

    def _ask(self):
        try:
            archive = self.live.hooks["archive"]() if "archive" in self.live.hooks else None
        except Exception:  # noqa: BLE001 - 封存還沒接上
            archive = None
        return Ask(self.db, archive, self.live.store.file)

    def asks(self):
        return {"work": self.work, "work_act": self.act}

    def _standby(self):
        """standby 開著：這一頁和其他畫面一樣先收起來；開著的這段時間只記一次。"""
        on = self.live.app.standby_now()
        if on and not self.covered:
            guard_events.note("app_standby", "work", "block", "app.work")
        self.covered = on
        return on

    async def _running(self):
        try:
            return await self.live.channel.host.tasks()
        except Exception as exc:  # noqa: BLE001 - xl-host 沒開：先看帳上的
            LOG.info("app work: host not asked (%s)", type(exc).__name__)
            return []

    # --- 清單 ---
    async def work(self, want):
        if self._standby():
            return {"items": [], "next": "", "more": False}
        now = await self._running()
        return await asyncio.to_thread(self._page, want, now)

    def _page(self, want, now):
        busy, dues = {row["id"] for row in now}, app_facts.dues(self.db)
        ask, last, more = self._ask(), want["before"], False
        items = [] if want["before"] else [*(self._past(row, ask, dues) for row in self._asking(busy)), *(self._now(row, dues) for row in now)]
        found = []
        for row in self._rows(want["before"]):
            if row["request_id"] in busy or state_of(row)[0] == "asking" or row["tools"] and not xl_tasks.used(row["tools"]):
                continue
            if len(found) == want["limit"]:
                more = True
                break
            found.append(self._past(row, ask, dues))
            last = f"{row['updated']!r}|{row['request_id']}"
        return {"items": [*items, *found], "next": last if more else "", "more": more}

    def _asking(self, busy):
        """停下來等他回的，新的在前。和正在做的一樣只在第一頁：畫面上「還沒做完」那格不往下翻。"""
        xl_work.get(self.db, "")
        rids = self.db.execute("SELECT request_id FROM ob_work WHERE status='pending' AND reason='waiting' AND delivery<>'cancelled' "
                               "ORDER BY updated DESC, rowid DESC").fetchall()
        return [row for row in (xl_work.get(self.db, rid) for (rid,) in rids) if row is not None and row["request_id"] not in busy]

    def _rows(self, before):
        """工作帳由新到舊；同一刻的看誰先建立（rowid）。"""
        at, _, ident = before.partition("|")
        try:
            mark = (float(at), ident) if before else (float("inf"), "")
        except ValueError:
            return
        xl_work.get(self.db, "")   # 還沒有這張表就先建
        while True:
            rids = self.db.execute("SELECT request_id, updated FROM ob_work WHERE (updated, rowid) < "
                                   "(?, COALESCE((SELECT rowid FROM ob_work WHERE request_id=?), 0)) "
                                   "ORDER BY updated DESC, rowid DESC LIMIT 50", mark).fetchall()
            for rid, _updated in rids:
                row = xl_work.get(self.db, rid)
                if row is not None:
                    yield row
            if len(rids) < 50:
                return
            mark = (rids[-1][1], rids[-1][0])

    @staticmethod
    def _now(row, dues):
        return {"id": row["id"], "state": row["state"], "text": shown(row["text"]), "at": int(row["at"]), "from": row["channel"],
                "why": "", "due": int(dues.get(row["id"], 0)), "can": ["cancel", "due"], "steps": row["steps"], "helpers": row["helpers"]}

    def _past(self, row, ask, dues):
        state, why = state_of(row)
        if state != "done" and _again(self.db, row["request_id"]):   # 接下來看新的那件
            why, can = AGAIN, []
        else:
            can = [] if state == "done" else ["cancel", "due"] if state == "asking" else ["due"] if why == RUNNING or ask.again(row)[0] is None else ["retry", "due"]
        return {"id": row["request_id"], "state": state, "text": ask.text(row), "at": int(row["updated"]), "from": row["channel"], "why": why,
                "due": int(dues.get(row["request_id"], 0)), "can": can, "steps": xl_tasks.steps(row["tools"]), "helpers": []}

    # --- 動一件 ---
    async def act(self, want):
        if self._standby():
            return xl_app.fail("standby", "現在先不動這裡的事。")
        return await getattr(self, "_" + want["op"])(want, want["work"])

    async def _cancel(self, _want, rid):
        now = next((row for row in await self._running() if row["id"] == rid), None)
        try:
            was = await self.live.channel.host.stop_task(rid)
        except Exception as exc:  # noqa: BLE001 - 沒停到就說沒停到，手機用同一個 id 再送
            LOG.warning("app work: cancel failed (%s)", type(exc).__name__)
            return xl_app.fail("busy", SAY["busy"])
        if was:
            his_acts.note(self.db, "", f"在手機上取消了交代{his_acts.ME}的「{his_acts.clip(shown(now['text']))}」" if now else
                          f"在手機上取消了交代{his_acts.ME}的一件事", time.time(), tell=True)
            return {"say": "取消了。" if was == "waiting" else "取消了，已經做的不會自動還原。"}
        row = xl_work.get(self.db, rid)
        if row is not None and state_of(row)[0] == "asking":   # 她停下來問他，他說不用做了
            xl_work.cancelled(self.db, rid)
            his_acts.note(self.db, "", f"在手機上取消了交代{his_acts.ME}的「{his_acts.clip(self._ask().text(row))}」", time.time(), tell=True)
            return {"say": "取消了，已經做的不會自動還原。"}
        return self._ended(rid)

    def _ended(self, rid):
        return xl_app.fail("used", SAY["used"]) if xl_work.get(self.db, rid) else xl_app.fail("not_found")

    async def _retry(self, want, rid):
        row = xl_work.get(self.db, rid)
        if row is None:
            return xl_app.fail("not_found")
        state, why = state_of(row)
        ident = xl_app.TAP + want["id"]
        fresh, before = xl_channel.rid_of(ident, "app"), _again(self.db, rid)
        if before and before != fresh:   # 同一個 id 重送的不算
            return xl_app.fail("used", AGAIN + "。")
        if state != "done" and why not in (RUNNING, ASKING) and rid in {each["id"] for each in await self._running()}:
            why = RUNNING
        if state == "done" or why in (RUNNING, ASKING):
            return xl_app.fail("used", SAY["used"] if state == "done" else why + "。")
        prompt, said, files, note = self._ask().again(row)
        if prompt is None:
            return xl_app.fail("not_found", SAY[said])
        with self.db:   # 先記再送：送出去那一刻就要認得出是再說一次
            self.db.execute("CREATE TABLE IF NOT EXISTS app_again (old TEXT PRIMARY KEY, new TEXT NOT NULL UNIQUE)")
            first = self.db.execute("INSERT OR IGNORE INTO app_again (old, new) VALUES (?, ?)", (rid, fresh)).rowcount
        if not first and _again(self.db, rid) != fresh:   # 兩支手機同時按
            return xl_app.fail("used", AGAIN + "。")
        if self.live.submit(ident, prompt, time.time() * 1000) != "ok":
            with self.db:
                self.db.execute("DELETE FROM app_again WHERE old=? AND new=?", (rid, fresh))
            return xl_app.fail("busy", SAY["busy"])
        app_facts.move_due(self.db, rid, fresh, time.time())
        return {"say": note, "said": said, "more": {"files": files} if files else {}}

    async def _due(self, want, rid):
        now = next((row for row in await self._running() if row["id"] == rid), None)
        row = None if now else xl_work.get(self.db, rid)
        if now is None and (row is None or state_of(row)[0] == "done"):
            return self._ended(rid)
        app_facts.due(self.db, rid, shown(now["text"]) if now else self._ask().text(row), want["due"], time.time())
        return {"say": f"記下了，{app_facts._clock(want['due'])} 前。" if want["due"] else "期限拿掉了。"}  # noqa: SLF001

    async def _stop(self, want, rid):
        try:
            done = await self.live.channel.host.stop_task(rid, want["helper"])
        except Exception as exc:  # noqa: BLE001
            LOG.warning("app work: stop failed (%s)", type(exc).__name__)
            return xl_app.fail("busy", SAY["busy"])
        return {"say": SAY["stopped"]} if done else xl_app.fail("used", SAY["used"])
