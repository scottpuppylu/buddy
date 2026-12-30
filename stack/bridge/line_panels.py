"""夥伴的功能卡：提醒、到價、早報、語音、主動通知，全部用按鈕操作。

按鈕送出的 postback 一律是「/ui <功能> [動作]」，按下後回傳更新過的同一張卡，
最上面附一行剛剛做了什麼，使用者不用打指令也不用記編號。
"""
import json
import re
import time

from her_name import HER
import line_care
import line_menu
import line_schedule
import line_voice

UI = line_menu.UI_PANEL
MORNING_TIMES = ("06:30", "07:00", "07:30", "08:00")
MORNING_CITIES = ("台北", "新北", "桃園", "台中", "台南", "高雄")
VOICE_MODES = (
    ("off", "關閉", "只回文字"),
    ("auto", line_voice.USABLE, "預設：你傳語音來她用語音回，其他時候她自己決定"),
)
NOTIFY_HINTS = {
    "到價": "股票或匯率到你設的價格",
    "生日": "記憶裡的生日、紀念日當天讓她知道，要不要祝賀她自己決定",
    "記憶回顧": "每月 1 號讓她看一眼這個月記了你哪些事，要不要跟你對由她",
    "健康警示": f"{HER}的服務掛掉或恢復時",
    "週報": "週日晚上的使用量報告",
    "評測退步": "每週品質評測分數掉下來時",
}
LIST_LIMIT = 8
GREEN, GREY, RED, INK = "#006C55", "#525C64", "#A12B35", "#162B2B"


# ---------- 卡片零件 ----------

def text(value, *, size="sm", color=GREY, bold=False, margin=None, flex=None):
    node = {"type": "text", "text": value, "size": size, "color": color, "wrap": True}
    if bold:
        node["weight"] = "bold"
    if margin:
        node["margin"] = margin
    if flex is not None:
        node["flex"] = flex
    return node


def button(label, command, *, primary=False, color=None, flex=None):
    node = {"type": "button", "height": "sm", "style": "primary" if primary else "secondary",
            "action": line_menu.postback(label[:20], command)}
    if color:
        node["color"] = color
    if flex is not None:
        node["flex"] = flex
    return node


def row(*items):
    return {"type": "box", "layout": "horizontal", "spacing": "sm", "margin": "sm", "contents": list(items)}


def grid(buttons, per_row):
    return [row(*buttons[index:index + per_row]) for index in range(0, len(buttons), per_row)]


def card(title, summary, body, footer, notice=None, alt=None):
    contents = [text(title, size="xl", color=INK, bold=True)]
    if notice:
        contents.append({"type": "box", "layout": "vertical", "paddingAll": "8px", "cornerRadius": "8px",
                         "backgroundColor": "#E1F4EB", "margin": "sm",
                         "contents": [text(notice, color="#004D3A")]})
    contents.extend(summary)
    if body:
        contents.append({"type": "separator", "margin": "md"})
        contents.extend(body)
    bubble = {"type": "bubble", "size": "mega",
              "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "16px",
                       "contents": contents}}
    if footer:
        bubble["footer"] = {"type": "box", "layout": "vertical", "spacing": "sm", "contents": footer}
    head = f"{notice}\n" if notice else ""
    return {"type": "flex", "altText": (head + (alt or title))[:400], "contents": bubble,
            "quickReply": line_menu.quick_replies([("☰ 全部功能", line_menu.MENU_PANEL)])}


def short(reply):
    """把指令回覆裡教人打字的那幾句拿掉，留在卡片最上面當結果提示。"""
    lines = [line for line in str(reply or "").splitlines() if line.strip() and "傳「" not in line]
    return "\n".join(lines)[:300]


# ---------- 提醒 ----------

def remind_card(db, channel, sender, notice=None):
    rows = db.execute("SELECT id, text, due, repeat FROM reminders WHERE channel=? AND sender=? AND done=0 "
                      "ORDER BY due LIMIT ?", (channel, sender, LIST_LIMIT + 1)).fetchall()
    body = []
    for item in rows[:LIST_LIMIT]:
        cycle = line_schedule.REPEATS.get(item["repeat"], "")
        when = line_schedule.fmt_when(item["due"]) + (f"・{cycle}" if cycle else "")
        body.append(row(
            {"type": "box", "layout": "vertical", "flex": 4, "contents": [
                text(item["text"], color=INK, bold=True), text(when, size="xs")]},
            button("取消", f"{UI} remind del {item['id']}", flex=2)))
    if len(rows) > LIST_LIMIT:
        body.append(text("還有更多，先取消前面的就會顯示。", size="xs", margin="sm"))
    summary = [text(f"共 {len(rows) if len(rows) <= LIST_LIMIT else f'{LIST_LIMIT}+'} 個提醒" if rows
                    else "目前沒有提醒。按「新增提醒」，或聊天時直接說「明天 8 點提醒我繳費」也可以。")]
    footer = [button("＋ 新增提醒", f"{UI} remind add", primary=True, color=GREEN),
              button("重新整理", f"{UI} remind")]
    return card("⏰ 提醒", summary, body, footer, notice, alt="提醒清單，可以新增或取消。")


# ---------- 到價 ----------

def alert_card(db, channel, sender, notice=None):
    rows = db.execute("SELECT id, label, op, target FROM price_alerts WHERE channel=? AND sender=? AND done=0 "
                      "ORDER BY id LIMIT ?", (channel, sender, LIST_LIMIT)).fetchall()
    body = [row(text(f"{item['label']} {'漲到' if item['op'] == 'above' else '跌到'} {item['target']:g}",
                     color=INK, bold=True, flex=4),
                button("取消", f"{UI} alert del {item['id']}", flex=2)) for item in rows]
    summary = [text(f"共 {len(rows)} 個到價通知，大約每 5 分鐘看一次。" if rows
                    else "目前沒有到價通知。按「新增到價」輸入股票或貨幣和價格就好。")]
    if not line_care.enabled(db, channel, sender, "alerts"):
        summary.append(text("到價通知目前在「主動通知」裡被關掉了，不會推給你。", size="xs", color=RED))
    footer = [button("＋ 新增到價", f"{UI} alert add", primary=True, color=GREEN),
              button("重新整理", f"{UI} alert")]
    return card("📈 到價通知", summary, body, footer, notice, alt="到價通知清單，可以新增或取消。")


# 這是「新增到價」那一格的欄位（按了按鈕才問），不是聊天的句型
_ALERT_FIELDS = re.compile(r"^(?P<what>.+?)\s*(?P<op>漲到|漲破|突破|高於|超過|跌到|跌破|低於|到)?\s*(?P<target>\d+(?:\.\d+)?)"
                           r"\s*(?:元|塊|美元)?\s*(?:就?(?:通知|提醒|告訴)我)?$")


def alert_fields(value):
    """「台積電 2400」「日圓低於0.2」拆成 (名稱, 方向, 價格)；沒寫方向＝""（照現價判斷），拆不出來＝None。"""
    match = _ALERT_FIELDS.match(" ".join(str(value or "").split()))
    if not match:
        return None
    side = {"跌到": "below", "跌破": "below", "低於": "below", "到": "", None: ""}.get(match["op"], "above")
    return match["what"].strip(), side, float(match["target"])


async def add_alert(db, webui, channel, sender, value):
    fields = alert_fields(value)
    return await line_care.add_alert(db, webui, channel, sender, *fields) if fields else None


# ---------- 早報 ----------

def morning_card(db, channel, sender, notice=None):
    state = line_schedule.morning_row(db, channel, sender)
    watch = json.loads(state["watch"] or "[]")
    on = bool(state["enabled"])
    summary = [
        text(f"目前：{'開啟' if on else '關閉'}" + (f"・每天 {state['at']}" if on else ""),
             size="md", color=GREEN if on else GREY, bold=True),
        text(f"天氣城市：{state['city']}　關注：{' '.join(watch) if watch else '還沒設定'}", size="xs"),
        text("內容：天氣、關注的股票匯率、今天的提醒、新聞重點。一天一則，送到哪邊看設定頁「主動訊息和通知送哪邊」。",
             size="xs"),
    ]
    times = [button(("✓" if on and state["at"] == at else "") + at, f"{UI} morning on {at}",
                    primary=on and state["at"] == at, color=GREEN if on and state["at"] == at else None)
             for at in MORNING_TIMES]
    cities = [button(("✓" if state["city"] == city else "") + city, f"{UI} morning city {city}",
                     primary=state["city"] == city, color=GREEN if state["city"] == city else None)
              for city in MORNING_CITIES]
    body = [text("幾點送（按了就開啟）", size="xs", color=INK, bold=True), *grid(times, 4),
            text("天氣城市", size="xs", color=INK, bold=True, margin="md"), *grid(cities, 3),
            row(button("其他城市", f"{UI} morning city"))]
    footer = [
        row(button("現在看一份", f"{UI} morning now", primary=True, color=GREEN),
            button("改關注清單", f"{UI} morning watch")),
        row(button("清空關注", f"{UI} morning clear"),
            button("關閉早報" if on else "開啟早報", f"{UI} morning {'off' if on else 'on'}",
                   primary=not on, color=None if on else GREEN)),
    ]
    return card("☀️ 每日早報", summary, body, footer, notice, alt=f"每日早報：{'開啟' if on else '關閉'}。")


# ---------- 語音 ----------

def voice_card(db, channel, sender, notice=None):
    current = line_voice.mode(db, channel, sender)
    name = next(label for key, label, _ in VOICE_MODES if (key == "off") == (current == "off"))
    summary = [text(f"目前：{name}", size="md", color=GREEN if current != "off" else GREY, bold=True),
               text(f"你傳語音給{HER}，一律會先轉成文字再回答；這裡設定的是{HER}能不能用聲音回你。", size="xs"),
               text("文字先到，語音跟著到。",
                    size="xs")]
    body = []
    for key, label, hint in VOICE_MODES:
        chosen = (key == "off") == (current == "off")
        body.append(button(("✓ " if chosen else "") + label, f"{UI} voice {key}",
                           primary=chosen, color=GREEN if chosen else None))
        body.append(text(hint, size="xxs"))
    return card("🎙 語音回覆", summary, body, [], notice, alt=f"語音回覆：{name}。")


# ---------- 主動通知 ----------

def notify_card(db, channel, sender, notice=None):
    summary = [text(f"{HER}會主動傳給你的通知。", size="xs")]
    body = []
    for label, key in line_care.SWITCHES.items():
        on = line_care.enabled(db, channel, sender, key)
        body.append(row(
            {"type": "box", "layout": "vertical", "flex": 4, "contents": [
                text(label, color=INK, bold=True), text(NOTIFY_HINTS[label], size="xxs")]},
            button("開" if on else "關", f"{UI} notify {label} {'off' if on else 'on'}",
                   primary=on, color=GREEN if on else None, flex=2)))
    body.append(text("按右邊的按鈕就會切換開關。", size="xxs", margin="md"))
    body.extend(route_rows(db, sender))
    if phones(sender):
        body.append(button("配對的手機", f"{UI} phone"))
    return card("🔔 主動通知", summary, body, [], notice, alt="主動通知開關。")


# 手機掉了，人不在電腦前也能從 Discord 解除配對（配對頁只在這台電腦上打得開）
def phones(sender):
    """配對過的手機；App 沒開、不是主人就沒有。"""
    import xl_app_run  # noqa: PLC0415
    live = xl_app_run.RUN["live"]
    return live.devices.list() if live is not None and sender == live.hooks["owner"]() else []


def phone_card(db, channel, sender, notice=None, asking=""):
    body = []
    for phone in phones(sender):
        name, when = phone["name"] or "沒有名字的手機", time.strftime("%Y-%m-%d %H:%M", time.localtime(phone["paired_at"]))
        body.extend([text(name, color=INK, bold=True, margin="md"), text(f"{when} 配對", size="xxs")])
        if phone["id"] == asking:
            body.extend([text("解除後，這支手機馬上不能再跟她聊、也收不到新訊息；已經在手機裡的內容不會消失。要再用就得在電腦前重新掃碼。", size="xs"),
                         row(button("確定解除", f"{UI} phone drop {asking}", primary=True), button("先不要", f"{UI} phone"))])
        else:
            body.append(button("解除配對", f"{UI} phone ask {phone['id']}"))
    summary = [text("手機掉了或換新的，在這裡解除。" if body else "現在沒有配對的手機。", size="xs")]
    return card("📱 配對的手機", summary, body, [button("回主動通知", f"{UI} notify")], notice, alt="配對的手機。")


def unpair(sender, ident):
    import xl_app_run  # noqa: PLC0415
    name = next((phone["name"] or "那支手機" for phone in phones(sender) if phone["id"] == ident), None)
    if name is None or not xl_app_run.RUN["live"].gateway.unpair(ident):
        return "這支手機已經不在配對名單裡了。"
    return f"「{name}」解除配對了。"


# 主動訊息和通知送哪邊。只有 Discord 打開時才多這一段（關著時卡片跟以前一模一樣）
ROUTE_VALUES = {"with_app": "Discord＋App", "discord": "Discord", "app": "App"}


def route_rows(db, sender):
    import transport  # noqa: PLC0415
    if not transport.discord_enabled(db):
        return []
    import notify_route  # noqa: PLC0415
    current = notify_route.preference(db, sender)
    buttons = [button(value, f"{UI} notify route {key}", primary=value == current,
                      color=GREEN if value == current else None, flex=2)
               for key, value in ROUTE_VALUES.items()]
    return [{"type": "separator", "margin": "md"},
            text("主動訊息和通知送哪邊", color=INK, bold=True, margin="md"),
            text(f"提醒、早報、主動找你送 Discord 的 #{HER}；系統通知送 #設定。選有 App 的，她說的話也會到手機 App。暫時送不出去會先存著，之後補送。",
                 size="xxs"),
            row(*buttons)]


def route_command(db, sender, key):
    import discord_routes  # noqa: PLC0415
    import notify_route  # noqa: PLC0415
    import transport  # noqa: PLC0415
    if not transport.discord_enabled(db):
        return "Discord 沒有打開；主動訊息和通知會先存著，打開後補送。"
    if key not in ROUTE_VALUES:
        return "不認得這個選項。"
    return discord_routes.set_setting(db, sender, notify_route.SETTING, ROUTE_VALUES[key])


# ---------- 分派 ----------

CARDS = {"remind": remind_card, "alert": alert_card, "morning": morning_card, "voice": voice_card,
         "notify": notify_card, "phone": phone_card}


def is_command(prompt):
    return isinstance(prompt, str) and prompt.split(maxsplit=1)[:1] == [UI]


async def handle(db, webui, channel, sender, prompt):
    """處理「/ui …」按鈕；回傳卡片 dict 或提示文字（要使用者接著輸入內容時）。"""
    parts = prompt.split()[1:]
    panel = parts[0] if parts else ""
    action = parts[1] if len(parts) > 1 else ""
    args = parts[2:]
    if panel not in CARDS:
        return line_menu.main_menu_card()
    notice = None
    if panel == "remind":
        if action == "add":
            return start_input(channel, sender, "remind")
        if action == "del" and args and args[0].isdigit():
            notice = line_schedule.cancel_reminder(db, channel, sender, int(args[0]))
    elif panel == "alert":
        if action == "add":
            return start_input(channel, sender, "alert")
        if action == "del" and args and args[0].isdigit():
            notice = short(await line_care.handle(db, webui, channel, sender, f"取消到價 {args[0]}"))
    elif panel == "morning":
        now = line_schedule.now_taipei()
        if action == "now":
            return await line_schedule.morning_command(db, webui, channel, sender, "現在", now)
        if action == "watch":
            return start_input(channel, sender, "watch")
        if action == "city" and not args:
            return start_input(channel, sender, "city")
        rest = {"on": "開", "off": "關", "city": "城市", "clear": "關注 清空"}.get(action)
        if rest:
            notice = short(await line_schedule.morning_command(
                db, webui, channel, sender, " ".join([rest, *args]), now))
    elif panel == "voice" and action in ("on", "auto", "off"):
        notice = line_voice.command(db, channel, sender, f"/語音 {action}")
    elif panel == "notify" and action == "route" and args[:1] and args[0] in ROUTE_VALUES:
        notice = route_command(db, sender, args[0])
    elif panel == "notify" and action in line_care.SWITCHES and args[:1] in (["on"], ["off"]):
        notice = line_care.notify_command(db, channel, sender, f"{action} {args[0]}")
    elif panel == "phone" and action == "ask" and args:
        return phone_card(db, channel, sender, asking=args[0])
    elif panel == "phone" and action == "drop" and args:
        notice = unpair(sender, args[0])
    return CARDS[panel](db, channel, sender, notice)


def start_input(channel, sender, action):
    line_menu.set_pending(channel, sender, action)
    return line_menu.pending_prompt(action)


async def finish_input(db, webui, channel, sender, action, value):
    """按了「新增提醒／新增到價／改關注／其他城市」之後，使用者輸入的那一句。"""
    now = line_schedule.now_taipei()
    if action == "remind":
        reply = await line_schedule.add_reminder(db, webui, channel, sender, value, now)
        if reply.startswith("好，記下來了"):
            return remind_card(db, channel, sender, short(reply))
        return reply
    if action == "alert":
        reply = await add_alert(db, webui, channel, sender, value)
        if not reply:
            return "我認不出這個股票或貨幣耶 😅 例如「台積電 2400」「日圓低於 0.2」「比特幣跌到 90000」。"
        if reply.startswith("好，"):
            return alert_card(db, channel, sender, short(reply))
        return reply
    if action == "watch":
        reply = await line_schedule.morning_command(db, webui, channel, sender, f"關注 {value}", now)
        return morning_card(db, channel, sender, short(reply))
    if action == "city":
        reply = await line_schedule.morning_command(db, webui, channel, sender, f"城市 {value.strip()}", now)
        return morning_card(db, channel, sender, short(reply))
    return None
