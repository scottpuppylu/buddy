"""每輪【現場】附註的精簡。同一件事一個會話只跟她說一次（她記得，不用每句再念一遍），內容一變就會再帶；
另外告訴她隔了多久、上次聊到哪、現在是半夜還是下午。只管「這一則要不要再帶一次」，不刪記憶、不改帳：
沒再帶的都還在她的會話裡，也都能用 my_log／bond_list／mind_note／my_views／who_i_am 查。
不經過這裡的：授權區塊和尾註、他的話、她主動說過的話、這句想起的、核心層、各種提醒她的事實。"""
from __future__ import annotations

import re
import time

import xl_calendar
import xl_scene
import xl_shared

OUTBOX_HEAD, OUTBOX_MORE = "【回傳檔案】", "只收這些副檔名"  # discord_media.OUTBOX_NOTE 的兩行
CLOCK_HELP = ("算「多久以前」用這個時間和記憶上的日期。"
              "問到哪件事先、哪件事後，就比對兩件事的日期，直接說哪個先、各是幾月幾號。")
NO_TOOLS = "你上一則回他時沒有用任何工具"  # 事實，不看她說了什麼（她說「查過了」時，自己看得出其實沒查）
GAP = 30 * 60  # 隔這麼久才寫上次講話是什麼時候
ABOUT_GAP = 2 * 3600  # 隔這麼久才再寫上次聊到哪（比較短的，同一段對話裡本來就看得到）


def _norm(line):
    """比對用：項目符號、編號、「3 天沒動靜」這種每天會變的字不算。"""
    text = re.sub(r"^[\s\-・•*]+", "", line)
    text = re.sub(r"#\d+|昨天(?=凌晨|清晨|早上|中午|下午|晚上)", "", text)  # 隔天「下午 2 點」變「昨天下午 2 點」，還是同一件
    text = re.sub(r"[（(]?\d+\s*(?:天|小時|分鐘)(?:多)?(?:沒動靜|前)[）)]?", "", text)
    return re.sub(r"\s", "", text)


def _is_head(line):
    line = line.strip()
    return line.startswith("【") or (line.endswith("：") and line[:1] not in "・-•*")


def remember(block, seen):
    """這段整段照帶（核心層），裡面說過的之後不用再說。"""
    seen.update(_norm(line) for line in block.split("\n") if line.strip())


def fresh(block, seen):
    """留下這個會話還沒說過的行；標題底下都沒了，標題也不留。seen 會一起更新。"""
    lines = [line for line in block.split("\n") if line.strip()]
    top = lines.pop(0) if lines and lines[0].startswith("【現場】") else None
    keep, head, body = [], None, []

    def flush():
        inline = head and re.sub(r"^【[^】]+】(?:（[^）]*）)?", "", head.strip())  # 標題後面同一行就寫了內容
        new = bool(inline) and not inline.endswith("：") and _norm(head) not in seen
        if body or new:
            if head:
                keep.append(head)
                if new:
                    seen.add(_norm(head))
            keep.extend(body)

    for line in lines:
        if _is_head(line):
            flush()
            head, body = line, []
        elif _norm(line) not in seen:
            body.append(line)
            seen.add(_norm(line))
    flush()
    return "\n".join(([top] if top else []) + keep) if keep else ""


# 記號怎麼寫、現在挑得到哪些（桌寵、手機房間、按表情）：一段對話說一次。桌寵那邊放在最前面，Discord 和 App 放在他的話旁邊。
# 薄轉接層每一則都附，說過沒有由這裡照那一段對話看，所以兩邊重開都不會重說。
# 每一行都用它講的那個記號開頭；寫到「名稱」「位置」這種程度才算，她話裡真的標記（〔動作：轉圈〕）不算
WAYS = ("〔動作：名稱〕", "〔移動：位置〕", "〔動作〕", "〔移動〕", "〔選項：第一個", "〔桌寵〕開頭", "[表情:emoji]", "想在他這則訊息上按 Discord 表情")
LIST = re.compile(r"^(〔(?:動作|移動)〕[^：]*)：(.+)$")  # 名單那一行
PET_LIST = "〔動作〕桌寵現在挑得到的"  # 桌寵那份名單的名字；Discord 那一整段裡的名單變了也這樣說
PET_NOTE = "【桌寵動作（可選）】"  # Discord 那一整段的開頭（line_pet_act.NOTE）
IN_NOTE = re.compile(r"動作只能從這些挑：([^。]+)。")
APP_BODY = "他在手機上看得到你"  # App 那邊她現在怎麼樣那一句的開頭（app_moves.BODY）：也只說一次，之後做過什麼，她自己寫的話裡就有


def _changed(name, line, now, before):
    """名單變了：只說多了什麼、少了什麼；整份都換掉了就說現在的名單。"""
    more, less = [x for x in now if x not in before], [x for x in before if x not in now]
    if not more and not less:
        return ""
    if len(more) == len(now):
        return line
    return f"{name}，" + "；".join(word + "、".join(names) for word, names in (("多了", more), ("少了", less)) if names)


def take_ways(hint, seen, lists=None):
    """附註裡講「記號怎麼寫」的那幾行拿出來：→ (剩下的附註, 這段對話還沒說過的那幾行)。
    seen（說過的行）、lists（{哪一份名單: 上次說的那些}）會一起更新；沒給 lists 就整行比。"""
    keep, ways = [], []
    for line in str(hint or "").split("\n"):
        listed = LIST.match(line) if lists is not None else None
        if line.startswith(APP_BODY):
            if APP_BODY not in seen:
                keep.append(line)
            seen.add(APP_BODY)
        elif line.startswith(PET_NOTE):
            said, names, rest = line, IN_NOTE.search(line), IN_NOTE.sub("", line)
            now = names.group(1).split("、") if names else []
            if rest in seen:  # 這一段說過了：名單變了才說變了什麼
                said = _changed(PET_LIST, f"{PET_LIST}：{'、'.join(now)}", now, (lists or {}).get(PET_LIST, now))
            seen.add(rest)
            if names and lists is not None:
                lists[PET_LIST] = now
            if said:
                ways.append("- " + said)
        elif not line.startswith(WAYS):
            keep.append(line)
        elif listed:
            name, now = listed.group(1), listed.group(2).split("、")
            said = _changed(name, line, now, lists[name]) if name in lists else line
            lists[name] = now
            if said:
                ways.append("- " + said)
        elif line not in seen:
            seen.add(line)
            ways.append("- " + line)
    return "\n".join(keep), "\n".join(ways)


def split_hint(hint, channel, last):
    """薄轉接層的附註 → (這一則要帶的, 做事時才要的回傳檔說明, 這輪從哪裡來那一行)。
    從哪裡來和上一則一樣就不重複；其他行（他按了什麼、被打斷的話、交辦…）是這一則的事，一律照帶。"""
    where = xl_scene.channel_line(channel, "owner").strip()
    keep, outbox, came = [], [], last
    for line in str(hint or "").split("\n"):
        if line.startswith(OUTBOX_HEAD) or (outbox and line.startswith(OUTBOX_MORE)):
            outbox.append(line)
        elif line.strip() == where:
            came = where
            if where != last:
                keep.append(line)
        else:
            keep.append(line)
    return "\n".join(keep).strip(), "\n".join(outbox), came


def _clip(text, cap):
    text = " ".join(str(text or "").split())
    return text if len(text) <= cap else text[:cap] + "…"


def clock(now, *, first=False, said=(), no_tools=False):
    """現在時間（帶時段）；said＝前面的原話（xl_rotate.Said）：隔了 GAP 以上就寫上次是什麼時候，ABOUT_GAP 以上再寫聊到哪。
    no_tools＝她上一則回他時一個工具都沒叫（那一輪沒有查、沒有做），照實寫給她，要不要補查、更正由她決定。"""
    stamp = time.localtime(now)
    out = (f"【現在時間】{time.strftime('%Y-%m-%d', stamp)}（週{'一二三四五六日'[stamp.tm_wday]}）"
           f"{xl_shared.spoken_time(now)}（{time.strftime('%H:%M', stamp)}）{xl_calendar.suffix(now)}")
    if first:
        out += "；" + CLOCK_HELP
    if no_tools:
        out += "；" + NO_TOOLS
    said = [one for one in said if getattr(one, "at", None)]
    if said and now - said[-1].at >= GAP:
        minutes = round((now - said[-1].at) / 60)
        hours = round(minutes / 60)
        gap = f" {hours // 24} 天" if hours >= 48 else f"大約 {hours} 小時" if minutes >= 90 else f"大約 {minutes} 分鐘"
        out += f"\n上次跟他講話是{xl_shared.when(said[-1].at, now)}，隔了{gap}。"
        his, mine = (next((text for role, text in reversed(said) if role == who), "") for who in ("user", "assistant"))
        about = "，".join(f"{name}「{_clip(text, cap)}」" for name, text, cap in (("他", his, 40), ("我", mine, 60)) if text.strip())
        if about and now - said[-1].at >= ABOUT_GAP:
            out += f"上次聊到：{about}"
    return out
