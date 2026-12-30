"""顯卡開關。

三段模式（他在設定頁／Discord #設定 控制台切；手動是主要控制方式）：
- 平常（auto，預設）：沒有旗標＝顯卡可以用，和以前「🖥️ 顯卡可以用」一樣。只有設定「自動讓路」（gpu_auto，
  預設關）打開時，line_gpu_guard 才每幾秒看一次別的程式有沒有在用顯卡，有就讓出、沒在玩一陣子才用回。
- 我在玩遊戲（yield，＝原本的「🎮 我在玩遊戲」）：旗標檔 buddy_gaming.flag 存在。最高優先，和以前一樣。
- 強制可用（free）：旗標檔 buddy_gpu_free.flag 存在；就算自動讓路偵測到在玩也照用顯卡。
兩個旗標都在時以「強制讓出」為準（保守）。

自動判斷的結果寫在狀態檔 buddy_gpu_auto.json（line_gpu_guard 每輪原子寫入）；超過 STALE_S 秒沒更新
（bridge 停了、偵測卡住）就不採用，只看手動旗標。子程序（向量模型）和評測工具都讀這裡，所以只用標準函式庫。

路徑：
- 讓出旗標：環境變數 BUDDY_GAMING_FLAG 優先，否則 %TEMP%\\buddy_gaming.flag。
- 強制可用旗標、狀態檔：各自的環境變數（BUDDY_GPU_FREE_FLAG、BUDDY_GPU_STATE）優先；否則跟讓出旗標放同一個資料夾
  （測試把 BUDDY_GAMING_FLAG 指到暫存資料夾，就三個一起隔開，不碰真的檔）。
寫入都是原子的（同資料夾暫存檔＋os.replace）；失敗只回報錯誤型別，不丟例外。

gaming(kind)：
- kind="gpu"（預設）：現在要不要讓：她先不醒、想說的話排著、不附語音、大量補算延後；評測也看這個決定用不用顯卡。
  找記憶用的向量一直都用 CPU（line_embed），和這個開關無關。
- kind="quiet"：要不要當作「他在打遊戲」（主動訊息少傳、不滑社群）。手動讓出一定算；自動偵測看設定 gpu_auto_quiet。
"""
import json
import os
import tempfile
import time
from pathlib import Path

ENV = "BUDDY_GAMING_FLAG"
NAME = "buddy_gaming.flag"
FREE_ENV = "BUDDY_GPU_FREE_FLAG"
FREE_NAME = "buddy_gpu_free.flag"
STATE_ENV = "BUDDY_GPU_STATE"
STATE_NAME = "buddy_gpu_auto.json"
STALE_S = 90  # 狀態檔超過這麼久沒更新（或超過 3 輪）就不採用

AUTO, YIELD, FREE = "auto", "yield", "free"
MODES = (AUTO, YIELD, FREE)
MODE_LABELS = {AUTO: "🖥️ 平常（顯卡可以用）", YIELD: "🎮 我在玩遊戲（顯卡讓出）", FREE: "📌 強制可用"}

LABEL_FREE = "顯卡：可用"
LABEL_GAMING = "顯卡：遊戲中（讓出）"
LABEL_AUTO_GAMING = "顯卡：偵測到在玩（自動讓出）"
LABEL_FORCED_FREE = "顯卡：強制可用"
SAID_FREE = "📌 好，顯卡強制可用：就算偵測到在玩也照用顯卡。要回到平常按「🖥️ 顯卡可以用」。"
SAID_GAMING = "🎮 好，你先玩：她想說的話等你玩完再傳，也先不自己醒來、不滑社群。玩完按「🖥️ 顯卡可以用」。"
SAID_AUTO = "🖥️ 好，顯卡回到平常。目前：{label}"
SAID_AUTO_ON = "（自動讓路開著：偵測到在玩會自動讓出，沒在玩一陣子再用回。）"
SAID_FAILED = "顯卡開關沒切成功（{error}），目前還是「{label}」，等一下再按一次。"


def _temp_dir():
    return Path(os.environ.get("TEMP") or tempfile.gettempdir())


def path():
    """讓出旗標檔的位置：BUDDY_GAMING_FLAG 優先，否則 %TEMP%\\buddy_gaming.flag。"""
    override = os.environ.get(ENV, "").strip()
    if override:
        return Path(override)
    return _temp_dir() / NAME


def _beside(env, name):
    override = os.environ.get(env, "").strip()
    if override:
        return Path(override)
    if os.environ.get(ENV, "").strip():
        return path().parent / name
    return _temp_dir() / name


def free_path():
    """強制可用旗標檔：BUDDY_GPU_FREE_FLAG 優先，否則和讓出旗標同一個資料夾。"""
    return _beside(FREE_ENV, FREE_NAME)


def state_path():
    """自動判斷的狀態檔：BUDDY_GPU_STATE 優先，否則和讓出旗標同一個資料夾。"""
    return _beside(STATE_ENV, STATE_NAME)


def _exists(target):
    try:
        return target.exists()
    except OSError:
        return False


def mode():
    """目前模式：yield（讓出旗標在）＞ free（強制可用旗標在）＞ auto。讀不到當作沒有。"""
    if _exists(path()):
        return YIELD
    if _exists(free_path()):
        return FREE
    return AUTO


def _atomic_write(target, text, prefix):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=prefix, suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temp, target)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def _remove(target):
    try:
        os.remove(target)
    except FileNotFoundError:
        pass


def set_mode(new_mode, source=""):
    """切三段模式。回 {"ok", "mode"（切完實際的模式）, "gaming"（重工作現在讓不讓）, "error"}；不丟例外。"""
    new_mode = new_mode if new_mode in MODES else AUTO
    stamp = f"since {time.strftime('%Y-%m-%d %H:%M:%S')} via {source or 'panel'}\n"
    try:
        if new_mode == YIELD:
            _atomic_write(path(), "gaming " + stamp, ".buddy_gaming.")
            _remove(free_path())
        elif new_mode == FREE:
            _remove(path())  # 先拿掉讓出旗標：失敗就停在原本的模式
            _atomic_write(free_path(), "free " + stamp, ".buddy_gpu_free.")
        else:
            _remove(path())
            _remove(free_path())
    except OSError as exc:
        return {"ok": False, "mode": mode(), "gaming": gaming(), "error": type(exc).__name__}
    return {"ok": True, "mode": mode(), "gaming": gaming(), "error": ""}


def write_state(data):
    """line_gpu_guard 每輪寫一次自動判斷的結果（原子寫入）。失敗回 False，不丟例外。"""
    try:
        _atomic_write(state_path(), json.dumps(data, ensure_ascii=False, sort_keys=True), ".buddy_gpu_auto.")
    except (OSError, TypeError, ValueError):
        return False
    return True


def auto_state(now=None):
    """讀自動判斷的狀態檔；沒有、壞掉、太舊（STALE_S 秒或 3 輪以上沒更新）回 None。"""
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    now = time.time() if now is None else now
    try:
        age = now - float(data.get("ts") or 0)
        poll = float(data.get("poll") or 5)
    except (TypeError, ValueError):
        return None
    if age < -60 or age > max(STALE_S, 3 * poll):
        return None
    return data


def gaming(kind="gpu"):
    """True＝現在要讓出。kind="gpu"：重工作讓出顯卡；kind="quiet"：當作他在打遊戲（少打擾）。"""
    current = mode()
    if current == YIELD:
        return True
    if current == FREE:
        return False
    state = auto_state()
    if not state:
        return False
    return bool(state.get("quiet" if kind == "quiet" else "yield"))


def _gated(switch):
    """遊戲中才做的保護（延後大量重算、不叫起本機語音）：手動讓出一定算、強制可用一定不算；設定關了就不做。"""
    current = mode()
    if current == FREE:
        return False
    state = auto_state()
    enabled = bool(state.get(switch, True)) if state else True
    if current == YIELD:
        return enabled
    return enabled and bool(state and state.get("yield"))


def defer_batch():
    """遊戲中把大量重算（舊對話補向量、換模型後重算）延到玩完；聊天時的少量查詢照常走 CPU。"""
    return _gated("defer_on")


def label(on=None):
    """狀態欄、設定頁用的一句。on 給了就只分「可用／遊戲中（讓出）」兩種（舊的呼叫法）。"""
    if on is not None:
        return LABEL_GAMING if on else LABEL_FREE
    current = mode()
    if current == YIELD:
        return LABEL_GAMING
    if current == FREE:
        return LABEL_FORCED_FREE
    return LABEL_AUTO_GAMING if gaming() else LABEL_FREE


def set_gaming(on, source=""):
    """舊的兩段開關：True＝我在玩遊戲（讓出），False＝回到平常。回 {"ok", "gaming", "error"}；不丟例外。"""
    result = set_mode(YIELD if on else AUTO, source)
    return {"ok": result["ok"], "gaming": result["gaming"], "error": result["error"]}


def said(result):
    """切完要回給他的一句（含目前狀態）。result 是 set_mode 或 set_gaming 的回傳。"""
    if not result.get("ok"):
        return SAID_FAILED.format(error=result.get("error") or "錯誤", label=label())
    current = result.get("mode") or (YIELD if result.get("gaming") else AUTO)
    if current == YIELD:
        return SAID_GAMING
    if current == FREE:
        return SAID_FREE
    state = auto_state()
    return SAID_AUTO.format(label=label()) + (SAID_AUTO_ON if state and state.get("auto_on") else "")


def panel_state():
    """設定頁：{"gaming"（重工作現在讓不讓）, "label", "mode"}。"""
    return {"gaming": gaming(), "label": label(), "mode": mode()}


def truthy(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "on", "yes", "game", "gaming")
    return bool(value)


def panel_act(value, source="panel"):
    """舊 op「gpu_gaming」：真＝我在玩遊戲（讓出），假＝回到平常。回一句給頁面顯示。"""
    return said(set_gaming(truthy(value), source=source))


def panel_mode(value, source="panel"):
    """op「gpu_mode」：auto／yield／free。不認得的值不動，回一句說明。"""
    value = str(value or "").strip().lower()
    if value not in MODES:
        return "顯卡模式只能選：平常、我在玩遊戲、強制可用。"
    return said(set_mode(value, source=source))
