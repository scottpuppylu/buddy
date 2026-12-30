"""夥伴 App 的臨時通道。開、看、換網址、告訴手機。只碰自己的 cloudflared。

開、看、認、關自己行程的那一段在 quick_tunnel.py，手機設定頁的臨時連線（panel_tunnel）也用同一份。

抄誰：
- 啟動方式、只認自己的 `--url` 才關：這個專案的 Line.ps1 以前開通道的寫法。
- 拿網址和健康狀態：cloudflared 官方的 metrics 伺服器 `GET /quicktunnel`、`GET /ready`
  （https://github.com/cloudflare/cloudflared metrics/metrics.go、readiness.go，Apache-2.0），不用猜 log。
- 沒用 pycloudflared（同一個埠只准一條，換的時候不能新舊並存；輸出管讀 50 行就不讀，久了會塞住）和
  flask-cloudflared（啟動時關掉電腦上全部 cloudflared，設定頁那條也會斷）。兩個都會自己下載執行檔、不核對雜湊。

換網址：
- 計畫中（replace）：新的先開好，從舊的告訴手機，手機都知道了或時間到才關舊的。
- cloudflared 說連上了，網址不一定查得到：Cloudflare 新網址的 DNS 常慢幾分鐘到二十幾分鐘
  （https://github.com/cloudflare/cloudflared/issues/1835，官方說在改；自己試也常超過 45 秒，久的約 7 分鐘）。
  所以從外面真的打得開（seen）才給手機、才傳更新連結；等的時候不重開，重開又是新網址、從頭等。
- 突然斷：開新的，穩了才請 notify 在 Discord 傳一則更新連結。還有手機沒接回來就照 AGAIN 再傳（上一則由 app.app_new_address 刪掉），
  重開 bridge 接著算，都接回來就停；一支手機 7 天（GIVE_UP）都沒接回來就不再為它傳，等它接回來或又換網址才從頭算。會漏是因為電腦版 Discord 判定他在用時，手機不跳通知。
bridge 關掉時不關通道，下次開起來接手同一條，網址不變。
"""
import asyncio
import logging
import math
import time

import httpx

import app_crypto
import app_gateway
from her_name import HER
from quick_tunnel import LOGS, Pipe, Quick

LOG = logging.getLogger("xl_app.tunnel")
METRICS = (15956, 15957)     # 新舊並存時各用一個
AGAIN = (1800, 7200, 21600)  # 手機還沒接回來：第一次之後 30 分鐘、2 小時、6 小時再傳
AGAIN_EVERY = 43200          # 之後每 12 小時一次
GIVE_UP = 7 * 86400          # 這麼久都沒接回來：多半是換了手機忘了解除舊的，不再傳
AFTER = "App 看到這則通知，通常會自己接回來，不用管。兩分鐘還沒好，再用手機點上面的連結。"


async def outside(url):
    """從外面真的打得開 App 的門口了沒。"""
    try:
        async with httpx.AsyncClient(timeout=8) as http:
            return (await http.get(url + app_gateway.PREFIX + "open")).status_code == 200
    except httpx.HTTPError:
        return False


def again_at(first, last):
    """第一次、最近一次傳的時間 → 下一次什麼時候。電腦關著錯過的不補，離最近一次至少隔第一段那麼久。"""
    soon = last - first + AGAIN[0]
    return first + next((each for each in AGAIN if each >= soon),
                        AGAIN[-1] + math.ceil((soon - AGAIN[-1]) / AGAIN_EVERY) * AGAIN_EVERY)


class Tunnel(Quick):
    """notify(text)：在 Discord 傳一則，回 True 才算傳了（可以是 async）。"""

    def __init__(self, inbox, devices, notify, *, command=None, port=app_gateway.PORT, metrics=METRICS, logs=LOGS,
                 clock=time.monotonic, every=5, ready_within=40, grace=120, stable=30, overlap=600, retry=(30, 600), reach=outside, reach_every=10, reach_within=2700):
        super().__init__(port, metrics, command=command, logs=logs, clock=clock, every=every, ready_within=ready_within,
                         reach=reach, reach_every=reach_every, reach_within=reach_within)
        self.inbox, self.devices, self.notify = inbox, devices, notify
        self.grace, self.stable, self.overlap, self.retry = grace, stable, overlap, retry
        self.old = None
        self.old_until = self.next_try = 0
        self.wait = retry[0]
        self.bad_since = None

    async def adopt(self):
        """bridge 重開：上次那條還活著就接著用，網址不變。其他自己留下來的關掉。"""
        address = (self.inbox.address() or {}).get("url")
        found = sorted(await self.left_over(), key=lambda each: (each[0], each[1].url == address), reverse=True)
        for ready, pipe in found:
            if ready and self.now is None:
                self._use(pipe)
            else:
                await self._stop(pipe)

    # ---------- 換 ----------
    def _use(self, pipe):
        self._fresh(pipe)
        self.bad_since, self.wait = None, self.retry[0]
        self.inbox.set_address(pipe.url)
        LOG.info("app tunnel up (address %d)", self.inbox.address()["n"])

    async def replace(self):
        """計畫中更換：新的開好才換，舊的留著告訴手機。回有沒有換成。"""
        pipe = await self._open()
        if pipe is None:
            return False
        until = self.clock() + self.reach_within
        while not await self.reach(pipe.url):   # 外面還查不到新的：舊的繼續用
            if self.clock() >= until:
                await self._stop(pipe)
                return False
            await asyncio.sleep(self.reach_every)
        if self.old:
            await self._stop(self.old)
        self.old, self.old_until = self.now, self.clock() + self.overlap
        self._use(pipe)
        self.seen = True
        return True

    async def step(self):
        """看一次。壞了就換，該關的關，該說的說。"""
        ready = (await self._ask(self.now))[0] if self.now else None
        if ready:
            await self._reached()
        late = ready and self._never()
        if late:
            LOG.warning("app tunnel never became reachable; opening another one")
        if ready and not late:
            self.bad_since = None
        else:
            if self.bad_since is None:
                self.bad_since = self.clock()
            gone = self.now is None or (self.now.process is not None and self.now.process.poll() is not None)
            # 還活著只是沒連上：可能是家裡網路斷了，它自己會接回去，等 grace 秒再開新的
            if (gone or late or self.clock() - self.bad_since >= self.grace) and self.clock() >= self.next_try:
                pipe = await self._open()
                if pipe is None:
                    self.next_try = self.clock() + self.wait
                    self.wait = min(self.wait * 2, self.retry[1])
                else:
                    if self.now:
                        await self._stop(self.now)
                    self._use(pipe)
        if self.old and (not self.inbox.unaware() or self.clock() >= self.old_until):
            await self._stop(self.old)
            self.old = None
        if ready and self.seen and self.old is None and self.clock() - self.up_since >= self.stable:
            await self._tell()

    async def _tell(self):
        """還有手機不知道新網址：傳一則更新連結。手機 App 從這則的通知自己讀出新網址（XlNotices.kt），連結排前面，通知被切短時才留得住。"""
        number = self.inbox.address()["n"]
        phones = [self.devices.get(each) for each in self.inbox.unaware()]
        phones = [phone for phone in phones if phone]
        now, waits, new = self.inbox.clock(), self.inbox.waits(), self.inbox.told() < number
        gone = {phone["id"] for phone in phones if now - waits.get(phone["id"], [now])[0] >= GIVE_UP}
        if not any(new or phone["id"] not in waits or phone["id"] not in gone and now >= again_at(*waits[phone["id"]]) for phone in phones):
            return
        phones.sort(key=lambda phone: phone["id"] in gone)   # 放棄等的排後面：連結還留著，但不擠掉別支的
        lines = [(f"{phone['name']}：" if len(phones) > 1 else "")
                 + f"{self.now.url}{app_gateway.PREFIX}open#{app_crypto.address_token(phone, self.now.url, number)}"
                 for phone in phones]
        sent = self.notify(f"{HER} App 的連線換了網址：\n" + "\n".join(lines) + "\n" + AFTER)
        if asyncio.iscoroutine(sent):
            sent = await sent
        if sent:
            for ident in (phone["id"] for phone in phones):
                if new and ident in gone:
                    waits.pop(ident)
                if new or ident not in gone:
                    waits[ident] = [waits.get(ident, [now])[0], now]
            self.inbox.told(number, waits)

    async def run(self):
        """bridge 開著就一直看。被取消時通道留著不關。"""
        adopted = False
        while True:
            try:
                if not adopted:  # 認不出來就下次再認，不先開新的，免得兩條一起跑
                    await self.adopt()
                    adopted = True
                await self.step()
            except Exception as exc:  # noqa: BLE001 - 一次看壞了不能讓通道從此沒人管
                LOG.warning("app tunnel step failed (%s)", type(exc).__name__)
            await asyncio.sleep(self.every)

    async def stop(self):
        """App 功能關掉時：自己的通道全部關。"""
        for pid in await self._mine():
            await self._stop(Pipe(pid, 0))
        for pipe in (self.now, self.old):
            if pipe:
                await self._stop(pipe)
        self.now = self.old = None
