"""泡泡上直接回答和核准。這裡只有規則（純函式），放泡泡在 line_pet_worker，核准的帳在 line_authz。

抄誰：DSH Go（https://github.com/ccch1mneyyy/dsh-Go，commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356，AGPL-3.0）
- app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/pet/OverlayPolicy.kt 的 PetAsk／BubbleAction：
  字數上限 300、選項最多 3 個每個 24 字、選項要嘛全放要嘛全不放、被截過的不給核准（Kotlin 改寫成 Python；
  畫面那半在 pet_bubble_patch.BUTTONS_JS）。
- 同資料夾 ResultSilence.kt：泡泡看得到就不再出聲（用在 xl_channel.deliver）。
改掉的：她寫的選項放不進按鈕時，字照樣留給他看；要核准的文字由我們的「動作：目標」組成。
"""
import re

MAX_TEXT, MAX_CHOICE, MAX_CHOICES = 300, 24, 3
ROOM = 120  # 她說的話加上要做的事不超過這麼多字就一起放；再長泡泡裝不下，只放要做的那幾件
PAGE = 100  # 沒有別的地方可以打開看時，泡泡一段一段給他看，一段幾個字
CHOICES_RE = re.compile(r"[ \t]*〔選項[：:]\s*([^〔〕\n]+?)\s*〕[ \t]*")


class Said(str):
    """她在桌寵上回的一句，順便帶著她列的〔待確認動作〕和〔選項〕。"""

    def __new__(cls, text, pending=(), choices=()):
        self = super().__new__(cls, text)
        self.pending, self.choices = [list(p) for p in pending or ()], tuple(choices or ())
        return self


def usable(choices):
    """選項按下去就是他的回答，所以照原字放或整組不放（PetAsk.fromMap）。"""
    return bool(choices) and len(choices) <= MAX_CHOICES and all(
        c and c == c.strip() and "\n" not in c and len(c) <= MAX_CHOICE for c in choices)


def parse_choices(text):
    """她自願寫的〔選項：A｜B〕→（剩下的話, 選項）。放不進按鈕的：不放按鈕，選項的字留在話裡。"""
    text = str(text or "")
    found = CHOICES_RE.search(text)
    if not found:
        return text, ()
    choices = tuple(c.strip() for c in re.split(r"[｜|]", found.group(1)) if c.strip())
    good = usable(choices)
    instead = "" if good else "／".join(choices)
    rest = text[:found.start()].rstrip() + "\n" + instead + "\n" + text[found.end():].lstrip()
    return rest.strip(), choices if good else ()


def with_choices(text, choices):
    return "\n".join(part for part in (str(text or ""), "／".join(choices)) if part)


def approval_text(said, items):
    """泡泡上那段字，和「要做的事是不是一字不漏都在上面」。清單本身可能在更早就被截過
    （line_authz.parse_pending 的上限），碰到上限的一律當成不完整。"""
    import line_authz  # noqa: PLC0415 - 只借上限
    items = [(str(v), str(t)) for v, t in items]
    body = "\n".join(f"{verb}：{target}" for verb, target in items)
    said = str(said or "").strip()
    text = f"{said}\n{body}" if said and len(said) + len(body) <= ROOM else body
    cut = len(items) >= line_authz.MAX_ITEMS or any(len(v) >= 40 or len(t) >= 200 for v, t in items)
    return text, bool(body) and not cut and len(text) <= MAX_TEXT


WHERE = "要我做的話，到 Discord 跟我說一次，那邊有「照這樣做」可以按；或在這裡直接打清楚要做什麼、哪個檔案。"


def plain_text(said, items, limit=400):
    """按鈕放不上去時的普通泡泡：她說的話＋要做的事＋去哪裡核准（先留位子給後兩樣）。"""
    tail = f"{approval_text('', items)[0][:limit // 2]}\n{WHERE}"
    return f"{str(said or '').strip()[:limit - len(tail) - 1]}\n{tail}".strip()


def pages(text):
    text = str(text or "")
    return [text[i:i + PAGE] for i in range(0, len(text), PAGE)]
