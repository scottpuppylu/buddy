"""xl-guard：大腦（DSH）的權限和花費。

這個外掛把散在各檔的「誰能做什麼、能花多少」收在一個入口，大腦的每一輪都經過這裡：
  改動閘門（什麼算你直接交代、往外傳、DSH 備份天數）→ line_authz（設定照舊放那裡，這裡只轉出）
  送出前遮金鑰 → line_guard.redact_outgoing
  每月花費上限：dsh.Dsh.task 送出前 cap_check → line_spend.turn_gate。到上限只擋，不換便宜模型
  主腦（Claude）失敗才換 DeepSeek 備援 profile（dsh_service.backup_profile），每次換都記一筆
  深查用同一個大腦的 deep profile
  作者記號（owner／other／mixed／unknown）→ line_audience.AUTHORS
  （別人的話走受限 profile 由 dsh_service 做）
  送出帳六狀態 → line_outbox.STATES／ALIASES

抄誰：dsh-budget（擋、不換模型）、dsh-llm-fallbacks／model-failover-manager（錯誤才換備援、冷卻後再試主腦）、
LiteLLM（只學：「錯誤備援」和「預算備援」分兩條，這裡只做前者）。出處見 stack/third_party/NOTICES.md。
"""

import json
import logging
import time

from her_name import HER
import line_audience
import line_spend
import ob_brain
import xl_errors
import xl_sqlite
import xl_work

LOG = logging.getLogger("xl_guard")

# ---------- 設定（兩個設定頁都有：LINE 面板、Discord 面板） ----------
FALLBACK = "ob_fallback"
PROBE = "ob_fallback_probe_min"
SETTINGS = {
    FALLBACK: ("主腦（Claude）出錯時改用 DeepSeek 備援", ("on", "off"), "on"),
    PROBE: ("額度／金鑰出錯後，幾分鐘內先直接用備援", ("10", "30", "60", "120"), "30"),
}
HINTS = {
    FALLBACK: ("只在主腦出錯（沒額度、帳單、太忙、對方伺服器出錯、逾時、連不上、沒金鑰、金鑰被拒）時才換；到每月花費上限不換、直接擋。"
               "要先用 Line.ps1 -Action DeepSeekKey 存 DeepSeek 金鑰，否則這格開著也沒有備援可用"),
    PROBE: "沒額度、帳單、沒金鑰、金鑰被拒這四種錯一時好不了：這段時間直接走備援，時間到再試主腦；"
           "連續兩則都是對方伺服器出錯或逾時，接下來 3 分鐘也直接走備援；其他錯只換這一輪",
}

# dsh_service.OB_FALLBACK_CLASSES 的副本（bridge 不能 import dsh_service：另一個 venv、import 時會清金鑰環境變數）。
# tests/test_xl_guard.py 用 ast 讀 dsh_service.py 檢查兩邊一致。
FALLBACK_CLASSES = frozenset({"billing", "quota", "rate_limit", "server", "timeout", "network", "nokey", "startup",
                              "auth"})
# 一時好不了的錯：在探測時間內直接走備援（其他錯只換這一輪，下一輪照樣先試主腦）
STICKY_CLASSES = frozenset({"billing", "quota", "nokey", "auth"})
# 對方正在忙的錯：連續 BUSY_AFTER 則都這樣，接下來 BUSY_SECONDS 秒直接走備援，不讓他每一則都先等主腦十幾秒。
# 時間到先試一次主腦：好了就回主腦、從頭算；還是不行就再等一段。做法參考 pybreaker 的 closed／open／half-open
# （BSD-3-Clause，只看做法）；次數存在同一個 meta 表，xl-host 重開也接得上。
BUSY_CLASSES = frozenset({"server", "timeout"})
BUSY_AFTER = 2
BUSY_SECONDS = 180
EMPTY = "empty"  # xl-host 自己判的：問了兩次都沒有一個字。服務沒有這一類，所以不放進上面那份副本
BACKUP_PROFILE = "backup"
BACKUP_SESSION_PREFIX = "obb-"  # dsh_service.backup_profile().session_prefix
MAIN_SESSION_PREFIX = "ob-"
LOG_KEEP = 50
K_UNTIL, K_REASON, K_LOG = "ob_fallback_until", "ob_fallback_reason", "ob_fallback_log"
K_SINCE = "ob_fallback_since"
K_BUSY = "ob_fallback_busy"  # 主腦已經連續幾則是 BUSY_CLASSES
K_TOLD = "ob_fallback_told"  # 這段備援已經用 Discord 跟他說過了（恢復時清掉）


# ---------- 設定讀寫 ----------
def setting(db, sender, name):
    """合法值；讀不到時回預設。"""
    import line_inner  # noqa: PLC0415
    default = SETTINGS[name][2]
    if db is None:
        return default
    try:
        value = str(line_inner.setting(db, sender, name, default))
    except Exception:  # noqa: BLE001
        return default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    return f"{SETTINGS[name][0]}：{value}。"


# ---------- 花費 ----------
def turn_gate(target, model, est_usd=0.0, now=None):
    """(ok, action, note)；action 只有 pass／block（到上限只擋，不換模型）。"""
    return line_spend.turn_gate(target, model, est_usd, now)


# ---------- 遮金鑰 ----------
def redact_outgoing(value, secrets=None):
    import line_guard  # noqa: PLC0415
    return line_guard.redact_outgoing(value, secrets)


# ---------- 備援狀態（存在 xl-host 和設定頁共用的 db 的 meta 表） ----------
def _now(now):
    return time.time() if now is None else float(now)


def _log_rows(db):
    try:
        rows = json.loads(line_spend._get(db, K_LOG) or "[]")  # noqa: SLF001 - 同一個 meta 表
    except ValueError:
        rows = []
    return rows if isinstance(rows, list) else []


def note_fallback(target, error_class, *, probe_min=30, now=None, used=True, why=""):
    """記一次「主腦出錯」：used＝備援接手了；沒接手就寫 why（沒換的原因，或備援自己的錯誤類別）。不存內容。
    備援接手時記下從什麼時候開始；一時好不了的錯（額度、帳單、金鑰）、連續忙不過來的主腦開探測時間。"""
    db = line_spend._db(target)  # noqa: SLF001
    if db is None:
        return
    at = _now(now)
    try:
        with xl_sqlite.hold(db):
            rows = _log_rows(db)
            rows.append({"at": round(at, 1), "class": str(error_class or "")[:20], "backup": bool(used)}
                        | ({"why": str(why)[:20]} if why else {}))
            line_spend._set(db, K_LOG, json.dumps(rows[-LOG_KEEP:]))  # noqa: SLF001
            busy = _busy_count(db) + 1 if error_class in BUSY_CLASSES else 0
            line_spend._set(db, K_BUSY, str(busy))  # noqa: SLF001
            if not used:  # 備援自己也沒回成：下一則照樣先試主腦
                return
            line_spend._set(db, K_REASON, str(error_class))  # noqa: SLF001
            if not fallback_since(db):
                line_spend._set(db, K_SINCE, f"{at:.0f}")  # noqa: SLF001
            if error_class in STICKY_CLASSES:
                line_spend._set(db, K_UNTIL, f"{at + int(probe_min) * 60:.0f}")  # noqa: SLF001
            elif busy >= BUSY_AFTER:
                line_spend._set(db, K_UNTIL, f"{at + BUSY_SECONDS:.0f}")  # noqa: SLF001
                LOG.warning("main brain %s %d times in a row; backup first for %ds", error_class, busy, BUSY_SECONDS)
    except Exception:  # noqa: BLE001 - 記不下來不影響這一輪
        LOG.warning("note_fallback failed", exc_info=True)


def _busy_count(db):
    try:
        return int(line_spend._get(db, K_BUSY) or 0)  # noqa: SLF001
    except (TypeError, ValueError):
        return 0


def fallback_since(target):
    """現在這段備援從什麼時候開始（秒）；現在不是用備援回 0。"""
    db = line_spend._db(target)  # noqa: SLF001
    try:
        return float(line_spend._get(db, K_SINCE) or 0) if db is not None else 0.0  # noqa: SLF001
    except (TypeError, ValueError):
        return 0.0


def use_backup_now(target, now=None):
    """探測時間內：(True, 原因)；過了或沒開：(False, "")。"""
    db = line_spend._db(target)  # noqa: SLF001
    if db is None:
        return False, ""
    try:
        until = float(line_spend._get(db, K_UNTIL) or 0)  # noqa: SLF001
    except (TypeError, ValueError):
        return False, ""
    if until and _now(now) < until:
        return True, line_spend._get(db, K_REASON) or ""  # noqa: SLF001
    return False, ""


def note_main_ok(target):
    """主腦這輪成功：這段備援結束。"""
    db = line_spend._db(target)  # noqa: SLF001
    if db is None:
        return
    try:
        if fallback_since(db) or line_spend._get(db, K_UNTIL) or _busy_count(db):  # noqa: SLF001
            for key in (K_UNTIL, K_REASON, K_SINCE, K_TOLD, K_BUSY):
                line_spend._del(db, key)  # noqa: SLF001
    except Exception:  # noqa: BLE001 - 清不掉不影響這一輪，下一則再清
        LOG.warning("note_main_ok failed", exc_info=True)


def notice_due(target, now=None):
    """額度、帳單、金鑰這種要他處理才會好的：這段備援還沒跟他說過就回那一句（先記下來再回，發不出去也不重發），其他回 ""。"""
    db = line_spend._db(target)  # noqa: SLF001
    if db is None:
        return ""
    state = fallback_state(db, now)
    if not state["active"] or state["reason"] not in STICKY_CLASSES or line_spend._get(db, K_TOLD):  # noqa: SLF001
        return ""
    with xl_sqlite.hold(db):
        line_spend._set(db, K_TOLD, f"{_now(now):.0f}")  # noqa: SLF001
    since = time.strftime("%m/%d %H:%M", time.localtime(state["since"])) if state["since"] else "剛才"
    main = "DeepSeek" if ob_brain.model().startswith("deepseek") else "Claude"  # 照他選的
    hint = FIX_HINTS[state["reason"]]
    if main == "DeepSeek":
        hint = hint.replace("Anthropic", "DeepSeek").replace("Claude", "DeepSeek")
    return (f"⚠️ {HER}平常用的 {main} 現在不能用（{label(state['reason'])}），{since} 起先用備援的 DeepSeek 回你。"
            f"{hint}處理好之後會自己換回 {main}；備援期間不會再提醒。")


def health(target, now=None):
    """/health 用：現在用備援才有這一段（原因、從什麼時候）；沒有就 None。不含內容。"""
    state = fallback_state(target, now)
    if not state["active"]:
        return None
    return {"reason": state["reason"], "label": label(state["reason"]),
            "since": time.strftime("%Y-%m-%d %H:%M", time.localtime(state["since"])) if state["since"] else ""}


def blocked(result):
    """主腦這個失敗不能換備援的原因（""＝可以換）：
      cap      到每月花費上限（只擋不換）
      acted    這一輪已經動過手（寄訊息、寫檔、操作電腦…），整輪重跑會做兩次；照「做到一半」說
      unknown  送出去了但沒等到回應，電腦那邊可能還在跑，不知道做過什麼
      class    不是名單裡的錯（例如請求格式錯、DSH 服務整個沒開，換了也一樣）"""
    kind = error_class(result)
    if result.get("capped") or kind == "cap":
        return "cap"
    if kind == "no_answer":
        return "unknown"
    if kind not in FALLBACK_CLASSES and kind != EMPTY:
        return "class"
    return "acted" if xl_work.acted(result) else ""


def error_class(result):
    """大腦結果的錯誤類別。這一輪跑滿時間被服務停掉、而且什麼都還沒做（DSH 記成 limit）＝模型一直沒回，算逾時。"""
    kind = str(result.get("error_class") or "")
    if kind == "limit" and result.get("aborted") and not (result.get("tools_called") or result.get("tool_calls")):
        return "timeout"
    return kind


def backup_session(session_id):
    tail = session_id[len(MAIN_SESSION_PREFIX):] if session_id.startswith(MAIN_SESSION_PREFIX) else session_id
    return (BACKUP_SESSION_PREFIX + tail)[:128]


def backup_request_id(request_id):
    return None if request_id is None else (str(request_id)[:125] + "-bk")


# ---------- 一輪（以前的 async 版沒有人叫，搬過來後拿掉） ----------
def run_turn(main, backup, *, db=None, sender=None, clock=time.time, stopped=lambda: False):
    """他的一則訊息：主腦回；主腦出錯而且可以換 → 同一則改由備援回。回那一則的大腦結果（dict）。
    main()、backup(why) 各叫一次大腦；why＝{"class": 為什麼用備援, "since": 從什麼時候（沒有＝這一則才開始）}。
    stopped()＝他中途取消了這一則，就不要再叫另一個大腦。狀態記在 db（xl-host 和設定頁共用的那個）。"""
    if setting(db, sender, FALLBACK) != "on":
        first = main()
        if first.get("ok"):
            note_main_ok(db)
        return first
    probe_min = int(setting(db, sender, PROBE))
    second = None
    sticky, reason = use_backup_now(db, clock())
    if sticky:  # 額度、帳單、金鑰一時好不了，或主腦連續忙不過來：探測時間內直接走備援，不先撞主腦
        second = backup({"class": reason, "since": fallback_since(db)})
        if second.get("ok") or stopped() or xl_work.acted(second):  # 備援動過手才出錯：也不整輪重跑
            return second
        LOG.warning("backup failed (%s); trying the main brain again", error_class(second) or "other")
    first = main()
    if first.get("ok"):
        note_main_ok(db)
        return first
    if first.get("busy") or first.get("rotate") or stopped():
        return first
    kind, why_not = error_class(first), blocked(first)
    if why_not:
        note_fallback(db, kind or "other", now=clock(), used=False, why=why_not)
        return first
    if second is None:
        LOG.warning("main brain failed (%s); trying backup", kind)
        second = backup({"class": kind, "since": fallback_since(db), "did": list(first.get("tools_called") or ())})
        if second.get("ok"):
            note_fallback(db, kind, probe_min=probe_min, now=clock())
            return second
    if second.get("no_profile"):  # 沒存 DeepSeek 金鑰：沒有備援這回事，和沒開一樣
        return first
    failed = error_class(second) or "other"
    LOG.warning("backup failed too (%s)", failed)
    note_fallback(db, kind, now=clock(), used=False, why=failed)
    if xl_work.acted(second):
        return second
    first["backup_error"] = failed
    return first


MAX_WAIT = 60.0


def call_main(run, turn, *, sleep=time.sleep, retries=None):
    """主腦叫一次：529／overloaded／429／5xx 先等一下重送，最多 2 次（照服務轉來的
    retry-after，沒有就 0.5 秒起跳加倍、上限 8 秒、帶抖動；規則抄 Anthropic SDK），還是不行才交給 run_turn 換備援；
    有備援可換時 retries=0：引擎自己已經重試過 6 次，這裡再重送會讓他等近一分鐘。提示太長截短再送一次。這輪已經動過工具就不重送，免得同一件事做兩次。"""
    retries = xl_errors.MAX_RETRIES if retries is None else retries
    attempt, shrunk = 0, False
    while True:
        result = run(turn) or {}
        kind = str(result.get("error_class") or "")
        if result.get("ok") or result.get("tools_called") or result.get("tool_calls"):
            return result
        if kind in xl_errors.RETRY_CLASSES and attempt < retries:
            delay = xl_errors.backoff(attempt, after=result.get("retry_after"))
            if delay > MAX_WAIT:  # 對方要我們等太久（Anthropic SDK 也只照 60 秒以內的）：不讓他乾等，換備援
                return result
            attempt += 1
            LOG.warning("main brain %s; retry %d/%d in %.1fs", kind, attempt, retries, delay)
            sleep(delay)
            continue
        if kind == "too_long" and not shrunk and not result.get("long_input"):
            ratio = xl_errors.shrink_ratio(str(result.get("error") or ""))
            shrunk = True
            turn = {**turn, "prompt": xl_errors.truncate_text(turn["prompt"], ratio)}
            LOG.warning("main brain prompt too long; retrying once shortened to %.0f%%", ratio * 100)
            continue
        return result


# ---------- 轉出 ----------
AUTHORS = line_audience.AUTHORS


def outbox_states():
    import line_outbox  # noqa: PLC0415
    return line_outbox.STATES, dict(line_outbox.ALIASES)


# ---------- 面板 ----------
def fallback_state(target, now=None):
    db = line_spend._db(target)  # noqa: SLF001
    if db is None:
        return {"active": False, "reason": "", "since": 0, "until": 0, "log": []}
    sticky, reason = use_backup_now(db, now)
    since = fallback_since(db)
    try:
        until = float(line_spend._get(db, K_UNTIL) or 0) if sticky else 0  # noqa: SLF001
    except ValueError:
        until = 0
    return {"active": bool(since or sticky), "reason": reason or (line_spend._get(db, K_REASON) if since else ""),  # noqa: SLF001
            "since": since, "until": until, "log": [{**row, "note": log_note(row)} for row in _log_rows(db)[-5:][::-1]]}


REASON_LABELS = {"billing": "帳單／餘額", "quota": "額度用完", "rate_limit": "太忙（429）", "server": "對方伺服器出錯",
                 "timeout": "逾時", "network": "連不上", "nokey": "沒有金鑰", "startup": "啟動失敗", "auth": "金鑰被拒（401／403）"}
# 備援紀錄裡「為什麼沒換」（blocked()）和只有備援會遇到的
WHY_LABELS = {"cap": "到每月花費上限", "acted": "這一輪已經動過手，不重做", "unknown": "送出去了但沒等到回應", "class": "這種錯換了也一樣",
              "down": "大腦服務沒開", "no_answer": "送出去了但沒等到回應", "too_long": "內容太長", "busy": "正在忙",
              EMPTY: "沒有給出回覆", "other": "其他錯誤"}


NOT_TRIED = ("cap", "acted", "unknown", "class")  # blocked() 的原因：沒有換；其他的是換了、備援自己也出錯
FIX_HINTS = {"billing": "要到 Anthropic 後台看帳單和餘額。", "quota": "要等額度恢復，或到 Anthropic 後台調高。",
             "nokey": "要重新存 Claude 金鑰。", "auth": "Claude 金鑰可能失效了，要重新存一次。"}


def log_note(row):
    """備援紀錄一筆的後半句：換成功回 ""。"""
    if row.get("backup"):
        return ""
    why = row.get("why")
    if not why:
        return "備援也沒回成"
    return f"沒有換：{label(why)}" if why in NOT_TRIED else f"備援也沒回成：{label(why)}"


def label(name):
    return REASON_LABELS.get(name) or WHY_LABELS.get(name) or str(name or "其他錯誤")


def fail_note(result):
    """主腦和備援都沒回成：給他看的一句原因；沒試過備援回 ""。"""
    other = (result or {}).get("backup_error")
    return f"（主腦：{label(error_class(result))}；備援也沒回成：{label(other)}）" if other else ""


def panel_state(db, sender, target=None, now=None):
    state = {name: setting(db, sender, name) for name in SETTINGS} | {
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "hints": dict(HINTS),
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items() if spec[1] != ("on", "off")},
        "reasons": WHY_LABELS | REASON_LABELS}
    state["fallback"] = fallback_state(target if target is not None else db, now)
    return state
