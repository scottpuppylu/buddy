"""測試用的虛擬時鐘。

擬人節奏預設開著（line_timing、discord_rp_timing／carry／typing_clean、quote_reply…）：
收到訊息先「等他講完」（reply_pacing.gather），第一則再照「讀完＋打完」的時間才送（reply_pacing.floor_wait）。
舊測試為了不等，把這些開關關掉——那只測到機制，沒測到新預設下訊息真的收得到、送得出去。
這裡給「全新預設」的整合測試用：不關任何開關，把等待交給假的 sleep——不真的睡，時間往前推，記下每段等了幾秒。

用法：
    vt = VirtualTime()
    with vt.patched():          # time.time、reply_pacing.gather 都走虛擬時間
        ...
    vt.slept                    # 每一段等待（秒）
不是 test_*.py，unittest discover 不會把它當測試跑。
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import time
from unittest import mock

import reply_pacing

REAL_TIME = time.time
PACING_STATE = ("OUT_AT", "TURNS", "CARRY", "TYPING_AT")


def reset_pacing():
    """reply_pacing 的模組層狀態（她上次什麼時候回、收集好的 Turn、沒講完的話、typing）會跨測試殘留：
    上一個測試剛回過 → 這一輪被當成「聊得熱」多等。每個新預設測試前後都清掉。"""
    for name in PACING_STATE:
        getattr(reply_pacing, name).clear()


class VirtualTime:
    def __init__(self):
        self.offset = 0.0
        self.slept = []

    def time(self):
        return REAL_TIME() + self.offset

    async def sleep(self, seconds=0, *_args, **_kwargs):
        wait = max(0.0, float(seconds or 0))
        self.slept.append(wait)
        self.offset += wait
        await asyncio.sleep(0)  # 讓出一次，其他 task（ack、快速道）照樣能跑

    def advance(self, seconds):
        self.offset += float(seconds)

    def total(self):
        return sum(self.slept)

    @contextlib.contextmanager
    def patched(self):
        """time.time 全域換成虛擬時間；gather 的 sleep／clock 換成假的。
        注意：測試自己的「最多等幾秒」要用 time.monotonic，不要用 time.time（虛擬時間會一下子跳很遠）。"""
        gather = reply_pacing.gather
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(time, "time", self.time))
            stack.enter_context(mock.patch.object(reply_pacing, "gather",
                                                  functools.partial(gather, sleep=self.sleep, clock=self.time)))
            yield self
