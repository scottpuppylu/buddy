"""兩個設定頁的可讀性小修。

從兩頁的原始碼抓出 CSS 變數（淺色 :root 和深色 @media 覆寫），用 WCAG 2.x 公式算對比：
- 選中的按鈕（品牌色底）上的字 >= 4.5:1（深淺色都要）
- 開關「關」的軌道、琥珀色燈號（非文字元件）>= 3:1
- 琥珀色當文字用 >= 4.5:1，而且不再寫死色碼
- 焦點框 >= 3:1
另外檢查：手機寬度下輸入框字級 >= 16px、toast 有 aria-live="polite"、
color-scheme、:focus-visible、prefers-reduced-motion 都有。
只讀原始碼，不 import 頁面模組，不碰 DB。

顏色變數改由 DESIGN.md 經 panel_theme 產生、在頁面的 /*THEME_CSS*/ 嵌入，
所以這裡先用 panel_theme.embed() 把主題放回原始碼再查；變數名對應主題的角色名
（card→surface、chip→surface-2）。保證的門檻不變。
"""
import re
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import panel_theme  # noqa: E402  # 只產生 CSS，不碰 DB
PAGES = {
    "control": BRIDGE / "line_control_page.py",
}


def _lum(hexcolor):
    h = hexcolor.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]


def contrast(a, b):
    x, y = sorted((_lum(a), _lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def _style(src):
    m = re.search(r"<style>(.*?)</style>", src, re.S)
    assert m, "找不到 <style>"
    return m.group(1)


def _vars(block):
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{3,6})\b", block))


def themes(css):
    """回傳 {'light': {...}, 'dark': {...}}；深色 = 淺色再蓋上 @media 覆寫。"""
    light = re.search(r":root\{(.*?)\}", css, re.S).group(1)
    dm = re.search(r"@media \(prefers-color-scheme:dark\)\{:root\{(.*?)\}\}", css, re.S)
    assert dm, "找不到深色模式覆寫"
    lv = _vars(light)
    dv = dict(lv)
    dv.update(_vars(dm.group(1)))
    return {"light": lv, "dark": dv}


def rule(css, selector):
    m = re.search(r"(?:^|[}\n])" + re.escape(selector) + r"\{([^}]*)\}", css)
    assert m, "找不到規則 " + selector
    return m.group(1)


class Base:
    page = None
    on_brand_selectors = ()
    sw_bgs = ()      # 開關會放在哪些底色上（變數名）
    warn_icon_bgs = ()

    @classmethod
    def setUpClass(cls):
        cls.src = panel_theme.embed(PAGES[cls.page].read_text(encoding="utf-8"))
        cls.css = _style(cls.src)
        cls.T = themes(cls.css)

    def c(self, mode, fg, bg):
        V = self.T[mode]
        return contrast(V[fg], V[bg])

    # 1. 選中的按鈕
    def test_selected_button_text_contrast(self):
        for sel in self.on_brand_selectors:
            body = rule(self.css, sel)
            self.assertIn("background:var(--brand)", body, sel)
            self.assertIn("color:var(--on-brand)", body, sel)
            self.assertNotIn("color:#fff", body, sel)
        for mode in ("light", "dark"):
            r = self.c(mode, "on-brand", "brand")
            self.assertGreaterEqual(r, 4.5, f"{mode} on-brand/brand = {r:.2f}")

    # 2. 開關關閉的軌道
    def test_switch_off_track_contrast(self):
        self.assertIn("background:var(--line-strong)", rule(self.css, ".sw"))
        self.assertNotIn("#C8D0CD", self.css.upper())
        for mode in ("light", "dark"):
            for bg in self.sw_bgs:
                r = self.c(mode, "line-strong", bg)
                self.assertGreaterEqual(r, 3.0, f"{mode} line-strong/{bg} = {r:.2f}")

    # 3. 琥珀色
    def test_amber_text_contrast_and_no_hardcode(self):
        # 琥珀字不可寫死色碼（寫死的話深色模式只有 3.3:1）；只能透過 --warn-text
        hard = re.findall(r"color:\s*#(?:b45309|d99a16|b7791f)", self.src, re.I)
        self.assertEqual(hard, [], "琥珀字寫死色碼")
        self.assertIn("color:var(--warn-text)", self.src)
        for mode in ("light", "dark"):
            for bg in ("surface", "surface-2", "brand-soft", "bg"):
                r = self.c(mode, "warn-text", bg)
                self.assertGreaterEqual(r, 4.5, f"{mode} warn-text/{bg} = {r:.2f}")

    # 4. 輸入框字級（不分寬度一律 16px，用 !important 蓋過頁面自己的規則）
    def test_mobile_input_font_at_least_16px(self):
        self.assertIn("input,select,textarea{font-size:var(--fs-body)!important}", self.css)
        m = re.search(r"--fs-body:(\d+)px", self.css)
        self.assertIsNotNone(m)
        self.assertGreaterEqual(int(m.group(1)), 16)
        # 頁面其他規則不能也用 !important 把輸入框字級改小
        others = [x for x in re.findall(r"font-size:[^;}]*!important", self.css)
                  if x != "font-size:var(--fs-body)!important"]
        self.assertEqual(others, [])

    # 5. color-scheme／focus-visible／reduced-motion／aria-live
    def test_a11y_basics(self):
        self.assertIn("color-scheme:light dark", rule(self.css, ":root"))
        fv = rule(self.css, ":focus-visible")
        self.assertIn("outline:2px solid var(--focus)", fv)
        for mode in ("light", "dark"):
            r = self.c(mode, "focus", "bg")
            self.assertGreaterEqual(r, 3.0, f"{mode} focus/bg = {r:.2f}")
            r = self.c(mode, "focus", "surface")
            self.assertGreaterEqual(r, 3.0, f"{mode} focus/surface = {r:.2f}")
        self.assertRegex(self.css, r"@media \(prefers-reduced-motion:reduce\)\{[^{}]*\{[^}]*transition(?::none|-duration:0s)")
        self.assertRegex(self.src, r'<div id="toast"[^>]*aria-live="polite"')
        self.assertRegex(self.src, r'<div id="toast"[^>]*role="status"')


class ControlPageTests(Base, unittest.TestCase):
    page = "control"
    on_brand_selectors = ("nav button.on", ".seg button.on")
    sw_bgs = ("surface", "surface-2", "bg")

    def test_btn_uses_on_brand(self):
        body = rule(self.css, ".btn")
        self.assertIn("color:var(--on-brand)", body)

    def test_amber_icon_contrast(self):
        self.assertIn("background:var(--warn)", rule(self.css, ".warn"))
        self.assertNotIn("#D99A16", self.css.upper())
        for mode in ("light", "dark"):
            for bg in ("surface", "surface-2"):  # 燈號放在 .light（surface-2 底）裡
                r = self.c(mode, "warn", bg)
                self.assertGreaterEqual(r, 3.0, f"{mode} warn/{bg} = {r:.2f}")


class FormulaTests(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(contrast("#FFFFFF", "#000000"), 21.0, places=2)
        self.assertAlmostEqual(contrast("#FFFFFF", "#3CC39A"), 2.22, places=2)
        self.assertAlmostEqual(contrast("#C8D0CD", "#FFFFFF"), 1.57, places=2)
        self.assertAlmostEqual(contrast("#D99A16", "#FFFFFF"), 2.45, places=2)


if __name__ == "__main__":
    unittest.main()
