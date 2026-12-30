"""桌寵 dsh-pet（v0.4.9 綠色包）的本機 HTTP 用戶端＋啟停。

- dsh-pet 每次啟動用隨機埠、只聽 127.0.0.1；本機小修改讓它把 {pid, port, token} 寫進
  runtime\\pet\\home\\dsh-pet\\standalone-runtime.json。
- 連線前先用根路徑 GET /health（不用權杖）確認是預期的桌寵：名稱 dsh-pet-app、版本 0.4.9、PID 跟檔案一樣。
- 每個呼叫都有逾時；dsh-pet 沒開、讀不到、版本不對一律安靜回 None，不讓回覆出錯。
- 權杖只在記憶體，不印、不進 log。
"""
import json
import logging
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

LOG = logging.getLogger("line_pet")
ROOT = Path(__file__).resolve().parents[2]
PET_DIR = ROOT / "runtime" / "pet"
HOME = PET_DIR / "home"
EXE = PET_DIR / "dsh-pet-0.4.9" / "dsh-pet-0.4.9-win-x64" / "dsh-pet.exe"
PID_FILE = PET_DIR / "pet.pid"
NAME, VERSION = "dsh-pet-app", "0.4.9"
PREFIX = "/dsh-pet-7340"
OWNER = "buddy"
TOOLS_OWNER = "buddy-tools"  # 右鍵內建項目改接（要改 dsh-pet 的 menu.js）
TOUCH = "碰了一下"  # 他碰了她（pet_touch_patch.py 加的；次數、怎麼碰接在 pet 欄後面「#3#throw」）
ANSWER = "泡泡回答"  # 他按了泡泡上的按鈕（一樣從選單長輪詢送回來）
AI_MODEL = "buddy"  # dsh-pet「對話」框的模型名稱（bridge /pet/v1 只認這個）
TIMEOUT = 2.0
CHECK_EVERY = 20  # 秒：連不上時多久再讀一次執行檔
CREATE_NO_WINDOW = 0x08000000
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def runtime_file(home=HOME):
    return Path(home) / "dsh-pet" / "standalone-runtime.json"


class Pet:
    """dsh-pet 用戶端。全部同步、短逾時；背景工作用 asyncio.to_thread 呼叫。"""

    def __init__(self, home=HOME, timeout=TIMEOUT):
        self.file = runtime_file(home)
        self.timeout = timeout
        self.info = None  # {"port", "token", "pid"}
        self.checked = float("-inf")  # 還沒看過（monotonic 從開機算起，不能寫 0）
        self.status = {"reachable": False, "version": None}
        self.calls = self.fails = 0  # log 只記次數

    # ---- 底層 ----
    def _http(self, method, url, body=None, token=None, timeout=None):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        headers = {"content-type": "application/json"}
        if token:
            headers["X-DSH-Pet-Token"] = token
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:  # noqa: S310  # 只連 127.0.0.1
            raw = response.read()
        return json.loads(raw or b"null")

    def _read_file(self):
        try:
            data = json.loads(self.file.read_text(encoding="utf-8"))
            port, token, pid = int(data["port"]), str(data["token"]), int(data["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not (0 < port < 65536) or not token:
            return None
        return {"port": port, "token": token, "pid": pid}

    def check(self, force=False):
        """讀執行檔、確認身分；回傳連得到與否。連不上時最多每 CHECK_EVERY 秒重讀一次。"""
        now = time.monotonic()
        if not force and self.info is None and now - self.checked < CHECK_EVERY:
            return False
        self.checked = now
        info = self._read_file()
        ok = False
        if info:
            try:
                health = self._http("GET", f"http://127.0.0.1:{info['port']}/health", timeout=self.timeout)
                ok = isinstance(health, dict) and health.get("name") == NAME and \
                    str(health.get("version")) == VERSION and int(health.get("pid") or -1) == info["pid"]
            except (OSError, ValueError, urllib.error.URLError, TypeError):
                ok = False
        self.info = info if ok else None
        self.status = {"reachable": ok, "version": VERSION if ok else None}
        return ok

    def call(self, method, path, body=None, query="", timeout=None, prefix=PREFIX):
        """呼叫 dsh-pet API（路徑不含前綴）。連不上或出錯回 None；dsh-pet 的業務錯誤（200＋ok:false）照原樣回。"""
        if self.info is None and not self.check():
            return None
        url = f"http://127.0.0.1:{self.info['port']}{prefix}{path}" + (f"?{query}" if query else "")
        self.calls += 1
        try:
            return self._http(method, url, body, token=self.info["token"], timeout=timeout)
        except (OSError, ValueError, urllib.error.URLError, TypeError) as exc:
            self.fails += 1
            LOG.info("pet call failed (%s); calls=%d fails=%d", type(exc).__name__, self.calls, self.fails)
            self.info = None
            self.status = {"reachable": False, "version": None}
            return None

    # ---- 常用動作 ----
    def state(self):
        return self.call("GET", "/state")

    def broadcast(self, text, ms, ask=None):
        """ask：泡泡上的按鈕；套過 pet_bubble_patch 的 dsh-pet 會回 {"ask": true}，沒套的當它不存在。"""
        # by=：本機修改過的 dsh-pet 睡著時只放行夥伴的泡泡（runtime/pet/buddy_menu_patch.py）
        return self.call("POST", "/broadcast", {"text": str(text), "duration": int(ms), "anim": False,
                                                **({"ask": ask} if ask else {})},
                         "pet=main&surface=desktop&by=" + TOOLS_OWNER)

    def clear(self):
        return self.call("POST", "/bubble/clear", {}, "pet=main&surface=desktop")

    def anim(self, name):
        return self.call("POST", "/anim", {"name": str(name)}, "pet=main&surface=desktop")

    def position(self, x, y, mode="line", duration=None):
        """移到 (x, y)：寵物中心，0～1 是所有螢幕工作區合起來的範圍（dsh-pet 會夾回螢幕內）。"""
        body = {"x": max(0.0, min(1.0, float(x))), "y": max(0.0, min(1.0, float(y))), "mode": mode}
        if duration:
            body["duration"] = int(duration)
        return self.call("POST", "/position", body, "pet=main&surface=desktop")

    def pose(self):
        """{ok, x, y, facing}：目前位置（同 position 的座標）。"""
        return self.call("GET", "/pose", query="pet=main")

    def sleep(self):
        return self.call("POST", "/sleep", {}, "pet=main")

    def wake(self):
        return self.call("POST", "/wake", {}, "pet=main")

    def lock(self):
        return self.call("POST", "/lock", {}, "pet=main")

    def release(self):
        return self.call("POST", "/lock/release", {}, "pet=main")

    def menu(self, labels, owner=OWNER, target=None):
        body = {"owner": owner, "labels": list(labels), **({"target": target} if target else {})}
        return self.call("POST", "/menu/item", body)

    def ai_settings(self, base_url, key):
        """dsh-pet 獨立模式的 AI 設定（根路徑 /standalone-ai/settings，要權杖）：「對話」框和碎碎念改問夥伴。
        金鑰是 bridge 每次開機產生的 chat_token，只在本機；dsh-pet 回的設定不含金鑰。"""
        body = {"protocol": "openai-compatible", "baseUrl": base_url, "model": AI_MODEL, "apiKey": key,
                "automaticWhispers": False, "maxTokens": 1024, "timeoutMs": 60000}
        return self.call("POST", "/standalone-ai/settings", body, prefix="")

    def config(self):
        """dsh-pet 現在的設定（GET /config 的 main；裡面沒有金鑰）。讀不到回 None。"""
        result = self.call("GET", "/config")
        main = result.get("main") if isinstance(result, dict) else None
        return main if isinstance(main, dict) else None

    def save_config(self, body):
        """寫回 dsh-pet 的設定（PUT /config；dsh-pet 會重開桌面程式）。成功回 True。"""
        result = self.call("PUT", "/config", body, timeout=10)
        return bool(isinstance(result, dict) and result.get("ok") is not False and "main" in result)

    def menu_events(self, wait_ms=0, owner=OWNER):
        """長輪詢選單點擊。dsh-pet 回 {ok, events: {label: petId 或 null}}；wait 單位毫秒、上限 10000。
        回傳被點的標籤清單（碰她的接「#次數#怎麼碰」、泡泡按鈕接「#泡泡號碼#按了什麼」）；owner 不在（dsh-pet 重開過）回 None，呼叫端要重新註冊。"""
        wait_ms = max(0, min(10000, int(wait_ms)))
        result = self.call("GET", "/menu/events", query=f"owner={owner}&wait={wait_ms}",
                           timeout=self.timeout + wait_ms / 1000)
        if not isinstance(result, dict) or not result.get("ok"):
            return None
        events = result.get("events") or {}
        if not isinstance(events, dict):
            return []
        return [label + "#" + str(pet).partition("#")[2] if label in (TOUCH, ANSWER) and "#" in str(pet) else label
                for label, pet in events.items() if pet]


# ---- 啟停（只動自己記下的 PID） ----

def _pid():
    try:
        return int(PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _is_pet(pid):
    """這個 PID 還活著、而且是 dsh-pet.exe 嗎（tasklist 不跳視窗）。"""
    if not pid or os.name != "nt":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"], capture_output=True,
                             text=True, timeout=5, creationflags=CREATE_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return '"dsh-pet.exe"' in out.lower()


def running():
    return _is_pet(_pid())


def start(exe=EXE, home=HOME):
    """啟動 dsh-pet（已在跑就不重開）。GUI 程式本身沒有主控台；不搶焦點由 dsh-pet 的 showInactive 處理。"""
    if running():
        return "桌寵已經開著。"
    if os.name != "nt" or not Path(exe).exists():
        return "找不到桌寵程式（runtime\\pet）。"
    env = {**os.environ, "DSH_HOME": str(home), "DSH_PET_FORCE_DSF": "0"}
    try:
        process = subprocess.Popen([str(exe)], cwd=str(Path(exe).parent), env=env, close_fds=True,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=DETACHED | CREATE_NO_WINDOW)
    except OSError as exc:
        return f"桌寵開不起來（{type(exc).__name__}）。"
    PID_FILE.write_text(str(process.pid), encoding="utf-8")
    LOG.info("pet started")
    return "桌寵開了（第一次約 5 秒會出現在右下角）。"


def stop():
    """只停 pet.pid 記的那個 dsh-pet.exe（連同它自己的子行程）。"""
    pid = _pid()
    if not _is_pet(pid):
        return "桌寵沒有開（或不是這裡開的，請從系統匣「退出」）。"
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10,
                       creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"桌寵關不掉（{type(exc).__name__}）。"
    try:
        PID_FILE.unlink()
    except OSError:
        pass
    LOG.info("pet stopped")
    return "桌寵關了。"
