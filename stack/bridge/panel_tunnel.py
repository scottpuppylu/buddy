"""手機要開設定頁時才臨時開的對外連線。平常沒有 cloudflared 在跑。

- 在 Discord 按「⚙️ 設定頁」才開（open）；同時按幾次都只有一條。
- cloudflared 說連上了，網址還要一陣子才查得到（常常幾秒，慢的時候幾分鐘到二十幾分鐘，見 app_tunnel），所以從外面真的打得開才給連結。
  這一次等不到就不給，那條留著，再按一次接著等；和 App 那條同一套判斷（quick_tunnel.Quick 的 _reached、_never）。
- 最後一次有人從外面用設定頁之後，過了設定的分鐘數就關（step）。首頁自己每 30 秒的更新不算有人在用。
- bridge 重開：上次那條還通就接著用、重新算時間；不通的關掉（adopt）。以前 LINE 用的那條沒有 metrics，也在這裡收掉。
- 開、看、認、關用 quick_tunnel.Quick，只認 `--url` 剛好是 bridge 自己這個埠的；App 那條和別人的 cloudflared 不會碰到。
埠由 Line.ps1 的 Run 用 PANEL_TUNNEL_PORT 給。沒有這個環境變數（測試、評測另外起的 bridge）就完全不管通道，
免得把正式那條關掉。
"""
import asyncio
import logging
import os

import httpx

import quick_tunnel

LOG = logging.getLogger("buddy.panel_tunnel")
METRICS = (15958,)
ENV = "PANEL_TUNNEL_PORT"
MINUTES = 30
REACH_S = 14 * 60  # 按一次最多等這麼久：Discord 只讓我們在 15 分鐘內改那則「正在開」
RUN = {"tunnel": None}


async def reachable(url):
    """從外面真的打得開設定頁了沒。"""
    try:
        async with httpx.AsyncClient(timeout=5) as http:
            return (await http.get(url + "/panel")).status_code == 200
    except httpx.HTTPError:
        return False


class PanelTunnel(quick_tunnel.Quick):
    def __init__(self, port, minutes=lambda: MINUTES, *, metrics=METRICS, every=15, reach=None, reach_every=2, **options):
        super().__init__(port, metrics, every=every, reach=reach or reachable, reach_every=reach_every, **options)
        self.minutes = minutes  # () → 幾分鐘沒人用就關（設定頁那格）
        self.lock = asyncio.Lock()
        self.adopted, self.failed, self.used = False, False, 0.0

    def touch(self):
        """有人從外面用了設定頁。"""
        self.used = self.clock()

    def _use(self, pipe):
        self._fresh(pipe)
        self.failed = False
        self.touch()

    async def adopt(self):
        for ready, pipe in await self.left_over():
            if ready and self.now is None:
                self._use(pipe)
                LOG.info("panel tunnel picked up again")
            else:
                await self._stop(pipe)
        self.adopted = True

    async def open(self):
        """回外面打得開的網址（https://…，不含鑰匙）；開不成、等不到打得開回空字串。"""
        until = self.clock() + REACH_S
        async with self.lock:
            if not self.adopted:
                await self.adopt()
            if self.now and (not await self._reached() and self._never() or not (await self._ask(self.now))[0]):
                await self._stop(self.now)
                self.now = None
            if self.now is None:
                pipe = await self._open()
                if pipe is None:
                    self.failed = True
                    return ""
                self._use(pipe)
            pipe = self.now
            self.touch()
        # 等的時候不佔著鎖：同時再按的一起等同一條，自己掛掉也看得到
        while self.now is pipe and not await self._reached() and self.clock() < until:
            self.touch()
            await asyncio.sleep(min(0.5, self.every))
        if self.now is not pipe or not self.seen:
            LOG.info("panel tunnel not reachable from outside yet")
            return ""
        self.touch()
        return pipe.url

    async def step(self):
        """看一次：沒人用夠久就關，自己掛掉的忘掉（下次按再開，不自動補）。"""
        async with self.lock:
            if not self.adopted:
                await self.adopt()
            if self.now is None:
                return
            if self.now.process is not None and self.now.process.poll() is not None:
                self.now = None
                LOG.info("panel tunnel ended by itself")
            elif self.clock() - self.used >= self.minutes() * 60:
                await self._stop(self.now)
                self.now = None
                LOG.info("panel tunnel closed after idle")

    async def run(self):
        """bridge 開著就一直看。被取消（bridge 要重開）時通道留著，下次接手。"""
        while True:
            try:
                await self.step()
            except Exception as exc:  # noqa: BLE001 - 一次看壞了，不能從此沒人關它
                LOG.warning("panel tunnel step failed (%s)", type(exc).__name__)
            await asyncio.sleep(self.every)


def start(minutes):
    """bridge 開機時叫一次；回傳背景工作，這個 bridge 不管通道時回 None。"""
    port = os.environ.pop(ENV, "")  # 拿掉：bridge 開的子行程（畫圖、測試）不會以為自己也要管
    RUN["tunnel"] = PanelTunnel(int(port), minutes) if port.isdecimal() else None
    return asyncio.create_task(RUN["tunnel"].run()) if RUN["tunnel"] else None


async def open_base():
    tunnel = RUN["tunnel"]
    return await tunnel.open() if tunnel else ""


def touch():
    if RUN["tunnel"]:
        RUN["tunnel"].touch()


def state():
    """設定頁燈號用：off／open／failed。"""
    tunnel = RUN["tunnel"]
    if tunnel is None or (tunnel.now is None and not tunnel.failed):
        return "off"
    return "open" if tunnel.now else "failed"
