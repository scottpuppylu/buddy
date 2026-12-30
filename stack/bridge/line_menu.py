import re
import threading
import time

from her_name import HER

POSTBACK_PREFIX = "buddy:"
PAGE_SIZE = 6
DSH_PANEL = "/dsh"
DSH_ON = f"{DSH_PANEL} on"
DSH_OFF = f"{DSH_PANEL} off"
DSH_RELOAD = f"{DSH_PANEL} reload"
DSH_MODEL_PANEL = "/dsh-model"
DSH_EFFORT_PANEL = "/dsh-effort"
DSH_SWITCH_PANELS = (DSH_MODEL_PANEL, DSH_EFFORT_PANEL)
DSH_COMMANDS = (DSH_PANEL, DSH_ON, DSH_OFF, DSH_RELOAD) + DSH_SWITCH_PANELS
RESULT_COMMAND = "/result"  # 取回因 reply token 過期而暫存的答案（免費、不用 push）
VOICE_COMMAND = "/voice-get"  # 「🔊 聽語音」：取回背景做好的語音（用這次點擊的回覆額度，不用 push）
CONTROL_COMMANDS = DSH_COMMANDS + (RESULT_COMMAND, VOICE_COMMAND)
REASONING_PANEL = "/reasoning"
MEMORY_PANEL = "/memory"
NEW_CHAT = "/new"
MODELS_PANEL = "/models"
MODEL_PANEL = "/model"
MENU_PANEL = "/menu"
MORE_PANEL = "/more"
HELP_PANEL = "/help"
TASK_PANEL = "/task"
DEEP_PANEL = "/deep"  # 深度研究面板（開關與提問按鈕）
UI_PANEL = "/ui"  # 功能卡（提醒、到價、早報、語音、主動通知），由 line_panels 處理
FEEDBACK = "/fb"  # 回覆下面的 👍👎（line_feedback）
CONTENT_HINT = "請輸入內容"
# 選單按鈕可以送出的指令（postback 白名單用；第一個字是卡片指令即可）。
PANEL_COMMANDS = (
    MODEL_PANEL, MODELS_PANEL, REASONING_PANEL, MEMORY_PANEL, DSH_PANEL,
    NEW_CHAT, MENU_PANEL, MORE_PANEL, HELP_PANEL, TASK_PANEL,
    DSH_MODEL_PANEL, DSH_EFFORT_PANEL, DEEP_PANEL, UI_PANEL, FEEDBACK,
)


def postback(label, command):
    return {"type": "postback", "label": label, "data": POSTBACK_PREFIX + command}


def quick_replies(items):
    return {"items": [
        {"type": "action", "action": postback(label, command)}
        for label, command in items
    ]}


def postback_prompt(data):
    """把 postback data 轉成可執行的指令；不合法就回 None。

    只接受 POSTBACK_PREFIX 開頭、且指令在白名單（CONTROL_COMMANDS／PANEL_COMMANDS）
    的資料，讓 app.py 不必自己重寫一份判斷。
    """
    if not isinstance(data, str) or not data.startswith(POSTBACK_PREFIX):
        return None
    prompt = data.removeprefix(POSTBACK_PREFIX).strip()
    if not prompt:
        return None
    if prompt in CONTROL_COMMANDS or prompt.partition(" ")[0] in PANEL_COMMANDS:
        return prompt
    if voice_token(prompt):
        return prompt
    return None


_VOICE_TOKEN = re.compile(r"n-[0-9a-f]{8}")


def voice_command(token):
    """「🔊 聽語音」按鈕帶這則回覆的編號，舊按鈕不會播到新回覆的語音。"""
    return f"{VOICE_COMMAND} {token}"


def voice_token(prompt):
    """從「/voice-get n-1a2b3c4d」取出編號；沒帶編號或格式不對回 None（光是 /voice-get 是舊版按鈕）。"""
    if not isinstance(prompt, str):
        return None
    head, _, arg = prompt.strip().partition(" ")
    return arg if head == VOICE_COMMAND and _VOICE_TOKEN.fullmatch(arg) else None


# ── 內容型按鈕的一次性輸入流程────────────────────────────────
# 使用者在 LINE 按下「記住內容／搜尋記憶／交辦工作」後，記住「這個聊天室的
# 下一個自由文字要拿來做什麼」；下一個訊息直接當內容處理，不必再打 slash。
# pending 只存在記憶體、只生效一次，超過 TTL 就忽略。純函式，只用標準庫。
PENDING_TTL = 300.0
PENDING_ACTIONS = ("remember", "search", "task", "deep", "remind", "alert", "watch", "city")
PENDING_PROMPTS = {
    "remember": "請直接輸入要記住的事，不用打指令。",
    "search": "請直接輸入要搜尋的關鍵字，不用打指令。",
    "task": "請直接輸入要交辦的內容；要動電腦的，先開工作模式。",
    "deep": "請直接輸入要深度研究的問題（會花比較多 token，約 2–5 分鐘，完成後點「看結果」）。",
    "remind": "請直接輸入要提醒什麼、什麼時候，例如：\n明天早上 8 點繳電話費\n每週五晚上 9 點倒垃圾\n30 分鐘後關瓦斯\n（不想設了就回「取消」）",
    "alert": "請直接輸入股票或貨幣和價格，例如：\n台積電 2400\n日圓低於 0.2\n比特幣跌到 90000\n（不想設了就回「取消」）",
    "watch": "請直接輸入早報要附上的股票或貨幣，用空白隔開，例如：\n2330 鴻海 NVDA 美元 日圓\n（不想改了就回「取消」）",
    "city": "請直接輸入早報天氣的城市，例如：基隆、花蓮、東京、首爾\n（不想改了就回「取消」）",
}
CANCEL_WORDS = ("取消", "算了", "不用了")
# slash 備用寫法與中文同義詞都對到同一種 pending 動作。
PENDING_ALIASES = {
    "remember": "remember", "記住": "remember", "記得": "remember",
    "search": "search", "搜尋": "search",
}
_PENDING_LOCK = threading.Lock()
_PENDING = {}


def pending_key(channel, sender):
    return (str(channel), str(sender))


def pending_action(word):
    """把 /memory 後面的子指令（英文或中文）轉成 pending 動作；不認得回 None。"""
    return PENDING_ALIASES.get(str(word).casefold())


def pending_prompt(action):
    """pending 動作對應的提示文字；未知動作回交辦工作的提示。"""
    return PENDING_PROMPTS.get(action, PENDING_PROMPTS["task"])


def set_pending(channel, sender, action, *, ttl=PENDING_TTL, now=None):
    """記住下一個自由文字要做的動作；action 必須是 PENDING_ACTIONS 之一。"""
    if action not in PENDING_ACTIONS:
        raise ValueError(f"unknown pending action: {action!r}")
    started = time.monotonic() if now is None else now
    with _PENDING_LOCK:
        _PENDING[pending_key(channel, sender)] = (action, started + ttl)


def pop_pending(channel, sender, *, now=None):
    """取出並清除 pending 動作；不存在或已過期回 None（過期也一併清掉）。"""
    key = pending_key(channel, sender)
    with _PENDING_LOCK:
        item = _PENDING.pop(key, None)
    if item is None:
        return None
    action, deadline = item
    current = time.monotonic() if now is None else now
    if current >= deadline:
        return None
    return action


def peek_pending(channel, sender, *, now=None):
    """唯讀查看 pending 動作（不彈出）；不存在或已過期回 None。"""
    item = _PENDING.get(pending_key(channel, sender))
    if item is None:
        return None
    action, deadline = item
    current = time.monotonic() if now is None else now
    if current >= deadline:
        return None
    return action


def clear_pending(channel, sender):
    """放棄 pending（例如使用者改打 slash 指令）。"""
    with _PENDING_LOCK:
        _PENDING.pop(pending_key(channel, sender), None)


def reset_pending():
    """清空全部 pending；只給測試使用。"""
    with _PENDING_LOCK:
        _PENDING.clear()


def memory_card(total, core, technical, episodes, recent):
    body = [
        {"type": "text", "text": f"{HER}的長期記憶", "size": "xl", "weight": "bold", "color": "#162B2B"},
        {"type": "text", "text": f"共 {total} 條 · 核心 {core} · 技術 {technical} · 情節 {episodes}",
         "size": "sm", "color": "#006C55", "wrap": True},
        {"type": "separator", "margin": "md"},
        {"type": "text", "text": "最近更新", "size": "sm", "weight": "bold", "color": "#404B50"},
    ]
    for line in recent or ["（還沒有記憶）"]:
        body.append({"type": "text", "text": line, "size": "xs", "color": "#525C64",
                     "wrap": True, "margin": "sm"})
    body.append({"type": "text", "margin": "md", "wrap": True, "size": "xs", "color": "#404B50",
                 "text": "按下方按鈕：搜尋記憶／記住內容；按下後直接輸入內容。"})
    return {
        "type": "flex", "altText": f"{HER}的長期記憶共 {total} 條。按卡片下方的搜尋記憶或記住內容即可查看或新增。",
        "contents": {
            "type": "bubble",
            "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "18px",
                     "contents": body},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": [
                {"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
                    {"type": "button", "height": "sm", "style": "secondary",
                     "action": postback("搜尋記憶", f"{MEMORY_PANEL} search")},
                    {"type": "button", "height": "sm", "style": "secondary",
                     "action": postback("記住內容", f"{MEMORY_PANEL} remember")},
                ]},
                {"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
                    {"type": "button", "height": "sm", "style": "secondary",
                     "action": postback("重新整理", MEMORY_PANEL)},
                    {"type": "button", "height": "sm", "style": "secondary",
                     "action": postback("使用說明", f"{MEMORY_PANEL} help")},
                ]},
            ]},
        },
        "quickReply": quick_replies([("記憶", MEMORY_PANEL), ("她的大腦", MODELS_PANEL)]),
    }

def _dsh_card_shell(title, body, buttons, quick, alt_text):
    return {
        "type": "flex",
        "altText": alt_text,
        "contents": {
            "type": "bubble",
            "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "18px",
                     "contents": body},
            "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": buttons},
        },
        "quickReply": quick_replies(quick),
    }


def brain_card(state, said=None):
    """模型卡：state＝ob_brain.panel_state()。said＝剛才那一按的結果。"""
    name = next((item["name"] for item in state["models"] if item["id"] == state["model"]), state["model"])
    effort = dict(state["efforts"]).get(state["effort"], state["effort"])

    def small(text, color="#525C64"):
        return {"type": "text", "text": text, "size": "xs", "color": color, "wrap": True}

    def button(chosen, label, command):
        return {"type": "button", "height": "sm", "style": "primary" if chosen else "secondary",
                "action": postback(("✓ " if chosen else "") + label, command)}

    body = [{"type": "text", "text": state["title"], "size": "xl", "weight": "bold", "color": "#162B2B"},
            {"type": "text", "text": f"{name}・思考程度{effort}", "size": "sm", "weight": "bold", "color": "#006047",
             "wrap": True}]
    if said:
        body.append(small(said, "#006047"))
    if state["problem"]:
        body.append(small(state["problem"], "#A12B35"))
    body += [small(state["hint"]), {"type": "separator", "margin": "md"}]
    body += [small(f"{item['name']}：{item['cost']}" + ("。要先存金鑰" if item["no_key"] else ""), "#404B50")
             for item in state["models"]]
    buttons = [button(item["id"] == state["model"], item["name"] + ("（要先存金鑰）" if item["no_key"] else ""),
                      f"{MODEL_PANEL} {item['id']}") for item in state["models"]]
    buttons.append({"type": "box", "layout": "horizontal", "spacing": "sm", "contents": [
        button(value == state["effort"], f"思考{label}", f"{REASONING_PANEL} {value}") for value, label in state["efforts"]]})
    return _dsh_card_shell(state["title"], body, buttons, [("工作模式", DSH_PANEL)],
                           f"{state['title']}：{name}，思考程度{effort}。點下方按鈕換，不用打指令。")


def dsh_card(online, enabled, session, model, error=None):
    status = "工作模式：已開啟" if enabled else "工作模式：已關閉"
    engine = "引擎：在線" if online else "引擎：離線"
    body = [
        {"type": "text", "text": "DSH 工作模式", "size": "xl", "weight": "bold", "color": "#162B2B"},
        {"type": "text", "text": status, "size": "sm", "weight": "bold",
         "color": "#006047" if enabled else "#525C64"},
        {"type": "text", "text": f"{engine} · {model}", "size": "xs", "color": "#525C64", "wrap": True},
    ]
    detail = (
        f"{HER}照常聊天，也能在這台電腦上幫你做事（檔案、程式、截圖），直接跟她說就好。"
        if enabled else
        f"{HER}照常聊天、查資料，不能動電腦。要她用電腦時，先開啟工作模式。"
    )
    body.append({"type": "text", "text": detail, "size": "sm", "color": "#404B50", "wrap": True, "margin": "md"})
    session_text = "工作階段：進行中（會延續前面的工作）" if session else "工作階段：尚未開始"
    body.append({"type": "text", "text": session_text, "size": "xs", "color": "#525C64", "wrap": True})
    if not online:
        detail = "DSH 服務目前離線，她暫時做不了電腦上的工作。先「關掉夥伴」再「打開夥伴」就會重開；還是不行就把電腦重開。"
        if error:
            detail += f"\n原因：{error[:300]}"
        body.append({"type": "text", "text": detail, "size": "xs", "color": "#A12B35", "wrap": True})
    buttons = [{
        "type": "button", "height": "sm", "style": "primary",
        "color": "#A12B35" if enabled else "#006C55",
        "action": postback("關閉工作模式" if enabled else "開啟工作模式",
                           DSH_OFF if enabled else DSH_ON),
    }]
    buttons.append({
        "type": "button", "height": "sm", "style": "secondary",
        "action": postback("交辦工作", TASK_PANEL),
    })
    buttons.append({"type": "button", "height": "sm", "style": "secondary",
                    "action": postback("換她的模型", MODELS_PANEL)})
    bubble = {
        "type": "bubble",
        "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "18px", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "spacing": "sm", "contents": buttons},
    }
    return {
        "type": "flex",
        "altText": f"DSH {status}。點下方按鈕開啟或調整。",
        "contents": bubble,
        "quickReply": quick_replies([
            ("換她的模型", MODELS_PANEL), ("工作模式", DSH_PANEL),
        ]),
    }

# 全部功能卡：每個功能都有一顆按鈕，按分類排，平常不用打任何指令。
MENU_SECTIONS = (
    ("生活助理", (
        ("⏰ 提醒", f"{UI_PANEL} remind"), ("📈 到價通知", f"{UI_PANEL} alert"),
        ("☀️ 每日早報", f"{UI_PANEL} morning"), ("🔔 主動通知", f"{UI_PANEL} notify"),
    )),
    (HER, (
        ("🎙 語音回覆", f"{UI_PANEL} voice"), ("🧠 記憶", MEMORY_PANEL),
    )),
    ("進階", (
        ("🤖 她的大腦", MODELS_PANEL), ("🛠 工作模式", DSH_PANEL),
        ("📨 交辦工作", TASK_PANEL), 
        ("深度研究（少用）", DEEP_PANEL),  # 平常她自己查就夠，放最後
    )),
)
MENU_ACTIONS = tuple(item for _, items in MENU_SECTIONS for item in items)


def _menu_button(label, command):
    return {"type": "button", "height": "sm", "style": "secondary",
            "action": postback(label, command)}


def main_menu_card():
    """全部功能：三個分類、每個功能一顆按鈕，最下面是使用說明。"""
    body = [
        {"type": "text", "text": f"{HER}的全部功能", "size": "xl", "weight": "bold", "color": "#162B2B"},
        {"type": "text", "text": "點按鈕就好，不用打指令；要輸入內容的會再提示你。", "size": "xs",
         "color": "#525C64", "wrap": True, "margin": "sm"},
    ]
    for title, items in MENU_SECTIONS:
        body.append({"type": "text", "text": title, "size": "sm", "weight": "bold", "color": "#006C55",
                     "margin": "lg"})
        for index in range(0, len(items), 2):
            body.append({"type": "box", "layout": "horizontal", "spacing": "sm", "margin": "sm",
                         "contents": [_menu_button(*item) for item in items[index:index + 2]]})
    return {
        "type": "flex", "altText": f"{HER}的全部功能：提醒、到價、早報、通知、語音、記憶、她的大腦與工作模式。",
        "contents": {
            "type": "bubble", "size": "mega",
            "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "16px",
                     "contents": body},
            "footer": {"type": "box", "layout": "vertical", "contents": [
                {"type": "button", "height": "sm", "style": "link", "action": postback("使用說明", HELP_PANEL)},
            ]},
        },
        "quickReply": quick_replies([("說明", HELP_PANEL)]),
    }


def deep_card(enabled):
    """深度研究面板：顯示開關狀態，給開啟／關閉與「提問」按鈕。"""
    state = "目前：開啟" if enabled else "目前：關閉"
    buttons = [
        {"type": "button", "height": "sm", "style": "primary",
         "action": postback("關閉深度研究" if enabled else "開啟深度研究",
                            f"{DEEP_PANEL} {'off' if enabled else 'on'}")},
    ]
    if enabled:
        buttons.insert(0, {"type": "button", "height": "sm", "style": "primary",
                           "action": postback("提出研究問題", f"{DEEP_PANEL} ask")})
    body = [
        {"type": "text", "text": "深度研究", "size": "xl", "weight": "bold", "color": "#162B2B"},
        {"type": "text", "text": state, "size": "md", "weight": "bold", "margin": "sm",
         "color": "#1B7F5C" if enabled else "#8A5A00"},
        {"type": "text", "text": f"{HER}會先擬計畫、分頭平行查、最後核對來源再給答案，約 2–5 分鐘，"
                                 "完成後點「看結果」。很耗 token（約一般聊天的 5–15 倍），用完記得關閉。",
         "size": "xs", "color": "#525C64", "wrap": True, "margin": "md"},
        {"type": "separator", "margin": "md"},
        *buttons,
    ]
    return {
        "type": "flex", "altText": f"深度研究（{state}）：開關與提問按鈕。",
        "contents": {
            "type": "bubble", "size": "mega",
            "body": {"type": "box", "layout": "vertical", "spacing": "sm", "paddingAll": "16px",
                     "contents": body},
        },
        "quickReply": quick_replies([("主選單", MENU_PANEL), ("說明", HELP_PANEL)]),
    }


def help_text():
    """說明：照按鈕的分類講，每項都說按哪裡。"""
    return (
        f"{HER}使用說明\n"
        "平常不用打指令：聊天室下方的選單、每則回覆下面的「☰ 功能」都點得到全部功能。\n\n"
        "【生活助理】\n"
        "⏰ 提醒：按「新增提醒」後直接打「明天 8 點繳電話費」；清單上每個提醒都有「取消」。"
        "聊天時直接說「每週五晚上 9 點提醒我倒垃圾」也可以。\n"
        "📈 到價通知：按「新增到價」後打「台積電 2400」「日圓低於 0.2」，到價就通知你。\n"
        "☀️ 每日早報：按時間就開啟，可選天氣城市、改關注清單，或「現在看一份」。\n"
        "🔔 主動通知：到價、生日提醒她、每月讓她看記了你什麼、服務警示、週報，每項一顆開關。\n"
        "提醒、早報和通知送到哪邊，看設定頁的「主動訊息和通知送哪邊」。\n\n"
        f"【{HER}】\n"
        f"🎙 語音回覆：可以用，由她決定（預設；你傳語音來她用語音回）、關閉（只回文字）。直接錄音傳給{HER}，一律會轉成文字回答。\n"
        "🧠 記憶：瀏覽長期記憶；按搜尋記憶、記住內容後直接輸入內容即可。\n"
        "\n"
        "【進階】\n"
        "🤖 她的大腦：換平常聊天用的模型和思考程度。想得越深越慢；模型旁邊寫著花費大約是 Haiku 的幾倍。\n"
        f"🛠 工作模式：開著時{HER}可以用電腦（檔案、程式、截圖）；關著就不能動，聊天和查資料照常。\n"
        "📨 交辦工作：按下後直接輸入要交辦的內容，下一個訊息她就照著做。要動電腦的，先開工作模式。\n"
        "深度研究：平常問她就會自己查，用不到這個；很耗 token（約一般聊天的 5–15 倍），平常關著。\n\n"
        "回答下面的按鈕是建議追問，點一下就問。"
        "原本的指令（/new、/model、/memory、/提醒、/早報、/語音、/通知）都保留當備用。"
    )

