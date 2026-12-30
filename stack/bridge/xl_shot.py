"""大腦截圖前先過桌寵看螢幕那一套隱私檢查；敏感時不截、回一句說明。

大腦（xl-host 的 DSH）用 windows-mcp 的 Screenshot／Snapshot 看螢幕。windows-mcp 自己沒有「哪些視窗不能截」的設定，
所以這裡做一個很薄的 stdio 轉接：DSH → 本程式 → windows-mcp。每一行 JSON-RPC 原樣轉過去，只有
tools/call 的 Screenshot（一律）和 Snapshot（設定頁 xl_shot_snapshot：all＝每次；vision＝要圖片或存檔時）
先檢查畫面：
  - 看得到的視窗（每個螢幕中間＋四角，和前景視窗）照 line_desk_screen.screen_blocked：
    不要提到的程式、只給名稱的程式（LINE、Outlook、密碼管理…）、無痕視窗、標題有敏感字 → 擋。
  - 沒被看到、但會出現在 windows-mcp 視窗清單文字裡的其他視窗：不要提到的程式、無痕、敏感字 → 擋
    （只給名稱的程式在背景時不擋，不然 LINE 開著就永遠截不了；這是知道的、還留著的風險）。
  - 名單和桌寵設定頁同一份（pet_never／pet_name_only／pet_sensitive），每次截圖前重讀（唯讀開 DB）。
  - 讀不到設定 → 用預設名單；檢查本身出錯 → 當成擋（fail closed）。
擋下時本機直接回 tool result（一句說明，不是錯誤），windows-mcp 根本收不到這次呼叫；log 只記原因代碼。

  - WaitFor（讀無障礙樹的字）一律檢查；Scrape 用 use_dom（讀目前瀏覽器分頁的字）時檢查，只抓網址的不檢查。
  - 看得到的視窗不再只抽 5 點：每個螢幕 7×7 個點（含四邊附近），小視窗也抽得到。
  - 只給名稱的程式在背景（含縮小）時照舊不擋，但 Snapshot／WaitFor／Scrape 回來的字裡把它們的標題換成程式名，
    標題（例如信件主旨、聊天對象）不會進到她的摘要。
  - 每次「擋／放」落檔：runtime/xl-shot/events-YYYYMM.jsonl（XL_SHOT_LOG 可改），一行一筆：時間、工具、
    結果（block／allow）、原因類別、遮了幾個標題；不記畫面內容、不記視窗標題。以前只寫到 stderr，事後查不到。

她自己醒來的那一輪（--round 那個檔寫 wake，見 xl_round）不動他的桌面。工具照列（聊天和醒來的前文要一樣），
叫到時這裡回一句。讀網址的 Scrape（不讀分頁）和 Wait 不碰桌面，照轉。擋下時記 guard_events（DESK_AWAKE＋工具名）和上面那個檔。

windows-mcp 平常佔約 114 MB、很少用到，所以真的叫到工具才開，
閒了設定頁 xl_shot_idle_min 那麼多分鐘就關，0＝不關（見 Child）。
沒開的時候，引擎開機要問的（server/discover、tools/list、subscriptions/listen）用上次記下的在本機回（見 Handshake）。
截圖類的呼叫在它剛開時會先等它開好、再檢查一次畫面才轉：開要好幾秒，這中間可能跳出不能看的視窗。

抄誰（找過的）：
- line_desk_screen.screen_blocked／windows_on（自己的，桌寵看螢幕）：判斷規則整套照用，不另寫一份。
- windows-mcp 0.8.9（MIT，CursorTouch）：Screenshot／Snapshot 的參數（use_vision、save_path）只讀它的工具定義，
  沒有內建隱私過濾，所以不改它、包在外面。
- MCP stdio 轉接的形狀（逐行轉發、攔 tools/call 本機回應）：sparfenyuk/mcp-proxy（MIT）、Invariant Labs
  mcp-scan proxy（Apache-2.0）的做法；程式是自己寫的，沒有複製。
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard_events  # noqa: E402
import her_social  # noqa: E402
import xl_round  # noqa: E402

LOG = logging.getLogger("xl_shot")
CREATE_NO_WINDOW = 0x08000000
IDLE_SETTING = "xl_shot_idle_min"  # windows-mcp 閒幾分鐘就關，0＝不關（設定頁）
IDLE = 30 * 60  # 讀不到設定就照這個（秒）
IDLE_LOOK = 60  # 最多隔幾秒看一次閒夠了沒
READY_WAIT = 100  # 截圖類的呼叫最多等它開好幾秒（引擎等一個工具 120 秒）
SETTING = "xl_shot_snapshot"
MODES = ("all", "vision")
GUARDED = ("Screenshot", "Snapshot", "WaitFor", "Scrape")
MASKED = ("Snapshot", "WaitFor", "Scrape")   # 會回文字（視窗清單、無障礙樹、DOM）的：背景只給名稱的程式標題要遮
GRID = (0.05, 0.2, 0.35, 0.5, 0.65, 0.8, 0.95)  # 每個螢幕 7×7 個抽樣點
ROOT = Path(__file__).resolve().parents[2]
LISTS = ("never", "name_only", "sensitive")
REFUSAL = ("這次先不截圖，因為畫面上有設定成不看的視窗（例如 LINE、信箱、密碼管理、無痕視窗，或標題有密碼、登入、銀行這類字），"
           "要我看的話先把那個視窗關掉或縮小再叫我。")


AWAKE = ("他的桌面現在不能動：他沒在跟你說話，你自己醒來時不碰他的畫面、滑鼠、鍵盤和剪貼簿。這次沒有做。"
         "上網查、你自己資料夾裡的檔案{social}都照用；真的要動他的電腦，等他在的時候再做。")
NO_DESK = ("Wait", "ControlStatus", "DisplayInventory")  # 不看也不碰畫面


# ---------- 要不要檢查 ----------
def _truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def needs_check(name, args, mode="all") -> bool:
    """這次工具呼叫會不會拿到畫面內容。Screenshot、WaitFor 一律算；Scrape 只有 use_dom（讀分頁的字）才算；Snapshot 看設定。"""
    if name in ("Screenshot", "WaitFor"):
        return True
    if name == "Scrape":
        return _truthy((args if isinstance(args, dict) else {}).get("use_dom"))
    if name != "Snapshot":
        return False
    if mode == "vision":
        args = args if isinstance(args, dict) else {}
        return _truthy(args.get("use_vision")) or bool(args.get("save_path"))
    return True


def touches_desk(name, args) -> bool:
    """會看到或動到他的桌面、剪貼簿、程式、登錄檔的。只抓網址的 Scrape 不算。"""
    return name not in NO_DESK and not (name == "Scrape" and not needs_check(name, args))


# ---------- 設定（唯讀） ----------
def _presence():
    import line_pet_presence  # noqa: PLC0415 - 只有真的要檢查時才載入（ctypes、桌寵模組）
    return line_pet_presence


def default_cfg():
    presence = _presence()
    return {name: [x.strip().lower() for x in presence.LISTS[name][1].splitlines() if x.strip()] for name in LISTS}


def _owner(db):
    """桌寵設定存在誰名下：先 LINE 主人（桌寵用這個），沒有再用排程那套（Discord 主人優先）。"""
    try:
        row = db.execute("SELECT sender FROM owners WHERE channel='line'").fetchone()
        if row and row[0]:
            return row[0]
    except sqlite3.Error:
        pass
    import schedule_host  # noqa: PLC0415
    return schedule_host.owner(db)


def _value(db, owner, name):
    import line_inner  # noqa: PLC0415 - 只拿 CHANNEL；不叫 init（唯讀 DB 不能建表）
    row = db.execute("SELECT value FROM inner_settings WHERE channel=? AND sender=? AND name=?",
                     (line_inner.CHANNEL, owner, name)).fetchone()
    return row[0] if row else None


def _open(db_path):
    return sqlite3.connect(f"file:{quote(str(Path(db_path).resolve()).replace(os.sep, '/'))}?mode=ro", uri=True, timeout=2)


def idle_seconds(db_path):
    """windows-mcp 閒幾秒就關，0＝不關。每次看錶都重讀，設定頁改了不用重開。"""
    if db_path and Path(db_path).is_file():
        try:
            with contextlib.closing(_open(db_path)) as db:
                owner = _owner(db)
                raw = _value(db, owner, IDLE_SETTING) if owner else None
            if raw is not None:
                return max(0, int(raw)) * 60
        except (sqlite3.Error, ValueError) as exc:
            LOG.warning("xl_shot idle setting unreadable (%s); using default", type(exc).__name__)
    return IDLE


def load(db_path):
    """(名單 cfg, Snapshot 模式)。DB 開不了、沒有主人、讀錯 → 預設名單＋all（最保守）。"""
    cfg, mode = default_cfg(), "all"
    if not db_path or not Path(db_path).is_file():
        return cfg, mode
    try:
        db = _open(db_path)
        try:
            owner = _owner(db)
            if not owner:
                return cfg, mode
            for name in LISTS:
                raw = _value(db, owner, "pet_" + name)
                if raw is not None:
                    cfg[name] = [x.strip().lower() for x in str(raw).splitlines() if x.strip()]
            got = _value(db, owner, SETTING)
            mode = got if got in MODES else "all"
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 - 讀不到就用預設（還是會擋）
        LOG.warning("xl_shot settings unreadable (%s); using defaults", type(exc).__name__)
        return default_cfg(), "all"
    return cfg, mode


# ---------- 畫面上有哪些視窗 ----------
def _windows_api():
    import ctypes  # noqa: PLC0415
    import ctypes.wintypes as wt  # noqa: PLC0415
    return ctypes, wt


def _describe(hwnd):
    ctypes, _ = _windows_api()
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    pid = ctypes.c_ulong(0)
    user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    app = _presence()._process_name(kernel32, pid.value) if pid.value else ""
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(ctypes.c_void_p(hwnd), buf, 256)
    return app, buf.value


def foreground():
    if os.name != "nt":
        return "", ""
    ctypes, _ = _windows_api()
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = ctypes.c_void_p
    hwnd = user32.GetForegroundWindow()
    return _describe(hwnd) if hwnd else ("", "")


def all_windows():
    """看得見（IsWindowVisible，含縮小的）、有標題的最上層視窗：[(程式名, 標題)]。windows-mcp 的視窗清單文字會列到這些。"""
    if os.name != "nt":
        return []
    ctypes, wt = _windows_api()
    user32 = ctypes.windll.user32
    found = []
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0:
            found.append(_describe(hwnd))
        return True

    user32.EnumWindows(proc(each), 0)
    return found


def windows_grid(mon, peek):
    """一個螢幕上 7×7 個點各是哪個視窗（去掉重複）。原本 line_desk_screen.windows_on 只抽中間＋四角 5 點，
    放在兩點之間的小視窗（例如 LINE 小視窗）會漏掉。"""
    left, top, w, h = mon["left"], mon["top"], mon["width"], mon["height"]
    seen = []
    for fy in GRID:
        for fx in GRID:
            got = peek(left + int(w * fx), top + int(h * fy))
            if got and got[0] and got not in seen:
                seen.append(got)
    return seen


def name_only_titles(cfg, others=all_windows):
    """背景（含縮小）的只給名稱程式：[(標題, 換成的字)]。標題就是程式名本身的不用遮。讀不到回 []。"""
    name_only = {x.lower() for x in cfg.get("name_only", ())}
    out = []
    try:
        for app, title in others():
            app, title = (app or "").lower(), (title or "").strip()
            stem = app[:-4] if app.endswith(".exe") else app
            if app in name_only and title and title.lower() != stem and (title, stem) not in out:
                out.append((title, f"（{stem} 視窗）"))
    except Exception as exc:  # noqa: BLE001
        LOG.warning("xl_shot title list failed (%s)", type(exc).__name__)
    return sorted(out, key=lambda pair: -len(pair[0]))  # 長的先換，短的是長的一部分時不會換一半


def _mask(value, titles):
    if isinstance(value, str):
        for title, label in titles:
            value = value.replace(title, label)
        return value
    if isinstance(value, list):
        return [_mask(x, titles) for x in value]
    if isinstance(value, dict):
        return {k: _mask(v, titles) for k, v in value.items()}
    return value


def events_path(now=None):
    """擋／放紀錄檔：XL_SHOT_LOG 指定檔案；沒指定就 runtime/xl-shot/events-YYYYMM.jsonl（按月分檔，不刪舊的）。"""
    configured = os.environ.get("XL_SHOT_LOG")
    if configured:
        return Path(configured)
    return ROOT / "runtime" / "xl-shot" / time.strftime("events-%Y%m.jsonl", time.localtime(now))


def blocked(cfg, screen=None, front=foreground, others=all_windows):
    """回原因代碼（never／name_only／incognito／sensitive／error）或 None（可以截）。"""
    try:
        if screen is None:
            import line_desk_screen as screen  # noqa: PLC0415
        seen = []
        peek = getattr(screen, "window_at", None)
        for mon in screen.monitors():
            for got in (windows_grid(mon, peek) if callable(peek) else screen.windows_on(mon)):
                if got not in seen:
                    seen.append(got)
        top = front()
        if top and top[0] and top not in seen:
            seen.append(top)
        why = screen.screen_blocked(cfg, seen)
        if why:
            return why
        background = [w for w in others() if w not in seen]
        return screen.screen_blocked(dict(cfg, name_only=()), background)
    except Exception as exc:  # noqa: BLE001 - 看不出來就不截
        LOG.warning("xl_shot check failed (%s); not capturing", type(exc).__name__)
        return "error"


# ---------- JSON-RPC 轉接 ----------
def refusal(msg_id, text=REFUSAL):
    return {"jsonrpc": "2.0", "id": msg_id,
            "result": {"content": [{"type": "text", "text": text}], "isError": False}}


class Guard:
    """decide(一則訊息) → (要轉給 windows-mcp 的訊息或 None, 本機直接回的回應清單)。"""

    def __init__(self, db_path=None, *, load_fn=None, check=None, titles=None, log_path=None, clock=time.time,
                 round_file=None):
        self.db_path, self.load, self.check = db_path, load_fn or load, check or blocked
        # 背景標題要遮哪些：真的檢查（check 沒換）就用真的視窗清單；測試換了 check 又沒給就不遮
        self.titles = titles or (name_only_titles if check is None else (lambda cfg: []))
        self.log_path, self.clock, self.pending = log_path, clock, {}
        self.round_file = round_file  # 沒給＝都當成他在跟她說話

    def note(self, tool, result, reason, masked=0):
        """一筆擋／放紀錄：只有時間、工具、結果、原因類別、遮了幾個；沒有畫面、標題。寫不進去只記 warning。"""
        LOG.info("xl_shot %s %s (%s)", result, tool, reason)
        path = self.log_path() if callable(self.log_path) else self.log_path
        if not path:
            return
        now = self.clock()
        row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)), "tool": str(tool),
               "result": result, "reason": reason, "masked": int(masked)}
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        except (OSError, ValueError) as exc:
            LOG.warning("xl_shot event not logged (%s)", type(exc).__name__)

    def outgoing(self, raw: bytes) -> bytes:
        """windows-mcp 回來的一行：如果是要遮標題的那次呼叫的回應，把背景只給名稱程式的標題換掉。"""
        if not self.pending:
            return raw
        try:
            msg = json.loads(raw)
        except ValueError:
            return raw
        if not isinstance(msg, dict):
            return raw
        try:
            titles = self.pending.pop(msg.get("id"), None)
        except TypeError:  # id 是 list／dict 這種不能當 key 的：不是我們記的
            return raw
        if not titles:
            return raw
        return (json.dumps(_mask(msg, titles), ensure_ascii=False) + "\n").encode("utf-8")

    def stops(self, name, args):
        """結束程式、改登錄檔，要這一輪 hands 查過他真的講了（xl_hands.stops）。可以就回 ""。"""
        if name not in ("Process", "Registry"):
            return ""
        import xl_hands  # noqa: PLC0415 - 只有這兩支才載入
        db = None
        try:
            if self.db_path and Path(self.db_path).is_file():
                db = sqlite3.connect(f"file:{quote(str(Path(self.db_path).resolve()).replace(os.sep, '/'))}?mode=ro", uri=True, timeout=2)
            return xl_hands.stops(db, _owner(db) if db else "", name, args, xl_round.rid_of(self.round_file))
        except Exception as exc:  # noqa: BLE001 - 查不出來就請她先叫 hands，不放過去
            LOG.warning("hands check failed (%s)", type(exc).__name__)
            return xl_hands.stops(None, "", name, args, "")
        finally:
            if db is not None:
                db.close()

    def _one(self, msg):
        if not isinstance(msg, dict) or msg.get("method") != "tools/call" or "id" not in msg:
            return msg, None
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        name = params.get("name")
        if xl_round.read(self.round_file) == xl_round.WAKE and touches_desk(name, params.get("arguments")):
            self.note(name, "block", "awake")
            guard_events.note("DESK_AWAKE", name, "block", "xl_shot")
            return None, refusal(msg["id"], AWAKE.format(social="、你自己的 IG 和 Threads " if her_social.has_at(self.db_path) else ""))
        if why := self.stops(name, params.get("arguments")):
            self.note(name, "block", "not_agreed")
            guard_events.note("HANDS_DESK", name, "block", "xl_shot")
            return None, refusal(msg["id"], why)
        if name not in GUARDED:
            return msg, None
        cfg, mode = self.load(self.db_path)
        if not needs_check(name, params.get("arguments"), mode):
            self.note(name, "allow", "not_checked")
            return msg, None
        why = self.check(cfg)
        if not why:
            titles = self.titles(cfg) if name in MASKED else []
            if titles:
                try:
                    self.pending[msg["id"]] = titles
                except TypeError:
                    pass
            self.note(name, "allow", "clean", len(titles))
            return msg, None
        self.note(name, "block", why)
        return None, refusal(msg["id"])

    def decide(self, msg):
        if isinstance(msg, list):  # 舊版 JSON-RPC 批次：擋下的本機回，其他照轉
            keep, local = [], []
            for item in msg:
                fwd, resp = self._one(item)
                if fwd is not None:
                    keep.append(fwd)
                if resp is not None:
                    local.append(resp)
            return (keep or None), local
        fwd, resp = self._one(msg)
        return fwd, ([resp] if resp is not None else [])


def handle_line(guard, raw: bytes):
    """一行（含換行）→ (要寫給 windows-mcp 的 bytes 或 None, 要回給 DSH 的 bytes 清單)。看不懂的原樣轉。"""
    text = raw.strip()
    if not text:
        return raw, []
    try:
        msg = json.loads(text)
    except ValueError:
        return raw, []
    fwd, local = guard.decide(msg)
    out = [(json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8") for r in local]
    if fwd is None:
        return None, out
    if fwd is msg:
        return raw if raw.endswith(b"\n") else raw + b"\n", out
    return (json.dumps(fwd, ensure_ascii=False) + "\n").encode("utf-8"), out


class Handshake:
    """DSH 開引擎時會等這支工具回完 initialize 和 tools/list 才算開好。電腦滿載時 windows-mcp 光載入就超過 60 秒，
    等兩次就超過引擎的 120 秒，她整個人開不起來。所以把上次的回答記在檔案，
    下次先用它回；同一句照樣轉給 windows-mcp，等它真的回來再對一次，不一樣就更新檔案並通知 DSH 重讀工具清單。
    工具呼叫不受影響：在 windows-mcp 開好前叫的，排在它的 stdin 裡等。沒有記錄（第一次、換版本）就照舊等。
    引擎用的是新版協定，開機先問 server/discover，不是 initialize；不記它就每次都得開 windows-mcp。
    同一版協定的「清單有變」要帶訂閱編號（subscriptions/listen 的 id）引擎才收，所以訂閱由本機確認、記下編號。"""

    METHODS = ("initialize", "server/discover", "tools/list")
    LISTEN = "subscriptions/listen"
    META = "io.modelcontextprotocol/"

    def __init__(self, path, child_cmd):
        self.path = Path(path) if path else None
        try:
            stamp = Path(child_cmd[0]).stat().st_mtime_ns
        except (OSError, IndexError, TypeError):
            stamp = 0
        self.child = json.dumps([list(map(str, child_cmd)), stamp], ensure_ascii=False)
        self.lock, self.waiting = threading.Lock(), {}
        self.saved = self._read()
        self.listen = None  # 引擎訂閱「清單有變」的編號；舊協定沒有

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data["answers"] if data.get("child") == self.child and isinstance(data["answers"], dict) else {}
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            return {}

    def _save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")  # 聊天和醒來的引擎可能同時寫
            temp.write_text(json.dumps({"child": self.child, "answers": self.saved}, ensure_ascii=False), encoding="utf-8")
            os.replace(temp, self.path)
        except OSError as exc:
            LOG.warning("xl_shot handshake not saved (%s)", type(exc).__name__)

    @staticmethod
    def _load(raw):
        try:
            msg = json.loads(raw)
        except ValueError:
            return None
        return msg if isinstance(msg, dict) and isinstance(msg.get("id"), (int, str)) else None

    def incoming(self, raw: bytes):
        """DSH 來的一行。有記過的回答 → 要先回給 DSH 的 bytes；沒有 → None。兩種都還是要轉給 windows-mcp。"""
        msg = self._load(raw)
        if msg is None or msg.get("method") not in (*self.METHODS, self.LISTEN):
            return None
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if msg["method"] == self.LISTEN:
            self.listen = msg["id"]
            return self._notice("notifications/subscriptions/acknowledged", {"notifications": params.get("notifications") or {}})
        if params.get("cursor"):
            return None
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        key = f"{msg['method']}|{params.get('protocolVersion') or meta.get(self.META + 'protocolVersion') or ''}"
        with self.lock:
            known = self.saved.get(key)
            self.waiting[msg["id"]] = (key, known)
        if known is None:
            return None
        return (json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": known}, ensure_ascii=False) + "\n").encode("utf-8")

    def again(self, raw):
        """windows-mcp 重開時補送的：引擎早就拿到回答了，這次的只拿來核對，不能再給一次。"""
        if self.incoming(raw) is None and (msg := self._load(raw)) is not None:
            with self.lock:
                key, known = self.waiting.get(msg["id"], (None, None))
                if key is not None and known is None:
                    self.waiting[msg["id"]] = (key, {})

    def _notice(self, method, params=None):
        params = dict(params or {})
        if self.listen is not None:
            params["_meta"] = {self.META + "subscriptionId": self.listen}
        return (json.dumps({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})},
                           ensure_ascii=False) + "\n").encode("utf-8")

    def outgoing(self, raw: bytes) -> bytes:
        """windows-mcp 回來的一行。已經先回過的吞掉（清單變了就改成一則通知）；其他照轉。"""
        if self.listen is not None and b"notifications/subscriptions/acknowledged" in raw[:200]:
            return b""  # 訂閱是本機確認的，它那份不用再給一次
        if not self.waiting and self.listen is None:
            return raw
        msg = self._load(raw)
        if msg is None or "method" in msg:
            return raw
        if self.listen is not None and msg["id"] == self.listen:
            return b""  # 它關掉時會說訂閱結束；對引擎來說這支還在
        with self.lock:
            key, known = self.waiting.pop(msg["id"], (None, None))
            if key is None:
                return raw
            fresh = msg.get("result")
            changed = isinstance(fresh, dict) and fresh != known
            if changed:
                self.saved[key] = fresh
                self._save()
        if known is None:
            return raw
        if changed and key.startswith("tools/list"):
            return self._notice("notifications/tools/list_changed")
        return b""


def handshake_path():
    configured = os.environ.get("XL_SHOT_HANDSHAKE")
    return Path(configured) if configured else ROOT / "runtime" / "xl-shot" / "handshake.json"


class Child:
    """windows-mcp 那個行程：第一次有事要轉給它才開，沒有還沒回完的呼叫、又閒了 idle() 秒就關（0＝不關），下次再開。"""

    def __init__(self, cmd, handshake, write, *, popen=subprocess.Popen, idle=lambda: IDLE):
        self.cmd, self.handshake, self.write, self.popen = cmd, handshake, write, popen
        self.idle = idle
        self.lock = threading.RLock()
        self.proc = self.reader = None
        self.ready = threading.Event()   # 這一次開的已經會回話了
        self.replay = {}                 # 引擎開機時送過的（本機先回掉的）：開的時候補送，順便核對有沒有變
        self.inflight = set()
        self.last = time.monotonic()
        self.code = 0
        self._over = threading.Event()

    def alive(self):
        return self.proc is not None

    def remember(self, key, raw):
        with self.lock:
            self.replay[key] = raw

    def start(self):
        with self.lock:
            if self.proc is not None:
                return
            self.ready = threading.Event()
            proc = self.popen(self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)
            self.proc, self.last = proc, time.monotonic()
            self.reader = threading.Thread(target=self._pump, args=(proc, self.ready), daemon=True)
            self.reader.start()
            for raw in self.replay.values():
                self.handshake.again(raw)
                self._put(proc, raw)
            if not self.replay:
                self.ready.set()  # 沒有可以拿來試的，照舊直接轉
            if not self._over.is_set():
                threading.Thread(target=self._watch, args=(proc,), daemon=True).start()

    @staticmethod
    def _put(proc, raw):
        proc.stdin.write(raw if raw.endswith(b"\n") else raw + b"\n")
        proc.stdin.flush()

    def send(self, raw, ids=()):
        with self.lock:
            self.start()
            self.inflight.update(ids)
            self.last = time.monotonic()
            self._put(self.proc, raw)

    def _pump(self, proc, ready):
        for line in iter(proc.stdout.readline, b""):
            if self.proc is not proc:
                continue  # 已經收掉的那一個，最後說的不用轉
            ready.set()
            self.last = time.monotonic()
            msg = Handshake._load(line) if self.inflight else None
            line = self.handshake.outgoing(line)
            if line:
                self.write(line)
            if msg is not None and "method" not in msg:
                self.inflight.discard(msg["id"])
        with self.lock:  # 它自己結束了（不是我們關的）：還沒回的要講，不讓她乾等到逾時；下次叫再開
            if self.proc is not proc or self._over.is_set():
                return
            self.proc, lost = None, sorted(self.inflight, key=str)
            self.inflight.clear()
        ready.set()
        for msg_id in lost:
            self.write((json.dumps(failure(msg_id, LOST), ensure_ascii=False) + "\n").encode("utf-8"))
        self._finish(proc, None)
        with contextlib.suppress(OSError):
            proc.stdout.close()

    def _watch(self, proc):
        idle = self.idle()
        while not self._over.wait(min(IDLE_LOOK, idle / 4) or IDLE_LOOK):
            idle = self.idle()
            with self.lock:
                if self.proc is not proc:
                    return
                if not idle or self.inflight or time.monotonic() - self.last < idle:
                    continue
                self.proc, reader = None, self.reader
            LOG.info("windows-mcp closed after idling")
            self._finish(proc, reader)
            return

    def _finish(self, proc, reader):
        """關它的 stdin，它自己會收尾；10 秒還在才強制停。"""
        with contextlib.suppress(OSError):
            proc.stdin.close()
        try:
            self.code = proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            self.code = proc.wait()
        if reader is not None:
            reader.join(timeout=5)
            with contextlib.suppress(OSError):
                proc.stdout.close()

    def close(self):
        """引擎關了：把已經送進去的等完（和以前一樣），再結束。沒開過就是 0。"""
        self._over.set()
        with self.lock:
            proc, reader = self.proc, self.reader
        if proc is not None:
            self._finish(proc, reader)
        return self.code


LOST = "電腦控制的工具做到一半自己停了，不確定這個動作做了沒有。先看一下畫面再決定要不要重做。"


def failure(msg_id, text="電腦控制的工具這次沒有開好，這個動作沒有做。等一下再試一次。"):
    return {"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": text}], "isError": True}}


def _items(raw):
    try:
        msg = json.loads(raw)
    except ValueError:
        return []
    return [m for m in (msg if isinstance(msg, list) else [msg]) if isinstance(m, dict)]


def _ids(items):
    return [m["id"] for m in items if "method" in m and isinstance(m.get("id"), (int, str))]


def _looks(items):
    """這一行有沒有會看畫面的呼叫。"""
    return any(m.get("method") == "tools/call" and isinstance(m.get("params"), dict) and m["params"].get("name") in GUARDED
               for m in items)


def run(child_cmd, db_path, stdin=None, stdout=None, popen=subprocess.Popen, guard=None, handshake=None, idle=None) -> int:
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    lock = threading.Lock()
    guard = guard or Guard(db_path)
    handshake = handshake or Handshake(None, child_cmd)

    def write(data):
        with lock:
            stdout.write(data)
            stdout.flush()

    child = Child(child_cmd, handshake, lambda line: write(guard.outgoing(line) if hasattr(guard, "outgoing") else line),
                  popen=popen, idle=idle or (lambda: idle_seconds(db_path)))

    def answer_failed(items):
        for msg_id in _ids(items):
            write((json.dumps(failure(msg_id), ensure_ascii=False) + "\n").encode("utf-8"))

    try:
        for raw in iter(stdin.readline, b""):
            items = _items(raw)
            method = items[0].get("method") if len(items) == 1 else None
            early = handshake.incoming(raw)
            if early:
                write(early)
                if child.alive():
                    child.send(raw)
                child.remember(method, raw)
                continue
            if not child.alive() and method:
                if "id" not in items[0]:
                    if method == "notifications/initialized":
                        child.remember(method, raw)
                    continue  # 取消、進度這些：它沒開，沒有東西可以取消
                elif method == "ping":
                    write((json.dumps({"jsonrpc": "2.0", "id": items[0]["id"], "result": {}}) + "\n").encode("utf-8"))
                    continue
            fwd, local = handle_line(guard, raw)
            if fwd is not None and _looks(items) and not (child.alive() and child.ready.is_set()):
                try:
                    child.start()
                except OSError as exc:
                    LOG.warning("windows-mcp did not start (%s)", type(exc).__name__)
                    answer_failed(items)
                    continue
                if not child.ready.wait(READY_WAIT):
                    LOG.warning("windows-mcp not ready in %ss", READY_WAIT)
                    answer_failed(items)
                    continue
                fwd, local = handle_line(guard, raw)  # 開好了，照現在的畫面再看一次
            for data in local:
                write(data)
            if fwd is None:
                continue
            try:
                child.send(fwd, _ids(_items(fwd)))
            except OSError as exc:
                if not any(m.get("method") == "tools/call" for m in items):
                    raise  # 引擎開機就開不起來：照舊結束，讓引擎自己重連
                LOG.warning("windows-mcp did not take the call (%s)", type(exc).__name__)
                child.inflight.difference_update(_ids(items))
                answer_failed(items)
                continue
            if method in (*Handshake.METHODS, "notifications/initialized"):
                child.remember(method, raw)  # 閒了關掉、再開時要重送
    except (BrokenPipeError, OSError):
        pass
    return child.close()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        print("usage: xl_shot.py --db <line.sqlite3> [--round <file>] -- <windows-mcp.exe> serve ...", file=sys.stderr)
        return 2
    cut = argv.index("--")
    own, child = argv[:cut], argv[cut + 1:]
    given = dict(zip(own, own[1:]))
    db_path = given.get("--db")
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(name)s: %(message)s")
    return run(child, db_path, guard=Guard(db_path, log_path=events_path, round_file=given.get("--round")),
               handshake=Handshake(handshake_path(), child))


if __name__ == "__main__":
    sys.exit(main())
