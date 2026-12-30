"""怎麼稱呼這個夥伴：她、他、TA（在設定頁選，沒選就是「她」）。選了哪一個、存在哪裡在 her_name。

程式裡的字照舊寫「她」（夥伴）、「他」（使用者），不用帶變數。選了別的稱呼時，每一支程式載入的當下把它「寫死在程式裡的字」換掉：
- 只換程式碼裡的字。他說的話、記憶、夥伴自己寫的字都是之後才讀進來的，碰不到。
- 選「她」就什麼都不掛，載入的程式和以前完全一樣。
- 同一句裡「他」已經是使用者，就改用夥伴的名字，不會兩個人都叫「他」。
- 給人看的畫面（SCREENS、TABLES）使用者一律是「你」；「」裡面兩個人說的原話不動。給模型看的字「他」還是使用者。
不換：拿去比對他說的話的規則和字元表（RULE 認得的樣子；test_pronoun 逐一對過）。
直接啟動的那一支（first_setup.py 這種）不是被載入的，裡面的字自己包 say()。app.py 比這支早載入，也一樣。
"""
import ast
import importlib.machinery
import re
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCREENS = frozenset(("settings_doc_rows", "settings_doc_g4", "settings_doc", "line_control_page", "web_pages", "panel_presets"))  # 整支都是畫面
TABLES = ("SETTINGS", "HINTS", "PATH_HINTS", "TUNING", "TUNING_HINTS", "NOTIFY_HINTS", "SWITCHES", "NUMBERS", "WORDS", "CHOICES", "TEXTS", "LISTS",
          "CAPS", "REASON_LABELS")  # 其他程式裡給設定頁用的表
SKIP = frozenset(("her_name", "her_word", "pet_touch_patch", "pet_bubble_patch"))  # 補丁拿整段字去認裝過沒有，換了會認不出來
RULE = re.compile(r"\(\?|\[[^\]\n]*[她妳]|[她妳]們|他她|她他|她它|你妳|妳你|妳她|[她妳]\||\|[她妳]")
TABLE = re.compile(rf"(?m)^(?:{'|'.join(TABLES)})\b[^=\n]*=")
HIS = re.compile(r"(?<![其吉維])他(?![們人國=])")
QUOTE = re.compile(r"(「[^「」]*」)")
NOW = {"word": "她"}


def _swap(text):
    """一段字裡的「她」。"""
    word = NOW["word"]
    if word == "他" and "她" in text and HIS.search(text):
        word = "{her}" if "{her}" in text else getattr(sys.modules.get("her_name"), "HER", word)
    return text.replace("她人設", word + "的人設").replace("她", word).replace("妳", "你")  # 「他人設」會讀成「他人」


def _you(text):
    if "他" not in text:
        return text
    return "".join(part if part.startswith("「") and re.search("[我你妳]", part) else HIS.sub("你", part) for part in QUOTE.split(text))


def say(text, screen=False):
    """這段字照現在的稱呼換好。選「她」原樣回。"""
    if NOW["word"] == "她" or not re.search("[她妳他]", text):
        return text
    if screen:
        return "\n".join(_swap(_you(line)) for line in text.split("\n"))  # 先把使用者換成「你」，剩下的「他」才不會混在一起
    return text if text in ("她", "妳") or RULE.search(text) else _swap(text)


def _shown(source):
    """這支程式裡，寫在 TABLES 那些表裡的字（給設定頁看的）。"""
    if not TABLE.search(source):
        return frozenset()
    found = set()
    for node in ast.parse(source).body:
        names = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign)) else ()
        if any(isinstance(name, ast.Name) and name.id in TABLES for name in names):
            found.update(one.value for one in ast.walk(node) if isinstance(one, ast.Constant) and isinstance(one.value, str))
    return found


def _code(code, screen):
    """screen(字)：這段字是不是給人看的。"""
    def change(value):
        if isinstance(value, str):
            return say(value, screen(value))
        if isinstance(value, types.CodeType):
            return _code(value, screen)
        return type(value)(change(one) for one in value) if type(value) in (tuple, frozenset) else value
    return code.replace(co_consts=tuple(change(one) for one in code.co_consts))


class Words(importlib.machinery.SourceFileLoader):
    """照平常的方式載入（編譯快取也照用），只在執行前換字。"""

    def get_code(self, fullname):
        code = super().get_code(fullname)
        if fullname in SKIP or code is None:
            return code
        shown = _shown(Path(self.path).read_text(encoding="utf-8"))
        return _code(code, lambda text: fullname in SCREENS or text in shown)


class Finder(importlib.machinery.PathFinder):
    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        spec = super().find_spec(fullname, path, target)
        if spec and type(spec.loader) is importlib.machinery.SourceFileLoader and Path(spec.origin).parent == HERE:
            spec.loader = Words(fullname, spec.origin)
        return spec


def start(word):
    """她的行程一開始叫一次，要在載入別的程式之前（her_name 開頭）。"""
    if word != "她" and Finder not in sys.meta_path:
        NOW["word"] = word
        sys.meta_path.insert(0, Finder)
