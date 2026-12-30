"""設計規範（DESIGN.md）和兩頁設定頁的共用主題守門測試。

查四件事：
1. 文字對比 ≥ 4.5:1（淺色、深色都查）；開關、邊框、燈號這類「不是字」的元件 ≥ 3:1。
2. 兩頁主題區塊以外不准寫死顏色，只能用 var(--…)。
3. 字級、圓角只能用白名單（DESIGN.md 的 typography / rounded）；例外要寫理由（見 EXCEPTIONS）。
4. 兩頁嵌的主題 CSS 一模一樣，而且就是 panel_theme.css() 現在產生的那份。
另外查幾個改過的缺陷有沒有補：color-scheme、:focus-visible、prefers-reduced-motion、
輸入框 16px（iPhone 不放大）、toast 的 aria-live。
"""
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE = os.path.dirname(HERE)
if BRIDGE not in sys.path:
    sys.path.insert(0, BRIDGE)

import panel_theme  # noqa: E402
import line_control_page  # noqa: E402

PAGES = {"control": line_control_page.PAGE}

# 白名單外的例外，每一條都要有理由。
EXCEPTIONS = {
    # 控制頁頭像格裡的表情符號是「圖」不是字，44px 才看得出表情；不影響閱讀字級。
    ("control", "font-size", "44px"): "頭像表情符號是圖，不是文字",
}

# 文字（含連結、按鈕字）要 ≥ 4.5:1 的組合：(前景, 背景)
TEXT_PAIRS = [(fg, bg) for fg in ("ink", "ink-sub", "brand", "danger", "warn-text")
              for bg in ("bg", "surface", "surface-2", "brand-soft")]
TEXT_PAIRS += [("on-brand", "brand"), ("bg", "ink")]  # 選中按鈕的字；toast（反色）
# 不是字的元件要 ≥ 3:1（WCAG 1.4.11）：(前景, 背景)
UI_PAIRS = [(fg, bg) for fg in ("line-strong", "ok", "warn", "bad", "focus", "brand")
            for bg in ("surface", "bg")]
UI_PAIRS += [("knob", "line-strong"),  # 關著的開關：圓鈕在灰軌道上
             ("on-brand", "brand"),    # 開著的開關：圓鈕改用 on-brand 在品牌色軌道上
             ("brand", "surface-2"),   # 24 小時時間條塗滿的格、預設組選中那一檔（都在 surface-2 底上）
             ("line-strong", "surface-2")]  # 時間條外框

NAMED_COLORS = ("white", "black", "red", "green", "blue", "gray", "grey", "orange",
                "yellow", "purple", "pink", "brown", "silver", "navy", "teal")


def _color_violations(text):
    """寫死的顏色（#色碼、rgb()/hsl()、顏色名）。抽出來給「故意塞一個進去要被抓到」的測試共用。"""
    out = re.findall(r"(?<![\w&])#[0-9A-Fa-f]{3,8}\b(?![\w-])", text)
    out += re.findall(r"\b(?:rgba?|hsla?)\(", text)
    out += re.findall(r"(?:color|background|border(?:-[a-z]+)?|outline)\s*:\s*[^;\"'}]*\b("
                      + "|".join(NAMED_COLORS) + r")\b", text)
    return out


# 設定頁後來加的元件：DESIGN.md YAML 的元件名 → 頁面上用的 class（CSS 從 YAML 產生，兩頁的主題區塊都有）
L6S3_COMPONENTS = {"scenario-icon": ".scene-ic", "preset": ".preset", "preset-option-on": ".preset button.on",
                   "stepper": ".step", "changed-dot": ".changed-dot", "day-bar": ".dbar",
                   "preset-confirm": ".confirm", "search": ".search input"}


def _outside_theme(name):
    page = PAGES[name]
    return page.replace(panel_theme.block(page), "")


def _allowed_px(group):
    data = panel_theme.tokens()[group]
    out = set()
    for v in data.values():
        if isinstance(v, dict):
            v = v.get("fontSize")
        if isinstance(v, str) and v.endswith("px"):
            out.add(v)
    return out


class TokenFileTest(unittest.TestCase):
    def test_all_roles_both_modes(self):
        colors = panel_theme.tokens()["colors"]
        for mode in ("light", "dark"):
            for role in panel_theme.ROLES:
                self.assertRegex(str(colors[mode][role]), r"^#[0-9A-Fa-f]{6}$", f"{mode}.{role}")

    def test_component_references_resolve(self):
        comps = panel_theme.tokens()["components"]
        refs = []
        for comp in comps.values():
            for v in comp.values():
                refs += re.findall(r"\{[^}]+\}", str(v))
        self.assertTrue(refs)
        for ref in refs:
            panel_theme.resolve(ref)  # 解不開會丟 KeyError

    def test_text_contrast_at_least_4_5(self):
        colors = panel_theme.tokens()["colors"]
        bad = []
        for mode in ("light", "dark"):
            c = colors[mode]
            for fg, bg in TEXT_PAIRS:
                r = panel_theme.contrast(c[fg], c[bg])
                if r < 4.5:
                    bad.append(f"{mode} {fg} on {bg} = {r:.2f}")
        self.assertEqual(bad, [])

    def test_ui_contrast_at_least_3(self):
        colors = panel_theme.tokens()["colors"]
        bad = []
        for mode in ("light", "dark"):
            c = colors[mode]
            for fg, bg in UI_PAIRS:
                r = panel_theme.contrast(c[fg], c[bg])
                if r < 3:
                    bad.append(f"{mode} {fg} on {bg} = {r:.2f}")
        self.assertEqual(bad, [])

    def test_old_defects_fixed(self):
        """以前有問題的四個對比數字（深色選中 2.22、開關關 1.57、琥珀 2.45）不能再出現。"""
        c = panel_theme.tokens()["colors"]
        self.assertGreaterEqual(panel_theme.contrast(c["dark"]["on-brand"], c["dark"]["brand"]), 4.5)
        for mode in ("light", "dark"):
            self.assertGreaterEqual(panel_theme.contrast(c[mode]["line-strong"], c[mode]["surface"]), 3)
            self.assertGreaterEqual(panel_theme.contrast(c[mode]["warn"], c[mode]["surface"]), 3)
        # 開著的開關圓鈕不能再用白鈕（深色模式白鈕在亮綠軌道上 2.22）
        self.assertEqual(panel_theme.tokens()["components"]["switch-on"]["knobColor"], "{colors.light.on-brand}")
        self.assertRegex(panel_theme.css(), r"\.sw\.on::after\{left:\d+px;background:var\(--on-brand\)\}")

    def test_contrast_math(self):
        self.assertAlmostEqual(panel_theme.contrast("#000000", "#FFFFFF"), 21.0, places=2)
        self.assertAlmostEqual(panel_theme.contrast("#FFFFFF", "#FFFFFF"), 1.0, places=2)

    def test_parser_matches_pyyaml_when_available(self):
        try:
            import yaml  # type: ignore
        except ImportError:
            self.skipTest("PyYAML 沒裝（bridge venv 本來就沒有），只用自己的解析器")
        text = panel_theme.front_matter(panel_theme.DESIGN.read_text(encoding="utf-8"))
        self.assertEqual(panel_theme.parse_yaml(text), yaml.safe_load(text))

    def test_parser_rejects_unknown_syntax(self):
        with self.assertRaises(ValueError):
            panel_theme.parse_yaml("a: [1, 2]\n")


class PageThemeTest(unittest.TestCase):
    def test_each_page_has_one_identical_theme_block(self):
        blocks = {}
        for name, page in PAGES.items():
            self.assertEqual(page.count(panel_theme.BEGIN), 1, name)
            self.assertEqual(page.count(panel_theme.END), 1, name)
            self.assertNotIn(panel_theme.MARK, page, name)
            blocks[name] = panel_theme.block(page)
        self.assertEqual(panel_theme.block(line_control_page.DIARY_PAGE), blocks["control"])  # 小日記那一頁用同一段
        expect = panel_theme.BEGIN + "\n" + panel_theme.css() + panel_theme.END
        self.assertEqual(blocks["control"], expect)

    def test_no_hardcoded_colors_outside_theme(self):
        for name in PAGES:
            self.assertEqual(_color_violations(_outside_theme(name)), [], f"{name} 有寫死的顏色")

    def test_injected_hardcoded_color_is_caught(self):
        """守門本身要有效：在控制頁（含後來加的元件的樣式）故意塞寫死的顏色，一定要被抓到。"""
        page = _outside_theme("control")
        self.assertEqual(_color_violations(page), [])
        for bad in (".scene{background:#ff0000}", ".changed-dot{background:red}", ".dbar i.on{background:rgb(1,2,3)}",
                    ".preset button.on{color:hsl(0,0%,0%)}", ".flash{outline:3px solid blue}"):
            self.assertNotEqual(_color_violations(page.replace("</style>", bad + "</style>", 1)), [], bad)

    def test_l6s3_components_from_yaml(self):
        """設定頁後來加的元件：YAML 有定義、CSS 從 YAML 產生（顏色只用色彩角色）、兩頁的主題區塊都有、元件表有列。"""
        tokens = panel_theme.tokens()
        theme = panel_theme.css()
        with open(os.path.join(BRIDGE, "DESIGN.md"), encoding="utf-8") as f:
            table = f.read()
        for comp, sel in L6S3_COMPONENTS.items():
            self.assertIn(comp, tokens["components"], comp)
            rule = next((r for r in theme.splitlines() if r.startswith(sel + "{")), None)
            self.assertIsNotNone(rule, sel)
            rules = [r for r in theme.splitlines() if r.startswith((sel + "{", sel + " "))]  # 元件本身＋它裡面的子元素
            self.assertEqual(_color_violations("".join(rules)), [], sel)
            for prop, ref in tokens["components"][comp].items():
                if isinstance(ref, str) and ref.startswith("{colors."):
                    self.assertIn(panel_theme.var(ref), "".join(rules), f"{comp}.{prop}")
            for name in PAGES:
                for r in rules:
                    self.assertIn(r, panel_theme.block(PAGES[name]), f"{name} 少了 {sel}")
        self.assertEqual(panel_theme.var("{colors.light.brand}"), "var(--brand)")
        self.assertEqual(panel_theme.var("{rounded.full}"), "var(--r-full)")
        with self.assertRaises(KeyError):
            panel_theme.var("{colors.light.no-such-role}")
        for row in ("情境卡 scenario-card", "預設組 preset", "步進器 stepper", "24 小時時間條 day-bar", "改過的記號", "搜尋 search"):
            line = next((x for x in table.splitlines() if x.startswith("| " + row)), "")
            self.assertIn("（已做好）", line, row)

    def test_no_fallback_colors_in_var(self):
        for name in PAGES:
            self.assertEqual(re.findall(r"var\(--[\w-]+\s*,", _outside_theme(name)), [],
                             f"{name} 的 var() 帶了寫死的備用色")

    def test_font_sizes_whitelisted(self):
        allowed = _allowed_px("typography")
        for name in PAGES:
            rest = _outside_theme(name)
            bad = []
            for v in re.findall(r"font-size\s*:\s*([^;\"'}!]+)", rest):
                v = v.strip()
                if v.startswith("var(--fs-") or v in ("inherit",) or v in allowed:
                    continue
                if (name, "font-size", v) in EXCEPTIONS:
                    continue
                bad.append(v)
            self.assertEqual(bad, [], f"{name} 字級不在白名單 {sorted(allowed)}")
            self.assertEqual(re.findall(r"\bfont\s*:\s*\d", rest), [], f"{name} 用 font: 簡寫寫死字級")

    def test_radii_whitelisted(self):
        allowed = _allowed_px("rounded")
        for name in PAGES:
            bad = []
            for v in re.findall(r"border-radius\s*:\s*([^;\"'}!]+)", _outside_theme(name)):
                v = v.strip()
                if v.startswith("var(--r-") or v in allowed or (name, "border-radius", v) in EXCEPTIONS:
                    continue
                bad.append(v)
            self.assertEqual(bad, [], f"{name} 圓角不在白名單 {sorted(allowed)}")

    def test_exceptions_still_used(self):
        """例外清單不能放著不用的條目（改掉了就要刪）。"""
        for (name, prop, value), reason in EXCEPTIONS.items():
            self.assertTrue(reason)
            self.assertIn(f"{prop}:{value}", _outside_theme(name).replace(" ", ""))

    def test_no_old_variable_names(self):
        for name, page in PAGES.items():
            for old in ("--card", "--sub)", "--soft", "--chip", "--del", "--warn)"):
                if old == "--warn)":
                    # --warn 現在是琥珀燈號色；舊頁拿它當紅字刪除鍵用，改成 --danger
                    self.assertNotIn("button.del{color:var(--warn)", page, name)
                    continue
                self.assertNotIn("var(" + old, page, f"{name} 還在用舊變數 {old}")

    def test_accessibility_basics(self):
        theme = panel_theme.css()
        self.assertIn("color-scheme:light dark", theme)
        self.assertIn("@media (prefers-color-scheme:dark)", theme)
        self.assertIn(":focus-visible", theme)
        self.assertIn("@media (prefers-reduced-motion:reduce)", theme)
        self.assertRegex(theme, r"input,select,textarea\{font-size:var\(--fs-body\)!important\}")
        self.assertIn("--fs-body:16px", theme)
        self.assertIn("safe-area-inset-bottom", theme)
        for name, page in PAGES.items():
            self.assertIn('<meta name="color-scheme" content="light dark">', page, name)
            self.assertRegex(page, r'<div id="toast" role="status" aria-live="polite"></div>', name)
            self.assertIn("width=device-width", page, name)


if __name__ == "__main__":
    unittest.main()
