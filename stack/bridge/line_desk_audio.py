"""桌面語音的錄音和播放：只用 Windows 內建 winmm（ctypes），不裝任何套件、不開任何視窗。

- 錄音：waveIn，16kHz 單聲道 16-bit，每 100 毫秒一塊；自己算音量判斷「開始說話」和「說完了」
  （說完後安靜 silence_ms 就停；有給 pause 的話先交出目前這段、再多聽 GRACE_MS，他只是想一下就接著錄）。
  回傳 WAV 位元組，只在記憶體。
- 播放：MCI mciSendString，全部在同一條播放執行緒裡做（MCI 的別名綁執行緒）。
  每段音檔帶回合編號（turn）；新的一輪開始時 stop() 會把舊的那段停掉，舊回合的音檔一律不播。
- 錄音內容、播放的檔名不寫 log；log 只記原因代碼。
"""
import array
import ctypes
import logging
import math
import os
import queue
import sys
import threading
import time

import line_fish

LOG = logging.getLogger("line_desk")
RATE = 16000
CHUNK_MS = 100
GRACE_MS = 800  # 安靜滿 silence_ms 先送聽寫，麥克風再多聽這麼久；他又開口就接著錄
WAVE_MAPPER = 0xFFFFFFFF
WHDR_DONE = 0x1


# ---------- 什麼時候算說完（純計算，測試用假音量） ----------

def rms(pcm):
    """16-bit 小端單聲道的音量（0～32768）。"""
    samples = array.array("h")
    samples.frombytes(pcm[:len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def steady(pcm, parts=5):
    """這一塊切成 5 小段（各 20 毫秒）的音量中位數。人聲整塊都有聲音，跟 rms 差不多；
    按鍵、滑鼠那種一下十幾毫秒的聲音，大部分小段是安靜的，中位數就很低。"""
    size = len(pcm) // parts // 2 * 2
    if not size:
        return rms(pcm)
    return sorted(rms(pcm[i * size:(i + 1) * size]) for i in range(parts))[parts // 2]


class Endpointer:
    """餵每一塊的音量，回 'wait'（繼續聽）、'done'（說完了）、'none'（一直沒說話）、'max'（到上限）。
    兩個門檻（底噪會自己調、說話中門檻比較低：做法參考 DSH Go 的 SpeechGate.kt，AGPL-3.0，
    https://github.com/ccch1mneyyy/dsh-Go commit b3922cc8；這裡是自己寫的，沒有照抄程式）：
    - 正常音量：底噪 ×3、至少 LOUD_LEVEL，連續 200 毫秒就算開始。
    - 小聲：底噪 ×3、至少 MIN_LEVEL，合計要多 SOFT_START_MS 才算開始，擋掉零星的小聲響。
    兩種都要整塊有聲音（steady），按鍵那種一下一下的不算。
    底噪：取開頭那幾塊的低百分位（他一按就開口時不會被拉高），封頂 FLOOR_CAP；還沒開始說話時只會往下修。
    grace_ms：安靜滿 silence_ms 先回 'pause'（可以先拿去聽寫），再多聽 grace_ms；
    這段時間又開口就回 'resume'（剛剛那份作廢、接著錄），沒有才回 'done'。0＝不多聽。
    小聲而且一直同樣大聲 HUM_MS 的是機器聲（後來才轉起來的電風扇、冷氣），不是人在講話。"""
    MIN_LEVEL = 200.0
    LOUD_LEVEL = 500.0
    START_MS = 200
    SOFT_START_MS = 400
    NO_SPEECH_MS = 6000
    FLOOR_MS = 300
    FLOOR_PCT = 20
    FLOOR_CAP = 1000.0
    RECENT = 10  # 往下修底噪看最近幾塊
    HUM_MS = 4000
    HUM_RATIO = 0.6  # 最小聲／最大聲高過這個＝幾乎沒起伏

    def __init__(self, silence_ms=1000, max_ms=30000, grace_ms=0):
        self.silence_ms, self.max_ms, self.grace_ms = int(silence_ms), int(max_ms), int(grace_ms)
        self.elapsed = self.loud = self.soft = self.quiet = self.spoke = 0
        self.floor = []
        self.recent = []
        self.voice = []  # 說話中有聲音的那幾塊
        self.hum = []  # 說話中最近 HUM_MS 的音量
        self.lowest = None
        self.speaking = self.paused = False

    @classmethod
    def _low(cls, levels):
        return sorted(levels)[len(levels) * cls.FLOOR_PCT // 100]

    def noise_floor(self):
        if not self.floor:
            return 0.0
        found = min(self.FLOOR_CAP, self._low(self.floor))
        return found if self.lowest is None else min(found, self.lowest)

    def threshold(self):
        return max(self.MIN_LEVEL, self.noise_floor() * 3)

    def _loud_threshold(self):
        return max(self.LOUD_LEVEL, self.noise_floor() * 3)

    def _hold(self):
        """說話中還算有聲音的門檻：他小聲就用低的；他正常音量講，旁邊的小聲電視不算他還在講。"""
        if not self.voice:
            return self.threshold()
        usual = sorted(self.voice)[len(self.voice) // 2]
        return min(self._loud_threshold(), max(self.threshold(), usual / 3))

    def _starts(self, level, ms, steady):
        """開始說話了嗎。"""
        low = self._hold()
        solid = steady >= self.threshold()
        self.loud = self.loud + ms if solid and level >= self._loud_threshold() else 0
        self.soft = self.soft + ms if solid and level >= low else max(0, self.soft - ms)
        return self.loud >= self.START_MS or self.soft >= self.SOFT_START_MS

    def _humming(self, level, ms):
        self.hum = (self.hum + [level])[-max(1, self.HUM_MS // ms):]
        return (len(self.hum) * ms >= self.HUM_MS and max(self.hum) < self.LOUD_LEVEL
                and min(self.hum) >= max(self.threshold(), self.HUM_RATIO * max(self.hum)))

    def feed(self, level, ms=CHUNK_MS, steady=None):
        steady = level if steady is None else steady
        self.elapsed += ms
        if self.elapsed <= self.FLOOR_MS and not self.speaking:
            self.floor.append(level)
        said = None
        if self.paused:
            self.quiet += ms
            if self._starts(level, ms, steady):
                self.paused, self.quiet, said = False, 0, "resume"
                self.voice.append(level)
            elif self.quiet >= self.silence_ms + self.grace_ms and not self.loud and not self.soft:
                return "done"  # 剛好在最後一刻開口的（loud／soft 還在累積）等聽清楚再決定
        elif not self.speaking:
            self.recent = (self.recent + [level])[-self.RECENT:]
            if len(self.recent) >= self.RECENT // 2:
                low = self._low(self.recent)
                self.lowest = low if self.lowest is None else min(self.lowest, low)
            if self._starts(level, ms, steady):
                self.speaking = True
                self.voice, self.hum, self.quiet, self.spoke = [level], [level], 0, 0
            elif self.elapsed >= self.NO_SPEECH_MS:
                return "none"
        else:
            self.spoke += ms
            heard = level >= self._hold()
            if heard:
                self.voice.append(level)
            self.quiet = 0 if heard else self.quiet + ms
            if self.quiet >= self.silence_ms:
                if not self.grace_ms:
                    return "done"
                self.paused, self.loud, self.soft, said = True, 0, 0, "pause"
            elif self._humming(level, ms):
                if self.spoke > self.HUM_MS + self.SOFT_START_MS:
                    return "done"  # 他講完之後才開始的機器聲
                self.speaking = False  # 從頭到尾都是機器聲：當成底噪，繼續等他開口
                self.floor, self.lowest = [sorted(self.hum)[len(self.hum) // 2]], None
                self.recent, self.voice, self.loud, self.soft = [], [], 0, 0
                if self.elapsed >= self.NO_SPEECH_MS:
                    return "none"
        if self.elapsed >= self.max_ms:
            return "max" if self.speaking else "none"
        return said or "wait"


# ---------- 錄音（winmm waveIn） ----------

class _WaveFormat(ctypes.Structure):
    _fields_ = [("wFormatTag", ctypes.c_ushort), ("nChannels", ctypes.c_ushort),
                ("nSamplesPerSec", ctypes.c_uint), ("nAvgBytesPerSec", ctypes.c_uint),
                ("nBlockAlign", ctypes.c_ushort), ("wBitsPerSample", ctypes.c_ushort), ("cbSize", ctypes.c_ushort)]


class _WaveHdr(ctypes.Structure):
    pass


_WaveHdr._fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", ctypes.c_uint),
                     ("dwBytesRecorded", ctypes.c_uint), ("dwUser", ctypes.c_size_t), ("dwFlags", ctypes.c_uint),
                     ("dwLoops", ctypes.c_uint), ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_size_t)]


def _winmm():
    winmm = ctypes.windll.winmm
    handle_p = ctypes.POINTER(ctypes.c_void_p)
    winmm.waveInOpen.argtypes = (handle_p, ctypes.c_uint, ctypes.POINTER(_WaveFormat), ctypes.c_size_t,
                                 ctypes.c_size_t, ctypes.c_uint)
    for name in ("waveInPrepareHeader", "waveInUnprepareHeader", "waveInAddBuffer"):
        getattr(winmm, name).argtypes = (ctypes.c_void_p, ctypes.POINTER(_WaveHdr), ctypes.c_uint)
    for name in ("waveInStart", "waveInStop", "waveInReset", "waveInClose"):
        getattr(winmm, name).argtypes = (ctypes.c_void_p,)
    return winmm


def listen(chunk, gate, cancel=None, pause=None, deadline=None):
    """錄音迴圈（跟聲音裝置分開，測試用假的 chunk）。chunk() 回一塊聲音，還沒好回 None。
    pause(WAV)＝他停下來了，先拿去聽寫；pause(None)＝他又開口，剛剛那份作廢。回 (全部的聲音, 原因)。"""
    pcm, why = bytearray(), "wait"
    while deadline is None or time.monotonic() < deadline:
        if cancel is not None and cancel.is_set():
            why = "cancel"
            break
        got = chunk()
        if got is None:
            time.sleep(0.02)
            continue
        pcm += got
        why = gate.feed(rms(got), max(1, len(got) * 1000 // (RATE * 2)), steady(got))
        if why in ("pause", "resume"):
            if pause is not None:
                pause(line_fish.pcm_to_wav(bytes(pcm), RATE) if why == "pause" else None)
            why = "wait"
        if why != "wait":
            break
    return bytes(pcm), why


def record(silence_ms=1000, max_s=30, cancel=None, chunk_ms=CHUNK_MS, pause=None):
    """錄到說完為止。回 (WAV 位元組, 原因)；沒說話或錄不到回 (b"", 原因)。cancel 是 threading.Event。
    給了 pause 才會在他停下來時先交出一份、再多聽一下（見 listen；在錄音這條執行緒呼叫）。"""
    if os.name != "nt":
        return b"", "not-windows"
    try:
        winmm = _winmm()
    except (AttributeError, OSError):
        return b"", "no-winmm"
    fmt = _WaveFormat(1, 1, RATE, RATE * 2, 2, 16, 0)
    handle = ctypes.c_void_p()
    if winmm.waveInOpen(ctypes.byref(handle), WAVE_MAPPER, ctypes.byref(fmt), 0, 0, 0) != 0:
        return b"", "mic"  # 沒有麥克風，或 Windows 隱私設定不讓桌面程式用麥克風
    size = RATE * 2 * chunk_ms // 1000
    buffers = [ctypes.create_string_buffer(size) for _ in range(4)]
    headers = [_WaveHdr(ctypes.cast(buf, ctypes.c_void_p), size, 0, 0, 0, 0, None, 0) for buf in buffers]
    hsize = ctypes.sizeof(_WaveHdr)
    gate = Endpointer(silence_ms, int(max_s) * 1000, GRACE_MS if pause else 0)
    turn = {"index": 0}

    def chunk():
        hdr = headers[turn["index"]]
        if not hdr.dwFlags & WHDR_DONE:
            return None
        got = ctypes.string_at(hdr.lpData, hdr.dwBytesRecorded)
        hdr.dwFlags &= ~WHDR_DONE
        winmm.waveInAddBuffer(handle, ctypes.byref(hdr), hsize)
        turn["index"] = (turn["index"] + 1) % len(headers)
        return got

    try:
        for hdr in headers:
            winmm.waveInPrepareHeader(handle, ctypes.byref(hdr), hsize)
            winmm.waveInAddBuffer(handle, ctypes.byref(hdr), hsize)
        winmm.waveInStart(handle)
        pcm, why = listen(chunk, gate, cancel, pause, time.monotonic() + int(max_s) + 5)
    finally:
        winmm.waveInStop(handle)
        winmm.waveInReset(handle)
        for hdr in headers:
            winmm.waveInUnprepareHeader(handle, ctypes.byref(hdr), hsize)
        winmm.waveInClose(handle)
    if why not in ("done", "max") or not gate.speaking:
        return b"", why if why != "wait" else "timeout"
    return line_fish.pcm_to_wav(pcm, RATE), why


record.can_pause = True  # 桌面語音看這個決定要不要先送聽寫（測試的假錄音沒有）


# ---------- 播放（winmm MCI，同一條執行緒） ----------

def _mci(command):
    buf = ctypes.create_unicode_buffer(128)
    error = ctypes.windll.winmm.mciSendStringW(command, buf, 128, None)
    return error, buf.value


PLAY_POLL = 0.02  # 多久看一次播完沒：長回覆是一段接一段，等太久段和段之間會聽到停頓


class Player:
    """播放執行緒。play(path, turn)：只播 turn ≥ 最新回合的；stop() 停掉現在這段並作廢更早的回合。
    播完（或被停）就刪掉那個暫存檔。mci 可注入（測試）。"""

    def __init__(self, mci=None):
        self.mci = mci or _mci
        self.latest = 0
        self.jobs = queue.Queue()
        self.playing = None
        self.stopped = threading.Event()
        self.lock = threading.Lock()  # stop() 和播放執行緒比回合、清停止旗標要同一把鎖
        self.counts = {"played": 0, "skipped": 0, "errors": 0}
        self.thread = None

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._run, name="xl-player", daemon=True)
            self.thread.start()
        return self

    def play(self, path, turn):
        self.start()
        self.jobs.put((path, turn))

    def stop(self, turn=None):
        """新的一輪：舊回合的音檔一律不播（還在排的也跳過）。"""
        with self.lock:
            if turn is not None:
                self.latest = max(self.latest, int(turn))
            self.stopped.set()

    def close(self):
        self.stop(sys.maxsize)  # 長回覆排在後面的幾段也不播了
        self.jobs.put(None)

    def _run(self):
        while True:
            job = self.jobs.get()
            if job is None:
                return
            path, turn = job
            try:
                with self.lock:  # 拿出來之後在鎖裡重新比一次：中間被 stop() 作廢的就不播
                    fresh = turn >= self.latest
                    if fresh:
                        self.latest = max(self.latest, turn)  # 只會往前，不會被舊的那段拉回去
                        self.stopped.clear()
                if not fresh:
                    self.counts["skipped"] += 1
                    continue
                self._play_one(path)
            except Exception as exc:  # noqa: BLE001 - 播放執行緒不能死
                self.counts["errors"] += 1
                LOG.warning("desk playback failed (%s)", type(exc).__name__)
            finally:
                _remove(path)

    def _play_one(self, path):
        alias = "xl%d" % (int(time.time() * 1000) % 1_000_000)
        kind = "mpegvideo" if path.lower().endswith(".mp3") else "waveaudio"
        error, _ = self.mci(f'open "{path}" type {kind} alias {alias}')
        if error:
            self.counts["errors"] += 1
            LOG.warning("desk playback open failed (mci-%s)", error)
            return
        try:
            self.playing = alias
            if self.stopped.is_set():  # 打開檔案的這一下被停掉了
                return
            self.mci(f"play {alias}")
            self.counts["played"] += 1
            while not self.stopped.wait(PLAY_POLL):
                _, mode = self.mci(f"status {alias} mode")
                if mode != "playing":
                    break
            self.mci(f"stop {alias}")
        finally:
            self.mci(f"close {alias}")
            self.playing = None


def _remove(path):
    try:
        if path:
            os.remove(path)
    except OSError:
        pass
