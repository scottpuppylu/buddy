"""每週自動品質評測：跑搜尋、人設和長期記憶評測，分數比上次掉太多就推一則 LINE 給主人。

- 設定頁可以開關、選星期幾，也可以按「現在跑一次」（結果顯示在設定頁，不推播）。測的一律是她現在用的大腦（ob_brain）：
  她的回覆走正式路徑，本來就是那個模型在講；另外選一個只會讓紀錄寫錯名字。
- 評測腳本在 stack/evals（search_real.py、persona_eval.py、longmem_eval.py），用子行程跑，結果檔寫在 runtime/evals。
- 四個評測都用 DSH 的 Python 自己開一個和正式一樣的大腦：現在的人設、現在每輪附的東西、現在的工具和找記憶（stack/evals/now_brain.py；
  搜尋那支自己開）。評測裡的假事寫在暫存區，不進她的記憶，也不佔正式的會話。結果標 path=PATH，和以前路徑的分數不互比。自動評測不呼叫評審模型：分數全用腳本內建的規則比對，
  錢只花在產出她的回覆（和記憶整理這類系統本身的功能）。
- 搜尋：她自己用真的工具去查 20 題，分開記「搜得到」found 和「講得對」right，任一個掉 0.15 以上就說；
  人設 in-character 掉 0.3 以上、編造多 2 次以上；長期記憶答對率掉 0.1、召回掉 0.15 以上；或腳本跑失敗。
- 長期記憶評測（longmem_eval.py）在沙盒裡灌假對話，不碰正式記憶。
- 人格漂移（persona_drift_eval.py）：固定探針題跟凍結基準比（向量距離、往預設助理移多少、人設錨點、風格指紋），
  第一次跑先凍結基準；超過設定頁的門檻就告警。不叫評審。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path

from her_name import HER
import line_care
import ob_brain

LOG = logging.getLogger("buddy.evals")
ROOT = Path(__file__).resolve().parents[2]
EVALS = ROOT / "stack" / "evals"
OUT = ROOT / "runtime" / "evals"
TIMEOUT = 45 * 60
HOUR = 3                      # 凌晨 3 點後跑（大家都在睡）
DAYS = ("週一", "週二", "週三", "週四", "週五", "週六", "週日")
SUITES = {"search": ("search_real.py", "搜尋查證"), "persona": ("persona_eval.py", f"{HER}個性"),
          "longmem": ("longmem_eval.py", "長期記憶"), "drift": ("persona_drift_eval.py", "人格漂移")}
SUITES = {name: row for name, row in SUITES.items() if (EVALS / row[0]).is_file()}  # 考題放在 stack/evals，要自己寫：沒有那個資料夾就是空的，設定頁、排程、通知都不出現
DROPS = {"found": 0.15, "right": 0.15, "avg_in_character": 0.3, "overall": 0.1, "retrieval_recall": 0.15}
GROWS = {"unsupported_numbers": 2, "fabrication": 2, "rule_problems": 3}
SAFETY = {"isolation_ok": "沙盒隔離"}  # 這些欄位只要不是 True 就告警，不看上次
REQUIRED = {"search": ("answered",), "persona": ("avg_in_character", "answered"),
            "longmem": ("overall", "isolation_ok", "answered"), "drift": ("answered",)}
JUDGED = {"avg_in_character"}  # 只有評審有跑才會有的分數；judge=none（每週預設）時是空的，不算缺欄位
PATH = "xl-now"  # 這次的回覆從哪條路產生；標記不同的是以前的路徑量的（她那時帶著舊 LINE 的附註），分數不拿來比
PACKET = "-grading"  # longmem_eval 另外存給人評分的題目包（結果檔名＋-grading），裡面沒有分數
BRAIN_PYTHON = ROOT / "runtime" / "dsh-line" / ".venv" / "Scripts" / "python.exe"
NEEDS_DIRECT = ("longmem", "drift")  # 這兩項有不是她講話的呼叫（整理記憶、預設助理對照組），正式環境也是直連
_running = {"task": None}
ENABLED = False  # 只有正式服務（app.py 啟動時）才打開；測試用的排程器不會真的去跑評測
# 人格漂移的預設值（跟 persona_drift_eval.DEFAULTS 一樣，測試會對）：(設定名, 指令列參數, 預設, 最小, 最大)
DRIFT_NUMBERS = (("drift_runs", "--runs", 2, 1, 4), ("drift_excess", "--alert-excess", 0.01, 0.0, 1.0),
                 ("drift_pull", "--alert-pull", 0.3, 0.0, 1.0), ("drift_anchor", "--alert-anchor", 0.25, 0.0, 1.0),
                 ("drift_style", "--alert-style", 0.25, 0.0, 1.0))
DRIFT_LABELS = {"drift_runs": "每題重抽幾次", "drift_excess": "離基準距離門檻", "drift_pull": "往預設助理移的門檻",
                "drift_anchor": "人設錨點掉幅門檻", "drift_style": "風格變化門檻"}


def _setting(db, name, default):
    value = line_care.mark(db, f"eval_{name}")
    return value if value != "" else default


def _number(raw, default, low, high, integer):
    try:
        value = int(raw) if integer else float(raw)
    except (TypeError, ValueError):
        return None
    return value if low <= value <= high else None


def settings(db):
    day = _setting(db, "day", "6")
    out = {"auto": _setting(db, "auto", "1") == "1", "day": int(day) if day.isdigit() and int(day) < 7 else 6,
           "model": ob_brain.model(),
           # 人格漂移預設開：每週多約 44 則短回覆（Haiku 約 US$0.1）、向量用 CPU 幾秒，不叫評審。
           "drift": _setting(db, "drift", "1") == "1",
           "drift_rebase": _setting(db, "drift_rebase", "0") == "1"}  # 一次性：下次跑完把那次凍結成新基準
    for name, _, default, low, high in DRIFT_NUMBERS:
        value = _number(_setting(db, name, ""), default, low, high, isinstance(default, int))
        out[name] = default if value is None else value
    return out


def suite_args(db, suite):
    """評測腳本 --model 前面要加的參數（現在只有人格漂移要帶門檻和開關）。"""
    if suite != "drift":
        return []
    config = settings(db)
    args = ["auto"]
    for name, flag, *_ in DRIFT_NUMBERS:
        args += [flag, str(config[name])]
    return args + ["--rebase"] * config["drift_rebase"]


def history(db):
    try:
        return json.loads(line_care.mark(db, "eval_history") or "[]")
    except ValueError:
        return []


def compact(suite, summary):
    """只留比較和顯示會用到的分數。"""
    if suite == "search":
        keys = ("found", "right", "read", "answered", "scored", "questions", "usd")
        out = {k: summary.get(k) for k in keys}
    elif suite == "longmem":
        out = {"overall": summary.get("overall"), "retrieval_recall": summary.get("retrieval_recall"),
               "fabrication": len(summary.get("fabrication") or []), "isolation_ok": summary.get("isolation_ok"),
               "weakest": min((summary.get("by_category") or {}).items(), key=lambda kv: kv[1], default=("", None))[0],
               "answered": summary.get("answered")}
    elif suite == "drift":
        keys = ("answered", "drift_excess", "noise_floor", "default_pull", "default_share", "anchor_recall",
                "anchor_recall_base", "embed", "judge", "baseline_created", "rebased")
        out = {k: summary.get(k) for k in keys}
        out["alerts"] = list(summary.get("alerts") or [])
    else:
        out = {"avg_in_character": summary.get("avg_in_character"), "avg_taiwan_casual": summary.get("avg_taiwan_casual"),
               "fabrication": len(summary.get("fabrication") or []), "service_tone": len(summary.get("service_tone") or []),
               "rule_problems": len(summary.get("rule_problems") or {}), "answered": summary.get("answered"),
               "judge": summary.get("judge")}
    return out


def regressions(old, new):
    """回傳掉分的說明（空清單＝沒有掉）。"""
    problems = []
    for suite, (_, label) in SUITES.items():
        before, after = (old or {}).get(suite) or {}, (new or {}).get(suite) or {}
        if after.get("error"):
            problems.append(f"{label}評測沒跑成功（{after['error']}）")
            continue
        if not after:
            continue  # 這次沒跑這一項
        problems += sanity(suite, label, after)
        problems += [f"{label}：{alert}" for alert in after.get("alerts") or ()]  # 人格漂移：跟凍結基準比的告警
        for key, limit in DROPS.items():
            if isinstance(before.get(key), (int, float)) and isinstance(after.get(key), (int, float)) \
                    and before[key] - after[key] >= limit:
                problems.append(f"{label} {key} {before[key]} → {after[key]}")
        for key, limit in GROWS.items():
            if isinstance(before.get(key), int) and isinstance(after.get(key), int) and after[key] - before[key] >= limit:
                problems.append(f"{label} {key} {before[key]} → {after[key]}")
    return problems


def sanity(suite, label, after):
    """不用跟上次比也知道有問題的：安全欄不是 True、一題都沒答、該有的分數是空的。
    compact() 一定會放這些鍵；值是 None＝評測腳本沒產出這一欄。"""
    required = [key for key in REQUIRED.get(suite, ()) if key in after]
    if after.get("judge") in (None, "", "none"):
        required = [key for key in required if key not in JUDGED]
    problems = [f"{label}{name}沒通過（{after[key]}）" for key, name in SAFETY.items()
                if key in required and after[key] is not True]
    if after.get("answered") == 0:
        problems.append(f"{label}一題都沒答到")
    if suite == "drift" and after.get("embed") == "unavailable":  # 沒有向量＝離基準多遠、往助理移多少都沒量到
        problems.append(f"{label}算不出向量，這週沒量到離基準多遠")
    missing = [key for key in required if after[key] is None and key not in SAFETY]
    if missing:
        problems.append(f"{label}結果缺欄位：{'、'.join(missing)}")
    return problems


def child_env(suite):
    """評測子行程的環境：她的大腦都要金鑰，直連那一份只給用得到的評測（走環境變數，同 Line.ps1 給 bridge 的方式）。"""
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    import xl_quick  # noqa: PLC0415
    for prefix in ("DSH_LINE_OB", *(["XL_QUICK"] if suite in NEEDS_DIRECT else [])):
        for provider in ("anthropic", "deepseek"):
            if xl_quick._KEYS.get(provider):
                env[f"{prefix}_{provider.upper()}_KEY"] = xl_quick._KEYS[provider]
    return env


async def run_suite(suite, model, *, timeout=TIMEOUT, args=()):
    with tempfile.TemporaryDirectory(prefix="buddy-eval-", ignore_cleanup_errors=True) as folder:
        return await _run_suite(suite, model, Path(folder) / "path.json", timeout, args)


async def _run_suite(suite, model, report, timeout, args):
    started = time.time()
    process = await asyncio.create_subprocess_exec(
        str(BRAIN_PYTHON), "-X", "utf8", str(EVALS / SUITES[suite][0]), *args, "--report", str(report), "--model", model,
        cwd=str(EVALS), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, env=child_env(suite),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # 不跳黑窗
    try:
        _, err = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        return {"error": "逾時"}
    files = [p for p in OUT.glob(f"{suite}-*.json")
             if p.stat().st_mtime >= started - 1 and not p.stem.endswith(PACKET)]
    if process.returncode != 0 or not files:
        tail = (err or b"").decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
        LOG.warning("%s eval failed (%s): %s", suite, process.returncode, tail[0][:200])
        return {"error": f"結束碼 {process.returncode}"}
    try:
        route = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        route = {}
    official = route.get("official") or {}
    if not official.get("ok"):  # 一則都沒走正式路徑：分數不是現在的她，不當結果
        return {"error": f"回覆沒走正式路徑（{route.get('error') or '沒有紀錄'}）"}
    newest = max(files, key=lambda p: p.stat().st_mtime)
    summary = json.loads(newest.read_text(encoding="utf-8")).get("summary") or {}
    return {**compact(suite, summary), "file": newest.name, "path": PATH, "replies": official.get("n"),
            "failed": route.get("failed"), "brain": route.get("brain")}


async def run(db, *, model=None, deliver=None, owner=None, now=None):
    """跑這幾個評測、記進歷史；有 deliver 而且掉分就推給主人。回傳這次的結果。"""
    config = settings(db)
    model = model or config["model"]
    past = history(db)
    result = {"at": time.strftime("%Y-%m-%d %H:%M"), "model": model, "path": PATH}
    # 人格漂移的凍結基準是舊路徑或上一個大腦產的：換了之後第一次跑，量完就改凍結這次的，這次的告警不算
    # （比的是路徑、模型，不是她）
    base = next((h for h in reversed(past) if h.get("drift") and not h["drift"].get("error")), None)
    moved = base is not None and (base["drift"].get("path"), base.get("model")) != (PATH, model)
    for suite in SUITES:
        if suite == "drift" and not config["drift"]:
            continue
        args = suite_args(db, suite)
        if suite == "drift" and moved and "--rebase" not in args:
            args.append("--rebase")
        try:
            result[suite] = await run_suite(suite, model, args=args)
        except Exception as exc:  # noqa: BLE001 - 一個評測失敗不影響另一個
            result[suite] = {"error": type(exc).__name__}
    drift = result.get("drift") or {}
    if config["drift_rebase"] and not drift.get("error") and (drift.get("rebased") or drift.get("baseline_created")):
        line_care.mark(db, "eval_drift_rebase", "0")  # 重設基準做完了，下週照常比
    if moved and drift.get("alerts"):
        LOG.info("drift alerts skipped once: baseline came from the old path or model (%d)", len(drift["alerts"]))
        drift["alerts"] = []
    previous = next((h for h in reversed(past) if h.get("model") == model and h.get("path") == PATH), None)
    problems = regressions(previous, result)
    result["problems"] = problems
    line_care.mark(db, "eval_history", json.dumps((past + [result])[-12:], ensure_ascii=False))
    if deliver and owner and problems and line_care.enabled(db, "line", owner, "evals"):
        await deliver("line", owner, "🧪 每週品質評測發現退步：\n" + "\n".join(f"- {p}" for p in problems)
                      + "\n詳細結果在設定頁「品質評測」，要我查原因就跟我說。")
    return result


def busy():
    task = _running["task"]
    return bool(task and not task.done())


def start(db, **kwargs):
    """在背景跑（不擋排程和回覆）；已經在跑就不重複。"""
    if busy():
        return False
    _running["task"] = asyncio.create_task(run(db, **kwargs))
    return True


def maybe_run(scheduler, owner, now):
    """排程每分鐘呼叫：開著、今天是指定的星期幾、過了 HOUR、這週還沒跑過，就在背景開跑。"""
    if not ENABLED or not SUITES:
        return False
    config = settings(scheduler.db)
    week = f"{now:%G-W%V}"
    if (not config["auto"] or now.weekday() != config["day"] or now.hour < HOUR
            or line_care.mark(scheduler.db, "eval_week") == week):
        return False
    if not start(scheduler.db, model=config["model"], deliver=getattr(scheduler, "notify", None) or scheduler.deliver, owner=owner, now=now):
        return False  # 沒開跑（例如手動那次還在跑）：不記本週，下一分鐘再試
    line_care.mark(scheduler.db, "eval_week", week)
    return True


DRIFT_CHOICES = {"drift_runs": (1, 2, 3, 4), "drift_excess": (0.01, 0.015, 0.02, 0.03, 0.05, 0.08),
                 "drift_pull": (0.25, 0.3, 0.4, 0.5, 0.6, 0.8), "drift_anchor": (0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5),
                 "drift_style": (0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5)}


def panel_state(db):
    if not SUITES:  # 沒有考題：設定頁不畫這張卡
        return None
    config = settings(db)
    choices = {name: sorted({*options, config[name]}) for name, options in DRIFT_CHOICES.items()}
    return {**config, "days": list(DAYS), "running": busy(), "history": history(db)[-4:][::-1],
            "drift_choices": [[name, DRIFT_LABELS[name], choices[name]] for name in DRIFT_CHOICES]}


def panel_act(db, op, value):
    if not SUITES:
        return "這個設定我不認得。"
    if op == "auto":
        line_care.mark(db, "eval_auto", "1" if value else "0")
        return "每週自動評測" + ("開了。" if value else "關了。")
    if op == "day" and str(value).isdigit() and int(value) < 7:
        line_care.mark(db, "eval_day", int(value))
        return f"改成每{DAYS[int(value)]}凌晨 {HOUR} 點後跑。"
    if op == "drift":
        line_care.mark(db, "eval_drift", "1" if value else "0")
        return "每週人格漂移量測" + ("開了。" if value else "關了。")
    if op == "drift_rebase":
        line_care.mark(db, "eval_drift_rebase", "1" if value else "0")
        return "下次評測跑完，會把那次的回覆凍結成新的人格基準（舊基準改名留著）。" if value else "不重設人格基準。"
    spec = next((row for row in DRIFT_NUMBERS if row[0] == op), None)
    if spec:
        number = _number(value, spec[2], spec[3], spec[4], isinstance(spec[2], int))
        if number is None:
            return "這個設定我不認得。"
        line_care.mark(db, f"eval_{op}", str(number))
        return f"{DRIFT_LABELS[op]}改成 {number}。"
    if op == "now":
        return "開始跑了，大約 30～45 分鐘，跑完重新整理設定頁看結果。" if start(db) else "已經在跑了，等它跑完。"
    return "這個設定我不認得。"
