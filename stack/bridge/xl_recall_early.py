"""趁等他講完的那幾秒，先把記憶找好。

他的訊息一到，bridge（xl_channel._gather）就跟 xl-host 說「現在有這幾句」（POST /early），這裡在背景照平常那一套找。
等完、真的要回的時候，_recall_lead 再把要拿去找的東西備一次；和先跑的那次一模一樣（同樣的話、同一批記憶、同樣帶過的）
就直接用那次的結果，還沒好就等它；有一點不同就丟掉，當場重找。所以先跑和後跑帶出來的規則是同一份，只差在什麼時候開始。

- 他又補了幾句：用全部的話重跑，舊的作廢。還沒問她的就不問了；已經問出去的收不回來，結果丟掉。
- 一輪最多先問她 PAID 次；超過就等他講完再找。
- 不先跑：不是他說的、standby 開著、她手上還有一輪（那輪回完，「前幾句」就變了）、設定關掉、只是喊取消。
"""
from __future__ import annotations

import collections
import logging
import threading
import time

LOG = logging.getLogger("line.xl_recall_early")
PAID = 2          # 一輪最多先問她幾次（每次都是一次模型呼叫）
LONGEST = 20.0    # 先跑的最多等它幾秒（向量和她想各有自己的上限，正常到不了）
KEEP = 20         # 記得幾個聊天室


class Dropped(Exception):
    """這次先跑的已經作廢：不要再問她。"""


class Job:
    def __init__(self):
        self.known, self.done = threading.Event(), threading.Event()  # 知道自己拿什麼去找了／找完了
        self.key = self.picked = None
        self.trace, self.dropped, self.began, self.ended = {}, False, time.time(), None


class Early:
    """host 要有 recall_inputs(item)（備好拿去找的東西）和 recall_search(asked, think, trace)（照平常那套找）。"""

    def __init__(self, host):
        self.host, self.lock = host, threading.Lock()
        self.slots = collections.OrderedDict()  # (通道, 聊天室) → {"turn", "paid", "job", "text"}

    def begin(self, item, turn):
        """背景開始找。turn＝這一輪第一則的編號（同一輪共用次數）。回 started／same／enough。"""
        place = (item["channel"], item["chat"])
        with self.lock:
            slot = self.slots.get(place)
            old = slot["job"] if slot else None
            if slot is None or slot["turn"] != turn:
                slot = self.slots[place] = {"turn": turn, "paid": 0, "job": None, "text": None}
            elif old is not None and slot["text"] == item["text"]:
                return "same"
            if old is not None:
                old.dropped = True
            slot["job"], slot["text"] = None, item["text"]
            if slot["paid"] >= PAID:
                return "enough"
            job = slot["job"] = Job()
            self.slots.move_to_end(place)
            while len(self.slots) > KEEP:
                self.slots.popitem(last=False)
        threading.Thread(target=self._run, args=(slot, job, item), name="xl-recall-early", daemon=True).start()
        return "started"

    def _run(self, slot, job, item):
        think = getattr(self.host, "recall_think", None)

        def ask(words, memories):
            with self.lock:
                if job.dropped:
                    raise Dropped
                slot["paid"] += 1
            return think(words, memories)
        try:
            asked = self.host.recall_inputs(item)
            job.key = asked.key
            job.known.set()
            job.picked = self.host.recall_search(asked, ask if think is not None else None, job.trace)
        except Dropped:
            pass
        except Exception as exc:  # noqa: BLE001 - 先跑壞了：等他講完照平常那樣找
            LOG.warning("xl_recall_early: skipped (%s)", type(exc).__name__)
            job.dropped = True
        finally:
            job.ended = time.time()
            job.known.set()
            job.done.set()

    def result(self, item, key):
        """這一輪要用的東西和先跑的一模一樣：回那個 Job（還沒好就等）；沒有、不一樣、壞了：回 None。"""
        with self.lock:
            slot = self.slots.get((item.get("channel"), item.get("chat")))
            job = slot["job"] if slot else None
        if job is None or job.dropped:
            return None
        stop = time.monotonic() + LONGEST
        job.known.wait(LONGEST)
        if job.key == key and job.done.wait(max(0.0, stop - time.monotonic())) and not job.dropped:
            return job
        with self.lock:
            job.dropped = True
        return None

    def forget(self, item):
        """這一輪回完了。"""
        with self.lock:
            slot = self.slots.pop((item.get("channel"), item.get("chat")), None)
            if slot and slot["job"] is not None:
                slot["job"].dropped = True
