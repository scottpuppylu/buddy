"""大腦（xl-host）每一輪的流程掛鉤——指令分流、連發合併、取消、送出前清理、記帳。

xl_host.Host(turn=TurnFlow(...)) 才會用到；turn=None 時 xl-host 行為和沒有這支一樣。
Discord 一般聊天一律進 xl-host；app.py 不 import 這裡。

一輪的順序（Host 為主，這裡只掛在中間）：
  收件 receive ─┬─ 指令表 fast（xl_commands，而且有接 runner）→ 快速道（不排隊、不叫大腦、不寫主會話）
               ├─ 取消字＋這個聊天室有一輪在跑 → 這一輪作廢，舊答案不送；主會話不換
               └─ 其他 → 排隊（排滿照丟 QueueFull，薄轉接層說「我手上排太多了」，這裡不另外說）
  大腦工作執行緒 process_one ─ _gather（分段貼上，line_deliver.paste_*，唯一一份）
      → before（連發合併：只併已經排著的，不另外等）→ think
      → 失敗：failed（記帳）→ _fail_line（line_deliver.failure_text 一句，不加第二句）
      → 成功：xl_spoken.gate → 圖表 → finish（送出前清理 finish_reply＋記帳）→ plan_bubbles → answered

抄誰（細節見 stack/third_party/NOTICES.md）：
- 連發合併：dafeiyu-qqbot（MIT）合併上限（則數、1600 字）、附件和指令立刻送出不併；dsh-im-humanize（MIT）
  message-mode 的 queue 模式：想的時候他又傳，排進下一輪（我們把排著的併成一輪）。
- 取消：xiaokeai（Apache-2.0）Runtime 的「中止後這一輪作廢」；dsh-im-humanize 的 abortableSleep('superseded')。
- 記帳：dsh.report_usage（學 LiteLLM 的「唯一出口記、記實際模型」）。
"""
from __future__ import annotations

import collections
import logging
import threading
import time

import reply_pacing
import xl_commands
import xl_petstate
import xl_react
import xl_rethink
import xl_work

LOG = logging.getLogger("line.xl_turn")

SETTINGS = {
    "xlt_burst_merge": ("你連傳幾則（還在排隊的）併成一輪回", ("on", "off"), "on"),
    "xlt_burst_parts": ("最多併幾則", ("3", "4", "6", "8"), "6"),
    "xlt_burst_gap": ("相鄰兩則隔超過幾秒就不併", ("60", "120", "300", "600"), "120"),
    "xlt_rethink": ("還沒送出你又補一句，就一起重想", ("on", "off"), "on"),
    "xlt_rethink_max": ("同一段最多重想幾次", ("1", "2", "3", "5"), "2"),
    "xlt_after": ("回完之後的事交給 bridge 補做", ("on", "off"), "on"),
    "xlt_void_note": ("取消的那輪，下一輪跟她說沒送出去", ("on", "off"), "on"),
}
HINTS = {
    "xlt_burst_merge": "想的時候他又傳了好幾則：下一輪一起看、回一次（不另外等，不會變慢）；分段貼上照「收發站」那套先收齊",
    "xlt_burst_parts": "超過就分下一輪；附件、指令、按鈕不併",
    "xlt_burst_gap": "排隊積壓時，隔很久才傳的那則是新的一題，留到下一輪自己回",
    "xlt_rethink": "她想好了但還沒送出去時你又補了一句：舊的那段不送，兩句一起看再回；已經動手做事的那一輪不重來",
    "xlt_rethink_max": "重想一次大約多花一輪的錢；你一直接著打字時，到這個次數就先送出來",
    "xlt_after": "寫進對話歷史、每 5 輪整理記憶、心情、話題、她說過的話、你傳的連結；bridge 沒開會先存著，開了再補",
    "xlt_void_note": "你說「算了」時她已經想好的那段沒送出去；下一句先跟她說一聲，她才不會接著那段講",
}
OFF_REASONS = {}  # 全部預設開
VOID_NOTE = "（你上一則想好的回覆他按了取消，沒有送出去，他沒看到。）"
# 她上一則講到自己後台的東西：只說是哪幾個，不擋、不改她的話。同一個這次開機只說一次
LEAK_NOTE = "（只有你看得到：你上一則的話裡有{names}，那是你後台的名字，他看不懂。他沒問就不用提，也不用道歉，照常聊。）"
VOID_KEEP = 6 * 3600  # 取消後多久內的下一句才帶這句


def _life_for(db, sender, item):
    """他的話那一輪，這輪帶進去的【生活】格當證據。別人的話、沒開、讀不到：什麼都不加。"""
    none = {"kw": {}, "on": False}
    if db is None or item.get("author") != "owner":
        return none
    try:
        import xl_life  # noqa: PLC0415
        if xl_life.setting(db, sender, "life_on") != "on":
            return none
        block = xl_life.turn_text(item.get("request_id"))
        return {"kw": {"evidence": (block,)} if block else {}, "on": True}
    except Exception as exc:  # noqa: BLE001 - 生活壞掉，照舊清理
        LOG.warning("xl_turn: life evidence skipped (%s)", type(exc).__name__)
        return none


def _turn_evidence(host, item):
    """這輪大腦看過的記憶段（召回、核心、她自己的、我們／他），送出前核對當證據。
    只加證據、不加任何擋（證據越完整，沒根據的共同過去被誤刪的越少）。只有他的話有。"""
    if item.get("author") != "owner":
        return ()
    getter = getattr(host, "turn_evidence", None)
    if not callable(getter):
        return ()
    try:
        return tuple(x for x in getter(item.get("request_id")) if str(x or "").strip())
    except Exception as exc:  # noqa: BLE001 - 拿不到證據照舊清理
        LOG.warning("xl_turn: turn evidence skipped (%s)", type(exc).__name__)
        return ()


# ---------- 設定（兩個設定頁共用；照 xl_host 的樣子） ----------
def setting(db, sender, name):
    spec = SETTINGS[name]
    if db is None or sender is None:
        return spec[2]
    import line_inner  # noqa: PLC0415 - 共用 inner_settings 表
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
    value = {"True": "on", "true": "on", "False": "off", "false": "off"}.get(value, value)
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    label = SETTINGS[name][0]
    return f"{label}：{'開' if value == 'on' else '關' if value == 'off' else value}。"


def panel_state(db, sender):
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items()},
        "hints": dict(HINTS), "off_reasons": dict(OFF_REASONS)}


def plain(item):
    """可以併的：純文字、沒有附件、不是指令或按鈕。"""
    text = str(item.get("text") or "").strip()
    return bool(text) and not item.get("attachments") and xl_commands.match(text) is None \
        and not text.startswith("/") and not xl_commands.is_cancel(text)


FACT_HEADS = ("他這句是用「回覆」", "他說「", "他對你", "他把對你")


def _carry_facts(item, taken):
    """被併進來的那幾則各自帶的事實（他回覆哪一句、他按了什麼表情）跟著過來；其他附註是講那一輪的，不帶。"""
    lines = []
    for other in taken:
        said = " ".join(str(other.get("text") or "").split())
        said = said if len(said) <= 30 else said[:30] + "…"
        for line in str(other.get("hint") or "").split("\n"):
            if line.startswith(FACT_HEADS[0]):
                line = f"他說「{said}」那句是用「回覆」" + line[len(FACT_HEADS[0]):]
            if line.startswith(FACT_HEADS):
                lines.append(line)
    return "\n".join([*lines, str(item.get("hint") or "")]).strip()


def _take_back(rotation, base, result):
    """這一輪最後那段沒送出去：從原話紀錄拿掉；中途已經說出口的留著。"""
    result = result or {}
    live, raw = result.get("live") or (), result.get("full_text") or result.get("text")
    if live:
        return rotation.delivered(base, raw, "\n\n".join(live))
    return rotation.void(base, raw)


class TurnFlow:
    """xl_host.Host 的每輪掛鉤。runner(item, command, text) 執行確定性指令，回文字、卡片（dict）或 None；
    沒接 runner（xl-host 獨立行程、看門狗起的那種）就不開快速道——指令在 Discord 那邊（xl_channel.route）
    本來就不會送進來。after_answer(item, text, result) 回完之後的事；context 是封存。"""

    def __init__(self, *, db=None, runner=None, after_answer=None, context=None, settings=None,
                 clock=time.time, finish=None, report_usage=None):
        self.db, self.runner, self.after_answer = db, runner, after_answer
        self.context, self.clock = context, clock
        self._override = dict(settings or {})
        self._finish = finish
        self._report_usage = report_usage
        self.cards = collections.OrderedDict()  # request_id → 卡片（快速道回的 dict），薄轉接層拿去畫
        self.inflight = {}  # (channel, chat) → request_id（大腦正在想的那一輪）
        self.cancelled = set()
        self.merged = collections.OrderedDict()  # 被併進別輪的 request_id → 併進哪一輪
        self.voided = {}  # 會話底名 → 取消的時間
        self.leaked = {}  # 會話底名 → 上一則講到的後台東西（下一輪帶 LEAK_NOTE）
        self._leak_told = set()  # 跟她提過的，不再提
        self._host_lock = None  # host 的資料庫鎖（before 時記下；release 沒有 host）
        self._setting_sender = None  # 設定存在哪個人名下（host.sender；finish 時記下，answered 沒有 host）
        self.stats = collections.Counter()
        self._lock = threading.Lock()

    # --- 設定 ---
    def cfg(self, name, sender=None):
        if name in self._override:
            return str(self._override[name])
        return setting(self.db, sender, name)

    # --- 收件 ---
    def route(self, host, event, author):
        """收件時決定走哪條道：回 "fast"／"cancel"／None（照常排隊）。"""
        owner = author == "owner"
        text = event.get("text") or ""
        if owner and xl_commands.is_cancel(text) and self._pending(host, event):
            return "cancel"
        # helper（/deep <問題>）：分派是確定的、在背景叫別的模型，也不進主會話 → 一樣走快速道交給 runner
        if owner and self.runner is not None and not event.get("attachments") and xl_commands.kind_of(
                text, owner=True, channel=event["channel"], sender=event["sender"]) in (xl_commands.FAST,
                                                                                    xl_commands.HELPER):
            return "fast"
        return None

    def _pending(self, host, event):
        """這個聊天室有他的一輪在想、或還在排隊。"""
        if self.inflight.get((event["channel"], event["chat"])):
            return True
        return any((q["channel"], q["chat"], q.get("author")) == (event["channel"], event["chat"], "owner")
                   for q in host.queue)

    def run_fast(self, host, item):
        """快速道：不排隊、不叫大腦、不寫主會話歷史、不 followup。
        /new 另外：主會話下一句換代（桌寵、#夥伴、#設定 共用，一起換）。"""
        text = xl_commands.normalize(item.get("text"))
        command = xl_commands.match(text)
        self.stats["fast"] += 1
        if command is not None and command.id == "new_chat":
            host.rotate()
        if self.runner is None:
            return []
        try:
            out = self.runner(item, command, text)
        except Exception as exc:  # noqa: BLE001 - 指令壞掉不能拖垮收發
            LOG.warning("xl_turn: fast command failed (%s)", type(exc).__name__)
            out = "這個指令剛剛出錯了，等一下再試一次。"
        if isinstance(out, dict):  # 卡片：薄轉接層畫；泡泡放替代文字
            with self._lock:
                self.cards[item["request_id"]] = out
                while len(self.cards) > 200:
                    self.cards.popitem(last=False)
            out = str(out.get("altText") or out.get("text") or "")
        if not out:
            host._close(item["request_id"])
            return []
        import xl_host  # noqa: PLC0415
        bubbles = xl_host.split_bubbles(str(out), max_chars=xl_host.CHANNEL_MAX_CHARS.get(item["channel"], 2000))
        return host.enqueue_reply(item["request_id"], bubbles)

    def cancel(self, host, event):
        """這個聊天室正在想的那一輪作廢（回來也不送）、還在排隊的他的訊息拿掉；主會話保留。
        呼叫時 host 的鎖已經拿著（receive 裡）。回作廢的 request_id 清單。"""
        key = (event["channel"], event["chat"])
        dropped = []
        for queued in list(host.queue):
            if (queued["channel"], queued["chat"], queued.get("author")) == (key[0], key[1], "owner"):
                self.drop(host, queued)
                dropped.append(queued["request_id"])
        rid = self.inflight.get(key)
        if rid:
            self.stop(host, rid)
            dropped.insert(0, rid)
        self.stats["cancelled"] += len(dropped)
        return dropped

    def drop(self, host, queued):
        """還在排隊的一則拿掉（host 的鎖已經拿著）。App 取消單一件工作也走這裡（xl_tasks.stop）。"""
        host.queue.remove(queued)
        host._inbox(queued["request_id"])  # 收件紀錄刪掉（重開時不補「剛剛電腦重開」）
        host._close(queued["request_id"])  # 薄轉接層停掉「輸入中…」
        if queued.get("resumed"):  # 做到一半先停下來的那件，不接著做了
            host.stop_paused(queued)
        if queued.get("rethought") or queued.get("resumed"):  # 等著重想的那輪，會話裡還有沒送出去的那段
            with self._lock:
                self.voided[host.session_for(queued)] = self.clock()

    def stop(self, host, rid):
        """正在想的那一輪作廢（host 的鎖已經拿著）。"""
        with self._lock:
            self.cancelled.add(rid)
        brain_cancel = getattr(host.brain, "cancel", None)
        if callable(brain_cancel):
            try:
                brain_cancel(rid)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("xl_turn: brain cancel failed (%s)", type(exc).__name__)
        host._cancel_tail(rid)  # 已經放出去一半的泡泡：後面的不送

    # --- 大腦 ---
    def before(self, host, item):
        """連發合併（_merge）；上一輪被他取消的話，這一輪帶一句「那段沒送出去」（xl_host._run_turn 放在最前面）。"""
        item = self._merge(host, item)
        if item.get("author") != "owner":
            return item
        with host._cond:  # 開始想之前就排著、沒併進來的，是另外一輪；之後才到的才算「補一句」
            item = dict(item, left_queued=[q["request_id"] for q in host.queue if q.get("author") == "owner" and not q.get("resumed")])
        if self._can_rethink(host, item) and self.db is not None:
            with self._lock:
                item["note_mark"] = xl_rethink.mark(self.db)
        base = host.session_for(item)
        with self._lock:
            at = self.voided.pop(base, None)
            leaked = self.leaked.pop(base, ())
        if at is not None and self.clock() - at <= VOID_KEEP and self.cfg("xlt_void_note", host.sender) == "on":
            item = dict(item, note=VOID_NOTE)
            self.stats["void_note"] += 1
        if leaked:
            note = LEAK_NOTE.format(names="、".join(leaked[:3]))
            item = dict(item, note="\n".join(x for x in (item.get("note"), note) if x))
            self.stats["leak_note"] += 1
        self._host_lock = getattr(host, "_lock", None)
        working = xl_rethink.working(item)
        self._pet(("working" if working else "thinking"), item, until=xl_petstate.BUSY_MAX)
        return item

    def _pet(self, state, item, *, until=0.0, only_if=None):
        """桌寵看得到她現在在想、在做事、等他核准、出錯（只有他的那幾輪）。"""
        if item.get("author") != "owner":
            return
        now = self.clock()
        xl_petstate.put(self.db, state, item["request_id"], now, until=now + until if until else 0.0,
                        only_if=only_if, lock=self._host_lock)

    def _merge(self, host, item):
        """連發合併：分段貼上（_gather）收齊之後，佇列裡同一個聊天室、同一個人接著傳的純文字
        併進這一輪（一行一則）。只拿已經排著的，不另外等——「等他講完」只有一份，在 line_deliver.paste_*。"""
        key = (item["channel"], item["chat"])
        with self._lock:
            self.inflight[key] = item["request_id"]
        work = xl_commands.strip_work_prefix(item.get("text"))
        if item.get("author") == "owner" and work != str(item.get("text") or "").strip():
            item = dict(item, text=work)  # /dsh <工作>：一個大腦不分工作模式，去掉前綴交給主會話
        if item.get("author") != "owner" or item.get("resumed") or not plain(item) or self.cfg("xlt_burst_merge", host.sender) != "on":
            return item
        parts = int(self.cfg("xlt_burst_parts", host.sender))
        gap = float(self.cfg("xlt_burst_gap", host.sender))
        texts, taken, last_at = [item["text"]], [], item.get("at")
        with host._cond:
            for other in list(host.queue):
                if len(texts) >= parts or sum(len(t) for t in texts) >= reply_pacing.MAX_CHARS:
                    break
                if (other["channel"], other["chat"], other["sender"]) != (item["channel"], item["chat"],
                                                                          item["sender"]):
                    continue
                if other.get("resumed") or not plain(other):
                    break  # 先停下來的那件、附件、指令：這一則和之後的都留給下一輪（順序不亂）
                at = other.get("at")
                if last_at is not None and at is not None and at - last_at > gap:
                    break  # 和上一則隔太久是新的一題，這一則和之後的留給下一輪（同 line_deliver.paste_run）
                host.queue.remove(other)
                taken.append(other)
                texts.append(other["text"])
                last_at = at if at is not None else last_at
        if not taken:
            return item
        for other in taken:  # 照 _gather 的收尾：收件紀錄刪掉、薄轉接層停「輸入中…」
            host._inbox(other["request_id"])
            host._close(other["request_id"])
        merged = dict(item)
        merged["text"] = "\n".join(t.strip() for t in texts)
        merged["merged_ids"] = [o["request_id"] for o in taken]
        merged["last_at"] = last_at
        if any(o.get("paused") for o in taken):  # 有一則是「這段先不要記」開著時傳的：整輪都不記
            merged["paused"] = True
        facts = _carry_facts(item, taken)
        if facts:
            merged["hint"] = facts
        with self._lock:
            for other in taken:
                self.merged[other["request_id"]] = item["request_id"]
            while len(self.merged) > 500:
                self.merged.popitem(last=False)
        self.stats["merged_turns"] += 1
        self.stats["merged_messages"] += len(taken)
        LOG.info("xl_turn: merged %d queued message(s) into one turn", len(taken))
        return merged

    def _record(self, result, task="xl"):
        """每一輪的用量都記（失敗但有用量的也記），模型欄是實際回報的模型。"""
        result = result or {}
        payload = {"usage": result.get("usage"), "model": result.get("model"), "duplicate": result.get("duplicate")}
        if not payload["usage"] or result.get("recorded"):
            return False  # recorded：大腦自己走 dsh.Dsh.task（唯一出口已經記過），不重複記
        report = self._report_usage
        if report is None:
            import dsh  # noqa: PLC0415
            import line_usage  # noqa: PLC0415
            with line_usage.purpose("ob-backup" if result.get("backup") else "ob-chat"), line_usage.task(task):
                dsh.report_usage(payload)
            return True
        report(payload)
        return True

    def release(self, item):
        """這一輪結束（不管成功、失敗、例外）：放掉「正在想」。回這一輪是不是被取消了。可以重複叫。"""
        with self._lock:
            key = (item["channel"], item["chat"])
            if self.inflight.get(key) == item["request_id"]:
                self.inflight.pop(key, None)
            was_cancelled = item["request_id"] in self.cancelled
            self.cancelled.discard(item["request_id"])
        self._pet("idle", item, only_if=item["request_id"])
        return was_cancelled

    def failed(self, host, item, result):
        """大腦失敗：記帳。回 True＝這一輪已經被他取消（那句失敗說明也不用說）。"""
        self._record(result)
        self.stats["failed"] += 1
        dropped = self.release(item)
        if not dropped:
            self._pet("error", item, until=xl_petstate.ERROR_SHOW)
        return dropped

    def finish(self, host, item, result, body):
        """大腦回來、說話閘門之後：記帳；取消了回 None（不送）；否則送出前清理（finish_reply），回清理後全文。
        清理壞掉回 ""（不送沒清過的原文；會照「空白回覆」說那句失敗說明）。"""
        self._record(result)
        waited = self._wait_for_him(host, item, result)  # 還在「正在想」：這時他說算了一樣取消得掉
        if self.release(item):
            self.stats["dropped_cancelled"] += 1
            LOG.info("xl_turn: turn cancelled by owner, reply dropped")
            self._void(host, item, result)
            return None
        item = self._settle_notes(item)
        if self._rethink(host, item, result, waited):
            return None
        body, emojis = self._marks(item, body, (result or {}).get("text"))
        if not body.strip():
            if emojis:  # 只按表情、沒打字：沒有泡泡，但這一輪算回了（照樣寫進歷史）
                self._setting_sender = getattr(host, "sender", None)
                said = host.said_midway(item["request_id"]) if hasattr(host, "said_midway") else []
                self.answered(item, "\n\n".join([*said, f"（只按了表情 {' '.join(emojis)}，沒有打字）"]), result)
                return None
            return ""
        self._setting_sender = getattr(host, "sender", None)
        life = _life_for(self.db, self._setting_sender, item)  # 他的話才帶【生活】格當證據
        try:
            done = self._cleaned(host, item, result, body, life)
        except Exception as exc:  # noqa: BLE001 - 清理壞掉：不送沒清過的原文
            LOG.error("xl_turn: finish_reply failed (%s)", type(exc).__name__)
            self.stats["finish_error"] += 1
            flag = getattr(host, "flag", None)
            if callable(flag):  # /health 帶 alert 一小時，看門狗和設定頁看得到（不只一行 log）
                flag("finish_error", item.get("request_id"))
            self._pet("error", item, until=xl_petstate.ERROR_SHOW)
            return ""
        out = str(done.get("text") or "")
        self._note_backstage(host, item, result, out)
        if not out.strip():
            self.stats["refused_" + str(done.get("refused") or "empty")] += 1
            return out
        if item.get("authz"):  # 她列了要他核准的事（按鈕由薄轉接層放）：等他按的這段時間
            import line_authz  # noqa: PLC0415
            if line_authz.parse_pending(str(result.get("text") or "")):
                minutes = int(line_authz.setting(self.db, item["sender"], "authz_minutes"))
                self._pet("approve", item, until=minutes * 60.0)
                return out
        if xl_rethink.working(item) or xl_work.acted(result):  # 把他交代的事做完了（一般聊天回完不算）
            self._pet("done", item, until=xl_petstate.DONE_SHOW)
        return out

    def _marks(self, item, body, raw):
        """她選的表情（標記，含寫壞的）不給他看到，記下來由薄轉接層按。回 (拿掉標記的話, 表情)。"""
        body, _ = xl_react.split(body)
        emojis = xl_react.split(raw)[1] if item["channel"] in ("discord", "app", "web") else []
        if emojis:
            xl_react.save_marks(self.db, item, emojis, self.clock())
            self.stats["her_reactions"] += len(emojis)
        return body, emojis

    def _cleaned(self, host, item, result, body, life):
        """送出前清理（finish_reply），回它的結果 dict。"""
        finish = self._finish
        if finish is None:
            import xl_finish  # noqa: PLC0415
            finish = xl_finish.finish_reply
        kw = dict(life["kw"])
        evidence = (*kw.get("evidence", ()), *_turn_evidence(host, item))  # 生活格＋召回、核心等記憶段
        if evidence:
            kw["evidence"] = evidence
        return finish(body, channel=item["channel"], sender=item["sender"], prompt=item.get("text") or "",
                      db=self.db, tools_called=result.get("tools_called") or (),
                      evidence_urls=xl_work.opened_urls(result), context=self.context,
                      finish=result.get("finish") or "", gated=True, split=False, **kw)

    def clean(self, host, item, body, raw):
        """她做事做到一半說的一句：和最後那段同一套送出前清理。清不了就丟例外，由 xl_host 留到最後一起送。"""
        body, _ = self._marks(item, body, raw)
        if not body.strip():
            return ""
        sender = getattr(host, "sender", None)
        life = _life_for(self.db, sender, item)
        # 她正在做：這時候還不知道叫了哪些工具，說「我查一下」不算沒做就說做了
        done = self._cleaned(host, item, {"tools_called": ("working",)}, body, life)
        out = str(done.get("text") or "")
        self._note_backstage(host, item, {}, out)
        return out

    def _note_backstage(self, host, item, result, out):
        """她這段話講到自己後台的東西（工具代號、段落標題、照念設定）：話照送，下一輪用一句事實告訴她。"""
        if item.get("author") != "owner" or not out.strip():
            return
        import xl_spoken  # noqa: PLC0415
        tools = [t.get("name") if isinstance(t, dict) else t for t in (result or {}).get("tools_called") or ()]
        try:
            found = xl_spoken.backstage(out, his=item.get("text"), tools=tools)
            base = host.session_for(item)
        except Exception as exc:  # noqa: BLE001 - 查不到、不知道是哪個會話就不提，照送
            LOG.warning("xl_turn: backstage check skipped (%s)", type(exc).__name__)
            return
        with self._lock:
            fresh = [name for name in found if name not in self._leak_told]
            self._leak_told.update(fresh)
            if fresh:
                self.leaked[base] = (*self.leaked.get(base, ()), *fresh)
                self.stats["leaked"] += 1

    def _can_rethink(self, host, item):
        return item.get("author") == "owner" and item["channel"] in ("discord", "app", "web") \
            and isinstance(getattr(host, "queue", None), collections.deque) and self.cfg("xlt_rethink", host.sender) == "on"

    def _wait_for_him(self, host, item, result):
        """他剛傳的那句 bridge 還在收（等他講完），最多等 xl_rethink.WAIT 秒。不能重想的就不等。"""
        if not self._can_rethink(host, item) or xl_rethink.blocked(
                item, result, int(self.cfg("xlt_rethink_max", host.sender))):
            return 0.0
        return xl_rethink.wait_for_him(host, self.db, item, gap=float(self.cfg("xlt_burst_gap", host.sender)),
                                       clock=self.clock)

    def _settle_notes(self, item):
        """收不成只記 log，照樣回他。"""
        if not item.get("note_mark") or self.db is None:
            return item
        try:
            with self._lock:
                return dict(item, noted=xl_rethink.settle(self.db, item, now=self.clock()))
        except Exception as exc:  # noqa: BLE001
            LOG.warning("xl_turn: notes not settled (%s)", type(exc).__name__)
            return item

    def _rethink(self, host, item, result, waited):
        """他又補了一句、這段還沒送 → 併進那一則重想，回 True（這段不送）。"""
        if not self._can_rethink(host, item):
            return False
        with host._cond:
            other = xl_rethink.queued(host, item, float(self.cfg("xlt_burst_gap", host.sender)))
            if other is None:
                return False
            reason = xl_rethink.blocked(item, result, int(self.cfg("xlt_rethink_max", host.sender)))
            if not reason:
                host.queue[host.queue.index(other)] = xl_rethink.join(item, other, _carry_facts)
        usd = 0.0 if reason else xl_rethink.cost(self.db, result)
        xl_rethink.record(host, self.db, item, other["request_id"], reason or "rethink", usd=usd, waited=waited,
                          now=self.clock())
        self.stats["rethink_" + (reason or "done")] += 1
        if reason:
            return False
        rotation = getattr(host, "rotation", None)
        if rotation is not None and hasattr(rotation, "void"):
            _take_back(rotation, (result or {}).get("base") or host.session_for(item), result)
        if hasattr(host, "said_midway"):
            host.said_midway(item["request_id"], move_to=other["request_id"])
        if item.get("attachments") and self.db is not None:  # 他傳的圖跟著到後面那一輪，回完才記成她的筆記
            import line_ownlife  # noqa: PLC0415
            with self._lock:
                line_ownlife.move_shots(self.db, item["request_id"], other["request_id"])
        with self._lock:
            self.merged[item["request_id"]] = other["request_id"]
        LOG.info("xl_turn: he added a line before it was sent, thinking again (#%d)", int(item.get("rethought") or 0) + 1)
        return True

    def _void(self, host, item, result):
        """取消的那一輪——答案從延續記憶的原話拿掉；下一輪跟她說那段沒送出去
        （DSH 的會話裡還有那段，DSH 沒有刪單輪的 API）；不進回完之後的事（answered 不會被叫，不寫歷史、記憶）。"""
        if item.get("author") != "owner":
            return
        base = host.session_for(item)
        rotation = getattr(host, "rotation", None)
        if rotation is not None and hasattr(rotation, "void"):
            if _take_back(rotation, (result or {}).get("base") or base, result):
                self.stats["void_history"] += 1
        with self._lock:
            self.voided[base] = self.clock()

    def answered(self, item, text, result):
        """泡泡已經放進送出帳：回完之後的事（after_answer：寫歷史、記憶、followup）。
        正式跑時是 xl_after.Writer（寫進交件匣，bridge 補做）；xlt_after 關掉就不寫。"""
        if self.after_answer is None:
            return
        if self.cfg("xlt_after", self._setting_sender) != "on":
            self.stats["after_off"] += 1
            return
        try:
            self.after_answer(item, text, result)
        except Exception as exc:  # noqa: BLE001 - 回完的事只是加分
            LOG.warning("xl_turn: after_answer failed (%s)", type(exc).__name__)
