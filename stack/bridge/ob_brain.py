"""她用哪個模型、想多深。只有一組，她做的每件事都跟著它：聊天、交辦、查資料、讀文件、寫程式、看 GitHub、醒來、滑、日記和回顧、記事情、整理記憶。

一份目錄、一份設定：設定頁（電腦、手機、Discord）寫 options.json（和 ob_options 同一個檔），dsh_service 每一輪開始前讀，
變了就在背景開新的引擎、開好才換手，對話照樣接著（和工作資料夾、子代理開關同一條路）。這支只用標準庫，dsh_service 也 import 它。

- 目錄 MODELS：每個模型列哪些思考程度（不列「關」；Claude 低中高、DeepSeek 低高最高）。
  舊值或換模型後不支援的，用最接近的（nearest），畫面寫出換成什麼。
- 換了不能用：dsh_service 退回上一個真的回過話的組合，把原因寫進 brain-state.json，設定頁照著寫。
  再按一次（新的 rev）就再試一次。
- 以前分「她的大腦」和「工作模式」兩組：還沒重新選過就照「她的大腦」那組的值，一選就存成一組、舊的兩個鍵一起刪掉。

模型＋思考程度的選法照 DSH Go（runtime/research/dshgo，AGPL，見 stack/third_party/NOTICES.md）。
"""
from __future__ import annotations

import json
import os
import threading
import time

import ob_options
import testmode

OPTION = "brain"
OLD_OPTIONS = ("brain_chat", "brain_work")  # 分兩組時的鍵：讀 brain_chat 當現在的值，存新的時候一起刪
TITLE = "她的大腦"
HINT = ("她做的每件事都用這個：聊天、交辦的工作、查資料、讀文件、寫程式、看 GitHub、自己醒來做的事、滑 IG 和脆、"
        "寫日記和回顧、記事情、整理記憶。")
EFFORT_LABELS = {"off": "關", "low": "低", "medium": "中", "high": "高", "xhigh": "超高", "max": "最高"}
_RANK = {"off": 0, "none": 0, "minimal": 0.5, "low": 1, "medium": 2, "high": 3, "xhigh": 3.5, "max": 4}

# compat：引擎內建目錄還沒有的型號要自己帶（claude-sonnet-5-6；不帶的話會送舊的 budget_tokens 寫法，API 回 400）
MODELS = {
    "claude-haiku-5-5": {"name": "Claude Haiku 5.5", "efforts": ("low", "medium", "high"), "key": "anthropic"},
    "claude-sonnet-5-6": {"name": "Claude Sonnet 5.6", "efforts": ("low", "medium", "high"), "key": "anthropic",
                          "compat": {"forceAdaptiveThinking": True, "supportsTemperature": False},
                          "note": "Sonnet 聊天一則大約花 US$0.03–0.06，會算進 Claude 每月上限。"},
    "deepseek-flash": {"name": "DeepSeek V4.1 Flash", "efforts": ("low", "high", "max"), "key": "deepseek",
                       "note": "DeepSeek 尖峰時段價錢是平常的兩倍。"},
}
KEY_NAMES = {"anthropic": "Claude", "deepseek": "DeepSeek"}
DEFAULT = ("claude-haiku-5-5", "high")


FAIL_WORDS = {
    "nokey": "這個模型還沒有金鑰", "auth": "金鑰不能用", "billing": "那邊的帳戶沒有餘額", "quota": "那邊的額度用完了",
    "rate_limit": "那邊說太頻繁", "server": "那邊的伺服器出錯", "timeout": "等太久沒有回應", "network": "連不上那邊",
    "invalid": "那邊不收這個模型或設定", "startup": "引擎開不起來",
}


def nearest(efforts, value) -> str:
    """最接近的程度；一樣近就選比較深的（DeepSeek 沒有「中」→ 高）。"""
    if value in efforts:
        return value
    rank = _RANK.get(str(value or ""), _RANK["high"])
    return min(efforts, key=lambda item: (abs(_RANK[item] - rank), -_RANK[item]))


def fit(model, effort) -> str:
    return nearest(MODELS[model]["efforts"], effort)


# ---------- 讀 ----------
def _live_in_tests() -> bool:
    """跑測試又沒指到別的檔：不讀也不寫正式的設定（和 guard_events 同一個做法）。"""
    return testmode.under_tests() and not any(os.environ.get(name) for name in ("DSH_LINE_OB_OPTIONS", "DSH_LINE_OB_ROOT"))


def _options() -> dict:
    return {} if _live_in_tests() else ob_options._read()  # noqa: SLF001 - 同一個檔


def _put(name, value, drop=()) -> str:
    return "" if _live_in_tests() else ob_options._write(name, value, drop=drop)  # noqa: SLF001


def picked() -> dict:
    """他選的：{"model", "effort", "rev"}；沒選過或值壞掉回 {}。"""
    data = _options()
    value = data.get(OPTION, data.get(OLD_OPTIONS[0]))
    if not isinstance(value, dict) or value.get("model") not in MODELS:
        return {}
    return {"model": value["model"], "effort": fit(value["model"], value.get("effort")), "rev": str(value.get("rev") or "")}


def state_file():
    return ob_options.options_file().with_name("brain-state.json")


def _state() -> dict:
    try:
        data = json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _pair(value):
    if isinstance(value, dict) and value.get("model") in MODELS:
        return value["model"], fit(value["model"], value.get("effort"))
    return None


def _row() -> dict:
    data = _state()
    row = data.get(OPTION, data.get("chat"))  # chat＝分兩組時的那一列
    return row if isinstance(row, dict) else {}


def good():
    """上一個真的回過話的（模型, 程度），沒有回 None。"""
    return _pair(_row().get("good"))


def failed() -> dict:
    """他現在選的這個試過不行：{"model","effort","reason","at"}；沒有回 {}。"""
    now, row = picked(), _row().get("failed")
    if now and isinstance(row, dict) and row.get("rev") == now["rev"] and row.get("model") == now["model"]:
        return dict(row)
    return {}


def effective(base=DEFAULT):
    """這一輪實際要用的（模型, 程度）。base＝profile 自己寫的，沒選過就用它。"""
    now = picked()
    if not now:
        return tuple(base)
    if failed():
        return good() or tuple(base)
    return now["model"], now["effort"]


def model() -> str:
    """她現在用的模型（不在引擎裡跑的那些呼叫也用這個）。"""
    return effective()[0]


# ---------- 記結果（只有 dsh_service 寫） ----------
_SAVING = threading.Lock()  # 聊天和醒來的引擎各自會記


def _save_state(**changes):
    with _SAVING:
        row = {**_row(), **changes}
        path = state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps({OPTION: {key: value for key, value in row.items() if value is not None}},
                                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)


def note_ok(model, effort):
    if picked() and model in MODELS and good() != (model, effort):  # 沒選過就是 profile 原本的，不用記
        _save_state(good={"model": model, "effort": effort})


def note_failed(model, effort, reason):
    now = picked()
    if now:
        _save_state(failed={"model": model, "effort": effort, "rev": now["rev"], "reason": str(reason)[:20],
                            "at": round(time.time())})


# ---------- 選 ----------
def choose(model=None, effort=None, *, keys=None) -> str:
    """他按了選單。只有兩種情形不換：模型沒有金鑰（keys 說沒有才算；讀不到金鑰狀態就讓他選，不能用會自己退回）、
    不在目錄裡的模型或程度。回要顯示的一句話。"""
    now = picked()
    old_model, old_effort = (now["model"], now["effort"]) if now else DEFAULT
    model = str(model or old_model)
    if model not in MODELS:
        return blocked("brain_unknown_model", "不在可以選的模型裡。")
    if isinstance(keys, dict) and keys.get(MODELS[model]["key"]) is False:
        return blocked("brain_no_key", f"{MODELS[model]['name']} 要先存 {KEY_NAMES[MODELS[model]['key']]} 金鑰才能用，沒有換。")
    if effort is not None and effort not in MODELS[model]["efforts"]:
        words = "、".join(EFFORT_LABELS[item] for item in MODELS[model]["efforts"])
        return blocked("brain_effort", f"{MODELS[model]['name']} 只有{words}，沒有換。")
    want = effort or old_effort
    new = fit(model, want)
    saved = _put(OPTION, {"model": model, "effort": new, "rev": f"{time.time():.3f}"}, drop=OLD_OPTIONS)
    if saved:
        return saved
    note = f"（它沒有「{EFFORT_LABELS.get(want, want)}」，換成最接近的「{EFFORT_LABELS[new]}」）" if new != want else ""
    return f"{TITLE}：{MODELS[model]['name']}，思考程度{EFFORT_LABELS[new]}{note}。背景開好就換過去，換好之前她照常用原本的回你。"


def blocked(rule, text) -> str:
    """擋下就留一筆：只記規則名。"""
    try:
        import guard_events  # noqa: PLC0415 - bridge 才有
        guard_events.note(rule, "setting", "block", "ob_brain")
    except Exception:  # noqa: BLE001 - 紀錄寫不了不影響回話
        pass
    return text


# ---------- 畫面 ----------
def failed_line() -> str:
    row = failed()
    if not row:
        return ""
    model, effort = effective()
    why = FAIL_WORDS.get(row.get("reason"), "它沒有回應")
    return (f"換成 {MODELS[row['model']]['name']} 沒有成功：{why}。現在還是用 {MODELS[model]['name']}"
            f"（{EFFORT_LABELS[effort]}）。修好之後再選一次就會再試。")


def failed_news(told):
    """換了不能用、還沒在聊天跟他說過的：(這次選擇的 rev, 要說的話)，沒有回 None。told＝上次說過的 rev。"""
    row = failed()
    if not row or str(row.get("rev")) == str(told or ""):
        return None
    return str(row.get("rev")), f"⚠️ {TITLE}：{failed_line()}"


def times_text(model) -> str:
    """「大約是 Haiku 的幾倍」：照一輪普通聊天的用量（輸入 2.5 萬字、九成是快取，輸出 500）和價目表算。"""
    try:
        import line_spend  # noqa: PLC0415 - dsh_service 不需要
        table = line_spend.DEFAULT_PRICES
        base = line_spend.cost(line_spend.price_of(table, DEFAULT[0], "claude"), 25000, 22500, 500)
        ratio = line_spend.cost(line_spend.price_of(table, model, line_spend.account(model)), 25000, 22500, 500) / base
    except Exception:  # noqa: BLE001
        return ""
    if model == DEFAULT[0]:
        return "最省"
    if model == "deepseek-flash":  # 價目表記的是尖峰價；離峰是一半（尖峰寫在選單下面的說明，選單放不下）
        ratio /= 2
        if round(ratio) <= 1:
            return "花費和 Haiku 差不多"
    return f"花費約 Haiku 的 {ratio:.0f} 倍"


def panel_state(keys=None) -> dict:
    """三個設定介面共用。keys＝dsh_service 回報的 {"anthropic": bool, "deepseek": bool}，讀不到就 None。"""
    now = picked()
    model, effort = (now["model"], now["effort"]) if now else DEFAULT
    return {
        "title": TITLE, "hint": MODELS[model].get("note", "") + HINT, "model": model, "effort": effort,
        "efforts": [[item, EFFORT_LABELS[item]] for item in MODELS[model]["efforts"]], "problem": failed_line(),
        "models": [{"id": name, "name": row["name"], "cost": times_text(name),
                    "efforts": [[item, EFFORT_LABELS[item]] for item in row["efforts"]],
                    "no_key": isinstance(keys, dict) and keys.get(row["key"]) is False} for name, row in MODELS.items()],
    }


def line() -> str:
    """一行現況：「她的大腦：Claude Haiku 5.5（思考程度高）」。"""
    model, effort = effective()
    return f"{TITLE}：{MODELS[model]['name'] if model in MODELS else model}（思考程度{EFFORT_LABELS.get(effort, effort)}）"

