"""設定頁（/panel）和小日記那一頁共用的主題 CSS。

設計數值只放在 DESIGN.md 前面的 YAML（顏色、字級、圓角、間距、動作）。這個檔：
1. tokens()：讀 DESIGN.md 的 YAML（自己的小解析器；bridge 的 venv 沒有 PyYAML，也不為這個裝）。
2. css()：產生共用 CSS：淺色 :root 變數、深色 prefers-color-scheme 覆寫、color-scheme、焦點框、
   prefers-reduced-motion、輸入框 16px、開關、toast、說明字，以及情境卡圖示、預設組、
   步進器、改過圓點、24 小時時間條、搜尋框、預設組確認區（component_rules，值都從 YAML components 來）。
3. embed(page)：把頁面裡的 /*THEME_CSS*/ 換成同一段 CSS（前後加記號，測試用來比對兩頁是不是同一份）。
4. contrast(a, b)：WCAG 2.x 對比，測試用。

頁面自己的 CSS 只准用 var(--…)；色碼只能出現在 DESIGN.md。檢查在 tests/test_design_tokens.py。
"""
import json
import re
from functools import lru_cache
from pathlib import Path

DESIGN = Path(__file__).with_name("DESIGN.md")
MARK = "/*THEME_CSS*/"
BEGIN = "/*THEME_CSS:begin*/"
END = "/*THEME_CSS:end*/"

# 深淺色兩組都要有的顏色角色（CSS 變數名稱 = --角色）
ROLES = ("bg", "surface", "surface-2", "ink", "ink-sub", "line", "line-strong", "brand", "on-brand",
         "brand-soft", "ok", "warn", "bad", "danger", "warn-text", "focus", "knob")


# ---------- YAML（DESIGN.md 用到的子集） ----------

def front_matter(text):
    """取出開頭 --- 和 --- 之間的 YAML 文字。"""
    lines = text.replace("\r\n", "\n").split("\n")
    if not lines or lines[0].strip() != "---":
        raise ValueError("DESIGN.md 開頭沒有 YAML（---）")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return "\n".join(lines[1:i])
    raise ValueError("DESIGN.md 的 YAML 沒有結尾的 ---")


def _strip_comment(s):
    quote = None
    for i, c in enumerate(s):
        if quote:
            if c == quote:
                quote = None
        elif c in "\"'" and (i == 0 or s[i - 1] in " :-"):
            quote = c
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            return s[:i].rstrip()
    return s.rstrip()


_INT = re.compile(r"^[-+]?\d+$")
_FLOAT = re.compile(r"^[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?$")


def _scalar(s):
    s = s.strip()
    if s.startswith('"'):
        if not s.endswith('"') or len(s) < 2:
            raise ValueError("雙引號沒有收尾：" + s)
        return json.loads(s)
    if s.startswith("'"):
        if not s.endswith("'") or len(s) < 2:
            raise ValueError("單引號沒有收尾：" + s)
        return s[1:-1].replace("''", "'")
    if s[:1] in "[{&*!|>%@`":
        raise ValueError("不支援的 YAML 寫法：" + s)
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if s in ("null", "~", ""):
        return None
    if _INT.match(s):
        return int(s)
    if _FLOAT.match(s):
        return float(s)
    return s


def parse_yaml(text):
    """只支援 DESIGN.md 用到的寫法：巢狀 mapping、`- key: value` 清單、> 摺疊字串、引號字串、# 註解。
    看不懂的寫法直接丟 ValueError，不猜。"""
    raw = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        if "\t" in line[:len(line) - len(line.lstrip())]:
            raise ValueError("YAML 縮排不能用 tab")
        indent = len(line) - len(line.lstrip(" "))
        raw.append((indent, line.strip()))
    lines = [(i, _strip_comment(t)) for i, t in raw]
    keep = [k for k, (i, t) in enumerate(lines) if t]
    raw = [raw[k] for k in keep]
    lines = [lines[k] for k in keep]
    pos = 0

    def split_key(t):
        if t.endswith(":"):
            return t[:-1].strip(), ""
        if ": " not in t:
            raise ValueError("看不懂這行 YAML：" + t)
        k, v = t.split(": ", 1)
        return k.strip(), v.strip()

    def block_scalar(indent, style):
        nonlocal pos
        parts = []
        while pos < len(raw) and raw[pos][0] > indent:
            parts.append(raw[pos][1])
            pos += 1
        if style.startswith(">"):
            body = " ".join(parts)
        else:
            body = "\n".join(parts)
        return body if style.endswith("-") else body + "\n"

    def mapping(indent):
        nonlocal pos
        out = {}
        while pos < len(lines) and lines[pos][0] == indent and not lines[pos][1].startswith("- "):
            key, rest = split_key(lines[pos][1])
            if key in out:
                raise ValueError("YAML 鍵重複：" + key)
            pos += 1
            if rest in (">", "|", ">-", "|-"):
                out[key] = block_scalar(indent, rest)
            elif rest == "":
                if pos < len(lines) and lines[pos][0] > indent:
                    out[key] = node(lines[pos][0])
                elif pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("- "):
                    out[key] = seq(indent)
                else:
                    out[key] = None
            else:
                out[key] = _scalar(rest)
        if pos < len(lines) and lines[pos][0] > indent:
            raise ValueError("YAML 縮排不對：" + lines[pos][1])
        return out

    def seq(indent):
        nonlocal pos
        out = []
        while pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("- "):
            body = lines[pos][1][2:].strip()
            if re.match(r"^[\w-]+:( |$)", body):
                lines[pos] = (indent + 2, body)
                raw[pos] = (indent + 2, body)
                out.append(mapping(indent + 2))
            else:
                out.append(_scalar(body))
                pos += 1
        return out

    def node(indent):
        if lines[pos][1].startswith("- "):
            return seq(indent)
        return mapping(indent)

    if not lines:
        return {}
    result = node(lines[0][0])
    if pos != len(lines):
        raise ValueError("YAML 沒有讀完：" + lines[pos][1])
    return result


@lru_cache(maxsize=1)
def _load(path_str, mtime):
    return parse_yaml(front_matter(Path(path_str).read_text(encoding="utf-8")))


def tokens(path=DESIGN):
    """DESIGN.md 的 YAML（dict）。"""
    p = Path(path)
    return _load(str(p), p.stat().st_mtime_ns)


def resolve(ref, data=None):
    """把 "{colors.light.bg}" 這種參照換成值；不是參照就原樣回傳。解不開丟 KeyError。"""
    data = data if data is not None else tokens()
    if not (isinstance(ref, str) and ref.startswith("{") and ref.endswith("}")):
        return ref
    cur = data
    for part in ref[1:-1].split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise KeyError(ref)
        cur = cur[part]
    return cur


# ---------- 對比 ----------

def _lum(hex_color):
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", h):
        raise ValueError("不是 #RRGGBB：" + hex_color)
    vals = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        vals.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]


def contrast(a, b):
    """WCAG 2.x 對比值（1～21）。"""
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


# ---------- CSS ----------

def _vars(pairs):
    return ";".join(f"--{k}:{v}" for k, v in pairs)


def var(ref):
    """YAML 元件值 → CSS：{colors.light.brand} → var(--brand)、{rounded.md} → var(--r-md)、
    {spacing.hit} → var(--hit)、{spacing.md} → var(--sp-md)、{typography.body} → var(--fs-body)；
    其他（例如 56px）原樣。這樣元件規則改深淺色時跟著 :root 變數走，不寫死色碼。"""
    if not (isinstance(ref, str) and ref.startswith("{") and ref.endswith("}")):
        return ref
    parts = ref[1:-1].split(".")
    if parts[0] == "colors" and len(parts) == 3 and parts[2] in ROLES:
        return f"var(--{parts[2]})"
    if parts[0] == "rounded" and len(parts) == 2:
        return f"var(--r-{parts[1]})"
    if parts[0] == "spacing" and len(parts) == 2:
        return "var(--hit)" if parts[1] == "hit" else f"var(--sp-{parts[1]})"
    if parts[0] == "typography" and len(parts) == 2:
        return f"var(--fs-{parts[1]})"
    raise KeyError("元件值沒有對應的 CSS 變數：" + ref)


def component_rules(t):
    """後來加的元件的共用規則：值全部從 YAML components 來。"""
    c = {k: {p: var(v) for p, v in comp.items()} for k, comp in t["components"].items()}
    ic, pr, on, st = c["scenario-icon"], c["preset"], c["preset-option-on"], c["stepper"]
    dot, bar, cf, se = c["changed-dot"], c["day-bar"], c["preset-confirm"], c["search"]
    return [
        f".scene-ic{{flex:none;display:inline-flex;align-items:center;justify-content:center;width:{ic['size']};"
        f"height:{ic['size']};border-radius:{ic['rounded']};background:{ic['backgroundColor']};"
        "font-size:var(--fs-title);line-height:1}",
        f".preset{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:var(--sp-xs);padding:{pr['padding']};"
        f"border-radius:{pr['rounded']};background:{pr['backgroundColor']}}}",
        f".preset button{{min-height:{pr['height']};margin:0;display:flex;flex-direction:column;align-items:center;"
        f"justify-content:center;gap:2px;border:0;border-radius:{on['rounded']};background:transparent;"
        "color:var(--ink);font:inherit;font-size:var(--fs-hint);padding:var(--sp-xs);cursor:pointer;min-width:0}",
        ".preset button .em{font-size:var(--fs-card-title);line-height:1.2}",
        f".preset button.on{{background:{on['backgroundColor']};color:{on['textColor']};font-weight:600}}",
        f".step{{display:inline-flex;align-items:center;flex:none;min-height:{st['height']};"
        f"border-radius:{st['rounded']};background:{st['backgroundColor']}}}",
        f".step button{{width:{st['height']};height:{st['height']};min-height:0;margin:0;border:0;padding:0;"
        f"background:transparent;color:var(--brand);font:inherit;font-size:var(--fs-title);"
        f"border-radius:{st['rounded']};cursor:pointer}}",
        ".step button:disabled{color:var(--ink-sub);cursor:default}",
        ".step output{min-width:4.5em;text-align:center;font-variant-numeric:tabular-nums;font-weight:600}",
        f".changed-dot{{display:inline-block;flex:none;width:{dot['size']};height:{dot['size']};"
        f"border-radius:{dot['rounded']};background:{dot['backgroundColor']};vertical-align:middle}}",
        f".dbar{{display:grid;grid-template-columns:repeat(24,1fr);height:{bar['height']};overflow:hidden;"
        f"border-radius:{bar['rounded']};background:{bar['backgroundColor']};border:1px solid {bar['borderColor']}}}",
        ".dbar i{display:block}",
        f".dbar i.on{{background:{bar['activeColor']}}}",
        ".dbar-ax{display:flex;justify-content:space-between;font-size:var(--fs-meta);color:var(--ink-sub);"
        "font-variant-numeric:tabular-nums;margin-top:2px}",
        f".search input{{width:100%;min-height:{se['height']};border-radius:{se['rounded']};"
        f"background:{se['backgroundColor']};color:var(--ink);border:1px solid var(--line-strong);"
        f"padding:0 var(--sp-lg);font-size:{se['typography']}}}",
        f".confirm{{background:{cf['backgroundColor']};border-radius:{cf['rounded']};padding:{cf['padding']};"
        "margin-top:var(--sp-sm)}",
    ]


def css(path=DESIGN):
    """兩頁共用的 CSS（一行一條規則；同一份 DESIGN.md 產生的結果永遠一樣）。"""
    t = tokens(path)
    light, dark = t["colors"]["light"], t["colors"]["dark"]
    for name, group in (("light", light), ("dark", dark)):
        missing = [r for r in ROLES if r not in group]
        if missing:
            raise ValueError(f"DESIGN.md colors.{name} 少了：{', '.join(missing)}")
    typo, rounded, spacing, motion = t["typography"], t["rounded"], t["spacing"], t["motion"]
    body = typo["body"]
    root = [(r, light[r]) for r in ROLES]
    root += [("font", body["fontFamily"])]
    root += [("fs-" + k, v["fontSize"]) for k, v in typo.items()]
    root += [("r-" + k, v) for k, v in rounded.items()]
    root += [("sp-" + k, v) for k, v in spacing.items() if k not in ("hit",)]
    root += [("hit", spacing["hit"])]
    root += [("dur-" + k, v["duration"]) for k, v in motion.items()]
    root += [("ease", motion["quick"]["timingFunction"])]
    root += [("shadow", t["components"]["card"]["shadow"])]
    dark_vars = [(r, dark[r]) for r in ROLES] + [("shadow", "none")]
    knob = t["components"]["switch-knob"]["size"]
    sw_w, sw_h = t["components"]["switch"]["width"], t["components"]["switch"]["height"]
    gap = (int(sw_h[:-2]) - int(knob[:-2])) // 2
    on_left = int(sw_w[:-2]) - int(knob[:-2]) - gap
    rules = [
        ":root{color-scheme:light dark;" + _vars(root) + "}",
        "@media (prefers-color-scheme:dark){:root{" + _vars(dark_vars) + "}}",
        "*{box-sizing:border-box}",
        f"body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--font);font-size:var(--fs-body);"
        f"line-height:{body['lineHeight']}}}",
        "a{color:var(--brand)}",
        ":focus-visible{outline:2px solid var(--focus);outline-offset:2px}",
        # iPhone 點進小於 16px 的欄位會自動放大畫面：表單欄位的字一律鎖 16px
        "input,select,textarea{font-size:var(--fs-body)!important}",
        ".hint{color:var(--ink-sub);font-size:var(--fs-hint)}",
        ".warn-text{color:var(--warn-text);font-weight:700}",
        f".sw{{position:relative;flex:none;width:{sw_w};height:{sw_h};min-height:0;border:0;padding:0;"
        "border-radius:var(--r-full);background:var(--line-strong);cursor:pointer;"
        "transition:background-color var(--dur-quick) var(--ease)}",
        f".sw::after{{content:\"\";position:absolute;top:{gap}px;left:{gap}px;width:{knob};height:{knob};"
        "border-radius:var(--r-full);background:var(--knob);transition:left var(--dur-quick) var(--ease)}",
        ".sw.on{background:var(--brand)}",
        f".sw.on::after{{left:{on_left}px;background:var(--on-brand)}}",
        ".sw:disabled{opacity:.6;cursor:default}",
        "#toast{position:fixed;left:50%;bottom:calc(20px + env(safe-area-inset-bottom,0px));transform:translateX(-50%);"
        "max-width:92%;background:var(--ink);color:var(--bg);padding:10px 14px;border-radius:var(--r-md);"
        "font-size:var(--fs-hint);opacity:0;transition:opacity var(--dur-toast) var(--ease);pointer-events:none;"
        "white-space:pre-line;z-index:9}",
        "#toast.show{opacity:1}",
        *component_rules(t),
        "@media (prefers-reduced-motion:reduce){*,*::before,*::after{transition-duration:0s!important;"
        "animation-duration:0s!important;scroll-behavior:auto!important}}",
    ]
    return "\n".join(rules) + "\n"


def embed(page, path=DESIGN):
    """把頁面裡唯一的 /*THEME_CSS*/ 換成共用 CSS。沒有佔位或有兩個都算錯。"""
    if page.count(MARK) != 1:
        raise ValueError("頁面要剛好有一個 " + MARK)
    return page.replace(MARK, BEGIN + "\n" + css(path) + END, 1)


def block(page):
    """從已嵌入的頁面取出共用 CSS 那一段（含前後記號）。"""
    i, j = page.find(BEGIN), page.find(END)
    if i < 0 or j < i:
        return ""
    return page[i:j + len(END)]
