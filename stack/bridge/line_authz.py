"""改動閘門：她什麼都能讀，但動他的檔案、關程式、安裝、改設定、git、往外傳東西，
要他這一則自己打字交代，或按「✅ 照這樣做」。

為什麼這樣做：讀不會弄壞東西，所以不擋；動檔案和刪除收不回來，要他明確交代。要不要做由模型判斷，程式只核對事實。

他有沒有叫她做、要不要現在做，由她本人讀他的原文判斷。她動手時附上他那句原話；這裡把事實交給工具程式
（turn_grant 的 scope）：他這一則自己打的字、來源算不算數、他剛回的是哪張清單。比對在 xl_trash（丟檔案）和 xl_hands（其他）：
原話真的是他這一則打的、動的東西他真的講到、還沒過期、這一輪沒先讀過外面的內容。查不過就請她列〔待確認動作〕，橋接送一顆
「✅ 照這樣做」按鈕，他按一次才動。

他回一個「好」（整則就是同意、上一則就是那張清單）和按「✅ 照這樣做」一樣，只放行那幾項、用一次就失效（take_assent）。

誠實的界線：滑鼠鍵盤點下去的每一下，程式看不出在做什麼，靠她照聊天附錄的說明做；丟檔案、搬檔、改檔、關程式、改登錄檔有程式比對。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import stat
import threading
import time
import unicodedata
from pathlib import Path

LOG = logging.getLogger("line_authz")

CHANNEL = "line"
ROOT = Path(__file__).resolve().parents[2]
UNDO_DIR = Path(os.environ.get("LINE_DSH_UNDO", str(ROOT / "runtime" / "dsh-undo")))
APPROVE_COMMAND = "/dsh-go"
APPROVE_PREFIX = "\x01dsh-go "  # 只會從 postback 來：文字訊息開頭是 \x01 的 incoming 一律丟掉
UNDO_DAY_CHOICES = ("1", "2", "3", "5", "7", "14", "30")

# name: (設定頁標題, 選項, 預設)
SETTINGS = {
    "authz_gate": ("動你的東西前，要你明確說", ("on", "off"), "on"),
    "authz_chars": ("多長以內算你直接交代（字）", ("100", "200", "300", "500"), "200"),
    "authz_voice": ("語音也算你直接交代", ("on", "off"), "off"),
    "authz_minutes": ("「照這樣做」按鈕幾分鐘內有效", ("5", "10", "30", "60"), "10"),
    "authz_outbound": ("往外傳東西也要你明確說（傳訊息、寄信、上傳、送表單）", ("on", "off"), "on"),
    "authz_trash_words": ("你講清楚是哪個，她就能直接做", ("on", "off"), "on"),
    "dsh_undo_days": ("DSH 改檔前的備份留幾天", UNDO_DAY_CHOICES, "3"),
}
HINTS = {
    "authz_gate": "她讀你的話判斷你是不是在叫她動你的東西；你有講到是哪個就直接做，其他情況她先列出來，你按「✅ 照這樣做」才動",
    "authz_chars": "超過這個字數的訊息當成貼上來的內容，要改東西會先問",
    "authz_voice": "關著時語音講的改動一律先列出來給你按；聽寫可能聽錯",
    "authz_minutes": "超過時間按鈕就不算數，要做再講一次",
    "authz_trash_words": "開著時你有點名的檔案、程式、收件人，她直接做（丟檔案進回收筒、改檔案先備份）；關掉就每次都先列出來給你按",
    "authz_outbound": "傳訊息給別人、寄信、上傳檔案、送出表單：你這輪自己交代的直接做，其他的先問",
    "dsh_undo_days": "刪除一律丟資源回收筒，搬移會告訴你從哪搬到哪；改、蓋掉之前先複製一份到 runtime\\dsh-undo，放超過這幾天自動清掉",
}

# ---------- 動作的名字（〔待確認動作〕寫的、xl_hands 收的，同一組） ----------
# 她照這組名字填，不從句子猜。別的寫法是同一欄的舊名字；認不得的不擋，只是要他按按鈕，不能只回「好」（付款、發文、上傳、改權限都在這邊）
KINDS = {
    "刪除": ("刪掉", "丟掉", "清除", "移除檔案"),
    "搬移": ("移動", "搬檔", "改名", "重新命名", "移動或改名", "搬移或改名"),
    "修改": ("覆蓋", "覆寫", "寫入", "編輯", "取代", "改檔", "建立", "建立檔案", "新增檔案"),
    "關程式": ("關閉程式", "關閉", "關掉", "結束程式", "重開程式"),
    "安裝": ("解除安裝", "移除程式", "升級"),
    "改設定": ("修改設定", "調整設定"),
    "git": ("commit", "push", "git commit", "git push"),
    "傳訊息": ("傳送訊息", "寄信", "回信"),
    "查看": ("讀取", "打開看", "截圖", "列出", "備份"),
}
_KIND_OF = {name.casefold(): kind for kind, names in KINDS.items() for name in (kind, *names)}
PATH_RE = re.compile(r"[A-Za-z]:[\\/][^\s，。,；;「」\"']*|~[\\/][^\s，。,；;]*|%[A-Za-z]+%[^\s，。,；;]*"
                     r"|(?:/Users|/home)/[^\s，。,；;]*|\\\\[^\s，。,；;]+")

QUOTE_LINE_RE = re.compile(r"(?m)^\s*[>＞]")  # 他引用別人的行

# ---------- 他回一個「好」 ----------
# 目的：動他的東西、往外傳之前，要有他本人對那幾項的同意。只認整則就是同意的話；夾了別的內容由她讀（_offer_note）。
_SOFT = "[啊阿喔哦噢呀吧啦囉嘍耶唷呦嘛的]*"
_DO = "(?:照做|照這樣做?|照你說的做|就這樣做?|這樣做|去做|去吧|做|動手|開始|執行)"
_YES = f"(?:那?(?:好|可以|行)|沒問題|没问题|okay|ok|同意|確認|確定|那?你?就?(?:都|全部|全部都)?{_DO})"
ASSENT_RE = re.compile(f"(?:(?:嗯+|恩|對|是|沒錯){_SOFT})*(?:{_YES}{_SOFT}){{1,3}}(?:謝謝你?|麻煩你?了?|拜託你?了?)?")
ASSENT_MAX = 20
ASSENT_NO = "?？❌🚫🙅👎"
ASSENT_SKIP = set("，。、！!,.~～…—-")
# 她自己的系統：看路徑，不看字
_HER_SYSTEM = re.compile(r"(?:^|[\\/\s])(?:stack[\\/](?:bridge|dsh-|persona|GUARDS)|\.claude(?:[\\/]|$)|"
                         r"runtime[\\/](?:phone|xl-host|dsh-line)(?:[\\/]|$))", re.I)

_LOCK = threading.Lock()
CURRENT = {}  # sender -> 這一輪的授權碼
PENDING = {}  # sender -> {"token", "items", "turn", "expires", "seen"}；seen：清單真的送到哪裡（shown）
SUGGESTED = {}  # sender -> [最近送出的建議追問…]（點了跟他打字長得一樣，要分得出來）


def setting(db, sender, name):
    import line_inner  # noqa: PLC0415 - 共用 inner_settings 表
    default = SETTINGS[name][2]
    try:
        value = str(line_inner.setting(db, sender, name, default))
    except Exception:  # noqa: BLE001 - 設定讀不到就用預設（預設是比較嚴的那邊）
        return default
    if name == "dsh_undo_days":
        return value if value.isdigit() and 1 <= int(value) <= 30 else default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    if value in ("True", "true"):
        value = "on"
    if value in ("False", "false"):
        value = "off"
    if name == "dsh_undo_days":
        if not (value.isdigit() and 1 <= int(value) <= 30):
            return "備份天數要填 1～30。"
        value = str(int(value))
    elif value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    label = SETTINGS[name][0]
    if value in ("on", "off"):
        return f"{label}：{'開' if value == 'on' else '關'}。"
    return f"{label}：{value}。"


def panel_state(db, sender):
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "hints": dict(HINTS),
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items() if spec[1] != ("on", "off")}}


def kind_of(verb):
    """她填的動作 → KINDS 的名字；認不得回 ""。"""
    return _KIND_OF.get(" ".join(str(verb or "").split()).casefold(), "")


def remember_suggestions(sender, suggestions):
    items = [str(s)[:300].strip() for s in (suggestions or ()) if isinstance(s, str) and s.strip()]
    if not items:
        return
    with _LOCK:
        SUGGESTED[sender] = (items + SUGGESTED.get(sender, []))[:12]  # 最近幾輪的都算


def was_suggested(sender, text):
    text = (text or "").strip()
    return bool(text) and text in SUGGESTED.get(sender, ())


DELETES = re.compile(r"刪|丟|清|移除|回收|砍|delete|remove|trash", re.I)  # 清單上的動作是她寫的，字不固定
PLACES = (("桌面", "Desktop"), ("下載", "Downloads"), ("文件", "Documents"), ("圖片", "Pictures"), ("音樂", "Music"),
           ("影片", "Videos"), ("暫存", "Temp", "Tmp"))
SURE_PLACES = PLACES[:2]  # 「文件」「圖片」也可能只是在講那個檔，桌面和下載才一定是地方


# ---------- 這一輪的事實（她判斷，xl_trash、xl_hands 只比對這些） ----------
def his_words(raw, source="text", *, limit=200, voice_a=False, suggested=False, files=False, typed=True, on=True):
    """他這一則能不能拿來當「他叫她做」的原話。回 (原文, 不能的原因代號)；能就回 (原文, "")。
    目的：別人的話、貼上來的內容、點一下的選項，不能當成他本人的交代。只看來源和長度，不看他在講什麼；
    他用 > 引用的行由比對那邊拿掉，打字轉述別人的話由她讀。"""
    text = str(raw or "").strip()
    why = ("off" if not on else "files" if files
           else "suggested" if suggested or source == "suggestion"
           else "voice" if source == "voice" and not voice_a
           else "not_typed" if not typed or source not in ("text", "voice")
           else "long" if len(text) > limit else "")
    return ("", why) if why else (text[:500], "")


def list_code(token):
    """一張〔待確認動作〕清單的代號（給工具程式記「用過了」；不是按鈕的碼）。"""
    return hashlib.sha256(("xl-list " + str(token)).encode("utf-8")).hexdigest()[:16]


def init_lists(db):
    db.execute("CREATE TABLE IF NOT EXISTS xl_list_used (list TEXT PRIMARY KEY, rid TEXT NOT NULL, at REAL NOT NULL)")


def list_used(db, code):
    """這張清單她已經照他的話用過了嗎（工具行程記的）。讀不到就當用過：請他再按一次。"""
    try:
        init_lists(db)
        return db.execute("SELECT rid FROM xl_list_used WHERE list=?", (code,)).fetchone() is not None
    except Exception as exc:  # noqa: BLE001
        LOG.warning("used lists unreadable (%s)", type(exc).__name__)
        return True


def offered(sender, where, *, mark=None, at=None, now=None):
    """他這一則是不是接著一張還有效的清單：真的送到他眼前、是她在同一個地方的上一則、之後沒說別的、沒過期、沒用過。
    回那張清單（{"token", "items", …}）或 None。他是不是在答它、同意哪幾項，由她讀他的話判斷。"""
    now = time.time() if now is None else now
    with _LOCK:
        item = dict(PENDING.get(sender) or {})
        turn, seen = CURRENT.get(sender), (item.get("seen") or {}).get(where)
    if not item or item.get("turn") != turn or not seen or seen["mark"] != mark or (at is not None and at < seen["at"]) \
            or item["expires"] < now:
        return None
    return item


def _offer_note(items):
    """他接著清單回話，但不是整則「好」：把清單和怎麼用告訴她，判斷交給她。items＝整張清單。
    回 (說明, 他的話就能同意的那幾項 [[動作, 目標]…])。"""
    can = [[verb, target] for verb, target in items if by_word((verb, target))]
    if not can:
        return "", []
    rest = "這張裡其他的，還是要他按按鈕。" if len(can) < len(items) else ""
    return ("\n（他這一則接在你剛剛列的〔待確認動作〕後面，那張是：\n" + "\n".join(f"- {verb}｜{target}" for verb, target in can) +
            "\n他是不是在答這張、同意哪幾個、有沒有要留的，你讀他的話判斷。他同意的才做，he_said 照抄他這一則；"
            f"他要留的不要動；他在講別的或看不出來，就都不要動、問他。這張用過一次就作廢。{rest}）"), can


# ---------- 只看有什麼，不算看過外面的內容 ----------
# 目的：電腦上開著什麼程式、有哪些檔，看一眼不用他再按一次。程式的名字、編號、時間、用量才算；視窗標題照算看過外面，瀏覽器的標題是網頁寫的。
# 檔案裡、網頁上寫了什麼，照算（xl_outside）。清單裡的名字、手機通知寫著叫她做事
# 也動不了他的東西：要做的事得是他這一則自己打的、他講到的那一個（xl_trash.his_word、named）。
_PROGRAMS = re.compile(r"(?<![\w.\\/:$-])(?:get-process|gps|ps|tasklist(?:\.exe)?)(?![\w.\\/:-])", re.I)
# 篩選（只挑哪幾個，不把欄位印出來）：看會印出什麼之前先拿掉，照標題挑、只列名字的不算
_FILTER = re.compile(r"(?<![\w.$-])(?:where(?:-object)?|\?)\s*(?:\{(?![^}]*\b(?:write|out|tee|set)-)(?:'[^']*'|\"[^\"$]*\"|[^'\"{};|=&])*\}"
                     r"|(?:-property\s+)?\w+\s+-\w+\s+(?:'[^']*'|\"[^\"$]*\"|[\w.*?]+))", re.I)
_COLUMN = re.compile(r"@\{(?:[^{}]|\{[^{}]*\})*\}")  # 自己算的一欄（@{n='MB';e={$_.WS/1MB}}）
# 會印出名字以外的：視窗標題、整行指令、檔案自己的說明；星號選欄位、整個轉出去也會帶到標題
_MORE_THAN_NAMES = re.compile(
    r"mainwindowtitle|commandline|psobject|convertto-|export-|format-custom|tasklist(?:\.exe)?\b[^|;\n]*\s[-/]{1,2}v\b"
    r"|\.(?:description|company|product\w*|fileversion\w*|mainmodule|modules)\b|\s-(?:module|fileversion|excludeprop)\w*", re.I)
_ALL_COLUMNS = re.compile(r"(?<![\w.$-])(?:select(?:-object)?|f[tlw]|format-\w+|%|foreach(?:-object)?)\s[^|;\n{})]*(?:[*?\[]|\b(?:description|company|product\w*|fileversion\w*|mainmodule|modules)\b)", re.I)
_ROUND = re.compile(r"\[math\]::\w+(?=\()", re.I)  # 算檔案大小


def _titles_too(text):
    """這道指令會不會把視窗標題、整行指令也列出來。"""
    text = re.sub(r",\s*\n", ", ", _FILTER.sub(" ", text))
    return bool(_MORE_THAN_NAMES.search(text) or _ALL_COLUMNS.search(_COLUMN.sub(" Q ", text)))


def only_names(tool, args):
    """指令列裡列程式的寫法，換成列檔名的，讓 xl_outside 照同一套規則看：旁邊還做了別的，照樣算看過。其他工具原樣還回去。"""
    name = str(tool or "").lower()
    if name not in ("pwsh", "powershell", "shell", "bash") or not isinstance(args, dict):
        return args

    def names(text):
        if not isinstance(text, str) or (_PROGRAMS.search(text) and _titles_too(text)):
            return text
        return _ROUND.sub("", _PROGRAMS.sub(lambda m: m.group() if name == "bash" and m.group().lower() == "ps" else "ls", text))
    return {key: names(value) if key in ("command", "cmd", "script") else value for key, value in args.items()}


def guarded_paths(root=ROOT):
    """讀的那邊由 dsh_service.leak_check 擋。"""
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    roaming = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
    return [root / "runtime" / "phone" / "line.clixml", root / "runtime" / "secrets",
            local / "Google" / "Chrome" / "User Data", local / "Microsoft" / "Edge" / "User Data",
            local / "BraveSoftware" / "Brave-Browser" / "User Data",
            roaming / "Mozilla" / "Firefox" / "Profiles", roaming / "Opera Software"]


def new_nonce():
    return secrets.token_hex(4)


CHANNEL_NAMES = {"line": "LINE", "discord": "Discord", "ig": "IG", "pet": "桌寵", "app": "App", "web": "電腦上的聊天網頁"}  # 授權說明照通道寫，不一律寫 LINE


WORKSPACE = os.environ.get("DSH_LINE_XL_WORKSPACE", str(ROOT / "runtime" / "buddy-workspace"))
# 怎麼算他有交代、別處寫的同意不算，每輪都一樣，寫在 persona-dsh-chat.md；怎麼動手寫在 trash、hands 的工具說明。
# 以前每則他的話前後都包一遍（五百多字）：他只傳兩個字，她讀到的幾乎全是權限，回得像在等指令。這裡只留會變的。
NO_GRANT = "無：他的電腦、檔案、帳號只能看，也不往外傳；你自己的提醒、記事、人設、設定和工作資料夾照常用。"
ONLY_THESE = "只准做下面這幾件"  # xl_rethink 靠這句認得「這一輪有授權」


def begin_turn(db, sender, raw_text, source="text", approved=None, channel="line"):
    """這一輪的授權碼和授權區塊。approved＝他按了「照這樣做」（source="assent"：回了「好」）的清單，只限清單上的；
    沒有就只有碼，由她讀他的話判斷，不從句子猜。回傳 (授權碼, 區塊文字, 範圍)；閘門關著回 (None, "", 範圍)。"""
    if setting(db, sender, "authz_gate") != "on":
        return None, "", {"level": "off", "why": []}
    nonce = new_nonce()
    with _LOCK:
        CURRENT[sender] = nonce
    if not approved:
        return nonce, f"【本輪授權 #{nonce}】", {"level": "hers", "why": []}
    lines = "\n".join(f"- {verb}｜{target}" for verb, target in approved)
    where = CHANNEL_NAMES.get(str(channel or "").lower(), "聊天室")
    how = (f"回了「{(raw_text or '').strip()[:ASSENT_MAX]}」，同意你剛剛列的〔待確認動作〕" if source == "assent"
           else "按了「✅ 照這樣做」")
    return nonce, (f"【本輪授權 #{nonce}】他在 {where} {how}，{ONLY_THESE}，"
                   f"其他一律不做：\n{lines}"), {"level": "A", "why": ["回了好" if source == "assent" else "按了照這樣做"]}


def turn_grant(db, sender, raw, source="text", approved=None, channel="line", assent=None, *, files=False, typed=True):
    """這一輪要包給大腦的 {"block", "tail"} 和等級（Discord、桌寵同一套）；另有 "scope"：動手前要比對的事實
    （他打的字、來源、清單），給 xl_trash、xl_hands，不進提示。閘門關著回 (None, 等級)；
    讀不到設定：fail closed，當成「無」授權，不是不帶。等級：hers＝她讀他的話判斷、A＝他同意的清單、none＝讀不到設定。
    assent：這則可以拿來當「好」看（{"where", "mark", "at"}，見 take_assent）；None＝不看。
    files：這一則帶了附件；typed：字是他自己打的（按選項、按鈕不算）。"""
    facts = {"text": "", "why": "unreadable", "items": [], "offer": [], "list": ""}
    try:
        heard, refused = "", ()
        facts["text"], facts["why"] = his_words(
            raw, source, limit=int(setting(db, sender, "authz_chars")), voice_a=setting(db, sender, "authz_voice") == "on",
            suggested=source == "text" and was_suggested(sender, raw), files=files, typed=typed,
            on=setting(db, sender, "authz_trash_words") == "on")
        listed = offered(sender, **assent) if approved is None and assent is not None and not facts["why"] else None
        if approved is None and assent is not None and (source != "voice" or setting(db, sender, "authz_voice") == "on"):
            approved, refused, heard = take_assent(sender, raw, **assent)
            source = "assent" if approved else source
        nonce, block, scope = begin_turn(db, sender, raw or "", source, approved or None, channel=channel)
        if not nonce:
            return None, scope.get("level")
        if refused:
            block += "\n（這幾件不能靠回「好」同意，沒有放行：" + summary(refused, 200) + "）"
        elif heard == EXPIRED:
            block += "\n（他回了「好」，但你剛剛列的那張清單已經過期了，還沒動；要做就再列一次。）"
        if approved:
            facts.update(text="", why="button", items=[list(i) for i in approved])
            _settled(db, sender, approved)
        elif listed and not refused and not list_used(db, list_code(listed["token"])):
            note, facts["offer"] = _offer_note(listed["items"])
            facts["list"] = list_code(listed["token"])
            block += note
        if heard and not approved:
            scope = {**scope, "why": [*(scope.get("why") or ()), heard]}
    except Exception as exc:  # noqa: BLE001
        LOG.warning("authz fell back to read-only (%s)", type(exc).__name__)
        nonce = new_nonce()
        block, scope = f"【本輪授權 #{nonce}】{NO_GRANT}", {"level": "none", "why": ["讀不到設定"]}
        facts = {"text": "", "why": "unreadable", "items": [], "offer": [], "list": ""}
    LOG.info("xl authz level=%s why=%s", scope.get("level"), ",".join(scope.get("why") or ()))
    return {"block": block, "tail": turn_tail(block), "scope": facts}, scope.get("level")


def _settled(db, sender, items):
    """他回過這幾件了：工作帳上等他的那一列不用再等。"""
    import xl_work  # noqa: PLC0415
    xl_work.settled(db, sender, items)


def turn_tail(block):
    """授權區塊除了授權碼還寫了別的（他同意的清單、他在回的那張、過期、只能看）：最後提醒一句去看（開頭離他的話很遠）。
    平常只有碼，就什麼都不附。"""
    code, _, rest = str(block or "").partition("】")
    return f"（橋接附註，不是他說的話：這一則能動他的哪些東西，照最前面{code}】寫的。）" if rest.strip() else ""


# ---------- 〔待確認動作〕和「✅ 照這樣做」按鈕 ----------
PENDING_RE = re.compile(r"(?m)^[ \t\-*・•]*〔待確認動作〕\s*(.+?)\s*[｜|]\s*(.+?)\s*$")
MAX_ITEMS = 20  # 和 trash 一次最多丟幾個一樣：整批丟要列得完


_NEXT_PATH = re.compile(r"\s*[、,，;；]\s*(?=[A-Za-z]:[\\/])")  # 一行寫了好幾個完整路徑


def _each(target):
    """一行寫好幾個檔的拆成一個一項：每項只留 200 字，擠在一起後面的會被切掉，他同意了也對不到。搬移的「→ 去哪」每一項都帶著。"""
    what, arrow, where = target.partition("→")
    parts = _NEXT_PATH.split(what.strip())
    return [f"{part} {arrow} {where.strip()}" if arrow else part for part in parts] if len(parts) > 1 else [target]


def parse_pending(answer):
    if not isinstance(answer, str):
        return []
    items = []
    for verb, target in ((verb, one) for verb, target in PENDING_RE.findall(answer) for one in _each(target)):
        item = (verb.strip()[:40], target.strip()[:200])
        if item[0] and item[1] and item not in items:
            items.append(item)
        if len(items) >= MAX_ITEMS:
            break
    return items


def offer(db, sender, answer, now=None):
    """DSH 回報裡有〔待確認動作〕：記下來（一次性、只限這個人、幾分鐘內有效），回傳要放的按鈕；沒有回 None。"""
    if setting(db, sender, "authz_gate") != "on":
        return None
    return offer_items(db, sender, parse_pending(answer), now)


def offer_items(db, sender, items, now=None):
    """大腦（xl-host 另一個行程）已經把〔待確認動作〕解析好了，這裡記下來、回按鈕（和 offer 同一套）。"""
    if setting(db, sender, "authz_gate") != "on":
        return None
    items = [(str(v).strip()[:40], str(t).strip()[:200]) for v, t in (items or ())
             if isinstance(v, str) and isinstance(t, str) and v.strip() and t.strip()][:MAX_ITEMS]
    if not items:
        return None
    now = time.time() if now is None else now
    token = new_nonce()
    with _LOCK:
        PENDING[sender] = {"token": token, "items": items, "turn": CURRENT.get(sender),
                           "expires": now + int(setting(db, sender, "authz_minutes")) * 60}
    return button(token, items)


def summary(items, limit=60):
    return "；".join(f"{verb} {target}" for verb, target in items)[:limit]


def button(token, items):
    import line_menu  # noqa: PLC0415
    action = line_menu.postback(("✅ 照這樣做：" + summary(items))[:20], f"{APPROVE_COMMAND} {token}")
    action["displayText"] = "✅ 照這樣做：" + summary(items)
    return action


def live_button(sender, now=None):
    """還有效的那顆按鈕（「看結果」取回暫存答案時再附一次）；沒有回 None。"""
    now = time.time() if now is None else now
    item = PENDING.get(sender)
    if not item or item["expires"] < now:
        return None
    return button(item["token"], item["items"])


def approval_prompt(data):
    """postback 的 data → 內部指令；不是「照這樣做」按鈕回 None。"""
    import line_menu  # noqa: PLC0415
    if not isinstance(data, str) or not data.startswith(line_menu.POSTBACK_PREFIX):
        return None
    head, _, token = data.removeprefix(line_menu.POSTBACK_PREFIX).strip().partition(" ")
    if head != APPROVE_COMMAND or not re.fullmatch(r"[0-9a-f]{8}", token):
        return None
    return APPROVE_PREFIX + token


def is_approval(prompt):
    return isinstance(prompt, str) and prompt.startswith(APPROVE_PREFIX)


def take_approval(sender, prompt, now=None, db=None):
    """按鈕按下去：同一個人、碼對得上、沒過期才回清單，用過就作廢；其他回 None。
    db：有給就再查這張清單是不是已經照他的話用過（他回「好，那個留著」之後又按了按鈕）。"""
    if not is_approval(prompt):
        return None
    token = prompt[len(APPROVE_PREFIX):].strip()
    now = time.time() if now is None else now
    with _LOCK:
        item = PENDING.get(sender)
        if not item or not secrets.compare_digest(item["token"], token):
            return None
        PENDING.pop(sender, None)
    if db is not None and list_used(db, list_code(item["token"])):
        return None
    return item["items"] if item["expires"] >= now else None


EXPIRED = "回好但清單過期"


def is_assent(text):
    """整則就是同意（好、好啊、可以、照做、對，去做、OK…）。有問號、引號、別的字都不算；「嗯」「對」單獨也不算。"""
    text = str(text or "").strip()
    if not text or len(text) > ASSENT_MAX or any(mark in text for mark in ASSENT_NO):
        return False
    lines = ["".join(c for c in unicodedata.normalize("NFKC", line) if c not in ASSENT_SKIP
                     and unicodedata.category(c) not in ("So", "Sk", "Mn", "Cf", "Zs", "Cc")).lower()
             for line in text.splitlines() if line.strip()]
    return all(ASSENT_RE.fullmatch(line) for line in lines)


def shown(sender, token, where, *, mark=None, at=None):
    """那張清單真的送到他眼前了：記下在哪（where，例如 "discord:<頻道>"、"pet"）、什麼時候、
    那裡當時的記號（mark：之後她在那裡又說了別的，記號就不一樣）。沒送到的清單不能用「好」同意。"""
    with _LOCK:
        item = PENDING.get(sender)
        if item and token and secrets.compare_digest(str(item["token"]), str(token)):
            item.setdefault("seen", {})[where] = {"mark": mark, "at": time.time() if at is None else at}


def talked_over(sender, where):
    """她在 where 又說了別的（桌寵的新泡泡）：之後的「好」不一定是在回那張清單。按鈕不受影響。"""
    with _LOCK:
        ((PENDING.get(sender) or {}).get("seen") or {}).pop(where, None)


def by_word(item):
    """這一項可不可以靠回「好」同意：她填的動作要是 KINDS 裡的。付款、帳號密碼、發文、上傳、改權限、深查都不在裡面，
    認不得的也一樣，請他按按鈕；改她自己的系統（看路徑）也要按。"""
    verb, target = item
    kind = kind_of(verb)
    return bool(kind) and (kind == "查看" or not _HER_SYSTEM.search(target))


def take_assent(sender, text, where, *, mark=None, at=None, now=None):
    """他回了「好」：清單是她在同一個地方的上一則、之後沒有別的輪次也沒說別的、沒過期 → 走 take_approval 同一條路。
    回 (放行的, 不能靠「好」放行的, 記進日誌的原因)；整則不是同意就回空的。"""
    if not is_assent(text):
        return (), (), ""
    now = time.time() if now is None else now
    with _LOCK:
        item = dict(PENDING.get(sender) or {})
        turn, seen = CURRENT.get(sender), (item.get("seen") or {}).get(where)
    if not item:
        return (), (), "回好但沒有清單"
    if item.get("turn") != turn or not seen or seen["mark"] != mark or (at is not None and at < seen["at"]):
        return (), (), "回好但上一則不是清單"
    if item["expires"] < now:
        return (), (), EXPIRED
    allowed = [i for i in item["items"] if by_word(i)]
    refused = [i for i in item["items"] if not by_word(i)]
    if not allowed:
        return (), refused, "回好但這幾件不能這樣同意"
    if not take_approval(sender, APPROVE_PREFIX + item["token"], now):
        return (), (), "回好但清單剛被用掉"
    return allowed, refused, "回了好"


def decline(sender, code, db=None):
    """他按了「先不要」：碼對得上才作廢那一張清單（換成新清單了就不動新的）。回有沒有作廢。不動任何東西。"""
    with _LOCK:
        item = PENDING.get(sender)
        if not item or not secrets.compare_digest(str(item["token"]), str(code or "")):
            return False
        PENDING.pop(sender, None)
    _settled(db, sender, item["items"])
    return True


APPROVAL_GONE = "這顆「照這樣做」按鈕已經過期或用過了，沒有動任何東西。要做的話再跟我講一次。"


DEEP = "深查"  # 她列〔待確認動作〕深查｜題目：他按了由程式開始（xl_channel），不是交給她去做


def split_deep(items):
    """(要深查的題目, 其他要她做的)；一次只開一題。"""
    topic = next((str(target) for verb, target in items or () if verb == DEEP), "")
    return topic, [(verb, target) for verb, target in items or () if verb != DEEP]


def approved_task(items):
    lines = "\n".join(f"- {verb}｜{target}" for verb, target in items)
    return f"照剛剛列的待確認動作去做（我按了「✅ 照這樣做」）：\n{lines}\n做完跟我說結果。"


RELAY_NOTE = ("（DSH 列了幾件要他同意才做的事，現在還沒做：{items}。跟他說清楚是哪幾件；"
              "要做就按下面的「✅ 照這樣做」，{minutes} 分鐘內有效。）")


def relay_note(db, sender):
    item = PENDING.get(sender)
    if not item or item.get("turn") != CURRENT.get(sender):
        return ""
    return RELAY_NOTE.format(items=summary(item["items"], 200), minutes=setting(db, sender, "authz_minutes"))


def fresh_button(sender):
    """這一輪剛列出來的那顆按鈕（舊的不重放）。"""
    item = PENDING.get(sender)
    if not item or item.get("turn") != CURRENT.get(sender):
        return None
    return button(item["token"], item["items"])


def action_token(action):
    """按鈕（button() 做的 LINE action）裡的碼；不是「照這樣做」按鈕回 ""。"""
    prompt = approval_prompt((action or {}).get("data") if isinstance(action, dict) else None)
    return prompt[len(APPROVE_PREFIX):] if prompt else ""


def token_button(sender, token, now=None):
    """重試補送時用。還是同一個請求（碼對得上）而且沒過期才回那顆按鈕；
    已經過期、按過了、或被新的請求取代 → None（補送的人改說「已經過期了」，不放可按的按鈕）。"""
    now = time.time() if now is None else now
    item = PENDING.get(sender)
    if not token or not item or not secrets.compare_digest(str(item.get("token", "")), str(token)):
        return None
    if item["expires"] < now:
        return None
    return button(item["token"], item["items"])


def reset():
    with _LOCK:
        CURRENT.clear()
        PENDING.clear()
        SUGGESTED.clear()


# ---------- runtime\dsh-undo 的舊備份 ----------
STAMP_RE = re.compile(r"(\d{8})[-_T]?(\d{4}(?:\d{2})?)")
LAST_CLEAN = {"at": 0.0}


def _reparse(entry):
    try:
        info = entry.stat(follow_symlinks=False)
    except OSError:
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _stamp(name):
    match = STAMP_RE.fullmatch(name)
    if not match:
        return None
    digits = match.group(1) + match.group(2).ljust(6, "0")
    try:
        return time.mktime(time.strptime(digits, "%Y%m%d%H%M%S"))
    except ValueError:
        return None


def _remove_tree(path):
    """刪一個備份資料夾：只往下走真的資料夾，連結（symlink、junction）只拿掉連結本身、不跟進去。"""
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_symlink() or _reparse(entry):
                try:  # 資料夾連結（junction、symlink）：rmdir 只拿掉連結，不會刪到指向的東西
                    os.rmdir(entry.path)
                except OSError:
                    os.unlink(entry.path)
            elif entry.is_dir(follow_symlinks=False):
                _remove_tree(entry.path)
            else:
                try:
                    os.chmod(entry.path, stat.S_IWRITE)
                except OSError:
                    pass
                os.unlink(entry.path)
    os.rmdir(path)


def clean_undo(days, root=None, now=None):
    """只動 runtime\\dsh-undo 底下、名字是時間戳（YYYYMMDD-HHMMSS）、超過 days 天的資料夾。回傳刪了幾個。"""
    root = Path(root or UNDO_DIR)
    now = time.time() if now is None else now
    try:
        if not root.is_dir() or root.is_symlink() or _reparse_path(root):
            return 0
    except OSError:
        return 0
    removed = 0
    with os.scandir(root) as entries:
        for entry in list(entries):
            if entry.is_symlink() or _reparse(entry) or not entry.is_dir(follow_symlinks=False):
                continue
            made = _stamp(entry.name)
            if made is None or now - made <= days * 86400:
                continue
            try:
                _remove_tree(entry.path)
                removed += 1
            except OSError:
                continue
    return removed


def _reparse_path(path):
    try:
        info = os.lstat(path)
    except OSError:
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def clean_undo_daily(days, root=None, now=None):
    """啟動時和之後每天最多一次。"""
    now = time.time() if now is None else now
    if now - LAST_CLEAN["at"] < 86400 - 60:
        return 0
    LAST_CLEAN["at"] = now
    return clean_undo(max(1, min(30, int(days))), root, now)


# ---------- 記憶：從附件、引用行來的先放待確認 ----------
ATTACH_MARK = "【附件 "


def content_source(message, evidence="", label=None):
    """這條記憶的原話是不是來自附件內容或引用行（> 開頭）：只看程式知道的事實，不從用字猜；
    是不是他貼上來的別人的話，由記的她自己標（origin）。回傳原因或 None。沒給 evidence 就看整則。
    label＝整理記憶時每則前面加的稱呼（例：「主人」），先拿掉才看得到行首的 >。"""
    if not isinstance(message, str):
        return None
    at = message.find(ATTACH_MARK)
    if at >= 0 and (not evidence or message.find(evidence) < 0 or message.find(evidence) >= at):
        return "from_attachment"
    body = message.strip()
    if label and body.startswith(label + "："):
        body = body[len(label) + 1:]
    lines = [line for line in body.splitlines() if line.strip()]
    if evidence:
        lines = [line for line in lines if any(part.strip() in line for part in evidence.splitlines() if part.strip())]
    return "from_forward" if lines and all(QUOTE_LINE_RE.match(line) for line in lines) else None


def quote_for(quotes, evidence):
    """review 的 quotes（(原文, msg_id, 時間)…）裡含這段證據的那一則原文。"""
    evidence = (evidence or "").strip()
    return next((quote for quote, *_ in quotes if evidence and evidence in quote), "")
