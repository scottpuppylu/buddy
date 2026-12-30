"""桌寵自己動。

- 回話時順便選：她在回話最後另起一行寫〔動作：名稱〕／〔移動：位置〕，程式拿掉這行（他看不到、不存進對話），
  檢查白名單和次數上限，過了才叫 dsh-pet 做。同一次回話順便決定，幾乎不多花錢。
- 閒著時：從她每週寫的「小日常」（跟碎碎念同一批）挑一件，照時段做；不每次叫模型。
- 白名單：畫面帶簡體字的「文字」類、「余額」類、女僕類、吃 Token 這種不給；節日類只在節日前後、
  季節類只在那幾個月、三餐只在吃飯時間。

這個模組只放規則（純函式），真正叫 dsh-pet 的是 line_pet_worker.PetRuntime。

「標記只收到一半先不顯示」和「多出來的動作自動取名」抄自 DSH Go（https://github.com/ccch1mneyyy/dsh-Go，AGPL-3.0，
commit b3922cc8ae6c64860fbfc3e5ea7df68d555b1356）app/lib/companion/companion_reply.dart 的 _partialMark、
companion_moves.dart 的 companionMoveLabel／_switchLike／_idleLike／_wordLike／_distinct；改成 Python、繁體、我們的標記。
"""
import collections
import random
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

import line_fish
import xl_react

TAIPEI = timezone(timedelta(hours=8))

# 她看到的名字（繁中）→ dsh-pet 動畫名（素材本身的簡體名，dsh-pet 內建的）
ALWAYS = {
    "哼歌": "悠闲哼歌", "伸懶腰": "超大伸懒腰", "敲桌子": "原地敲击桌面互动", "蹲下壓扁": "原地重力下蹲压缩",
    "被嚇一跳": "被吓一跳", "原地轉一圈": "小幅度原地360度旋转展示", "偷吃零食被抓到": "偷吃零食被抓住",
    "尾巴拍地": "用鲸鱼尾巴拍打地面", "照鏡子": "照镜子", "換衣服": "整体换装试色", "記筆記": "轻快记录",
    "寫程式": "写代码", "玩魔術方塊": "原地专心玩魔方", "玩玩具車": "原地蹲下玩玩具汽车", "吐泡泡": "鲸鱼吐泡泡特效",
    "跳起來抓東西": "原地跳跃抓碎头顶物品", "打電動氣急敗壞": "玩游戏气急败坏", "玩水槍": "玩水枪",
    "拉小提琴": "小提琴演奏", "藍鯨現身": "蓝鲸现世", "搖擺舞": "轻快摇摆舞", "宅舞": "可爱宅舞", "吹氣球": "吹气球",
    "小動物圍過來": "动物环绕", "放風箏": "放风筝", "拆禮物": "拆礼物", "變鴿子": "变鸽子", "撲克牌魔術": "扑克魔术",
    "打陀螺": "抽陀螺", "吹笛子": "吹笛子", "頭上開花": "蝴蝶蜜蜂环绕头顶开花", "摸貓": "撸猫", "變出一朵花": "凭空生花",
    "騎木馬": "骑木马", "拋三顆球": "三球抛接", "踢毽子": "踢毽子", "下五子棋": "下五子棋", "盪鞦韆": "荡秋千",
    "大口吃零食": "大口吃零食", "擦桌子": "碎碎念-擦桌碎碎念", "發呆": "碎碎念-发呆碎碎念", "對著螢幕碎碎念": "碎碎念-对屏碎碎念",
    "開心跳起來": "点击回应-开心跃动", "害羞": "点击回应-害羞惊讶", "傲嬌生氣": "点击回应-傲娇生气",
    "咯咯笑": "点击回应-挠痒咯咯笑", "揮手": "点击回应-元气挥手", "想事情": "工作状态-思考冒泡",
    "歡呼": "工作状态-雀跃庆祝", "嘆氣冒汗": "工作状态-垂头叹气冒汗", "踱步張望": "工作状态-原地踱步张望",
    "東張西望": "东张西望", "開心小跑": "开心小跑", "急急忙忙跑": "侧身急躁跑",
}
# 只在這些時段（台北時間，[開始, 結束) 小時；可跨午夜）
TIMED = {
    "打哈欠": ("哈欠连天", ((22, 6), (13, 15))), "打個小盹": ("原地小憩沉眠", ((13, 15), (23, 6))),
    "打瞌睡被驚醒": ("打瞌睡被惊醒", ((13, 16), (22, 6))), "刷牙": ("晨间刷牙", ((6, 10), (22, 24))),
    "吃早餐": ("吃早餐", ((6, 10),)), "吃午餐": ("吃午餐", ((11, 14),)), "吃晚餐": ("吃晚餐", ((17, 21),)),
    "期待開飯": ("期待开饭", ((11, 13), (17, 19))), "吃一碗飯": ("吃饭·碗饭", ((11, 14), (17, 21))),
    "吃飯糰": ("吃饭团", ((6, 10), (11, 14))),
}
# 只在這幾個月
SEASON = {
    "搖扇子乘涼": ("摇扇纳凉", (6, 7, 8, 9)), "吃西瓜": ("吃西瓜", (6, 7, 8)), "吃冰淇淋": ("吃冰淇淋融化", (5, 6, 7, 8, 9)),
    "吃火鍋": ("涮火锅", (11, 12, 1, 2)), "吃糖葫蘆": ("吃糖葫芦", (12, 1, 2)), "堆雪人": ("堆雪人", (12, 1, 2)),
    "被落葉淹沒": ("被落叶淹没", (10, 11)), "吃大閘蟹": ("吃大闸蟹", (9, 10, 11)),
}
# 節日前後（含頭尾）。農曆節日寫到 2030 年；之後查不到就不用（不會在錯的日子用）。
FIXED = {  # (月, 日) 起訖，每年一樣
    "清明": ((4, 3), (4, 6)), "萬聖節": ((10, 25), (10, 31)), "聖誕節": ((12, 18), (12, 26)),
    "冬至": ((12, 20), (12, 23)), "跨年": ((12, 30), (1, 1)),
}
# 農曆節日「當天」（國曆）。用 Windows 內建的 .NET ChineseLunisolarCalendar 離線算一次寫死
# （沒有裝任何套件），測試對過已公布的國定假日日期。
LUNAR_DAYS = {
    "春節": ("2026-02-17", "2027-02-06", "2028-01-26", "2029-02-13", "2030-02-03"),
    "元宵": ("2026-03-03", "2027-02-20", "2028-02-09", "2029-02-27", "2030-02-17"),
    "端午": ("2026-06-19", "2027-06-09", "2028-05-28", "2029-06-16", "2030-06-05"),
    "七夕": ("2026-08-19", "2027-08-08", "2028-08-26", "2029-08-16", "2030-08-05"),
    "中元": ("2026-08-27", "2027-08-16", "2028-09-03", "2029-08-24", "2030-08-13"),
    "中秋": ("2026-09-25", "2027-09-15", "2028-10-03", "2029-09-22", "2030-09-12"),
    "重陽": ("2026-10-18", "2027-10-08", "2028-10-26", "2029-10-16", "2030-10-05"),
}
# 節日前幾天、後幾天也算（跟 2026／2027 原本手寫的範圍一樣）
LUNAR_AROUND = {"春節": (7, 5), "元宵": (2, 1), "端午": (3, 1), "七夕": (2, 1), "中元": (2, 1), "中秋": (5, 1),
                "重陽": (2, 1)}


def _lunar_spans():
    out = {}
    for name, days in LUNAR_DAYS.items():
        before, after = LUNAR_AROUND[name]
        spans = []
        for text in days:
            day = date.fromisoformat(text)
            spans.append(((day - timedelta(days=before)).isoformat(), (day + timedelta(days=after)).isoformat()))
        out[name] = tuple(spans)
    return out


LUNAR = _lunar_spans()  # {節日: ((起, 訖), ...)}
FESTIVE = {
    "收紅包": ("收红包", ("春節",)), "寫福字": ("写福字", ("春節",)), "舞獅": ("舞狮头", ("春節",)),
    "吃年糕": ("吃年糕", ("春節",)), "吃餃子": ("吃饺子", ("春節",)), "放煙火": ("放烟花", ("春節", "跨年")),
    "吃湯圓": ("吃汤圆", ("元宵", "冬至")), "放天燈": ("放孔明灯", ("元宵",)), "吃青團": ("吃青团", ("清明",)),
    "吃粽子": ("吃粽子", ("端午",)), "穿針乞巧": ("穿针乞巧", ("七夕",)), "放水燈": ("放河灯", ("中元",)),
    "賞月吃月餅": ("中秋赏月吃月饼", ("中秋",)), "賞菊": ("插茱萸赏菊", ("重陽",)), "吃重陽糕": ("吃重阳糕", ("重陽",)),
    "提南瓜燈討糖": ("讨糖南瓜灯", ("萬聖節",)), "變小幽靈": ("萌化小幽灵", ("萬聖節",)),
    "裝飾聖誕樹": ("装点圣诞树", ("聖誕節",)),
}
# 閒著時各類動作多常出現（自己訂的）。想要的樣子：平常的小動作常見，玩東西有時候，大場面偶爾才有；
# 吃飯、作息、當季、節日的動作只在對的時候才放進來（上面幾張表管），節日越近越常做；最近做過的先跳過。
# 小動作＋玩＋大場面＝100，平常的日子就是每 100 次裡各幾次；對的時候多出來的幾類照自己的份量一起分。同一類裡每個一樣常見。
SHARE = {"小動作": 65, "玩": 30, "大場面": 5, "吃飯": 30, "作息": 15, "當季": 15, "節日": 45}
PLAY = {
    "玩魔術方塊", "玩玩具車", "跳起來抓東西", "玩水槍", "拉小提琴", "吹笛子", "搖擺舞", "宅舞", "吹氣球", "放風箏", "打陀螺",
    "撲克牌魔術", "拋三顆球", "踢毽子", "下五子棋", "盪鞦韆", "騎木馬", "摸貓", "換衣服", "偷吃零食被抓到",
}
BIG = {"藍鯨現身", "小動物圍過來", "拆禮物", "變鴿子", "頭上開花", "變出一朵花"}
ROUTINE = {"打哈欠", "打個小盹", "打瞌睡被驚醒", "刷牙"}  # TIMED 裡不是吃飯的
KIND = {  # dsh-pet 動畫名 → 哪一類；不在這裡的（平常的、桌寵後來多出來的）都算小動作
    **{ALWAYS[name]: "玩" for name in PLAY}, **{ALWAYS[name]: "大場面" for name in BIG},
    **{anim: "作息" if name in ROUTINE else "吃飯" for name, (anim, _) in TIMED.items()},
    **{anim: "當季" for anim, _ in SEASON.values()}, **{anim: "節日" for anim, _ in FESTIVE.values()},
}
FEST_DAYS = {  # 國曆節日當天（每年一樣）；清明、冬至每年差一天，兩天都算
    "清明": ((4, 4), (4, 5)), "萬聖節": ((10, 31),), "聖誕節": ((12, 25),), "冬至": ((12, 21), (12, 22)), "跨年": ((12, 31), (1, 1)),
}

# 心情影響閒置動作（學 DyberPet DyberPet/modules.py 的 _cal_prob 做法，GPL-3.0 只學做法沒抄程式）：
# 動作分三級精神（0 懶洋洋、1 普通、2 很有精神），心情也對到一級；權重 ×0.25^(兩邊差幾級)。
# 另外精神差的時候比較少動（DyberPet 的 nonDefault_prob：狀態越差越少做事）。
LIVELY = {
    "开心小跑", "侧身急躁跑", "轻快摇摆舞", "可爱宅舞", "点击回应-开心跃动", "工作状态-雀跃庆祝", "原地跳跃抓碎头顶物品",
    "小幅度原地360度旋转展示", "玩水枪", "玩游戏气急败坏", "踢毽子", "三球抛接", "荡秋千", "骑木马", "放风筝", "吹气球",
    "点击回应-挠痒咯咯笑", "点击回应-元气挥手", "蓝鲸现世", "用鲸鱼尾巴拍打地面", "抽陀螺", "点击回应-傲娇生气", "被吓一跳",
    "放烟花", "舞狮头", "堆雪人",
}
SLEEPY = {
    "哈欠连天", "原地小憩沉眠", "打瞌睡被惊醒", "碎碎念-发呆碎碎念", "悠闲哼歌", "超大伸懒腰", "工作状态-思考冒泡",
    "轻快记录", "照镜子", "碎碎念-擦桌碎碎念", "碎碎念-对屏碎碎念", "晨间刷牙", "撸猫", "原地重力下蹲压缩", "写代码",
    "原地专心玩魔方", "下五子棋", "摇扇纳凉", "工作状态-原地踱步张望",
}
# 看起來就是在表達心情的動作：閒著時程式不替她抽這些，要她自己寫（小日常、〔動作：〕、心情上的表情）才做
FEELING = {
    "点击回应-开心跃动", "点击回应-害羞惊讶", "点击回应-傲娇生气", "点击回应-挠痒咯咯笑", "点击回应-元气挥手",
    "工作状态-思考冒泡", "工作状态-雀跃庆祝", "工作状态-垂头叹气冒汗", "被吓一跳", "玩游戏气急败坏",
}
MOOD_LEVEL = {"開心": 2, "得意": 2, "調皮": 2, "驚訝": 2, "害羞": 1, "溫柔": 1, "思考": 1, "平靜": 1, "賭氣": 1,
              "擔心他": 0, "有點悶": 0, "睏": 0}
MOOD_MOVE = {0: 0.5, 1: 1.0, 2: 1.0}  # 這次閒著要不要動的機率（懶洋洋時一半機會不動）

# 她可以去的位置（中間會擋到他在用的視窗，去不去由她決定）
OTHER = "另一個螢幕"  # 換到她現在不在的那個螢幕，在螢幕上的位置照舊
SPOTS = ("左上", "右上", "左下", "右下", "左邊", "右邊", "上面", "下面", "中間", OTHER)


class OneScreen(Exception):
    """叫她去別的螢幕，但現在只有一個：照實說，不假裝動了。"""


SLOTS = {"早上": (6, 11), "中午": (11, 14), "下午": (14, 18), "晚上": (18, 23), "深夜": (23, 6), "隨時": (0, 24)}
TAG_RE = re.compile(r"[〔\[［【（(]\s*(動作|移動|动作|移动)\s*[:：]\s*([^〔〕\[\]［］【】（）()\n]{1,24}?)\s*[〕\]］】）)]")
# 回覆還沒寫完時結尾的半個標記（[ 〔 開頭，寫到一半的「表情／動作／移動」）；寫完了才發現不是標記，字會自己出來
HALF_RE = re.compile(r"\s*[〔\[［【（(](?:\s*(?:表情?|動作?|动作?|移動?|移动?)?\s*(?:[:：][^〔〕\[\]［］【】（）()\n]{0,40})?)?$")
# 回覆寫完了但最後被切斷：只有標記專用的〔動作…／〔移動… 才算
CUT_RE = re.compile(r"\s*〔\s*(?:動作|移動|动作|移动)\s*(?:[:：][^〔〕\n]{0,40})?$")
# 本來就有、但刻意不給她的（女僕類、吃 Token、會誤會的）。不在上面各表也不在這裡的＝以後新加的，自動取名給她
NOT_GIVEN = {"女仆屈膝礼仪", "优雅女仆舞", "吃Token", "吃白饭", "吃长寿面", "吃腊八粥", "工作状态-忙碌点按", "工作状态-清点归档"}
OWN_MOST = 24  # 自動取名的最多告訴她幾個（同 DSH Go）
_EXT = re.compile(r"\.(?:webm|(?:exp3|motion3)\.json)$", re.I)
_POOL = re.compile(r"^(?:工作状态|点击回应|碎碎念)-")
_SWITCH = re.compile(r"消失|隐藏|水印|切换|开关|显示|hide|toggle|switch|watermark|\boff\b", re.I)
_IDLE = re.compile(r"^idle", re.I)
_WORD = re.compile(r"[^\W\d_]{2,}")
ROUTINE_RE = re.compile(r"^\s*(早上|中午|下午|晚上|深夜|隨時)\s*[|｜/／、,，:：]\s*(.{1,20}?)\s*$")
# Discord 那一份：一整段，xl-host 一段對話只說一次。量過另外兩種只寫事實的寫法，她在 Discord 動得比較少
NOTE = ("【桌寵動作（可選）】你也在他的電腦桌面上（桌寵）。想的話，可以在回話最後另起一行寫標記，桌寵會照著做，"
        "他看不到這行字：{how}。一則最多各一個；不是每句都要，跟你這句話的心情、內容搭才寫，沒有想做就不要寫。{acts}{spots}")
WAY = "{how}寫在回話最後另起一行，桌寵會照著做，他看不到那行字；一則最多各一個。"  # 他在桌寵上跟她說話時用這份：只說怎麼寫
HOW_ACT, HOW_MOVE = "〔動作：名稱〕", "〔移動：位置〕"


def local(now):
    return datetime.fromtimestamp(float(now), TAIPEI)


def _in_hours(hour, spans):
    return any((start <= hour < end) if start < end else (hour >= start or hour < end) for start, end in spans)


def festivals(now):
    """今天在哪些節日前後（台北時間）。"""
    day = local(now).date()
    out = []
    for name, ((m1, d1), (m2, d2)) in FIXED.items():
        start, end = date(day.year, m1, d1), date(day.year, m2, d2)
        inside = start <= day <= end if start <= end else (day >= start or day <= end)
        if inside:
            out.append(name)
    for name, spans in LUNAR.items():
        if any(date.fromisoformat(a) <= day <= date.fromisoformat(b) for a, b in spans):
            out.append(name)
    return out


def allowed(now, festive=True):
    """現在可以做的動作：{她看到的名字: dsh-pet 動畫名}。"""
    when = local(now)
    out = dict(ALWAYS)
    out.update({name: anim for name, (anim, spans) in TIMED.items() if _in_hours(when.hour, spans)})
    out.update({name: anim for name, (anim, months) in SEASON.items() if when.month in months})
    if festive:
        today = set(festivals(now))
        out.update({name: anim for name, (anim, days) in FESTIVE.items() if today & set(days)})
    return out


def festive_now(now):
    today = set(festivals(now))
    return {name: anim for name, (anim, days) in FESTIVE.items() if today & set(days)}


def every_name():
    """所有可能出現的動作（不管時間）：寫小日常時用。"""
    return {**ALWAYS, **{n: a for n, (a, _) in TIMED.items()}, **{n: a for n, (a, _) in SEASON.items()}}


def auto_label(raw):
    """動作檔名 → 看得懂的繁體名字：去資料夾、副檔名、開頭編號、分類字首（「04 弹吉他」→「彈吉他」）。"""
    name = _EXT.sub("", str(raw).split("/")[-1])
    name = _POOL.sub("", re.sub(r"^[\s\d_\-.]+", "", name)).strip()
    return line_fish.to_traditional(name) or str(raw)


def own_moves(main):
    """dsh-pet 的設定（GET /config）裡、我們的表沒列過的動作 → {她看到的名字: dsh-pet 動畫名}。
    畫面帶字的（文字類）、余額類、待機／拖曳／走路這些由 dsh-pet 自己用的池不看。"""
    pools = main.get("animations") if isinstance(main, dict) else None
    if not isinstance(pools, dict):
        return {}
    events = pools.get("events") or {}
    raws = list(pools.get("clicks") or [])
    for cat in pools.get("categories") or []:
        if not cat.get("noMirror"):
            raws += cat.get("actions") or []
    raws += (events.get("workStatus") or []) + (events.get("whisper") or []) + (pools.get("baifan") or [])
    named = {**every_name(), **{n: a for n, (a, _) in FESTIVE.items()}}
    known, taken, out = NOT_GIVEN | set(named.values()), set(named), {}
    for raw in raws:
        if not isinstance(raw, str) or raw in known or _IDLE.match(raw) or _SWITCH.search(raw):
            continue
        known.add(raw)
        label = base = auto_label(raw)
        if not _WORD.search(label) or len(label) > 20 or re.search(r"[〔〕\[\]［］【】（）()]", label):
            continue
        n = 2
        while label in taken:
            label, n = f"{base} {n}", n + 1
        taken.add(label)
        out[label] = raw
        if len(out) >= OWN_MOST:
            break
    return out


def save_moves(db, moves):
    """bridge 連上桌寵時存；xl-host 是另一個行程，從這裡讀。"""
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS pet_moves (label TEXT PRIMARY KEY, anim TEXT NOT NULL)")
        db.execute("DELETE FROM pet_moves")
        db.executemany("INSERT INTO pet_moves VALUES (?,?)", list(moves.items()))


def saved_moves(db):
    try:
        return dict(db.execute("SELECT label, anim FROM pet_moves").fetchall())
    except (sqlite3.Error, AttributeError):  # 沒有這張表＝沒有多出來的動作
        return {}


def note(now, act=True, move=True, extra=None):
    """Discord 那一份（NOTE）；兩個都關回空字串。"""
    if not act and not move:
        return ""
    how = "、".join(part for part, on in ((HOW_ACT, act), (HOW_MOVE, move)) if on)
    acts = ("動作只能從這些挑：" + "、".join({**(extra or {}), **allowed(now)}) + "。") if act else ""
    spots = ("位置只能是：" + "、".join(SPOTS) + "。") if move else ""
    return NOTE.format(how=how, acts=acts, spots=spots)


def ways(now, act=True, move=True, extra=None):
    """他在桌寵上跟她說話時的那一份：怎麼寫、現在挑得到什麼。兩個都關回空字串。分行：一段對話各說一次，換時段（挑得到的不同）只再說那一行（xl_notes.take_ways）。"""
    lines = [WAY.format(how="".join(part for part, on in ((HOW_ACT, act), (HOW_MOVE, move)) if on))] if act or move else []
    if act:
        lines.append("〔動作〕桌寵現在挑得到的：" + "、".join({**(extra or {}), **allowed(now)}))
    if move:
        lines.append("〔移動〕挑得到的位置：" + "、".join(SPOTS))
    return "\n".join(lines)


BODY_NOTE = "你在他的桌面上，"


def body(last=None, extra=None):
    """每則都附的一句事實：她在桌面上的身體上一個動作是什麼（last＝dsh-pet 動畫名；重開後還沒動過＝站著）。
    沒有這句她就忘了自己有身體。照她自己寫的樣子寫，讀到就知道那是她動的。"""
    names = {anim: name for name, anim in {**(extra or {}), **{n: a for n, (a, _) in FESTIVE.items()}, **every_name()}.items()}
    return BODY_NOTE + (f"上一個動作是〔動作：{names[last]}〕。" if last in names else "站著。")


def _is_mark(match, ok):
    """她寫的動作標記，還是回話的內容？〔〕是標記專用的寫法；其他括號（例如健身菜單「（動作：深蹲）」）
    只有認得的動作／位置才算，不認得的留著給他看。"""
    kind, value = match.group(1), match.group(2).strip()
    return match.group(0).startswith("〔") or value in SPOTS or (
        kind in ("動作", "动作") and ok is not None and (value in ok or value in ok.values()))


def arriving(text, now=None, extra=None):
    """回覆還在一個字一個字進來時，現在可以給他看的部分：完整的標記拿掉，結尾只收到一半的先不顯示。
    （給一邊收一邊顯示的地方用，例如 App；現在的聊天都是寫完才送。）"""
    text = str(text or "")
    held = HALF_RE.sub("", text)
    clean = split(xl_react.split(held)[0], now, strict=True, extra=extra)[0]
    return clean.rstrip() if held != text or clean != text else text


def split(text, now=None, strict=False, extra=None, only=None):
    """拿掉回話裡的標記。回 (乾淨的回話, {"anim": dsh-pet 名或 None, "spot": 位置或 None})。
    不在白名單／不是現在能做的、寫錯的標記一樣拿掉，只是不做。
    strict：一般聊天（xl-host 每一則）用：只拿掉確定是標記的（_is_mark），不動到回話內容。
    extra：桌寵多出來、自動取名的動作（saved_moves）。only：只能從這份挑（手機房間，app_moves.offered；沒有位置）。最後被切斷的半個〔動作…也拿掉。"""
    picked = {"anim": None, "spot": None}
    text = CUT_RE.sub("", text) if text else text
    if not text or not TAG_RE.search(text):
        return text, picked
    ok = None if now is None else only if only is not None else {**(extra or {}), **allowed(now)}
    marks = [m for m in TAG_RE.finditer(text) if not strict or _is_mark(m, ok)]
    if not marks:
        return text, picked
    for kind, value in (m.groups() for m in marks):
        value = value.strip().strip("「」『』\"'")
        if kind in ("動作", "动作") and picked["anim"] is None and ok is not None:
            anim = ok.get(value) or (value if value in ok.values() else None)
            picked["anim"] = anim
        elif kind in ("移動", "移动") and picked["spot"] is None:
            spot = value if value in SPOTS else value.replace("角", "").replace("螢幕", "").replace("的", "").strip()
            spot = {"左上方": "左上", "右上方": "右上", "左下方": "左下", "右下方": "右下"}.get(spot, spot)
            picked["spot"] = spot if spot in SPOTS and only is None else None
    drop = {m.span() for m in marks}
    clean = TAG_RE.sub(lambda m: "" if m.span() in drop else m.group(0), text)
    clean = re.sub(r"[ \t]+\n", "\n", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean).strip()
    return clean, picked


def parse_routine(lines):
    """小日常：「時段｜動作」一行一件；動作不在名單、時段不對就丟掉。回 ["時段|dsh-pet 名", ...]（不重複）。"""
    names = every_name()
    out = []
    for raw in lines or ():
        match = ROUTINE_RE.match(str(raw))
        if not match:
            continue
        slot, name = match.group(1), match.group(2).strip().strip("「」『』")
        anim = names.get(name) or (name if name in names.values() else None)
        item = f"{slot}|{anim}" if anim else ""
        if item and item not in out:
            out.append(item)
    return out


def festival_distance(day, fest):
    """離最近一次節日當天幾天（找不到回無限大）。農曆的查 LUNAR_DAYS，國曆的查 FEST_DAYS。"""
    days = [date.fromisoformat(x) for x in LUNAR_DAYS.get(fest, ())]
    for month, mday in FEST_DAYS.get(fest, ()):
        days.extend(date(year, month, mday) for year in (day.year - 1, day.year, day.year + 1))
    return min((abs((day - d).days) for d in days), default=float("inf"))


def level(anim):
    """動作的精神等級：0 懶洋洋、1 普通、2 很有精神。"""
    return 2 if anim in LIVELY else 0 if anim in SLEEPY else 1


def mood_level(category):
    """心情 → 精神等級；不知道的心情當普通。"""
    return MOOD_LEVEL.get(category, 1)


def move_chance(category):
    """這次閒著要不要動的機率（DyberPet nonDefault_prob 的做法）。"""
    return MOOD_MOVE[mood_level(category)]


def weights(choices, now, mood=None, table=True):
    """這些動作各佔多少：同一類平分 SHARE，節日的再除以（離節日幾天＋1）。table＝False 不分類（每個一樣重）。
    mood（心情種類）給了就再乘 0.25^(精神差幾級)。"""
    kinds = [KIND.get(anim, "小動作") for anim in choices]
    out = [SHARE[kind] / kinds.count(kind) for kind in kinds] if table else [1.0] * len(choices)
    if table and "節日" in kinds:
        day = local(now).date()
        away = {anim: min(festival_distance(day, fest) for fest in fests) for anim, fests in FESTIVE.values()}
        out = [value / (1 + away[anim]) if kind == "節日" else value for anim, kind, value in zip(choices, kinds, out)]
    if mood is not None:
        out = [value * 0.25 ** abs(level(anim) - mood_level(mood)) for anim, value in zip(choices, out)]
    return out


def pick_idle(routine, now, recent=(), rng=random, weighted=False, mood=None):
    """閒著時挑一件：她的小日常裡這個時段的（剛做過的先跳過）；節日前後偶爾做節日的。
    小日常還沒寫好就從現在能做的挑（表達心情的 FEELING 不替她挑）。回 dsh-pet 動畫名或 None。
    weighted＝True（設定「閒著照權重挑」）：照 SHARE 抽，節日動作一起放進去；
    小日常這個時段沒有、或寫的都剛做過，就從現在能做的全部裡抽，不連著做同一個。
    mood（設定「心情影響閒著的動作」開著時給心情種類）：跟心情精神差越多越少被挑到。兩個都沒開＝原本的做法。"""
    ok = allowed(now, festive=False)
    hour = local(now).hour
    festive = list(festive_now(now).values())
    if not weighted and festive and rng.random() < 0.3:
        fresh = [a for a in festive if a not in recent] or festive
        return rng.choice(fresh) if mood is None else rng.choices(fresh, weights(fresh, now, mood, table=False))[0]
    choices = []
    for item in routine or ():
        slot, _, anim = str(item).partition("|")
        if slot in SLOTS and _in_hours(hour, (SLOTS[slot],)) and anim in ok.values():
            choices.append(anim)
    if not choices or (weighted and all(a in recent for a in choices)):
        choices = [a for a in (ok if weighted else ALWAYS).values() if a not in FEELING]
    if weighted:
        choices += [a for a in festive if a not in choices]
    fresh = [a for a in choices if a not in recent] or choices
    if not weighted and mood is None:
        return rng.choice(fresh)
    return rng.choices(fresh, weights(fresh, now, mood, table=weighted))[0]


class Budget:
    """她自己動的次數：一小時內最多 limit 次（回話＋閒著合計）。"""

    def __init__(self):
        self.times = collections.deque(maxlen=50)

    def room(self, now, limit):
        while self.times and now - self.times[0] >= 3600:
            self.times.popleft()
        return len(self.times) < int(limit)

    def take(self, now, limit):
        if not self.room(now, limit):
            return False
        self.times.append(now)
        return True
