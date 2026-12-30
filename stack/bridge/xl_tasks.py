"""他交代的事，現在排著和正在做的（xl-host 這一側）；列出來、停掉其中一件。
做完、沒做成、取消的看工作帳（xl_work），App 那一頁怎麼排在 app_tasks。"""
import logging

import app_facts
import xl_mind
import xl_rethink
import xl_work

LOG = logging.getLogger("buddy.xl_tasks")
ASK_MAX = 300
APPROVED = "照剛剛列的待確認動作去做"   # line_authz.approved_task 的開頭：他按了「照這樣做」


def used(tools):
    """用過的工具裡，真的在做事的那些：記憶、她自己的帳、只是說話的（語音、地圖）不算。"""
    return [str(t) for t in tools or () if not xl_work.is_memory_tool(t) and xl_work._bare(t) not in xl_mind.SAY_ONLY]  # noqa: SLF001


def steps(tools):
    did = xl_work.tool_summary(used(tools))
    return did.split("、") if did else []


def his_work(item):
    """程式確定是他交代的：按了交辦、照這樣做、回了「好」。用講的要等她動手（used）才算。"""
    return item.get("author") == "owner" and (xl_rethink.asks_for_work(item) or str(item.get("text") or "").startswith(APPROVED))


class Tasks:
    """掛在 xl_host.Host 上。鎖用 host 的。"""

    def __init__(self, host):
        self.host, self.doing, self.stopped = host, {}, set()

    # --- process_one 叫的 ---
    def begin(self, item):
        """從佇列拿出來了。呼叫時 host 的鎖已經拿著。"""
        self.doing[item["request_id"]] = {"item": item, "turn": None}

    def merged(self, rid, item):
        """他連發的幾則併成一則，編號換成後面那則；剛好在這時候被取消的，也跟著換。"""
        host, new = self.host, item["request_id"]
        with host._cond:  # noqa: SLF001
            now = self.doing.pop(rid, None) or {"turn": None}
            self.doing[new] = {**now, "item": item}
            if new != rid:
                app_facts.move_due(host.db, rid, new, host.clock())
            if new != rid and rid in self.stopped:
                self.stopped.discard(rid)
                self.stopped.add(new)
                host.turn.cancelled.add(new)

    def turn(self, item, turn):
        """交給大腦的是哪一輪（重試、接著做會換編號），問做到哪要用。"""
        now = self.doing.get(item["request_id"])
        if now is not None:
            now["turn"] = turn

    def end(self, item, paused=False):
        """這一輪結束。取消的那件要是什麼都還沒動，補一筆，他看得到。"""
        rid = item["request_id"]
        with self.host._cond:  # noqa: SLF001
            self.doing.pop(rid, None)
            stopped = rid in self.stopped
            self.stopped.discard(rid)
        if stopped and not paused:
            row = xl_work.get(self.host.db, rid)
            if row is None:
                self._note(item, told=True)
            elif row["delivery"] == "waiting":   # 剛寫好還沒送就被他取消
                xl_work.cancelled(self.host.db, rid, now=self.host.clock())

    def _note(self, item, told):
        with self.host._lock:  # noqa: SLF001
            xl_work.dropped(self.host.db, item, told=told, now=self.host.clock())

    # --- App 問的 ---
    def _progress(self, now):
        look = getattr(self.host.brain, "progress", None)
        if not callable(look) or not now["turn"]:
            return {}
        try:
            return look(now["turn"]) or {}
        except Exception as exc:  # noqa: BLE001 - 問不到就先不寫做到哪
            LOG.info("xl_tasks: progress skipped (%s)", type(exc).__name__)
            return {}

    def list(self):
        """正在做的在前，再來照順序排著的。一筆 {"id","state","text","at","channel","steps","helpers"}。"""
        host = self.host
        with host._cond:  # noqa: SLF001
            doing = [dict(now, at=host.working.get(rid)) for rid, now in self.doing.items() if rid not in self.stopped]
            waiting = [dict(item) for item in host.queue if item.get("author") == "owner"]
        out = []
        for now in doing:
            item = now["item"]
            if item.get("author") != "owner":
                continue
            seen = self._progress(now)
            did = [*(item.get("did") or {}).get("tools_called", ()), *(seen.get("tools") or ())]
            if his_work(item) or used(did):
                out.append(self._row(item, "doing", did, seen.get("helpers")))
        for item in waiting:
            # 她還沒讀到的：是不是交代要她讀了才知道，先都列著，他看得到、也能先取消；讀了只是聊天就不在這裡
            out.append(self._row(item, "waiting", (item.get("did") or {}).get("tools_called") or ()))
        return out

    def _row(self, item, state, did, helpers=None):
        return {"id": item["request_id"], "state": state, "text": str(item.get("text") or "").strip()[:ASK_MAX],
                "at": float(item.get("at") or self.host.clock()), "channel": item["channel"], "steps": steps(did),
                "helpers": list(helpers or ())}

    def _stop_helper(self, rid, helper):
        """只停她派出去的那一個，她自己和別的幫手照做。"""
        with self.host._cond:  # noqa: SLF001
            now = dict(self.doing.get(rid) or {})
        stop = getattr(self.host.brain, "stop_helper", None)
        got = stop(now["turn"], helper) if callable(stop) and now.get("turn") else None
        if got is None:
            return ""
        with self.host._lock:  # noqa: SLF001
            app_facts.helper_stopped(self.host.db, rid, helper, got["name"], self.host.clock())
        return "helper"

    def stop(self, rid, helper=""):
        """停掉這一件，別的照做。回 "waiting"（還沒開始，拿掉了）、"doing"（請她停，手上這一步做完就停）或 ""（找不到，多半剛做完）。"""
        host = self.host
        if helper:
            return self._stop_helper(rid, helper)
        if host.turn is None:
            return ""
        with host._cond:  # noqa: SLF001
            for item in list(host.queue):
                if item["request_id"] == rid and item.get("author") == "owner":
                    host.turn.drop(host, item)
                    self._note(item, told=False)  # 她還沒看到這一件：下一次說話時讓她知道他交代過、又取消了
                    return "waiting"
            now = self.doing.get(rid)
            if now is None or now["item"].get("author") != "owner" or rid in self.stopped:
                return ""
            self.stopped.add(rid)
            host.turn.stop(host, rid)
            return "doing"
