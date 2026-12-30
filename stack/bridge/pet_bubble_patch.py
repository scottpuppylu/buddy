"""讓 dsh-pet 桌寵（0.4.9）的說話泡泡能放按鈕（先不要／照這樣做／選項／打開看完整）。
改的是本機那份 dsh-pet 的三個檔，三個都能改才一起寫，有一個不行就全部不寫；寫到一半失敗就全部還原。

用法（預設改這個專案的桌寵；改完要重開桌寵才生效）：
  python -X utf8 pet_bubble_patch.py            套用（先備份 *.before-bubble；重跑不會重複套）
  python -X utf8 pet_bubble_patch.py --check    只看套了沒，不寫檔
  python -X utf8 pet_bubble_patch.py --restore  還原（只拿掉自己加的那幾段）
  --pet <資料夾>  指定別的 dsh-pet（裡面要有 resources/app）

做法和 pet_touch_patch.py 同一套（唯一錨點、照原檔換行、先備份、node 驗語法），兩支先後都行。
哪些情況給哪些按鈕抄 DSH Go（https://github.com/ccch1mneyyy/dsh-Go，commit
b3922cc8ae6c64860fbfc3e5ea7df68d555b1356，AGPL-3.0）OverlayPolicy.kt 的 BubbleAction.of：
字沒有全部看得到就只給「打開看完整」。看不看得到用畫出來的大小量，不用字數猜。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import line_pet
import pet_touch_patch

APP = Path("resources/app")
SUFFIX = ".before-bubble"
BEGIN, END = "// >>> buddy-bubble", "// <<< buddy-bubble"

BUTTONS_JS = """function xlButtons(ask, whole) {
  if (!whole) return [['打開看完整', 'open']];
  if (ask.kind === 'approval' && ask.approvable) return [['先不要', 'reject'], ['照這樣做', 'allow']];
  if (ask.kind === 'question' && ask.choices.length) return ask.choices.map((c, i) => [c, 'choose:' + i]);
  return [[ask.next ? '看下一段' : '打開看完整', 'open']];
}
"""

ALLOW_AFTER = 800  # 毫秒：核准泡泡剛冒出來這段時間不收「照這樣做」（他可能正要點別的，剛好點到）

METHODS = f"""  // 整個泡泡（含按鈕）都在窗口裡、也在螢幕工作區裡才算看得到完整的字
  xlAskWhole() {{
    const r = this.bubble.getBoundingClientRect();
    const x = this.pos.x - this.winOffset.x, y = this.pos.y - this.winOffset.y;
    const a = S.resolveRect(WORK_AREAS, this.pos.x, this.pos.y);
    const inWindow = r.left >= 0 && r.top >= 0 && r.right <= window.innerWidth && r.bottom <= window.innerHeight;
    return inWindow && (!a || (r.left + x >= a.x && r.top + y >= a.y && r.right + x <= a.x + a.width && r.bottom + y <= a.y + a.height));
  }},
  // 先照完整的畫，量了放不下才把字收短、只留「打開看完整」
  xlAskRow() {{
    const ask = this.xlAsk, text = this.bubble.querySelector('.pet-bub-row');
    if (!text) return;
    if (this.xlAskSeen !== ask) {{ this.xlAskSeen = ask; this.xlAskAt = performance.now(); }}
    text.style.whiteSpace = 'pre-line';
    const draw = (whole) => {{
      this.bubble.querySelector('.xl-ask')?.remove();
      const row = document.createElement('div');
      row.className = 'xl-ask';
      row.style.cssText = 'display:flex;flex-wrap:wrap;gap:.4em;justify-content:center;margin-top:.5em';
      for (const [label, what] of xlButtons(ask, whole)) {{
        const b = document.createElement('button');
        b.type = 'button';
        b.textContent = label;
        b.style.cssText = 'font:inherit;line-height:1.4;padding:.55em .9em;border:0;border-radius:.9em;cursor:pointer;'
          + (what === 'allow' ? 'background:#2f7d5b;color:#fff' : 'background:#e6e8ec;color:#2b2b2b');
        b.addEventListener('click', (e) => {{
          e.stopPropagation();
          e.preventDefault();
          this.xlAnswer(what);
        }});
        row.appendChild(b);
      }}
      this.bubble.appendChild(row);
    }};
    draw(true);
    if (this.xlAskWhole()) return;
    text.style.display = '-webkit-box';
    text.style.webkitBoxOrient = 'vertical';
    text.style.webkitLineClamp = '6';
    text.style.overflow = 'hidden';
    draw(false);
  }},
  xlAnswer(what) {{
    const ask = this.xlAsk;
    if (!ask) return;
    if (what === 'allow' && performance.now() - this.xlAskAt < {ALLOW_AFTER}) return; // 剛冒出來：不送，按鈕留著
    if (what === 'allow' && !this.xlAskWhole()) return this.renderBubble(); // 按之前她被搬到看不完整的地方：重畫，不送
    S.postAction(BASE + '/menu/click?by={line_pet.TOOLS_OWNER}', {{ owner: '{line_pet.TOOLS_OWNER}', label: '{line_pet.ANSWER}', pet: this.pet.id + '#' + ask.id + '#' + what }}).catch(() => {{}});
    if (what === 'open' || what === 'close') return;
    this.xlAsk = null; // 一個泡泡只答一次
    this.renderBubble();
  }},
"""

# 檔案 → [(錨點, 要插的, 插在前面還是後面)]：每個錨點都要剛好只有一處
FILES = {
    str(APP / "lib/app.js"): (
        ("\t\t\t\ttext: d.text,\n", '\t\t\t\t...o.ask && typeof o.ask === "object" ? { ask: o.ask } : {},\n', "after"),
        ("\t\t\t\tduration: d.duration,\n\t\t\t\tanim: d.anim,\n"
         "\t\t\t\t...speak && voiceTo ? { voiceTo } : {}\n\t\t\t});\n",
         '\t\t\tif (o.ask && typeof o.ask === "object") return okResult({ ok: true, ask: true });\n', "after"),
    ),
    str(APP / "runtime/electron-helper/events.js"): (
        ("    s.showWhisper(said.text, said.image, said.url, said.duration, said.anim);\n",
         "    s.xlAsk = leaf.data?.ask ?? null;\n", "before"),
        ("  this.applyWhisperHold({ kind: 'clear' });\n", "  this.xlAsk = null;\n", "before"),
        ("  this.bubble.classList.add('is-popping');\n", "  this.xlAnswer('close');\n", "before"),
    ),
    str(APP / "runtime/electron-helper/sprite/bubble.js"): (
        ("Object.assign(PetSprite.prototype, {\n", BUTTONS_JS, "before"),
        ("    window.__dshPetDebug.lastBubbleTitle = this.bubble.textContent.slice(0, 60);\n",
         "    if (slot === 'whisper' && this.xlAsk) this.xlAskRow();\n", "after"),
        ("  setTip(on) {\n", METHODS, "before"),
    ),
}
OURS = re.compile(r"[ \t]*" + re.escape(BEGIN) + r"\r?\n.*?" + re.escape(END) + r"\r?\n", re.S)


def patched(text, edits):
    """(拿掉自己加的, 套好的)；錨點對不上回 None。"""
    newline = "\r\n" if "\r\n" in text else "\n"
    clean = want = OURS.sub("", text)
    for anchor, block, side in edits:
        anchor = anchor.replace("\n", newline)
        block = f"{BEGIN}\n{block}{END}\n".replace("\n", newline)
        if clean.count(anchor) != 1:
            return None
        want = want.replace(anchor, block + anchor if side == "before" else anchor + block)
    return clean, want


def syntax_ok(text, name):
    return pet_touch_patch.syntax_ok(text, "app.mjs" if name.endswith("app.js") else "x.js")


def main(argv=None):
    parser = argparse.ArgumentParser(description="dsh-pet 桌寵：說話泡泡放得上按鈕（可還原）")
    parser.add_argument("--pet", type=Path, default=line_pet.EXE.parent)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args(argv)
    todo = []
    for name, edits in FILES.items():
        path = args.pet / name
        try:
            raw = path.read_bytes()
        except OSError as exc:
            print(f"讀不到 {path.name}（{type(exc).__name__}）：{path}")
            return 1
        text = raw.decode("utf-8")
        both = (OURS.sub("", text),) * 2 if args.restore else patched(text, edits)
        if both is None:
            print(f"{path.name} 找不到（或不只一處）要接的地方，可能換了版本，三個檔都沒有改")
            return 1
        clean, want = both
        if want != text:
            todo.append((path, raw, clean == text, want))
    if not todo:
        print("沒有套過，不用還原" if args.restore else "已經套好了，不用改")
        return 0
    if args.check:
        print("套著，可以還原" if args.restore else "還沒套（或是舊的一版）")
        return 0
    for path, _, _, want in todo:
        if syntax_ok(want, path.name) is False:
            print(f"{path.name} 改完的語法沒過 node --check，三個檔都沒有寫")
            return 1
    jobs = []
    for path, raw, fresh, want in todo:
        if not args.restore and fresh:
            jobs.append((path.with_name(path.name + SUFFIX), raw))
        jobs.append((path, want.encode("utf-8")))
    if not pet_touch_patch.write_all(jobs):
        return 1
    for path, _, _, want in todo if args.restore else ():
        backup = path.with_name(path.name + SUFFIX)
        if backup.exists() and backup.read_bytes() == want.encode("utf-8"):
            backup.unlink()
    print(("還原好了" if args.restore else f"套好了，備份在 *{SUFFIX}") + "；重開桌寵才生效")
    return 0


if __name__ == "__main__":
    sys.exit(main())
