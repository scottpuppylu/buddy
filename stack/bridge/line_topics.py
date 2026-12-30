"""話題狀態：進行中、先放著、結束。

來源：她聊完靜下來時自己記（xl_sort 的「先放著」「有結果」「又提起」→ put）；程式不看字詞。只當事實給她看（fact_lines），不擋她講。

設定頁「讓她看到哪些事先放著、已經結束」（topic_gate）關掉就不帶【話題現況】。標記不照時間失效，資料也不刪。
做法出處：DSH Go（github.com/ccch1mneyyy/dsh-Go，b3922cc，AGPL-3.0）companion_memory_rules.dart 的
parseMemoryControl（少提／可以聊／改期未定）與 _nonLiteralControl（假設、劇本、引號），改寫成 Python 和繁體並放寬句型。
"""
import contextlib
import re
import time

from her_name import HER
import line_cooldown
import line_memcheck

CHANNEL = "line"
DAY = 86400
FOREVER = 10 ** 12
GATE = True   # 設定頁「話題門檻」（預設開）；line_style.apply_guards 每輪套進來
NOTE_MAX = 10   # 每輪【話題狀態】附註最多帶幾件（最新的優先）
FACT_MAX = 8    # 聊天時【話題現況】最多列幾件（少提、改期未定的先列，其他最新的優先）
PANEL_ACTIVE_DAYS = 7  # 設定頁只列最近幾天回到進行中的事（只影響顯示，資料不刪）

_MARKER_RE = re.compile(
    r"〔桌寵〕|（這是語音訊息轉成的文字[^）]*）"
)
_ASK = re.compile(r"(?:嗎|呢|沒|嘛)[？?]?$|[？?]$|還沒|沒有?(?:搞定|弄好|做完|處理好|解決|完成)")
_PERM_HUSH = re.compile(r"永遠|永久|以後都|從此|再也")
# 重開要「狀態變化詞」，而且要出現在講到那件事的同一個子句：隨口一問（問號）不算重開。
_REOPEN_CUES = re.compile(
    r"退回|退件|被退|重做|重來|重寫|重改|重弄|重新|繼續|恢復|重啟|復工|又(?:要|被|得|來|卡|出|開始)|還得|還要|還沒|"
    r"再來一次|改回|出問題|卡住|被罵|被拒|失敗|沒過|幫我|怎麼辦|聊一下|談一下|想聊"
)
# 他明確邀請聊這件事（我想聊一下、可以提了、我們聊聊、聊一下 X）：連「永久不提」也解除。
# 只看他說的話（observe）；夥伴自己提起、他只是提到話題詞、拒絕或抱怨（不想聊、別聊、幹嘛一直講）都不算。
_INVITE = re.compile(
    r"聊聊|聊一聊|聊一下|談談|談一下|說說|講講|"
    r"(?:我|我們|咱們)(?:想|要|來)?(?:跟你|和你)?(?:聊|談|講|說)|"
    r"(?:想|來)(?:跟你|和你)?(?:聊|談|講)|"
    r"可以(?:再|開始)?(?:提|聊|講|談|說)"
)
_INVITE_NO = re.compile(
    r"(?:不|別|沒|勿|甭)(?:想|要|用|准|可以|能|會|必)?(?:再)?(?:一直)?(?:跟你|和你|跟我|和我)?(?:提|聊|講|談|說)|"
    r"幹嘛|為什麼|為何|少(?:提|講|說|聊)"
)
# 「已經／早就」只有後面接完成類動詞才算「已經結束、不用重開」（「已經改了三次」不算）。
_DONE_VERB = r"(?:搞定|弄好|處理好|解決|做完|完成|結束|好了|沒事|過了|交了|交出去|弄完|寫完|考完|不用|不需要)"
_DISMISS_CUES = re.compile(rf"還好|幸好|(?:早就|已經){_DONE_VERB}|不用提|不要提|別提|不用管|結束了|搞定了|弄好了|沒事了")
STATUS = (
    ("parked", re.compile(r"(?:明天|之後|改天|晚點|下次|以後|有空|過幾天|下禮拜|下週|回來)再(?:說|聊|弄|看|處理|講)|"
                          r"先(?:放著|擱著|不管|不弄|緩緩|暫停|不聊|不講|放一邊)")),
    ("done", re.compile(r"(?:搞定|弄好|處理好|解決|做完|完成|寫完|交出去|考完|弄完|修好|結束|交了|報完)了|"
                        r"交了(?:啦|喔|耶|欸|呀|囉)?(?![一-鿿])")),
    ("hush", re.compile(r"(?:永遠|永久|以後都|從此|再也)?(?:別|不要|不准|勿)再?(?:提|問|聊|講)(?:起|及)?|"
                        r"(?:永遠|永久)(?:不要|別|不用)再?(?:提|問|聊|講)|(?:永遠|永久)放著")),
)
LABELS = {"parked": "先放著", "done": "已經結束", "hush": "他說不用你管", "active": "進行中",
          "less": "少提一點", "later": "改期了，時間還沒定"}
FACT_LABELS = {**LABELS, "hush": "他說過別再提", "less": "他說少提一點"}
SOFT = ("less", "later")  # 只當事實給她看，不算「關掉」的話題
_SPLIT = re.compile(r"[^一-鿿A-Za-z0-9]+|(?:今天|明天|昨天|晚上|早上|下午|現在|剛剛|剛才|一下|真的|覺得|那個|這個|"
                    r"什麼|怎麼|可以|應該|還是|因為|所以|但是|然後|一直|好像|有點|其實|已經|我們|你們|他們|自己|"
                    r"事情|東西|問題)|[我你妳他她它在的了是有要想好很也都就跟和啊吧喔呢嗎啦欸耶哦嗯唉哈]")


def strip_markers(text):
    """拿掉系統附加標記（語音轉字提示、桌寵標記），避免流進話題偵測或記憶抽取。"""
    if not isinstance(text, str) or not text:
        return "" if text is None else text
    return _MARKER_RE.sub("", text).strip()


def init(db):
    db.execute("CREATE TABLE IF NOT EXISTS topic_state (channel TEXT NOT NULL, sender TEXT NOT NULL, topic TEXT NOT NULL, "
               "state TEXT NOT NULL, at REAL NOT NULL, until REAL NOT NULL, PRIMARY KEY(channel, sender, topic))")
    db.execute("CREATE TABLE IF NOT EXISTS topic_prev (channel TEXT NOT NULL, sender TEXT NOT NULL, "
               "prompt TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(channel, sender))")
    # 舊列只整理一次：先看有沒有要改的。UPDATE 就算一列都沒改到也會開交易，這裡每次讀都會叫，
    # 沒人提交就一直佔著寫鎖，別的行程和同一條連線上的人都寫不進去。
    old = db.execute("SELECT 1 FROM topic_state WHERE state='cancelled' OR (state!='active' AND until<?) LIMIT 1",
                     (FOREVER / 2,)).fetchone()
    if old is None:
        return
    with contextlib.nullcontext() if db.in_transaction else db:  # 已經在別人的交易裡就跟著他一起提交
        # 以前「先放著／結束」7 天後就過期；還留在表裡的舊列（含已過期還沒被刪的）一律改成不失效。
        db.execute("UPDATE topic_state SET until=? WHERE state!='active' AND until<?", (FOREVER, FOREVER / 2))
        db.execute("UPDATE topic_state SET state='active' WHERE state='cancelled'")  # 以前用字串猜的取消不再算數


# 話題詞頭尾修剪。
# - base：最早的規則，只剝動作字。
# - words（預設）：base 再加「整個詞」的剝除（時間詞＋的、我的／我們的、那趟、終於、總算、全都、我已經…）。
#   不剪單字尾綴（我／你／他／她／全）：會把「練吉他」剪成「練吉」、「我的吉他」剪成「的吉」。
TRIM = "words"
_LEAD_VERBS = r"幫我|幫|查|那個|這個|一個|說|去|來|要|在|考|做|寫|改|買|看|弄|準備|處理|整理|處裡"
_LEAD_BASE = r"算了|決定|打算|乾脆|還是|還好|幸好|幸虧|反正|其實|剛想到|突然想到|忽然想到|想到|突然|忽然|剛"
_TAIL_BASE = (r"還沒(?:改完|做完|寫完|弄完|好)?|改完|做完|寫完|弄完|的事情?|這件事|那件事|那邊都?|這邊都?|"
              r"那趟|這趟|那個|這個|早就|已經|全部|完全|都")
_EDGE = {
    "base": (re.compile(rf"^(?:{_LEAD_BASE}|{_LEAD_VERBS})+"), re.compile(rf"(?:{_TAIL_BASE})+$")),
    "words": (
        re.compile(
            rf"^(?:{_LEAD_BASE}|"
            r"(?:今天|明天|昨天|前天|這週|這禮拜|上週|下週|下禮拜|週末|假日|昨晚|今晚|早上|中午|下午|晚上)的?|"
            r"(?:那|這)(?:台|臺|支|隻|件|場|次|本|雙|張|顆|間|家|趟)|"
            r"(?:我|你|他|她)們?的|"
            r"(?:我|你)(?=幫|去|來|要|在|考|做|寫|改|買|看|弄|準備|處理|整理|打算|決定)|"
            rf"{_LEAD_VERBS})+"
        ),
        re.compile(
            rf"(?:{_TAIL_BASE}|終於|總算(?:過關)?|好不容易|過關|太(?:重|貴|難|煩|累)|全都|"
            r"(?:我|你)(?=已經|早就|都|全都|全部|也|終於|總算))+$"
        ),
    ),
}


def trim(topic):
    """話題詞去掉頭尾的動作字（「去墾丁衝浪」→「墾丁衝浪」、「履歷還沒改完」→「履歷」）；剩不到 2 字就照原樣。"""
    lead, tail = _EDGE.get(TRIM) or _EDGE["words"]
    out = tail.sub("", lead.sub("", topic or ""))
    return out if len(out) >= 2 else (topic or "")


NEAR = 4  # 4 字以上的話題：頭兩字和尾兩字中間最多隔幾個字還算同一件事


def mentions(topic, text):
    """這段話有沒有講到這件事：整個詞出現，或 4 字以上的詞頭兩字後面不遠處接著尾兩字（「墾丁衝浪」↔「在墾丁玩衝浪」）。
    頭尾兩字各自散在不相干的地方（「部門聚餐…期末簡報」）不算。"""
    body = re.sub(r"\s", "", text or "")
    if not topic:
        return False
    if topic in body:
        return True
    if len(topic) < 4:
        return False
    head, tail = topic[:2], topic[-2:]
    start = body.find(head)
    while start >= 0:
        window = body[start + 2:start + 2 + len(topic) - 4 + NEAR + 2]
        if tail in window:
            return True
        start = body.find(head, start + 1)
    return False


def focus(text):
    """一句話的主題（最後一個最長的內容詞塊，2～8 字）；看不出來回空字串。"""
    text = strip_markers(text)
    if not isinstance(text, str):
        return ""
    chunks = [trim(c) for c in _SPLIT.split(text)]
    chunks = [c for c in chunks if 2 <= len(c) <= 8]
    if not chunks:
        return ""
    best = max(len(c) for c in chunks)
    return [c for c in chunks if len(c) == best][-1]


_PREV_TAIL = re.compile(r"(?:又|還|再|一直|終於)?(?:被|給)?(?:退回|退件|退|罵|拒絕|拒|打槍|卡住|卡|延期|刪掉|刪)$")


def _prev_focus(previous):
    """「別提了」「搞定了」沒講是哪件事、改用上一則的主題時，修掉尾巴的狀態變化（「履歷又被退」→「履歷」）。"""
    topic = focus(previous)
    cut = _PREV_TAIL.sub("", topic)
    return cut if len(cut) >= 2 else topic


_VERB_TOPIC = {"考完": "考試", "報完": "報名"}
_KIN = re.compile(r"^(?:我|你|妳|他|她)(?=媽|爸|哥|姐|姊|弟|妹|家|阿嬤|阿公|奶奶|爺爺|外婆|外公|男友|女友|老婆|老公|兒子|女兒)")


def _head_topic(head):
    """狀態詞前面那段的話題詞。words：先整詞修剪（「我的吉他」→「吉他」）再拿掉前後的語氣詞，
    「我媽健檢」這種親屬開頭的保留「我」（不剪成「媽健檢」）。base：只照前後語氣詞修剪，不先整詞修剪。"""
    if TRIM == "base":
        return trim(_bare_topic(head))
    pre = trim(head)
    topic = trim(_bare_topic(pre))
    if topic and _KIN.match(pre) and topic == pre[1:]:
        return pre
    return topic


# 標記不再照時間失效，記錯的話題詞（句子碎片）也會一直留著，所以收進來之前先擋掉明顯不是話題的詞。
# 沒擋的時候抓到的多半是碎片，例如「那我應該」「現在是」。
_LEAD = re.compile(r"^(?:對了|然後|還有|那個|就是|其實|欸|啊|喔|嗯|好啦|好|所以|我就說了?|我說了?|跟你說了?|說了|都說了?)+")
_TAIL = re.compile(r"(?:的事情?|這件事|那件事|了|啦|喔|嘛|啊|吧|欸|耶|哦|好嗎|好不好|拜託)+$")
_NOT_TOPIC = {"這個", "那個", "這件事", "那件事", "這些", "那些", "什麼", "為什麼", "怎麼", "我們", "你們", "他們",
              "自己", "東西", "事情", "一下", "太多", "那麼多", "這麼多", "了啦", "我啦", "我了"}


def _bare_topic(raw):
    topic = _TAIL.sub("", _LEAD.sub("", raw or "").strip()).strip()
    topic = re.sub(r"^(?:我|你|妳|他)(?=.{2,})", "", topic)  # 「我吃藥」→「吃藥」
    if len(topic) < 2 or topic in _NOT_TOPIC or topic.startswith(("是不是", "要不要", "可不可以")):
        return ""
    return topic


_NOT_TOPIC_CHARS = re.compile(r"[^一-鿿A-Za-z0-9]|也|就|是|更|讓|應該|還沒|那我|這也")
_PRONOUN = re.compile(r"[我你妳]|^[他她]")  # 「吉他」「其他」裡的他不算
_FUNC_HEAD = re.compile(r"^(?:給|讓|把|被|跟|和|對|從|在|到|用)")


def _plausible(topic):
    """話題詞像不像一件事：2～8 字、沒有標點／空白、不含虛詞或代名詞（「我媽健檢」這種親屬開頭的可以）。"""
    if not isinstance(topic, str) or not 2 <= len(topic) <= 8:
        return False
    if _NOT_TOPIC_CHARS.search(topic) or _FUNC_HEAD.match(topic):
        return False
    rest = topic[1:] if _KIN.match(topic) else topic
    return not _PRONOUN.search(rest)


def _detect_full(text, previous=""):
    """內部版偵測：[(topic, state, permanent)]。保留句末與分句標點，問句不誤判，長訊息看前後文。"""
    body = strip_markers(text)
    previous = strip_markers(previous)
    if not isinstance(body, str) or not body.strip() or body.startswith(("/", "\x01")):
        return []
    if _is_quote(body):
        return []
    max_chars = line_memcheck.number("topic_max_chars")
    sentences = re.findall(r"[^。！？!?\n]+[。！？!?]*", body)
    if len(body) > max_chars:  # 很長的訊息：只看有狀態詞的句子（中段講到的「先放著」也看得到）
        sentences = [s for s in sentences if any(p.search(s) for _, p in STATUS)]
    found = []
    for sent in sentences:
        clauses = re.findall(r"[^，,、]+[，,、。！？!?]*", sent) or [sent]
        matched_sent = False
        deferred = None
        for idx, raw_clause in enumerate(clauses):
            clause_trim = raw_clause.strip()
            clause = re.sub(r"[，,、。！？!?]+$", "", clause_trim).strip()
            if _unreal(clause):
                break  # 「如果露營結束了，…」：這句從這裡起都是假設
            soft = _soft(clause, "".join(clauses[idx + 1:])) if clause and not re.search(r"[？?]$|嗎$", clause_trim) else None
            if soft:
                if all(soft[0] != t for t, _, _ in found):
                    found.append((*soft, False))
                continue
            if not clause or _ASK.search(clause_trim):
                continue
            for state, pattern in STATUS:
                match = pattern.search(clause)
                if not match:
                    continue
                after_tail = clause_trim[match.end():match.end() + 4]
                if re.search(r"^(?:嗎|呢|沒|嘛)[？?]?$", after_tail):
                    continue
                last_head = re.sub(r"[，,、。！？!?]+$", "", raw_clause[:match.start()]).strip()
                prefix_parts = [*clauses[:idx], raw_clause[:match.start()]]
                head_text = re.sub(r"[，,、]+$", "", "".join(prefix_parts)).strip()
                topic = (
                    (_head_topic(last_head) if 2 <= len(last_head) <= 24 else "")
                    or focus(last_head)
                )
                if not last_head and not topic and idx + 1 < len(clauses):
                    if deferred is None:
                        deferred = (raw_clause, clause, match, state, head_text)
                    break  # 先讓後面的具體子句（如「弄好了，展覽的事先放著」）有機會先命中
                if not topic:
                    topic = trim(focus(head_text))
                topic = topic or focus(clause[match.end():]) or _prev_focus(previous)
                topic = topic or _VERB_TOPIC.get(match.group()[:2], "")  # 「考完了」沒講是哪一科：記成「考試」
                if topic and _plausible(topic) and all(topic != t for t, _, _ in found):
                    perm = state == "hush" and bool(_PERM_HUSH.search(sent))
                    found.append((topic, state, perm))
                matched_sent = True
                break
            if matched_sent:
                break
        if not matched_sent and deferred is not None:
            raw_clause, clause, match, state, head_text = deferred
            topic = focus(head_text) or focus(clause[match.end():]) or _prev_focus(previous)
            topic = topic or _VERB_TOPIC.get(match.group()[:2], "")
            if topic and _plausible(topic) and all(topic != t for t, _, _ in found):
                perm = state == "hush" and bool(_PERM_HUSH.search(sent))
                found.append((topic, state, perm))
    return found


def detect(text, previous=""):
    """他這一則講到的話題狀態：[(topic, state)]。問句（「搞定了嗎」「搞定了？」）不算。"""
    return [(t, s) for t, s, _ in _detect_full(text, previous)]


_LESS_VERB = r"少(?:再|跟我|和我|對我|在我面前)*(?:聊(?!天)|談|講|提(?![醒供升高出議款案示早到過]|前(?![女男任夫妻公老世同主上])))(?:起|到)?"
_LESS_LEAD = (r"(?:以後|之後|拜託|麻煩|請|你|妳|可以|可不可以|能不能|盡量|儘量|最好|先|最近|這陣子|這幾天|那|就|欸|對了|然後|還有|"
              r"我們|希望|幫我|[ 　])*")
_LESS_A = re.compile(rf"^{_LESS_LEAD}{_LESS_VERB}(?:一點|一些|點)?(?P<t>.+)$")
_LESS_B = re.compile(rf"^(?P<t>.{{2,14}}?)(?:的事情?|這件事)?(?:你|妳|就|以後|可以|盡量|儘量|最好|請|先)*{_LESS_VERB}"
                     r"(?:(?:一點|一些|點|一下)(?:啦|吧|喔|哦|嘛|好嗎|好不好)*|(?:啦|吧))$")
_NOT_LESS = re.compile(r"^(?:一點|一下|點|幹話|廢話|話|[一兩二三幾]句|這些|那些|這種|那種)")
_MOVED = re.compile(r"改期|延期|延後|順延")
_UNDATED = re.compile(r"(?:還沒|還未|尚未|沒|未)(?:有)?(?:決定|確定|敲定|喬好|定|訂)|待定|不(?:確定|知道)(?:要)?(?:改到|延到)?(?:什麼時候|哪天|時間|日期)")
_DATED = re.compile(r"(?:改|延|順延|改期|延期|延後|定|訂|排|敲定|喬)(?:到|在|成)|(?:敲定|喬好|確定|定好|訂好|定|訂)了")
_TALK_OK = re.compile(r"可以(?:再|開始)?(?:提|聊|講|談|說)(?:起|到)?(?:了|啦|囉)?")
# 假設、劇本：這句從這裡開始都不是真的發生。排除：重要是／主要是、例如果汁、他說的話／我的話
_HYPO = re.compile(r"(?<![例不])如果(?![汁凍醬斷然])|假如|假設|假使|倘若|(?<![重主])要是|萬一|(?<![說講你妳我他她們真])(?<!可以)(?<!方便)的話(?!題)")
_STORY = re.compile(r"(?:劇本|小說|故事|台詞)(?:裡|中|：|:)")
_WISH = re.compile(r"就好|多好")
_QUOTED = re.compile(r"^[「『“\"]([^」』”\"]*)")


def _unreal(clause):
    """這個子句起是不是假設或劇本。希望的口氣（「如果你別再半夜放音樂就好了」）是真的在拜託她，不算。"""
    return bool(_STORY.search(clause) or (_HYPO.search(clause) and not _WISH.search(clause)))


def _is_quote(body):
    """整則以引號開頭、狀態詞在引號裡：在講這句話本身，不是發生了什麼。「露營」結束了（只框名稱）照算。"""
    match = _QUOTED.match(body)
    inside = match.group(1) if match else ""
    return bool(inside) and (any(p.search(inside) for _, p in STATUS) or bool(_LESS_A.match(inside)))


def _soft(clause, rest):
    """這個子句是不是「少提 X」或「X 改期了，時間還沒定」：(topic, state) 或 None。rest＝同一句裡它後面的話。"""
    match = _LESS_A.match(clause) or _LESS_B.match(clause)
    if match and not _NOT_LESS.match(match.group("t")):
        topic = _head_topic(match.group("t"))
        return (topic, "less") if topic and _plausible(topic) else None
    match = _MOVED.search(clause)
    if match and not _DATED.search(clause) and _UNDATED.search(clause[match.end():] + rest):
        topic = _head_topic(clause[:match.start()]) or focus(clause[:match.start()])
        return (topic, "later") if topic and _plausible(topic) else None
    return None


def _talkable(db, sender, body):
    """「以後可以聊 X 了」：回要回到進行中的話題。講的是短名（考試↔期中考試）時，只有對到唯一一件才算；
    對到好幾件就都不動，她在【話題現況】看得到那幾件，自己問他。"""
    names = [t for (t,) in db.execute("SELECT topic FROM topic_state WHERE channel=? AND sender=? AND state!='active'",
                                      (CHANNEL, sender)).fetchall()]
    try:
        names += [t for (t,) in db.execute("SELECT topic FROM hush_topics WHERE channel=? AND sender=?",
                                           (CHANNEL, sender)).fetchall() if t not in names]
    except Exception:  # noqa: BLE001  # 沒有這張表
        pass
    out = []
    for clause in re.findall(r"[^，,、。！？!?；;\n]+", body or ""):
        match = _TALK_OK.search(clause)
        if not match or _INVITE_NO.search(clause) or _unreal(clause):
            continue
        hits = [t for t in names if mentions(t, clause)]
        if not hits:
            said = _head_topic(clause[match.end():]) or _head_topic(re.sub(r"(?:以後|之後|現在)$", "", clause[:match.start()]))
            hits = [t for t in names if len(said) >= 2 and said in t]
            hits = hits if len(hits) == 1 else []
        out += [t for t in hits if t not in out]
    return out


def last_prompt(db, sender):
    try:
        row = db.execute("SELECT prompt FROM topic_prev WHERE channel=? AND sender=?", (CHANNEL, sender)).fetchone()
        return row[0] if row else ""
    except Exception:  # noqa: BLE001
        return ""


def _is_reopen(body, topic):
    """講到 topic 的那個子句裡有狀態變化詞（被退回、還沒、又要、卡住…），而且同一子句沒說已經結束，才算重開。"""
    for clause in re.findall(r"[^，,、。！？!?；;\n]+", body or ""):
        if not mentions(topic, clause):
            continue
        if _REOPEN_CUES.search(clause) and not _DISMISS_CUES.search(clause):
            return True
    return False


def _is_invite(body, topic):
    """講到 topic 的那個子句裡，他明確邀請聊這件事（不是拒絕、不是抱怨）才算。"""
    for clause in re.findall(r"[^，,、。！？!?；;\n]+", body or ""):
        if mentions(topic, clause) and _INVITE.search(clause) and not _INVITE_NO.search(clause):
            return True
    return False


def put(db, sender, topic, state, now=None):
    """她記下的話題狀態（xl_sort）：parked 先放著、done 有結果、active 他又提起（同名的「別提」也一起解除）。回記下的名字。"""
    topic = " ".join(str(topic or "").split())[:40]
    if not topic or state not in ("parked", "done", "active"):
        return ""
    now = now or time.time()
    init(db)
    with db:
        if state == "active":
            return topic if _reopen(db, sender, topic, now) else ""
        db.execute("INSERT OR REPLACE INTO topic_state (channel, sender, topic, state, at, until) VALUES (?, ?, ?, ?, ?, ?)",
                   (CHANNEL, sender, topic, state, now, FOREVER))
    return topic


def _reopen(db, sender, topic, now):
    """這件事回到進行中（列保留，不刪）。
    同名的「不用管」清單（line_cooldown）也一起拿掉，不然 closed() 還是會擋。"""
    hit = db.execute("UPDATE topic_state SET state='active', at=?, until=? WHERE channel=? AND sender=? AND topic=?",
                     (now, FOREVER, CHANNEL, sender, topic)).rowcount
    try:
        hit += db.execute("DELETE FROM hush_topics WHERE channel=? AND sender=? AND topic=?",
                          (CHANNEL, sender, topic)).rowcount
    except Exception:  # noqa: BLE001  # 沒有「不用管」清單就只改話題狀態
        pass
    return hit


def observe(db, sender, text, previous="", now=None):
    """看他這一則：記下新的狀態；只有明確重提／卡住時才把非 hush 話題翻回進行中。"""
    now = now or time.time()
    init(db)
    cleaned = strip_markers(text)
    prev = strip_markers(previous) or last_prompt(db, sender)
    full = _detect_full(cleaned, prev)
    found = [(t, s) for t, s, _ in full]
    body = re.sub(r"\s", "", cleaned or "")
    with db:
        had = dict(db.execute("SELECT topic, state FROM topic_state WHERE channel=? AND sender=?", (CHANNEL, sender)))
        for topic, state, _perm in full:  # 不照時間失效：until 一律 FOREVER
            if (state == "less" and had.get(topic, "active") not in ("active", *SOFT)) or (
                    state == "later" and had.get(topic) == "less"):
                continue  # 已經結束／不提的事不因為「少提」又打開；他要少提的事改了期還是少提
            db.execute("INSERT OR REPLACE INTO topic_state VALUES (?, ?, ?, ?, ?, ?)",
                       (CHANNEL, sender, topic, state, now, FOREVER))
        named = {t for t, _ in found}
        for topic, cur_state in db.execute(
            "SELECT topic, state FROM topic_state WHERE channel=? AND sender=? AND state!='active'",
            (CHANNEL, sender),
        ).fetchall():
            if cur_state in SOFT:  # 少提：只有他說可以聊了才解除（下面）；改期未定：說了新時間就不是未定
                if cur_state == "later" and topic not in named and mentions(topic, body) \
                        and _DATED.search(body) and not _UNDATED.search(body) and not _unreal(body):
                    _reopen(db, sender, topic, now)
                continue
            if cur_state == "hush":
                if topic not in named and _is_invite(body, topic):  # 他明確邀請才解除
                    _reopen(db, sender, topic, now)
                continue
            if mentions(topic, body) and topic not in named and _is_reopen(body, topic):
                db.execute("UPDATE topic_state SET state='active', at=? WHERE channel=? AND sender=? AND topic=?",
                           (now, CHANNEL, sender, topic))
        for topic in _talkable(db, sender, body):
            if topic not in named:
                _reopen(db, sender, topic, now)
        try:  # 「不用管」清單裡的事，他明確邀請聊也解除
            for (topic,) in db.execute("SELECT topic FROM hush_topics WHERE channel=? AND sender=?",
                                       (CHANNEL, sender)).fetchall():
                if topic not in named and _is_invite(body, topic):
                    db.execute("DELETE FROM hush_topics WHERE channel=? AND sender=? AND topic=?",
                               (CHANNEL, sender, topic))
        except Exception:  # noqa: BLE001  # 沒有這張表
            pass
        # 以前這裡會刪掉過期（7 天）和超過 30 筆的舊列，現在不刪（不模擬遺忘）；帶進上下文的上限見 NOTE_MAX。
        if cleaned and not cleaned.startswith(("/", "\x01")):
            db.execute("INSERT OR REPLACE INTO topic_prev VALUES (?, ?, ?, ?)",
                       (CHANNEL, sender, cleaned[:500], now))
    return found


def closed(db, sender, now=None):
    """不是進行中的事：[(topic, state)]，最新的在前；含 line_cooldown 的「不用管」清單（state＝hush）。"""
    init(db)
    rows = db.execute("SELECT topic, state FROM topic_state WHERE channel=? AND sender=? "
                      "AND state NOT IN ('active','less','later') ORDER BY at DESC", (CHANNEL, sender)).fetchall()
    out = [(row[0], row[1]) for row in rows]
    try:
        out += [(topic, "hush") for topic, _ in line_cooldown.active(db, sender, now)
                if all(topic != t for t, _ in out)]
    except Exception:  # noqa: BLE001 - 清單壞了就只看話題狀態
        pass
    return out


def blocks(db, sender, text, now=None):
    """給主動訊息／每月回顧共用的話題檢查：命中任何已結束／先放著／不用管的話題時回傳該話題字。"""
    if not isinstance(text, str) or not text:
        return ""
    body = re.sub(r"\s", "", text)
    try:
        return next((topic for topic, _ in closed(db, sender, now) if mentions(topic, body)), "")
    except Exception:  # noqa: BLE001
        return ""


def fact_lines(db, senders, now=None):
    """聊天時她看得到的話題現況，一種狀態一行、最多 FACT_MAX 件。只是他說過的事，不擋她講。
    他各入口（LINE、Discord）合起來看，同一件事以最新的為準；【他說過別提的】已經有的不重複。只讀，不建表。"""
    if not GATE or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='topic_state'").fetchone():
        return []
    latest = {}
    for sender in dict.fromkeys(s for s in senders or () if s):
        for topic, state, at in db.execute(
                "SELECT topic, state, at FROM topic_state WHERE channel=? AND sender=?", (CHANNEL, sender)):
            if topic not in latest or at > latest[topic][1]:
                latest[topic] = (state, at)
    shown = {row[0] for row in line_cooldown.facts(db, senders, now)}
    items = [(t, s, at) for t, (s, at) in latest.items() if s in FACT_LABELS and s != "active"
             and not (s == "hush" and t in shown)]
    items.sort(key=lambda i: (i[1] not in SOFT, -i[2]))
    groups = {}
    for topic, state, at in items[:FACT_MAX]:
        groups.setdefault(state, []).append(f"{topic}（{time.strftime('%m/%d', time.localtime(at))}）")
    return [f"・{FACT_LABELS[state]}：{'、'.join(names)}" for state, names in groups.items()]


_CONT_PREFIX = re.compile(r"^(?:所以|然後|後來|結果|可是|但是|不過|對了|那時候|那時|還有呢|怎麼樣|如何|他呢|她呢|那個|這個|那|這|它)")
_BULLET_PREFIX = re.compile(
    r"^(\s*(?:[-*•‧・]\s*(?:\d{4}[-/]\d{2}[-/]\d{2}(?:\s*摘要)?[:：]\s*|\d{1,2}/\d{1,2}(?:\s+\d{2}:\d{2})?\s*你[:：]\s*)?))"
)


# 核心記憶的「身分／長期事實」句（職業、公司、住處、名字、喜好）：碰到先放著／結束的話題也保留，
# 只有句子同時在講那件事的進度、時間、狀態時才拿掉。「不用你管」（hush）的話題照樣整句拿掉。
# 「是」只認身分句型（是店長、是台南人、是做軟體的），不認「工作是下週要交的那份」。
_ROLE = (r"師|員|生|家|者|工|手|長|官|商|醫|匠|人|族|迷|控|同學|同事|朋友|老闆|主管|經理|總監|"
         r"上班族|自由業|公務員|軍人|警察|護士|學生")
_PROFILE = re.compile(
    rf"是(?:一?(?:個|位|名))?[^，,。；;！!？?]{{0,8}}?(?:{_ROLE})(?![一-鿿])|是做.{{1,8}}?的|"
    r"住|叫|姓|名字|生日|喜歡|討厭|過敏|老家|出生|職業|擔任|從事|"
    r"在(?!做|弄|忙|趕|改|寫|處理|準備).{1,8}?(?:工作|上班|任職|讀書|念書|就讀|教)|(?<![在正要])做(?![那這完])[^，,。；;！!？?]{1,6}?(?:工作|業)(?![一-鿿])|"
    r"養了|家裡有|習慣|個性|擅長|單身|結婚|老婆|老公|小孩"
)
_EVENT = re.compile(
    r"今天|明天|昨天|最近|這週|下週|上週|這禮拜|下禮拜|週末|正在|準備|還沒|快要|打算|計畫|要去|要做|要改|要交|"
    r"延期|截止|進度|專案|面試|考試|報告|搞定|弄完|做完|完成|交了|卡住|退回|被|擔心|煩惱|壓力|處理|安排|預約|"
    r"那件事|這件事|\d{1,2}[/月]\d{1,2}"
)
def _profile_hit(body, topic):
    """這句有沒有身分／長期事實句型；比對到的那段整個落在話題詞裡面的不算。"""
    spans = [(m.start(), m.end()) for m in re.finditer(re.escape(topic), body)] if topic else []
    pos = 0
    while True:
        m = _PROFILE.search(body, pos)
        if not m:
            return False
        if not any(a <= m.start() and m.end() <= b for a, b in spans):
            return True
        pos = m.start() + 1


PLACEHOLDER = "（略）"  # 歷史裡整則被濾空的使用者／夥伴訊息留這個，前後輪次結構不變


class Gate:
    """

    fresh：上一輪或這一輪才剛結束／放著的話題。這一輪他很可能還在接著聊（「對啊所以我超開心」），
    送出前檢查、話題附註先不擋；歷史裡「結束那一則」和之後的回覆也先不擋，下一輪才開始擋。
    just：fresh 裡面這一輪才結束的（「搞定了」指的是上一則講的事，上一則要留著她才看得懂）。"""

    def __init__(self, items, prompt="", previous="", fresh=(), just=()):
        clean_prompt = strip_markers(prompt or "")
        self.items = [(t, s) for t, s in items if not mentions(t, clean_prompt)]  # 他這一則自己提到的不擋
        self.prompt, self.previous = clean_prompt, strip_markers(previous or "")
        hush = {t for t, s in self.items if s == "hush"}
        self.fresh = {t for t in (fresh or ()) if t not in hush}
        self.just = {t for t in (just or ()) if t in self.fresh}

    def query(self, previous=None):
        """撈記憶用的查詢：只用最新一句；太短（<=6字）或明顯承接上一句時才帶上一句。"""
        text = self.prompt.strip()
        previous = strip_markers(previous) if isinstance(previous, str) and previous.strip() else self.previous
        compact = re.sub(r"\W", "", text)
        if previous and (len(compact) <= 6 or _CONT_PREFIX.match(text)):
            return previous + "\n" + text
        return text

    def blocks(self, line):
        body = re.sub(r"\s", "", line or "")
        return next((t for t, _ in self.items if mentions(t, body)), "")

    def _drop_topic(self, sentence, skip=()):
        """這一句要不要拿掉：hush 話題提到就拿掉；其他話題拿掉，除非這句是不帶進度／時間的身分事實。"""
        body = re.sub(r"\s", "", sentence or "")
        for topic, state in self.items:
            if topic in skip or not mentions(topic, body):
                continue
            if state == "hush":
                return topic
            # 身分句型用原句比對（「他在台積電工作。」的「工作」本身就是句型的一部分），
            # 只有整段都落在話題詞裡面的才不算（「生日派對」裡的「生日」）；判斷事件時才拿掉話題詞本身。
            if _profile_hit(body, topic) and not _EVENT.search(body.replace(topic, "")):
                continue
            return topic
        return ""

    def _strip_sentences(self, text, skip=()):
        """逐句過濾：拿掉命中關閉話題的句子，留下同一行或同一段裡其他不相關的句子。"""
        if not self.items or not isinstance(text, str) or not text:
            return text
        m_pre = _BULLET_PREFIX.match(text)
        prefix = m_pre.group(1) if m_pre else ""
        body = text[len(prefix):] if prefix else text
        sents = re.findall(r"[^。！？；!?\n]+[。！？；!?]*", body)
        if len(sents) <= 1:
            return "" if self._drop_topic(body, skip) else text
        kept = [s for s in sents if not self._drop_topic(s, skip)]
        if not kept:
            return ""
        if len(kept) == len(sents):
            return text
        return (prefix + "".join(kept).lstrip()).strip()

    def filter(self, text, skip=()):
        """逐句／逐行拿掉碰到非進行中話題的內容；標題底下沒東西了就連標題一起拿掉。"""
        if not self.items or not isinstance(text, str) or not text:
            return text
        out, dropped = [], 0
        for line in text.split("\n"):
            if line.startswith(("【", "## ")) or not line.strip():
                out.append(line)
                continue
            if self.blocks(line):
                cleaned = self._strip_sentences(line, skip)
                if cleaned:
                    out.append(cleaned)
                    if cleaned != line:
                        dropped += 1
                else:
                    dropped += 1
            else:
                out.append(line)
        if not dropped:
            return text
        kept = []
        for index, line in enumerate(out):
            if line.startswith(("【", "## ")):
                rest = next((x for x in out[index + 1:] if x.strip()), "")
                if not rest or rest.startswith(("【", "## ")):
                    continue
            kept.append(line)
        return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()

    def filter_messages(self, messages):
        """過濾歷史對話與摘要（不動最後一則當前使用者訊息）。
        剛結束的話題（fresh）：他上一則就是結束那一則（或這一則的「搞定了」指的就是上一則），
        從上一則開始的歷史先不擋；使用者／夥伴的訊息整則被濾空時留佔位，不刪掉那一輪。"""
        if not self.items or not messages or len(messages) <= 1:
            return list(messages)
        start = self._grace_start(messages)
        out = []
        for index, msg in enumerate(messages[:-1]):
            content = msg.get("content")
            if not isinstance(content, str):
                out.append(msg)
                continue
            role = msg.get("role")
            # 寬限輪裡最上方的摘要（位置在寬限起點之前）也先不擋剛結束的話題，下一輪才擋
            skip = self.fresh if index >= start or (role == "system" and start < len(messages) - 1) else ()
            if role == "system":
                cleaned = self.filter(content, skip)
            else:
                cleaned = self._filter_turn_text(content, skip)
            if cleaned and cleaned.strip():
                out.append(msg if cleaned == content else {**msg, "content": cleaned})
            elif role in ("user", "assistant"):
                out.append({**msg, "content": PLACEHOLDER})
        out.append(messages[-1])
        return out

    def _grace_start(self, messages):
        """歷史從哪一則開始不擋 fresh 話題：上一則使用者訊息講到 fresh 話題，而且它自己就在說結束／放著，
        或那件事是這一輪才結束的。都不是就回最後一則（全部照常擋）。"""
        last = len(messages) - 1
        if not self.fresh:
            return last
        for index in range(last - 1, -1, -1):
            msg = messages[index]
            if msg.get("role") != "user":
                continue
            content = msg.get("content") if isinstance(msg.get("content"), str) else ""
            body = re.sub(r"\s", "", strip_markers(content))
            hit = [t for t in self.fresh if mentions(t, body)]
            if hit and (self.just.intersection(hit) or any(p.search(body) for _, p in STATUS)):
                return index
            return last
        return last

    def _filter_turn_text(self, content, skip=()):
        paras = []
        for para in content.split("\n"):
            if not para.strip():
                paras.append(para)
                continue
            cleaned = self._strip_sentences(para, skip)
            if cleaned:
                paras.append(cleaned)
        return re.sub(r"\n{3,}", "\n\n", "\n".join(paras)).strip()

    def note(self):
        items = [(t, s) for t, s in self.items if t not in self.fresh]
        if not items:
            return ""
        groups = {}
        for topic, state in items[:NOTE_MAX]:
            groups.setdefault(state, []).append(topic)
        parts = [f"{LABELS[s]}：{'、'.join(groups[s])}" for s in ("parked", "done", "hush") if s in groups]
        return ("【話題狀態】" + "；".join(parts)
                + "。這些是他說先不提或已經結束的，他自己提起時就照常聊。")


def gate(db, sender, prompt, previous="", now=None):
    """設定開著時：看完他這一則、回傳這一輪的 Gate；關著回 None。
    上一則（topic_prev.at）之後才結束／放著的話題標成 fresh。"""
    if not GATE:
        return None
    now = now or time.time()
    init(db)
    row = db.execute("SELECT at FROM topic_prev WHERE channel=? AND sender=?", (CHANNEL, sender)).fetchone()
    since = row[0] if row else now
    just = [t for t, s in observe(db, sender, prompt, previous, now) if s in ("done", "parked")]
    rows = db.execute(
        "SELECT topic FROM topic_state WHERE channel=? AND sender=? AND state IN ('done','parked') AND at>=?",
        (CHANNEL, sender, min(since, now))).fetchall()
    return Gate(closed(db, sender, now), prompt, previous, fresh=[r[0] for r in rows] + just, just=just)


def panel_state(db, sender, now=None):
    now = now or time.time()
    init(db)
    rows = db.execute("SELECT topic, state, until FROM topic_state WHERE channel=? AND sender=? "
                      "AND (state!='active' OR at>?) ORDER BY at DESC",
                      (CHANNEL, sender, now - PANEL_ACTIVE_DAYS * DAY)).fetchall()
    return [{"topic": row[0], "key": row[1], "state": LABELS.get(row[1], row[1]),
             "left": "永久" if row[2] >= FOREVER / 2 else max(1, int((row[2] - now + DAY - 1) // DAY))}
            for row in rows]


def release(db, sender, topic, now=None):
    """設定頁「解除」：只把這一件事改回進行中（永久不提也是）。"""
    if not isinstance(topic, str) or not topic.strip() or len(topic) > 40:
        return "要解除哪件事？"
    now = now or time.time()
    init(db)
    with db:
        row = db.execute("SELECT state FROM topic_state WHERE channel=? AND sender=? AND topic=?",
                         (CHANNEL, sender, topic)).fetchone()
        if not row or row[0] == "active":
            return "清單裡沒有這件事，或它本來就是進行中。"
        _reopen(db, sender, topic, now)
    return f"「{topic}」解除了：他之後提起，{HER}會照常接著聊；記憶裡跟它有關的事也會帶回來。"
