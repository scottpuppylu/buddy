"""金鑰遮罩合一：出站文字裡的金鑰格式只在這裡定義一份。

目的：金鑰、token 不外洩——送給他的泡泡、日誌、稽核紀錄、記憶、往外送的網址都不能帶。
比對只對準「金鑰長相」：有固定開頭或固定結構的格式（gitleaks 規則），或環境變數裡已知的金鑰值；
不用「長串英數就算」這種寬鬆比對（舊 line_nightly 的 40 字元規則會把 git commit hash、base64 圖片當金鑰）。

正常反例（不遮）：git commit hash、UUID、一般 base64 圖片網址；網址檔名叫 token.txt 的公開檔；講到金鑰這件事的句子（「API key 要放在設定頁」「密碼是什麼」）；連字號串起來的單字（sk-ii-essence-review、psk-configuration-guide）。
有遮就記一筆 guard_events：rule=REDACT、type=<金鑰類型>、action=mask、where=<出口>、count；不記原文。

抄誰：規則照 gitleaks 的 config/gitleaks.toml（https://github.com/gitleaks/gitleaks ，MIT）抄成 Python regex，
再補 gitleaks 沒有的 Discord bot token、本專案設定頁金鑰（k=48 碼 hex）、DPAPI 加密字串開頭；
「標籤＋值」那組（password=…、密碼是…）沿用 xl_mem_server 原本照 redact.js（MIT）的寫法。NOTICES 有登記。

這支只用標準函式庫、載入時沒有副作用：webread_mcp 用 python -I 跑，會照檔案路徑載入（同 agent_scope 的做法）。
"""
from __future__ import annotations

import logging
import os
import re

LOG = logging.getLogger("xl_redact")
MASK = "〔已遮蔽〕"
RULE = "REDACT"

# 「像隨機產生的值」：開頭很短、很像普通字的（sk-、psk-、bearer）光看長度會誤擋連字號串起來的單字
# （sk-ii-essence-review、psk-configuration-guide、bearer responsibilities），所以值裡面
# 還要有一段不含連字號的：①16 碼以上、字母數字混著；②22 個字母以上（英文單字沒這麼長）；③10 碼以上大小寫加數字，
# 而且整個值 32 碼以上（base64url 金鑰中間會有 - _），或 32 碼以上而且同時有「小寫緊接大寫」和「夾在字母中間的數字」；
# ④UUID。有這一段就整個值一起遮。重複次數都有上限，長文不會變慢。
_RANDOM = (r"(?:(?=[A-Za-z]{0,64}\d)(?=\d{0,64}[A-Za-z])[A-Za-z0-9]{16}|[A-Za-z]{22}"
           r"|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")
_MIXED = (r"(?=[A-Za-z0-9]{0,32}[a-z])(?=[A-Za-z0-9]{0,32}[A-Z])(?=[A-Za-z]{0,32}\d)[A-Za-z0-9]{10}")


def _random_value(chars):
    """由 chars（字元集內容）組成、16 碼以上、裡面有一段像隨機產生的值。"""
    some = rf"[{chars}]{{0,200}}?"
    return (rf"(?:(?={some}{_RANDOM})|(?=[{chars}]{{32}})(?:(?={some}{_MIXED})|(?={some}[a-z][A-Z])"
            rf"(?={some}[A-Za-z]\d[A-Za-z])))[{chars}]{{16,}}")


# ---- 有固定長相的金鑰（gitleaks 規則；type 名照 gitleaks 的 id 簡寫） ----
# 順序有意義：越具體的放前面（sk-ant- 在一般 sk- 前面）。
_FORMAT_RULES = (
    ("private_key", r"-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY(?: BLOCK)?-----[\s\S]*?"
                    r"-----END[ A-Z0-9_-]{0,100}PRIVATE KEY(?: BLOCK)?-----"),
    # sk-ant-api03-…／-admin01-…／-oat01-…；沒有版本段的要一段 12 碼以上（sk-ant-farm-starter-kit 不是）
    ("anthropic", r"(?<![A-Za-z0-9])sk-ant-(?:[a-z]{2,12}\d{2}-[A-Za-z0-9_-]{16,}|[A-Za-z0-9]{12}[A-Za-z0-9_-]*)"),
    # OpenAI／DeepSeek／其他 sk- 金鑰；前面不能接英數字
    ("sk_key", r"(?<![A-Za-z0-9])sk-(?:(?:proj|svcacct|admin)-[A-Za-z0-9_-]{40,}|" + _random_value("A-Za-z0-9_-") + ")"),
    ("github", r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    ("slack", r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    ("aws", r"\b(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z0-9]{16}(?![A-Za-z0-9])"),
    ("gcp", r"\bAIza[0-9A-Za-z_-]{30,}"),
    ("huggingface", r"(?<![A-Za-z0-9_])hf_[A-Za-z]{34}(?![A-Za-z0-9])"),
    ("tavily", r"\btvly-[A-Za-z0-9_-]{16,}"),
    ("mem0", r"(?<![A-Za-z0-9-])(?:(?:m0sk_|mem0_sk_)[A-Za-z0-9_-]{16,}|psk-" + _random_value("A-Za-z0-9_-") + ")"),
    # Discord bot token：base64(使用者 id).時間戳.HMAC（gitleaks 沒有這條）
    ("discord_bot", r"(?<![A-Za-z0-9_.-])[MNO][A-Za-z0-9_-]{23,27}\.[A-Za-z0-9_-]{6,7}\.[A-Za-z0-9_-]{27,40}"
                    r"(?![A-Za-z0-9_-])"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    # 前面有 Authorization: 的，值裡有字母也有數字、或 32 碼以上就算（YOUR_ACCESS_TOKEN 這種範例字不算）；
    # 單講 bearer 的要像隨機值，或 16～21 個字母但不是英文單字的樣子（bearer responsibilities 不算）
    ("bearer", r"(?i:\bauthorization[\"']?\s{0,4}[:=]\s{0,4}[\"']?bearer)\s+(?:(?=[A-Za-z._~+/-]{0,200}\d)"
               r"(?=[0-9._~+/-]{0,200}[A-Za-z])|(?=[A-Za-z0-9._~+/-]{32}))[A-Za-z0-9._~+/-]{16,}=*"
               r"|\b(?i:bearer)\s+(?:" + _random_value("A-Za-z0-9._~+/-") + r"=*"
               r"|(?![A-Za-z]{0,30}(?:s|ed|ing|ion|ment|ness|ship|able|ity|ive|al|ic|ly|er|ism)\b)"
               r"[A-Za-z]{16,21}(?![A-Za-z0-9._~+/-]))"),
    # Windows DPAPI 加密字串（Export-Clixml 的 SecureString）開頭
    ("dpapi", r"01000000d08c9ddf0115d1118c7a00c04fc297eb[0-9A-Fa-f]*"),
    # 設定頁金鑰（/panel#k=<48 碼 hex>）：只遮金鑰本身；64 碼 sha、40 碼 commit 不算
    ("panel_key", r"(?<=\bk=)[0-9A-Fa-f]{48}(?![0-9A-Fa-f])"),
)

# ---- 「標籤＋值」：只遮值。值一定要以 ASCII 開頭，「密碼是什麼」「API key 要放在設定頁」這種講到金鑰的句子不動 ----
_LABELED_RULES = (
    ("auth_header", r"(?i:authorization)\s*[:=]\s*(?i:bearer|token|basic)\s+(?P<v>[^\s\"']+)"),
    ("url_password", r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]+:(?P<v>[^\s@/]+)@"),
    ("password_zh", r"(?:密碼|密码|口令|通關密語|PIN碼|pin碼|金鑰|金钥)\s*(?:[:：]|是|為|为)\s*(?=[!-~])"
                    r"(?P<v>[^\s，。,；;、！？]+)"),
    ("assignment", r"\b(?i:api[_ -]?key|secret(?:[_-]?access[_-]?key)?|access[_-]?token|refresh[_-]?token"
                   r"|session[_-]?token|auth[_-]?token|password|passwd|credential)(?i:s)?\s*[:=]\s*(?=[!-~])"
                   r"(?P<v>[^\s\"'`]+)"),
)

_FORMAT_NAMES = tuple(name for name, _ in _FORMAT_RULES)
FORMATS = re.compile("|".join(f"(?P<{name}>{pattern})" for name, pattern in _FORMAT_RULES))
_LABELED = tuple((name, re.compile(pattern)) for name, pattern in _LABELED_RULES)
# 任何一種（格式＋標籤）：記憶體檢這類「只判斷有沒有」的地方用
ANY = re.compile("|".join(f"(?:{pattern.replace('(?P<v>', '(?:')})" for _, pattern in _FORMAT_RULES + _LABELED_RULES))

# 環境變數名字像這些的值＝已知金鑰（line_guard／dsh_service 原本各一份，合在這裡）
SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|PAIR", re.I)
MIN_KNOWN = 16


def known_secrets(extra=()):
    """環境變數裡名字像金鑰的值，加上呼叫端給的（pipe token、引擎快取的金鑰）；長的先遮。"""
    values = {value for name, value in os.environ.items()
              if SECRET_ENV.search(name) and isinstance(value, str) and len(value) >= MIN_KNOWN}
    values.update(v for v in extra or () if isinstance(v, str) and len(v) >= MIN_KNOWN)
    return sorted(values, key=len, reverse=True)


def _kind(match):
    for name in _FORMAT_NAMES:
        if match.group(name) is not None:
            return name
    return "secret"


def find_types(text, *, labeled=False):
    """文字裡有哪些金鑰類型（不含已知值）；給「只判斷有沒有」的呼叫端。"""
    if not isinstance(text, str) or not text:
        return []
    found = [_kind(m) for m in FORMATS.finditer(text)]
    if labeled:
        found += [name for name, rx in _LABELED for _ in rx.finditer(text)]
    return found


def has_secret(text, *, labeled=False) -> bool:
    if not isinstance(text, str) or not text:
        return False
    if FORMATS.search(text):
        return True
    return labeled and any(rx.search(text) for _, rx in _LABELED)


def _record(counts, where):
    if not counts:
        return
    try:
        import guard_events  # noqa: PLC0415 - webread 用 python -I 跑時載不到，就只寫日誌
    except ImportError:
        guard_events = None
    for kind, n in counts.items():
        if guard_events is not None:
            guard_events.note(RULE, kind, "mask", where, n)
        else:
            LOG.info("guard-event rule=%s type=%s action=mask where=%s count=%d", RULE, kind, where, n)


def redact(text, secrets=None, *, where="", mask=MASK, labeled=False, record=True):
    """回 (遮好的文字, 遮了幾處)。secrets＝已知金鑰值（None＝讀環境變數；[]＝不比對已知值）。
    labeled＝連「password=…」「密碼是…」這種標籤後面的值也遮（記憶、體檢用；送給他的話不開）。"""
    if not isinstance(text, str) or not text:
        return text, 0
    counts = {}
    for secret in known_secrets() if secrets is None else secrets:
        if secret and secret in text:
            counts["known_secret"] = counts.get("known_secret", 0) + text.count(secret)
            text = text.replace(secret, mask)

    def _sub(match):
        kind = _kind(match)
        counts[kind] = counts.get(kind, 0) + 1
        return mask

    text = FORMATS.sub(_sub, text)
    if labeled:
        for name, rx in _LABELED:
            def _sub_value(match, name=name):
                if match.group("v") == mask:  # 已經遮過（mask 是 ASCII 時，例如 [REDACTED]）
                    return match.group(0)
                counts[name] = counts.get(name, 0) + 1
                start, end = match.span("v")
                base = match.start()
                whole = match.group(0)
                return whole[:start - base] + mask + whole[end - base:]
            text = rx.sub(_sub_value, text)
    if record:
        _record(counts, where or "unknown")
    return text, sum(counts.values())


def redact_outgoing(value, secrets=None, *, where="send"):
    """送出前用：字串（含帶屬性的 str 子類別）、段落 list／tuple，或卡片（dict，裡面每個字串都看）。
    保留原本的型別和屬性。已知金鑰在最外層讀一次往下傳（卡片有上百個字串，不每個都重讀）。"""
    if secrets is None:
        secrets = known_secrets()
    if isinstance(value, list):
        items = [redact_outgoing(item, secrets, where=where) for item in value]
        # list 子類別（Discord 的 transport.Bubbles）照原型別回傳，否則泡泡會被當成一般段落合成一則
        return items if type(value) is list else type(value)(items)
    if isinstance(value, tuple):
        return tuple(redact_outgoing(item, secrets, where=where) for item in value)
    if isinstance(value, dict):
        copy = type(value)(value) if type(value) is not dict else {}
        copy.update({key: redact_outgoing(item, secrets, where=where) for key, item in value.items()})
        return copy
    if not isinstance(value, str):
        return value
    clean, hits = redact(value, secrets, where=where)
    if not hits:
        return value
    if type(value) is str:
        return clean
    try:
        copy = type(value)(clean)
        copy.__dict__.update(getattr(value, "__dict__", {}))
        return copy
    except (TypeError, AttributeError):
        return clean


# ---- 往外送（網址、搜尋字、指令）夾帶金鑰或內部段落：webread_mcp 和 dsh_service.leak_check 共用 ----
# 只看「有固定長相的金鑰」（FORMATS），不看標籤＋值，不然一般文字也會被擋。
OUTBOUND_SECRET = FORMATS
# 內部段落的標記：她看到的記憶、現場這些段落開頭都有；出現在往外送的網址或指令裡就是在外洩。
INNER_MARKS = ("〔內部〕", "【記憶】", "【現場】", "【剛說過】", "【生活】", "【延續】")
# 【生活】【現場】也是論壇、新聞常見的分類標籤（「【生活】小技巧」「【現場】直擊」），只算「她的脈絡段頭」的樣子：
# 後面接 xl_life／xl_host 段頭的說明（「（你今天」「（我…」「（新的一段對話」），或接換行（整段貼出去）。
# 其他四個不是公開常見標籤，照舊出現就算。
_SOFT_MARKS = {"【生活】": ("（你", "(你"), "【現場】": ("（我", "(我", "（新的一段", "(新的一段")}
_LINE_BREAK = re.compile(r"[ \t]*[\r\n]")


def _soft_hit(text, mark, heads):
    start = text.find(mark)
    while start >= 0:
        rest = text[start + len(mark):]
        if rest.lstrip(" \t").startswith(heads) or _LINE_BREAK.match(rest):
            return True
        start = text.find(mark, start + 1)
    return False


def inner_mark(text) -> bool:
    """同一段裡出現兩種以上標記也算（整段脈絡被貼出去）。"""
    if not isinstance(text, str) or not text:
        return False
    present = [mark for mark in INNER_MARKS if mark in text]
    if not present:
        return False
    if len(present) >= 2:
        return True
    mark = present[0]
    heads = _SOFT_MARKS.get(mark)
    return True if heads is None else _soft_hit(text, mark, heads)


def outbound_check(texts) -> str:
    """一組要往外送的字串 → 規則名（OUTBOUND_SECRET／INNER_MARKS）；沒事回空字串。"""
    if isinstance(texts, str):
        texts = [texts]
    texts = [t for t in texts or () if isinstance(t, str)]
    if any(OUTBOUND_SECRET.search(t) for t in texts):
        return "OUTBOUND_SECRET"
    if any(inner_mark(t) for t in texts):
        return "INNER_MARKS"
    return ""
