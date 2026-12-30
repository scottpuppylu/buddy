"""一份相對時間解析：句子裡的時間詞 → 日期範圍 (開始, 結束, 說明)。

以前三份：line_context.time_window（查詢時間窗）、line_ownlife._window（她自己的生活查哪幾天）、
line_memcheck.absolutize（寫入時把相對時間換成日期）。前兩份現在都呼叫這裡的 parse。
absolutize 是寫入時改寫文字（要往未來算），合約不同，保留它自己的替換；
但只往回看的模糊說法（前幾天、前陣子、半個月前）改用這裡的範圍補「（約…）」。

抄誰：JioNLP（Apache-2.0，https://github.com/dongrixinyu/JioNLP）time_parser 的規則表思路——
模糊時間詞給範圍不給單一天（「前幾天」「月初」「去年夏天」「中秋節」「兩個禮拜前」）；只抄規則表，不裝套件。
農曆節日不另算曆法：2020–2030 的國曆日期寫成表，表外的年份不認。

範圍一律是 [開始, 結束)（秒）；週一開始算一週。
判斷順序：明確的說法（日期、昨天、前天、上週…）→ 有「去年／上個月」前綴的 →
上個月／這個月 → 今天 → 最後才是方向不明的（單講「月初／月底」、節日、季節、「禮拜天」「11號」）。
方向不明的只在「真的在問過去」時才算（_tense）：「你昨天看到的那部聖誕節影片」是昨天、「聖誕節你要幹嘛？」不開窗、
「一號餐」「5 號電池」「聖誕樹」不是日期。拿不準就不開：不開＝查全部，開錯＝查錯那幾天、變成「查無紀錄」。
這不是擋她說話，只是決定要不要只撈那幾天；不算時會記 guard_events（TIME_VAGUE_NO_ASK，只記筆數）。
"""
from __future__ import annotations

import datetime
import re
import time

import line_cn_num

DAY = 86400
WDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_NUM = r"[一二兩三四五六七八九十廿卅\d]{1,3}"

# 「今天」要配回想的說法才算；ASK 只給「前陣子」用（本來就是過去，問句就算）
RECALL_CUE = re.compile(r"記得|記不記得|忘了|聊(?:了|過)?(?:什麼|啥|些什麼)|說(?:了|過)?(?:什麼|啥|些什麼)|講(?:了|過)?(?:什麼|啥)"
                        r"|提過|說過|講過|聊過|的事嗎|發生(?:了)?什麼")
ASK = re.compile(r"[嗎呢？?]|什麼|甚麼|啥|哪|怎麼|如何|多少")

# 農曆節日的國曆日期（春節＝正月初一；中秋＝八月十五）
LUNAR_NEW_YEAR = {2020: (1, 25), 2021: (2, 12), 2022: (2, 1), 2023: (1, 22), 2024: (2, 10), 2025: (1, 29),
                  2026: (2, 17), 2027: (2, 6), 2028: (1, 26), 2029: (2, 13), 2030: (2, 3)}
MID_AUTUMN = {2020: (10, 1), 2021: (9, 21), 2022: (9, 10), 2023: (9, 29), 2024: (9, 17), 2025: (10, 6),
              2026: (9, 25), 2027: (9, 15), 2028: (10, 3), 2029: (9, 22), 2030: (9, 12)}
SEASONS = {"春天": ((3, 1), 3), "夏天": ((6, 1), 3), "秋天": ((9, 1), 3), "冬天": ((12, 1), 3),
           "暑假": ((7, 1), 2), "寒假": ((1, 15), 1)}


def sec(ts):
    """秒或毫秒時間戳統一轉成秒（避免 Windows time.localtime 對毫秒拋 OSError）。"""
    if not ts:
        return 0.0
    val = float(ts)
    return val / 1000.0 if val > 1e11 else val


def day_start(ts):
    return time.mktime(time.strptime(time.strftime("%Y-%m-%d", time.localtime(sec(ts))), "%Y-%m-%d"))


def months_ago(now, months):
    """now 往前 N 個月那天的 00:00；那個月沒有這一天就落在月底。"""
    base = time.localtime(now)
    total = base.tm_year * 12 + base.tm_mon - 1 - months
    year, month = divmod(total, 12)
    month += 1
    for dom in range(base.tm_mday, 27, -1):
        ts = time.mktime((year, month, dom, 0, 0, 0, 0, 0, -1))
        if time.localtime(ts).tm_mon == month:
            return ts
    return time.mktime((year, month, min(base.tm_mday, 28), 0, 0, 0, 0, 0, -1))


def month_span(now, back, label):
    """往前 back 個月的整個月份。"""
    base = time.localtime(now)
    total = base.tm_year * 12 + base.tm_mon - 1 - back
    year, month = divmod(total, 12)
    start = time.mktime((year, month + 1, 1, 0, 0, 0, 0, 0, -1))
    ny, nm = divmod(total + 1, 12)
    end = time.mktime((ny, nm + 1, 1, 0, 0, 0, 0, 0, -1))
    return start, end, label


def last_month(now):
    year, month = time.localtime(now)[:2]
    first_this = time.mktime((year, month, 1, 0, 0, 0, 0, 0, -1))
    year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return time.mktime((year, month, 1, 0, 0, 0, 0, 0, -1)), first_this, "上個月"


# 台灣日期：「11月3日」「2025年11月3日」「民國113年11月18日」「2024/12/25」照算；
# 「1/2」「9/10」只有像日期時才算；「12月3次」「1月2個禮拜」「12月300元」後面接數量詞不算日期。
_ROC_DATE = re.compile(r"民國\s*(\d{2,3})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日號]?")
_ROC_SLASH = re.compile(r"民國\s*(\d{2,3})\s*/\s*(\d{1,2})\s*/\s*(\d{1,2})(?!\d)")
_MONTH_DATE = re.compile(r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})(\s*[日號])?")
_MONTH_UNIT_AFTER = re.compile(
    r"^(?:\d|\s*(?:次|個|週|周|禮拜|星期|天|年|小時|分鐘|分|秒|倍|杯|碗|份|塊|片|成|元|萬|千|百|人|位|家|間|台|臺|輛|支|隻|條|張|本|首|部|篇|場|趟|回|遍|輪|步|層|樓|點|%|％))"
)
_YEAR_DATE = re.compile(r"(?<!\d)(\d{4})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{1,2})(?!\d)")
_SLASH_DATE = re.compile(r"(?<![\d/.])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/.])")
_NOT_DATE_AFTER = re.compile(r"\s*(?:的|分|倍|杯|碗|份|個|塊|片|成|%|％|左右|以上|以下|而已|比)")
_NOT_DATE_BEFORE = re.compile(r"(?:給|吃了|喝了|剩|剩下|佔|占|約|大約|大概|率|只有|打|評分|比例|機率|分數)\s*$")
_DATE_AT_END = re.compile(r"(?:是|在|於|到|從|那天|當天)\s*$")


def dates(text):
    """文字裡像日期的 (年或 None, 月, 日)，照出現順序。"""
    found = []
    taken = []
    for pat in (_ROC_DATE, _ROC_SLASH):
        for m in pat.finditer(text):
            found.append((m.start(), int(m[1]) + 1911, int(m[2]), int(m[3])))
            taken.append(range(m.start(), m.end()))
    for m in _MONTH_DATE.finditer(text):
        if any(m.start() in r for r in taken):
            continue
        if not m[4] and _MONTH_UNIT_AFTER.match(text[m.end():]):
            continue
        found.append((m.start(), int(m[1]) if m[1] else None, int(m[2]), int(m[3])))
        taken.append(range(m.start(), m.end()))
    for m in _YEAR_DATE.finditer(text):
        if any(m.start() in r for r in taken):
            continue
        found.append((m.start(), int(m[1]), int(m[2]), int(m[3])))
        taken.append(range(m.start(), m.end()))
    for m in _SLASH_DATE.finditer(text):
        if any(m.start() in r for r in taken):
            continue
        before, after = text[:m.start()], text[m.end():]
        if not re.match(r"\s*[日號]", after):
            if _NOT_DATE_AFTER.match(after) or _NOT_DATE_BEFORE.search(before):
                continue
            if not after.strip(" ？?。！!~～") and not _DATE_AT_END.search(before):
                continue  # 句尾單獨一個「9/10」多半是評分或比例
        found.append((m.start(), None, int(m[1]), int(m[2])))
    return [item[1:] for item in sorted(found)]


def date_start(year, month, dom):
    """那天 00:00 的時間戳；不存在的日期（2月31日、13月）回 None。"""
    try:
        datetime.date(year, month, dom)
        return time.mktime((year, month, dom, 0, 0, 0, 0, 0, -1))
    except (OverflowError, ValueError):
        return None


def _month_first(year, month):
    year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return time.mktime((year, month, 1, 0, 0, 0, 0, 0, -1))


# ---- 新加的說法 ----
_PART = {"初": (1, 11, "初"), "中": (11, 21, "中"), "底": (21, None, "底"), "尾": (21, None, "底")}
_MONTH_PART = re.compile(r"(上上個?月|上個?月|這個?月|本月|去年|今年)?\s*(" + _NUM + r")?\s*月\s*([初中底尾])(?!旬)"
                         r"|(上上個?月|上個?月|這個?月|本月)([初中底尾])")
# 「N號」後面接得下去像日期才算（號碼、號稱、5 號電池、一號餐、3 號線都不是日期；排除名單列不完，改成正面列）
_DAY_ONLY = re.compile(r"(上上個?月|上個?月|這個?月|本月)?\s*(?<![\d/第幾編門牌號])(?<!\d月)(?<!\d月\s)(" + _NUM + r")\s*號\s*"
                       r"(?=$|[，,。？?！!、]|的(?:事|時|晚|早|那|對話|聊|行程)|[那當晚早跟和有在去來聊說講提做吃喝玩買發到前後以之下剛就"
                       r"還也都又因沒我你妳他她咱]|上午|中午|凌晨|半夜|左右|大家|本來|生日|看(?!板|台)|出(?!口)|開(?!關)|是(?!誰|哪|什麼))")
# 節日、季節當形容詞用（聖誕樹、聖誕節禮物、冬天的外套）不是在講時間；「…的時候／的事」是
_AS_NOUN = (r"(?!的(?!時|那|事|晚|早|對話)|\s*(?:那部|影片|電影|節目|禮物|活動|市集|計[畫劃]|行程|大餐|餐|蛋糕|派對|連假|假期|檔期|照片|歌|音樂"
            r"|紅包|外套|衣|穿搭|作業|東西|快樂|特[別輯價]|限[定量]|[樹老卡帽襪燈裝]))")
_FESTIVAL = re.compile(r"(?:(去年|前年)(?:的)?|(今年)(?:的)?)?(中秋(?:節)?|過年|春節|除夕|聖誕(?:節)?|耶誕(?:節)?|跨年)"
                       r"(?(1)|(?!節)" + _AS_NOUN + ")")
_SEASON = re.compile(r"(?:(去年|前年)(?:的)?|(今年)(?:的)?)?(春天|夏天|秋天|冬天|暑假|寒假)(?(1)|" + _AS_NOUN + ")")
_BARE_WDAY = re.compile(r"(?<![上這本下個每幾隔雙單兩一二三四五六七八九十\d])(?:禮拜|星期|週)([一二三四五六日天])(?![次直])")

# 時間詞後面第一個出現的說法決定在問過去還是未來；後面沒有才看前面（「還記得中秋節嗎」）
_PAST = (r"的事(?:嗎|$)|聊(?:了|過)?(?:什麼|啥|些什麼)|[說講](?:了|過)?(?:什麼|啥|些什麼)|發生(?:了)?什麼|記得|忘了"
         r"|(?:那|上)次|那時|當時|那陣子|怎麼過的|過得|在(?:幹嘛|做什麼|忙)|(?:什麼|啥|哪[裡邊]?|幹嘛|幹什麼)了"
         r"|(?:[看去做吃喝玩買聽讀寫說講聊提問拍送收見跑弄學打搬遇碰傳帶睡辦搭住逛畫唱追滑刷煮訂吵哭笑]|發生|分享|推薦|告訴|答應)"
         r"(?:到|完|掉|給|見|起|來)?(?:了|過(?!年|節))"
         r"|[看聽讀遇碰收買吃夢]到(?![時底])|有(?:沒有)?[看去做吃喝玩買聽讀說講聊提](?!空)")
_FUTURE = (r"(?<![重主])要|(?<![感夢理回幻猜])想(?![到起法念像])|打算|計[畫劃]|準備|預計|安排"
           r"|(?<![聚約機開社學唱晚宴誤體教年大])會(?!議|員|場)|怎麼過|快[到要]|[到來]了|還有幾天|有沒有空|有空|沒空|適合|應該|希望"
           r"|期待|可以|能不能|明天|後天|明年|下個?月|下[週禮星]|放假|休假")
_CUE = re.compile(f"(?P<past>{_PAST})|(?P<future>{_FUTURE})")
_THAT = re.compile(r"(?:節)?\s*(?:那(?:一)?[天晚]|當天|的時候)")


def _tense(text, start, end):
    """text[start:end] 是時間詞：這句在問過去（"past"）、講未來（"future"）、只說「那天」（"that"），還是看不出來（""）。"""
    for part in (text[end:end + 60], text[max(0, start - 60):start]):  # 只看附近：也免得超長文字一段段重掃
        m = _CUE.search(part)
        if m:
            return m.lastgroup
    return "that" if _THAT.match(text, end) else ""


def _asked_past(text, match, start, period, now):
    """方向不明的時間詞算不算在問過去。只說「12 號那天呢」時，看最近的是上一次還是下一次（period＝幾天一輪）。"""
    tense = _tense(text, match.start(), match.end())
    return tense == "past" or (tense == "that" and now - start <= period * DAY / 2)


def _vague(text, now, today, prefixed):
    """方向不明的說法。prefixed＝True 只看有「上個月／去年」這種往回看前綴的；False 看沒前綴的，要真的在問過去才算。
    回範圍或 None。"""
    lt = time.localtime(now)
    for m in _MONTH_PART.finditer(text):
        prefix = m[1] or m[4] or ""
        part = _PART[m[3] or m[5]]
        if m[2]:  # 「十二月初」「去年 6 月底」
            month = line_cn_num.cn_int(m[2])
            if not 1 <= month <= 12:
                continue
            year = lt.tm_year - (1 if prefix == "去年" else 0)
        else:
            back = 2 if prefix.startswith("上上") else 1 if prefix.startswith("上") else 0
            year, month = lt.tm_year, lt.tm_mon - back
        start = _month_first(year, month) + (part[0] - 1) * DAY
        end = _month_first(year, month + 1) if part[1] is None else _month_first(year, month) + (part[1] - 1) * DAY
        if not prefix and start > now:  # 還沒到：有寫月份的是去年那段，沒寫的是上個月
            back_to = (year - 1, month) if m[2] else (year, month - 1)
            start = _month_first(*back_to) + (part[0] - 1) * DAY
            end = (_month_first(back_to[0], back_to[1] + 1) if part[1] is None
                   else _month_first(*back_to) + (part[1] - 1) * DAY)
        past = prefix.startswith("上") or prefix == "去年"
        if past if prefixed else (not past and start <= now and _asked_past(text, m, start, 365 if m[2] else 30, now)):
            label = f"{prefix}{m[2]}月" if m[2] else (prefix if prefix.endswith("月") else prefix + "月")
            return start, end, label + part[2]
    for m in _DAY_ONLY.finditer(text):
        dom = line_cn_num.cn_int(m[2])
        prefix = m[1] or ""
        back = 2 if prefix.startswith("上上") else 1 if prefix.startswith("上") else 0
        if not 1 <= dom <= 31 or bool(back) != prefixed:
            continue
        start = date_start(*time.localtime(_month_first(lt.tm_year, lt.tm_mon - back))[:2], dom)
        if start is not None and not prefix and start > now:  # 這個月的還沒到：上個月那天
            start = date_start(*time.localtime(_month_first(lt.tm_year, lt.tm_mon - 1))[:2], dom)
        if start is not None and (prefixed or start <= now and _asked_past(text, m, start, 30, now)):
            return start, start + DAY, f"{prefix}{dom}號"
    for m in _FESTIVAL.finditer(text):
        if bool(m[1]) == prefixed:
            got = _festival(m[3], m[1] or m[2] or "", now)
            if got and (prefixed or _asked_past(text, m, got[0], 365, now)):
                return got
    for m in _SEASON.finditer(text):
        if bool(m[1]) != prefixed:
            continue
        (smon, sday), months = SEASONS[m[3]]
        year = lt.tm_year - {"去年": 1, "前年": 2}.get(m[1] or "", 0)
        start = time.mktime((year, smon, sday, 0, 0, 0, 0, 0, -1))
        if not prefixed and start > now:
            year -= 1
            start = time.mktime((year, smon, sday, 0, 0, 0, 0, 0, -1))
        if prefixed or _asked_past(text, m, start, 365, now):
            end = _month_first(year, smon + months) + (sday - 1) * DAY
            return start, end, f"{m[1] or m[2] or ''}{m[3]}"
    for m in _BARE_WDAY.finditer(text) if not prefixed else ():
        start = today - ((lt.tm_wday - WDAY[m[1]]) % 7) * DAY
        if _asked_past(text, m, start, 7, now):
            return start, start + DAY, f"禮拜{m[1]}"
    return None


def _festival(name, prefix, now):
    """最近一次已經開始的那個節日（有「去年／前年」就往前算）；表外的年份回 None。"""
    year_now = time.localtime(now).tm_year
    back = {"去年": 1, "前年": 2}.get(prefix, 0)
    if name.startswith("中秋"):
        table, before, days = MID_AUTUMN, 1, 3  # 中秋前一天到隔天
    elif name in ("過年", "春節", "除夕"):
        table, before, days = LUNAR_NEW_YEAR, 1, 6  # 除夕到初五
    elif name == "跨年":
        table, before, days = {y: (12, 31) for y in range(1990, 2100)}, 0, 2
    else:  # 聖誕／耶誕
        table, before, days = {y: (12, 25) for y in range(1990, 2100)}, 1, 3
    for year in (year_now - back, year_now - back - 1):
        if year not in table:
            continue
        month, dom = table[year]
        start = time.mktime((year, month, dom, 0, 0, 0, 0, 0, -1)) - before * DAY
        if prefix == "今年" and start > now:
            return None  # 今年的還沒到，不是去年那次
        if back or start <= now:
            return start, start + days * DAY, f"{prefix}{name}"
    return None


def _around(center, before, after, label):
    return center - before * DAY, center + (after + 1) * DAY, label


def parse(text, now=None):
    """把「昨天、上週、上禮拜二、民國113年11月18日、兩個禮拜前、前幾天、十二月初、去年夏天、中秋節」這類時間詞
    變成 (開始, 結束, 說明)；沒有時間詞回 None。週一開始算一週。"""
    if not isinstance(text, str) or not text:
        return None
    now = sec(now) or time.time()
    today = day_start(now)
    weekday = time.localtime(now).tm_wday
    asks = bool(RECALL_CUE.search(text) or ASK.search(text))

    def span(start, days, label):
        return start, start + days * DAY, label

    for year, month, dom in dates(text):
        start = date_start(year or time.localtime(now).tm_year, month, dom)
        if start is not None and not year and start > now:
            if re.search(_FUTURE, text) and not re.search(_PAST, text):
                continue  # 「12/25 你想做什麼？」問的是快到的那天，不是去年
            start = date_start(time.localtime(now).tm_year - 1, month, dom)  # 沒寫年份、還沒到：去年那天
        if start is not None:
            return span(start, 1, f"{year}/{month}/{dom} 那天" if year else f"{month}/{dom} 那天")
    match = re.search(r"(去年|前年)(?:的)?(?:今天|今日|這天|這一天)", text)
    if match:
        return span(months_ago(now, 12 if match[1] == "去年" else 24), 1, f"{match[1]}今天")
    match = re.search(r"(" + _NUM + r")\s*天前", text)
    if match:
        count = line_cn_num.cn_int(match[1])
        if 1 <= count <= 60:
            return span(today - count * DAY, 1, f"{count} 天前")
    if re.search(r"半個?月(?:之|以)?前", text):  # 半個月前＝15 天前前後三天
        return (*vague_past("半個月前", now), "半個月前（前後幾天）")
    match = re.search(r"(" + _NUM + r")\s*(週|周|個禮拜|禮拜|個星期|星期|個月|年)(?:之|以)?前", text)
    if match:  # N 週／個月／年前是大約的說法，給一段範圍（以前只給那一天）
        count, unit = line_cn_num.cn_int(match[1]), match[2]
        if unit in ("個月", "年") and 1 <= count <= (24 if unit == "個月" else 10):
            center = months_ago(now, count * (12 if unit == "年" else 1))
            pad = 7 if unit == "個月" else 15
            return _around(center, pad, pad, f"{count} {unit}前（前後幾天）")
        if unit not in ("個月", "年") and 1 <= count <= 12:
            return _around(today - count * 7 * DAY, 3, 3, f"{count} 週前（前後幾天）")
    m_wday = re.search(r"(上上|上|下下|下|這|本)(?:個)?(?:週|禮拜|星期)([一二三四五六日天])", text)
    if m_wday and not (m_wday[1] == "上" and m_wday[2] in "六日天" and re.search(r"(?<!上)上(?:禮拜|週)[六日天]", text)):
        prefix, w = m_wday[1], m_wday[2]
        weeks = {"上上": -2, "上": -1, "這": 0, "本": 0, "下": 1, "下下": 2}[prefix]
        offset = weeks * 7 + WDAY[w] - weekday
        return span(today + offset * DAY, 1, f"{prefix}週{w}")
    rules = (
        (r"大前天", lambda: span(today - 3 * DAY, 1, "大前天")),
        (r"(?<![節夜年誕])前幾天", lambda: (*vague_past("前幾天", now), "前幾天")),  # 2～6 天前
        (r"(?<![以目之從])前天(?![天氣])", lambda: span(today - 2 * DAY, 1, "前天")),
        (r"昨天|昨晚|昨日", lambda: span(today - DAY, 1, "昨天")),
        (r"上週末|(?<!上)上(?:禮拜|週)[六日天]", lambda: span(today - (weekday + 2) * DAY, 2, "上週末")),
        (r"上上週|上上禮拜|上上星期|上上個禮拜", lambda: span(today - (weekday + 14) * DAY, 7, "上上週")),
        (r"上週|上禮拜|上星期|上個禮拜|上個星期", lambda: span(today - (weekday + 7) * DAY, 7, "上週")),
        (r"下週|下禮拜|下星期|下個禮拜|下個星期", lambda: span(today + (7 - weekday) * DAY, 7, "下週")),
        (r"這週|本週|這禮拜|本禮拜|這星期|本星期|這個禮拜", lambda: span(today - weekday * DAY, weekday + 1, "這週")),
        ("", lambda: _vague(text, now, today, True)),  # 上個月底、去年聖誕節：比單講「上個月」更明確
        (r"上上個月", lambda: month_span(now, 2, "上上個月")),
        (r"上個月|上月", lambda: last_month(now)),
        # 「今天」只在回想問句才算（「今天我們聊了什麼」「還記得今天的事嗎」）；「今天好累」照舊不算
        (r"今天|今日|今晚|今早", lambda: span(today, 1, "今天") if RECALL_CUE.search(text) else None),
        # 沒有更明確的時間才輪到方向不明的（這個月初、月底、12 號、聖誕節、禮拜天）
        ("", lambda: None if re.search(r"今天|今日|今晚|今早", text) else _vague(text, now, today, False)),
        (r"這個月|本月", lambda: (time.mktime(time.localtime(now)[:2] + (1, 0, 0, 0, 0, 0, -1)), today + DAY,
                                "這個月")),
    )
    for pattern, make in rules:
        window = make() if re.search(pattern, text) else None
        if window:
            return window
    if re.search(r"前陣子|前一陣子|前些日子", text) and asks:  # 約 1～4 週前
        return (*vague_past("前陣子", now), "前陣子")
    return None


VAGUE_PAST = re.compile(r"前幾天|前一?陣子|前些日子|半個?月(?:之|以)?前")


def vague_past(word, now):
    """只往回看的模糊說法 → [開始, 結束)；和 parse 同一套範圍（absolutize 寫入時補「（約…）」用）。"""
    today = day_start(now)
    if word == "前幾天":
        return today - 6 * DAY, today - DAY
    if word.startswith("半"):
        return _around(today - 15 * DAY, 3, 3, "")[:2]
    return today - 30 * DAY, today - 2 * DAY


def vague_unasked(text):
    """有方向不明的時間詞（parse 沒開窗時呼叫）：給 guard_events 記筆數，抽查有沒有漏開。"""
    if not isinstance(text, str):
        return False
    return bool(re.search(r"(?<![上下這本])月[初中底尾]|中秋|過年|春節|除夕|聖誕|耶誕|跨年|前陣子"
                          r"|(?<![上這本下個每幾])(?:禮拜|星期)[一二三四五六日天]", text))


def days(window, now=None, cap=None):
    """範圍 → 日期字串清單（新到舊，YYYY-MM-DD）；沒到的日子不算（只看已經過的）。cap＝最多幾天。"""
    if not window:
        return []
    start, end = window[0], window[1]
    limit = min(end, day_start(sec(now) or time.time()) + DAY)
    out, cursor = [], day_start(limit - 1)
    while cursor >= start and (cap is None or len(out) < cap):
        out.append(time.strftime("%Y-%m-%d", time.localtime(cursor)))
        cursor = day_start(cursor - DAY / 2)
    return out
