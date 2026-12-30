"""把 DSH Go 的鯨嶼（whale_island/index.html，da15c4d81，AGPL-3.0）改成 App 房間用的那一份。

拿掉：編號、銘牌、星章、GitHub、拆信、提示字、它自己的按鈕；屋裡會出現的字換成中性的。
加上：去背的圖照他現在轉到的角度拍；訊息改走 App 的 XlApp。
python -X utf8 make_island.py <DSH Go 的 app/assets/whale_island/index.html> <輸出>
"""
import re
import sys


def esc(text):
    """原檔的中文寫成 \\uXXXX；這裡寫看得懂的字，比對時換成一樣的寫法。"""
    out = []
    for char in text:
        code = ord(char)
        out.append(char if code < 0xa0 else f"\\x{code:02X}" if code < 0x100 else f"\\u{code:04X}" if code < 0x10000 else f"\\u{{{code:X}}}")
    return "".join(out)


# (原本的, 換成的)；每段在原檔只出現一次，找不到或不只一個就停，免得換了新版還默默少改。
SWAPS = [
    ("鲸屿 · Whale Island 3D Diorama</title>", "鯨嶼</title>"),
    ('<html lang="zh-CN">', '<html lang="zh-Hant-TW">'),
    ("window.WhaleIslandBridge&&typeof window.WhaleIslandBridge.postMessage==\"function\"&&window.WhaleIslandBridge.postMessage(",
     "window.XlApp&&window.XlApp.postMessage("),
    # 提示字、拆信
    ('let J=document.getElementById("toast");J&&(', 'let J=null;J&&('),
    # 外牆的銘牌、門牌、星章和它的燈
    ("h.add(D.group);let S=D.sheenMat", "0;let S=D.sheenMat"),
    ('let r=e&&s?String(s).padStart(3,"0"):"???";', 'let r="鯨";'),
    ('p.name="star_shadowbox",', 'p.name="star_shadowbox",p.visible=!1,'),
    ("me.intensity=a.starLit?J.starSpotInt:.12", "me.intensity=0"),
    ("me.intensity=a.starLit?ps[A].starSpotInt:.12", "me.intensity=0"),
    ("me.intensity=ps[A].starSpotInt", "me.intensity=0"),
    # 小黑板、螢幕、平板、拍立得、月曆、唱片、大型電玩
    ("`WHALE CAFE · ${r}`", '"WHALE CAFE"'),
    ('`🐋  Reserved for @${Ul(e||"stargazer",16)}`', '"🐋  Table for two"'),
    ("  │  DSH-Go  ·  Whale Island Engine v1.0         │", "  │  Whale Island                                │"),
    ("island_id : ${c}${u}`", "island    : whale`"),
    ("owner     : @${l}`", "sea       : calm`"),
    ("status    : ${h}`", "lights    : on`"),
    ("together  : ${d} days`", "door      : open`"),
    ('whale.dream("今晚也在数字角落陪你写代码");', 'whale.dream("sea");'),
    ('return { stars: "${i?"verified":"preview"}", mood };', "return { stars: \"out\", mood };"),
    ('`  $ dsh-go status --island ${i&&s?String(s).padStart(5,"0"):"preview"}`', '"  $ whale status"'),
    ("  ● LOCAL ENGINE READY · LATTE 68°C · 100% OFFLINE", "  ● ALL QUIET · LATTE 68°C"),
    ('`whale_island_${i&&s?String(s).padStart(5,"0"):"preview"}.dart  —  DSH-Go Studio`', '"whale_island.dart"'),
    ("🐋 伙伴小屋 · Deepy", "🐋 鯨嶼"),
    ("h=[...u[A]||u.lateNight,{from:\"sys\",text:a}]", "h=[]"),
    ("`♥  ${m} DAYS TOGETHER`", '"♥"'),
    ('h=[`@${Ul(String(t||"stargazer").replace(/^@+/,""),12)} · 初见`,`★ ${c}`,"02:14 · 深夜伴行","WHALE ISLAND"]',
     'h=["傍晚的海","星星","深夜的燈","燈塔"]'),
    ('} ${String(e.getDate()).padStart(2,"0")} · 鲸屿历`', "}`"),
    ("n.fillText(String(i),128,200)", "n.fillText(String(e.getDate()),128,200)"),
    ('n.fillText("DAYS TOGETHER",128,266)', 'n.fillText(["SUN","MON","TUE","WED","THU","FRI","SAT"][e.getDay()],128,266)'),
    ('n.fillText("♥ 与大飞鱼同行",128,298)', "0"),
    ("`SIDE A · ${o}`", '"SIDE A"'),
    ("DEEPY ARCADE", "WHALE ARCADE"),
    ("HI-SCORE  00042", "HI-SCORE  99990"),
    # 去背的圖：照他轉到的角度，不是固定的那一面；不用裁掉陰影外圈
    ("vt=new B(...$e.pos).sub(new B(...$e.target)).normalize(),He=[];", "vt=U.position.clone().sub(z.target).normalize(),He=[];"),
]


def make(html):
    for old, new in SWAPS:
        inside = old in html
        old, new = (old, new) if inside else (esc(old), esc(new))
        assert html.count(old) == 1, (html.count(old), old)
        html = html.replace(old, new)
    # 它自己的按鈕、提示、拆信那幾塊和樣式
    html, n = re.subn(r'  <div id="hudLayer">.*?(?=<script>)', "", html, count=1, flags=re.S)
    assert n == 1
    html, n = re.subn(r"\n  /\* Standalone-only chrome\..*?(?=</style>)", "\n", html, count=1, flags=re.S)
    assert n == 1
    return html.replace("<!DOCTYPE html>\n", """<!DOCTYPE html>
<!-- Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/assets/whale_island/index.html
     Commit da15c4d81. Licence: AGPL-3.0; contains three.js (MIT) and KayKit Furniture Bits (CC0). See stack/third_party/NOTICES.md.
     Changes: made by stack/app/tool/make_island.py. -->
""", 1)


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8", newline="") as file:
        page = make(file.read())
    with open(sys.argv[2], "w", encoding="utf-8", newline="") as file:
        file.write(page)
