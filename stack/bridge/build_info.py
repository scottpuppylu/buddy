"""跑的是哪一版（/health 的 commit）、該開的外掛有沒有開。

- commit：每個服務啟動時用 `git rev-parse` 讀一次放在記憶體；/health 只回記著的那個，不會每次叫 git。
  啟動後才換的程式要重啟才算數，所以要的就是「啟動當下」那一版。讀不到就不顯示這個欄位。
- 外掛：引擎開好後在背景叫一次 `dsh --dump-config`，把 DSH 真的開著的列和我們要的對一次。
  不合只記日誌、放進 /health 的 plugins_alert，不擋啟動，也不影響她說話。
  看 patch 檔不算數：寫了不存在的列，DSH 只印一行 not found、什麼都沒做。
  所以是讓 DSH 把設定印一份來對，只留摘要。
只用標準函式庫（dsh_service、xl_host、bridge 三個服務共用）。
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

LOG = logging.getLogger("xl_build")
REPO = Path(__file__).resolve().parents[2]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DUMP_TIMEOUT = 60  # 平常 0.4 秒；電腦滿載時多等一下，等不到就當沒查，不影響引擎

_COMMIT = {"value": ""}


def read_commit(repo=REPO) -> str:
    """服務啟動時叫一次。讀不到（沒裝 git、不是 repo）回空字串。"""
    try:
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), "rev-parse", "--short=10", "HEAD"],
                              capture_output=True, text=True, timeout=15, check=False, creationflags=NO_WINDOW)
        found = done.stdout.strip() if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning("build commit not read (%s)", type(exc).__name__)
        found = ""
    _COMMIT["value"] = found if re.fullmatch(r"[0-9a-f]{7,40}", found) else ""
    return _COMMIT["value"]


def fields() -> dict:
    """/health 要加的欄位；啟動時沒讀到就是空的。"""
    return {"commit": _COMMIT["value"]} if _COMMIT["value"] else {}


# --- 外掛 -------------------------------------------------------------------
PLUGINS = {"alert": []}  # bridge：最近一次健康檢查從 DSH 服務拿到的 plugins_alert


def dump_states(text: str) -> dict:
    """`--dump-config` 的輸出 → {列: on／off／看不懂的原文}。只讀「- id:」和「disabled:」，不讀 config（裡面有路徑）。"""
    rows, current = {}, None
    for line in text.splitlines():
        found = re.match(r"- id: (\S+)", line)
        if found:
            current = found.group(1)
            rows[current] = "on"
            continue
        found = re.match(r"\s+disabled: (.*)", line)
        if found and current:
            value = found.group(1).strip()
            if value in ("true", "false"):
                rows[current] = "off" if value == "true" else "on"
            elif re.fullmatch(r"!!js process\.platform (===|!==) 'win32'", value):  # 這台是 Windows，照它算
                rows[current] = "off" if "===" in value else "on"
            else:
                rows[current] = value
    return rows


def compare(rows: dict, want_on, want_off) -> list[str]:
    """不合的列，一列一句。看不懂的狀態（!!js 條件式）不猜，也不報。"""
    return ([f"{row} 沒開" for row in want_on if rows.get(row, "off") == "off"]
            + [f"{row} 應該關卻開著" for row in want_off if rows.get(row) == "on"])


def dump_config(home, patch, env) -> dict:
    """叫 DSH 自己說現在開了哪些列。用引擎 profile 的暫存複本跑（它會重寫 cordis.yml，不碰線上那份）。"""
    from deepseek_harness_runtime import resolve_bundled_launch_args  # noqa: PLC0415 - 只有 DSH 服務的 venv 有
    with tempfile.TemporaryDirectory(prefix="xl-dump-", ignore_cleanup_errors=True) as folder:
        shutil.copytree(Path(home) / "profiles" / "sdk", Path(folder) / "profiles" / "sdk")
        done = subprocess.run([*resolve_bundled_launch_args(), "--profile", "sdk", "--patch", str(patch), "--dump-config"],
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=DUMP_TIMEOUT, check=False,
                              cwd=folder, env={**env, "DSH_HOME": folder}, creationflags=NO_WINDOW)
    if done.returncode != 0:
        raise RuntimeError(f"dump-config exit {done.returncode}")
    rows = dump_states(done.stdout.decode("utf-8", "replace"))
    if not rows:
        raise RuntimeError("dump-config printed nothing")
    return rows
