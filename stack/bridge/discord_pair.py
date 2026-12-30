"""Discord 自己的配對碼：不再借 LINE 的 LINE_PAIR。

- 碼放在 `runtime/discord/pair-code.txt`（可用環境變數 DISCORD_PAIR_FILE 換路徑，測試用）。
  長度和 LINE 的一樣：18 bytes 亂數 → 36 個 hex（`secrets.token_hex(18)`，和 Line.ps1 New-PairCode 同強度）。
- 產生：`python -I -X utf8 stack/bridge/discord_pair.py --new`，只在本機終端機印一行 `/pair …`，
  他把那行貼到 Discord（私訊 bot 或 #設定）。bridge 每次有人傳 /pair 才讀檔，不用重啟。
- 配對成功就把檔案刪掉（一次性）；之後要換帳號：先在設定頁「取消登記 Discord」，再 `--new` 一次。
- 沒檔案、或內容太短（< 24 字）→ 視為沒有碼，Discord 不接受 `/pair`（設定頁的「配對 Discord」按鈕不受影響）。
- 不建帳號、不碰 Discord 開發者後台；碼不寫進 log。
"""
from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAIR_PATH = ROOT / "runtime" / "discord" / "pair-code.txt"
PAIR_MIN = 24
PAIR_BYTES = 18


def path():
    """配對碼檔案位置：DISCORD_PAIR_FILE 優先（測試用），否則 runtime/discord/pair-code.txt。"""
    return Path(os.environ.get("DISCORD_PAIR_FILE") or PAIR_PATH)


def code(where=None):
    """現在有效的 Discord 配對碼；沒有或太短回空字串。"""
    try:
        text = Path(where or path()).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return text if len(text) >= PAIR_MIN else ""


def new(where=None):
    """產生新的配對碼（蓋掉舊的），回傳碼本身。"""
    target = Path(where or path())
    target.parent.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(PAIR_BYTES)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(value, encoding="utf-8")
    os.replace(tmp, target)
    return value


def burn(where=None):
    """配對成功後作廢（刪檔）。刪不掉只回 False，不影響已完成的登記。"""
    try:
        Path(where or path()).unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Discord 配對碼（只在本機終端機顯示）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--new", action="store_true", help="產生新的碼並印出 /pair 那一行")
    group.add_argument("--show", action="store_true", help="印出目前的 /pair 那一行")
    group.add_argument("--clear", action="store_true", help="作廢目前的碼")
    args = parser.parse_args(argv)
    if args.clear:
        burn()
        print("Discord 配對碼已作廢。")
        return 0
    value = new() if args.new else code()
    if not value:
        print("目前沒有 Discord 配對碼；用 --new 產生。", file=sys.stderr)
        return 1
    print(f"/pair {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
