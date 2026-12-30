"""逐字比兩份稿，印出每一處差在哪。只用標準函式庫，不叫模型、不連外、不寫檔。

用法：python compare.py 舊稿 新稿 [--from 第幾處]
收 .txt .md .csv 這類純文字（UTF-8）和 .docx（只比段落文字，不比格式、圖、註解）。
規則參考 DSH Go（ccch1mneyyy，AGPL-3.0）的 compare-drafts-content.js：照行對齊、每一處附兩邊行號和原文、只差空白的分開算。
"""
import argparse
import difflib
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

MOST_BYTES, SHOW, SIDE, KEEP = 512 * 1024, 40, 300, 16
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def lines_of(path):
    """一份稿 → 每行的字。讀不了丟 ValueError（白話）。"""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"找不到 {path}")
    if path.suffix.lower() == ".docx":
        try:
            with zipfile.ZipFile(path) as box:
                if box.getinfo("word/document.xml").file_size > 40 * MOST_BYTES:
                    raise ValueError(f"{path.name} 太大，沒有比")
                root = ET.fromstring(box.read("word/document.xml"))
        except (zipfile.BadZipFile, KeyError, ET.ParseError):
            raise ValueError(f"{path.name} 打不開，不是完整的 docx") from None
        text = "\n".join("".join({W + "t": node.text or "", W + "tab": "\t", W + "br": "\n"}.get(node.tag, "") for node in para.iter())
                         for para in root.iter(W + "p"))
    else:
        if path.stat().st_size > MOST_BYTES:
            raise ValueError(f"{path.name} 超過 {MOST_BYTES // 1024} KB，沒有比")
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = None
        if text is None or "\0" in text:
            raise ValueError(f"{path.name} 不是 UTF-8 純文字，這支比不了（PDF、舊版 doc、圖片要先變成文字檔）")
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _bare(lines):
    return "".join("".join(lines).split())


def changes(old, new):
    """→ (差異 [(種類, 舊起, 舊迄, 新起, 新迄)], 只差空白或空行的有幾處)。行號從 0、迄不含。"""
    found, spacing = [], 0
    for kind, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if kind == "equal":
            continue
        if _bare(old[a:b]) == _bare(new[c:d]):
            spacing += 1
        else:
            found.append(({"replace": "改", "delete": "刪", "insert": "加"}[kind], a, b, c, d))
    return found, spacing


def _clip(text):
    return text if len(text) <= SIDE else f"{text[:SIDE]}…（這一處共 {len(text)} 字，後面沒印）"


def marked(old, new):
    """一處改過的 → 兩邊各一段，換掉的字用［］框起來，沒變的長段縮短。整段重寫的就照印原文。"""
    if len(old) * len(new) <= 4_000_000:
        match = difflib.SequenceMatcher(None, old, new, autojunk=False)
        if match.ratio() >= 0.5:
            sides = ["", ""]
            for kind, a, b, c, d in match.get_opcodes():
                for at, part in enumerate((old[a:b], new[c:d])):
                    if kind != "equal":
                        sides[at] += f"［{part}］" if part else ""
                    else:
                        sides[at] += part if len(part) <= 2 * KEEP + 1 else f"{part[:KEEP]}…{part[-KEEP:]}"
            return [_clip(side) for side in sides]
    return [_clip(old), _clip(new)]


def _place(side, a, b):
    if a == b:
        return f"{side}第 {a} 行之後" if a else f"{side}最前面"
    return f"{side}第 {a + 1} 行" if b == a + 1 else f"{side}第 {a + 1}～{b} 行"


def report(old_name, new_name, old, new, start=1):
    found, spacing = changes(old, new)
    out = [f"舊稿：{old_name}（{len(old)} 行）", f"新稿：{new_name}（{len(new)} 行）"]
    if not found:
        return "\n".join([*out, f"字都一樣，只有 {spacing} 處空白或空行不同。" if spacing else "兩份的字完全一樣。"])
    count = {kind: sum(1 for each in found if each[0] == kind) for kind in "改加刪"}
    out.append(f"共 {len(found)} 處不一樣（" + "、".join(f"{kind} {n} 處" for kind, n in count.items() if n) + "）"
               + (f"，另外 {spacing} 處只差空白或空行。" if spacing else "。"))
    for number, (kind, a, b, c, d) in list(enumerate(found, 1))[start - 1:start - 1 + SHOW]:
        before, after = "⏎".join(old[a:b]), "⏎".join(new[c:d])
        out.append(f"{number}. {kind}　{_place('舊稿', a, b)} → {_place('新稿', c, d)}")
        if kind == "改":
            before, after = marked(before, after)
            out += [f"   舊：{before}", f"   新：{after}"]
        else:
            out.append(f"   {'原本有' if kind == '刪' else '多了'}：{_clip(before or after)}")
    if len(found) > start - 1 + SHOW:
        out.append(f"還有 {len(found) - (start - 1 + SHOW)} 處沒印，加 --from {start + SHOW} 接著看。")
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(description="逐字比兩份稿")
    parser.add_argument("old")
    parser.add_argument("new")
    parser.add_argument("--from", dest="start", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        old, new = lines_of(args.old), lines_of(args.new)
    except (ValueError, OSError) as exc:
        print(f"沒有比成：{exc}")
        return 1
    print(report(Path(args.old).name, Path(args.new).name, old, new, max(1, args.start)))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
