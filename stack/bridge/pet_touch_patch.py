"""讓 dsh-pet 桌寵（0.4.9）把「他點她、拖她、甩她」告訴夥伴。改的是本機那份 sprite/input.js。

用法（預設改這個專案的桌寵；改完要重開桌寵才生效）：
  python -X utf8 pet_touch_patch.py            套用（先備份；重跑不會重複套）
  python -X utf8 pet_touch_patch.py --check    只看套了沒，不寫檔
  python -X utf8 pet_touch_patch.py --restore  還原（只拿掉自己加的那一段，別人後來改的留著）
  --pet <資料夾>  指定別的 dsh-pet（裡面要有 resources/app/runtime/electron-helper/sprite/input.js）

做法：找到唯一的錨點才改、先留備份、可重跑；和 pet_bubble_patch.py 互不影響、先後都行。
input.js 不進 repo；備份叫 input.js.before-touch，還原後和備份一樣就順手刪掉。
寫檔前先用 node 驗語法（有 node 才驗），不過就不寫。
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from her_name import HER
import line_pet

INPUT_JS = Path("resources/app/runtime/electron-helper/sprite/input.js")
BACKUP = "input.js.before-touch"
QUIET_MS = 1200  # 停手這麼久才算一陣結束，一陣報一次
BEGIN, END = "    // >>> buddy-touch", "    // <<< buddy-touch"
METHOD = f"""{BEGIN}：他碰了她 → 告訴{HER}（次數＋怎麼碰：tap 點、drag 拖、throw 甩）。同一種連著來合成一次；
    // 睡著時點是叫醒，不算；動畫照舊
  xlTouched(how) {{
    if (this.sleeping) return;
    if (this.xlTouch && this.xlTouchHow !== how) this.xlTouchSend();
    this.xlTouchHow = how;
    this.xlTouch = (this.xlTouch || 0) + 1;
    clearTimeout(this.xlTouchTimer);
    this.xlTouchTimer = setTimeout(() => this.xlTouchSend(), {QUIET_MS});
  }},
  xlTouchSend() {{
    const n = this.xlTouch;
    this.xlTouch = 0;
    clearTimeout(this.xlTouchTimer);
    S.postAction(BASE + '/menu/click?by={line_pet.TOOLS_OWNER}', {{ owner: '{line_pet.TOOLS_OWNER}', label: '{line_pet.TOUCH}', pet: this.pet.id + '#' + n + '#' + this.xlTouchHow }}).catch(() => {{}});
  }},
{END}
"""


def _call(how):
    return f"{BEGIN}\n    this.xlTouched('{how}');\n{END}\n"


# (錨點, 要插的, 插在錨點前面還是後面)：每個錨點都要剛好只有一處
EDITS = (
    ("  onClick(e) {\n", METHOD, "before"),
    ("    if (this.pressScoreFired) {\n", _call("tap"), "before"),
    ("        this.startThrow(px, py, v.vx, v.vy);\n", _call("throw"), "after"),  # 彈弓
    ("          this.startThrow(px, py, vel.vx, vel.vy);\n", _call("throw"), "after"),  # 甩出去
    ("          // 释放后的最终窗口位置：冒烟断言「释放不位移」用\n", _call("drag"), "before"),  # 拖著放下
)
OURS = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\r?\n", re.S)


def syntax_ok(text, name="input.js"):
    """node --check；沒有 node 就當過（回 None）。"""
    node = shutil.which("node")
    if not node:
        return None
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / name
        path.write_text(text, encoding="utf-8", newline="")
        done = subprocess.run([node, "--check", str(path)], capture_output=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.returncode == 0


def write(path, raw):
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_bytes(raw)
        os.replace(temp, path)
    except OSError:
        temp.unlink(missing_ok=True)
        raise


def write_all(wanted):
    """[(路徑, 新內容)] 照順序寫；有一個失敗就把寫過的全部放回去（新做的備份也拿掉）。回有沒有全部寫好。"""
    done, stuck = [], []
    try:
        for path, new in wanted:
            old = path.read_bytes() if path.exists() else None
            write(path, new)
            done.append((path, old))
        return True
    except OSError as exc:
        failed = f"{path.name} 寫不進去（{type(exc).__name__}），可能桌寵還開著"
    for path, old in reversed(done):
        try:
            if old is not None:
                write(path, old)
            elif not stuck:  # 有檔案放不回去就把備份留著
                path.unlink()
        except OSError:
            stuck.append(path.name)
    print(f"{failed}；" + (f"{'、'.join(stuck)} 放不回去，關掉桌寵後跑一次 --restore" if stuck else "全部都還原了，等於沒動"))
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description=f"dsh-pet 桌寵：點她一下告訴{HER}（可還原）")
    parser.add_argument("--pet", type=Path, default=line_pet.EXE.parent)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args(argv)
    path = args.pet / INPUT_JS
    backup = path.with_name(BACKUP)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        print(f"讀不到 input.js（{type(exc).__name__}）：{path}")
        return 1
    text = raw.decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"  # 只照它的換行插一段，其他位元組不動
    clean = want = OURS.sub("", text)
    if not args.restore:
        for anchor, block, side in EDITS:
            anchor, block = anchor.replace("\n", newline), block.replace("\n", newline)
            if clean.count(anchor) != 1:
                print("找不到（或不只一處）要接的地方，可能換了版本，沒有改")
                return 1
            want = want.replace(anchor, block + anchor if side == "before" else anchor + block)
    if want == text:
        print("沒有套過，不用還原" if args.restore else "已經套好了，不用改")
        return 0
    if args.check:
        print("套著，可以還原" if args.restore else "還沒套（或是舊的一版）")
        return 0
    if syntax_ok(want) is False:
        print("改完的語法沒過 node --check，沒有寫檔")
        return 1
    new = want.encode("utf-8")
    fresh = [(backup, raw)] if not args.restore and clean == text else []
    if not write_all([*fresh, (path, new)]):
        return 1
    if args.restore and backup.exists() and backup.read_bytes() == new:
        backup.unlink()
        print("還原好了，和套之前一模一樣；重開桌寵才生效")
    elif args.restore:
        print(f"還原好了（套用之後別人還改過這個檔，那些留著；備份還在 {BACKUP}）；重開桌寵才生效")
    else:
        print(f"套好了，備份在 {BACKUP}；重開桌寵才生效")
    return 0


if __name__ == "__main__":
    sys.exit(main())
