"""現有的卡片（LINE Flex 樣子的 dict）→ App 卡片，和 App 的那幾張固定畫面。只轉，不寫資料庫。

抄誰：
- 讀卡片照 transport.card_parts；下拉（掛在列上的 postback）用 ui_discord.select_items；輸入框的標題、提示、
  字數上限用 ui_discord.MODALS。新加的提醒、模型、記憶卡都不用在這裡再寫一次。
- App 卡片的樣子（標題、一段一段的字和按鈕）照 DSH Go 的 dsh_ui_model.dart（AGPL-3.0，da15c4d81）。

這裡的按鈕還沒有代號，要做的事放在 "do"；app_buttons.mint 才把 "do" 換成一次性代號，手機看不到指令。
"""
import json
from datetime import datetime

import line_menu
import line_schedule
import ui_discord

MAX_BYTES, MAX_NODES, MAX_LINE = 15_000, 40, 400   # 協定是 16 KB、40 個節點；留一點給代號
DIRECT = "con:"   # 這種不進聊天，電腦端直接做（顯卡、桌寵）

# 固定的畫面：名字 → (顯示的字, 拿卡片用的指令；None＝電腦端直接組)
VIEWS = {
    "console": ("控制台", None),
    "menu": ("全部功能", line_menu.MENU_PANEL),
    "status": ("她的狀態", None),
    "remind": ("提醒", f"{line_menu.UI_PANEL} remind"),
    "alert": ("到價通知", f"{line_menu.UI_PANEL} alert"),
    "morning": ("每日早報", f"{line_menu.UI_PANEL} morning"),
    "notify": ("主動通知", f"{line_menu.UI_PANEL} notify"),
    "voice": ("她的聲音", f"{line_menu.UI_PANEL} voice"),
    "memory": ("記憶", line_menu.MEMORY_PANEL),
    "models": ("模型", line_menu.MODELS_PANEL),
    "work": ("工作模式", line_menu.DSH_PANEL),
    "computer": ("電腦和桌寵", None),
    "deep": ("深度研究", line_menu.DEEP_PANEL),
}
VIEW_OF = {command: name for name, (_, command) in VIEWS.items() if command}
VIEW_KEY = "view:"
NOTIFY = f"{line_menu.UI_PANEL} notify "
LINE_ONLY = "按右邊的按鈕就會切換開關。"  # 手機上按鈕在字的下面
USING_OFF = DIRECT + "using-off"
REMIND = DIRECT + "remind-"
REMIND_DEL = f"{line_menu.UI_PANEL} remind del "
CONFIRM_NEW = "要開新對話嗎？舊的對話和記憶都還在。"


def own(card, name):
    """卡片上「打開自己」的按鈕，就是重新整理。「回提醒清單」在改提醒那張卡上，按了是回去，字不動。"""
    for part in card["sections"]:
        for made in part["actions"]:
            if made.get("view") == name and not made["label"].startswith("回"):
                made["label"] = "重新整理"
    return card


def _notify(label, do, style):
    """主動通知卡在 LINE 上靠左右位置和顏色分辨，手機上看不出來：現在是開是關、選了哪個，寫在字上。"""
    name, _, to = do[len(NOTIFY):].rpartition(" ")
    if name == "route":
        return "✓ " + label if style == "primary" else label
    return {"off": "開著，按一下關掉", "on": "關著，按一下打開"}.get(to, label)


def _action(label, command):
    """一個指令 → 按鈕（還沒有代號）。App 不給的回 None。"""
    command = str(command or "").strip()
    head, _, rest = command.partition(" ")
    if not command or command == "con:panel":
        return None  # 外部的設定頁網址不給
    if command in VIEW_OF:
        return {"type": "open", "label": label, "view": VIEW_OF[command]}
    modal = ui_discord.modal_command(command)
    if modal:
        title, name, hint, style, limit = ui_discord.MODALS[modal]
        return {"type": "input", "label": label, "title": title, "hint": f"{name}。{hint}", "max": limit,
                "multiline": style == 2, "again": True, "do": ui_discord.MODAL_PREFIX + modal}  # 每填一次是一件新的事
    if head == line_menu.MEMORY_PANEL and rest.startswith("edit ") and len(rest.split()) == 2:
        return {"type": "input", "label": label, "title": "修改這條記憶", "hint": "改成什麼？送出後會再問你一次", "max": 1000,
                "multiline": True, "do": command + " "}
    out = {"type": "command", "label": label, "do": command}
    if command == line_menu.NEW_CHAT:
        out["confirm"] = CONFIRM_NEW
    elif head == line_menu.UI_PANEL and rest.partition(" ")[2].startswith("del "):
        out.update(style="danger", confirm="要取消這個" + ("提醒" if rest.startswith("remind") else "到價通知") + "嗎？")
    return out


def action(native):
    """LINE 的 action dict → 按鈕（還沒有代號）；不能用的回 None。"""
    if not isinstance(native, dict):
        return None
    label, kind = str(native.get("label") or "").strip(), native.get("type")
    if not label:
        return None
    if kind == "postback":
        prompt = line_menu.postback_prompt(native.get("data"))
        if prompt and prompt.partition(" ")[0] == line_menu.FEEDBACK:
            return {"type": "feedback", "label": label, "do": prompt}
        return _action(label, prompt)
    if kind == "uri":
        url = str(native.get("uri") or "")
        return {"type": "link", "label": label, "url": url} if url.startswith("https://") else None
    text = str(native.get("text") or "").replace("\x01", "").strip()
    return {"type": "say", "label": label, "do": text} if text else None


def from_line(message):
    """卡片 → {"title", "sections", "footer"}，照原本由上往下的順序。"""
    contents = message.get("contents") or {}
    title, sections, seen = "", [], set()

    def section(name="", fresh=False):
        if fresh or not sections or sections[-1]["actions"]:
            sections.append({"title": name, "lines": [], "actions": []})
        return sections[-1]

    def text(node):
        nonlocal title
        words = str(node.get("text") or "").strip()
        if not words or words == LINE_ONLY:
            return
        if not title:
            title = words
        elif node.get("weight") == "bold" and len(words) <= 60 and "\n" not in words:
            section(words, fresh=True)
        elif node.get("size") == "xxs" and sections and sections[-1]["actions"] and not sections[-1]["lines"]:
            sections[-1]["lines"].append(words)  # 按鈕下面的小字是在說那顆按鈕，留在同一段
            sections.append({"title": "", "lines": [], "actions": []})
        else:
            section()["lines"].append(words)

    def add(native, style=None):
        made = action(native)
        if made and str(made.get("do")).startswith(NOTIFY):
            made["label"] = _notify(made["label"], made["do"], style)
        key = made and (made["type"], made.get("do") or made.get("view") or made.get("url"))
        if made and key not in seen:
            seen.add(key)
            here = (sections[-1] if sections else section())["actions"]
            if str(made.get("do") or "").startswith(REMIND_DEL):  # 只有 App 的卡多這一顆：Discord 用說的改
                here.append({"type": "command", "label": "改", "do": f"{REMIND}edit-{made['do'][len(REMIND_DEL):]}"})
            here.append(made)

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            kind = node.get("type")
            if kind == "text":
                text(node)
            elif kind == "button":
                add(node.get("action"), node.get("style"))
            elif kind == "separator":
                section(fresh=True)
            elif kind == "box":
                mixed = _has(node, "text") and _has(node, "button")  # 一列「字＋按鈕」自己一段
                if mixed:
                    section(fresh=True)
                walk(node.get("contents"))
                if mixed:
                    section(fresh=True)

    picks = ui_discord.select_items(message)
    plain = ui_discord.without_select_rows(message) if picks else message
    contents = plain.get("contents") or {}
    if plain.get("type") == "text":
        section()["lines"].append(str(plain.get("text") or ""))
    walk((contents.get("header") or {}).get("contents"))
    walk((contents.get("body") or {}).get("contents"))
    if picks:
        section(fresh=True)["actions"].append({
            "type": "select", "label": "選一個",
            "options": [{"label": label, "do": command, "chosen": chosen} for label, command, chosen in picks]})
    section(fresh=True)
    walk((contents.get("footer") or {}).get("contents"))
    pinned = (message.get("pinnedQuickReply") or {}).get("action")
    for native in [pinned] + [(item or {}).get("action") for item in (message.get("quickReply") or {}).get("items") or ()]:
        add(native)
    return fit({"title": title or str(message.get("altText") or "")[:60], "sections": sections, "footer": ""})


def _has(node, kind):
    if isinstance(node, list):
        return any(_has(item, kind) for item in node)
    return isinstance(node, dict) and (node.get("type") == kind or _has(node.get("contents"), kind))


def _nodes(card):
    return bool(card["title"]) + bool(card["footer"]) + sum(
        bool(part["title"]) + len(part["lines"]) + len(part["actions"]) for part in card["sections"])


def fit(card):
    """空的段拿掉；太大就從最長的那段刪字，按鈕最後才動。"""
    card["sections"] = [part for part in card["sections"] if part["title"] or part["lines"] or part["actions"]]
    for part in card["sections"]:
        part["lines"] = [line if len(line) <= MAX_LINE else line[:MAX_LINE - 1] + "…" for line in part["lines"]]
    cut = False
    while _nodes(card) + (cut and not card["footer"]) > MAX_NODES or len(json.dumps(card, ensure_ascii=False).encode()) > MAX_BYTES:
        parts = [part for part in card["sections"] if part["lines"]]
        if parts:
            max(parts, key=lambda part: (len(part["lines"]), sum(map(len, part["lines"]))))["lines"].pop()
        elif card["sections"]:
            (card["sections"][-1]["actions"] or [None]).pop()
            card["sections"] = [part for part in card["sections"] if part["title"] or part["actions"]]
        else:
            break
        cut = True
    if cut and not card["footer"]:
        card["footer"] = "太長了，後面的沒有顯示。"
    return card


def text_of(card):
    """卡片的純文字版（給看不懂卡片的手機、給她自己的紀錄）。"""
    lines = [card["title"]]
    for part in card["sections"]:
        lines += [part["title"], *part["lines"]]
    return "\n".join(line for line in [*lines, card["footer"]] if line)


# ---------- 電腦端直接組的三張 ----------

def _section(title, items, lines=()):
    return {"title": title, "lines": list(lines), "actions": [made for made in items if made]}


def menu(message):
    """全部功能卡（line_menu.main_menu_card）多一顆「開新對話」。"""
    card = from_line(message)
    card["sections"].append(_section("對話", [_action("🆕 開新對話", line_menu.NEW_CHAT)]))
    return fit(card)


PAGES = (("設定頁", "panel"), ("記憶設定", "panel/mem"), ("她的小日記", "diary"), ("我們的月曆", "calendar"))


def console(gpu="", pages=False):
    """控制台：和 Discord #設定 釘選那則同一份按鈕。gpu：顯卡現在的一句話；pages：手機開得了 App 自己的畫面才放那幾顆。"""
    daily, cards = [], []
    graphics = []
    for label, _, value in ui_discord.CONSOLE_BUTTONS:
        if value == "con:mood":
            cards.append({"type": "open", "label": label, "view": "status"})
        elif value in ui_discord.GPU_MODES:
            graphics.append({"type": "command", "label": label, "do": value})
        else:
            made = _action(label, ui_discord.CONSOLE_PROMPTS.get(value, value))
            (daily if made and made["type"] == "input" else cards).append(made)
    cards.append({"type": "open", "label": "🖥 電腦和桌寵", "view": "computer"})
    more = [_section("更多", [{"type": "open", "label": label, "view": "page:" + page} for label, page in PAGES])] if pages else []
    return fit({"title": "控制台", "footer": "",
                "sections": [_section("", daily), _section("", cards), *more,
                             _section("顯卡", graphics, [gpu] if gpu else ())]})


def computer(on, using, lines, manual=True):
    """桌寵和「我在不在電腦前」。on：桌寵程式開著；using：她能不能看電腦；manual：能不能手動說在不在。
    開始看電腦不放按鈕：只能在電腦上按（手機只能關）。"""
    def direct(label, do, **more):
        return {"type": "command", "label": label, "do": DIRECT + do, **more}
    pet = direct("關掉桌寵", "pet-off") if on else direct("打開桌寵", "pet-on")
    where = [direct("我在電腦前", "at-here"), direct("我離開一下", "at-away"), direct("讓她自己判斷", "at-auto"),
             *(direct(f"勿擾 {hours} 小時", f"at-dnd{hours}") for hours in (1, 2, 4))] if manual and using else []
    look = [{**direct("結束用電腦", "using-off"), "style": "danger",
             "confirm": "要讓她完全不看電腦嗎？要再開始，得在電腦上按。"}] if using else []
    return fit({"title": "電腦和桌寵", "footer": "", "sections": [
        _section("桌寵", [pet], ["開著。" if on else "沒有開。"]), _section("你在不在電腦前", where, lines),
        _section("看電腦", look, () if using else ["現在完全不看。要開始的話，請在電腦上按桌寵右鍵「開始用電腦」。"])]})


def edit_reminder(row, note=""):
    """改一個提醒：兩顆輸入先填好現在的。row：line_schedule 的那一筆，None＝已經響過或取消了。"""
    back = {"type": "open", "label": "回提醒清單", "view": "remind"}
    if not row:
        return fit({"title": "改提醒", "footer": "", "sections": [
            _section("", [back], ["找不到這個提醒，可能已經響過或取消了。"])]})
    cycle = line_schedule.REPEATS.get(row["repeat"], "")
    when = line_schedule.fmt_when(row["due"]) + (f"・{cycle}重複" if cycle else "")
    return fit({"title": "改提醒", "footer": "", "sections": [_section(row["text"], [
        {"type": "input", "label": "改時間", "title": "改時間", "hint": "例如：2026-12-26 08:00", "max": 100, "multiline": False,
         "value": datetime.fromtimestamp(row["due"], line_schedule.TAIPEI).strftime("%Y-%m-%d %H:%M"),
         "do": f"{REMIND}when-{row['id']}-"},
        {"type": "input", "label": "改內容", "title": "改內容", "hint": "提醒什麼", "max": 300, "multiline": True,
         "value": row["text"], "do": f"{REMIND}text-{row['id']}-"}, back], [when, *([note] if note else [])])]})


def status(embed):
    """ui_discord.status_embed 的結果（同一份白名單）→ 卡片。"""
    lines = str(embed.get("description") or "").split("\n")
    short = [f"{field['name']}：{field['value']}" for field in embed.get("fields") or () if field.get("inline")]
    long = [f"{field['name']}：{field['value']}" for field in embed.get("fields") or () if not field.get("inline")]
    return fit({"title": str(embed.get("title") or "她的狀態"), "footer": str((embed.get("footer") or {}).get("text") or ""),
                "sections": [_section("", (), lines), _section("", (), short),
                             _section("", [{"type": "open", "label": "重新整理", "view": "status"}], long)]})
