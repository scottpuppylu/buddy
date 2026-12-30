"""Discord 的常駐入口與卡片升級：控制台、Modal、select menu、心情和狀態卡。

- 控制台：#設定 釘選一則，8 顆持久按鈕。custom_id 都是固定的白名單字串（modal:…、con:…、
  buddy:…），不靠程序裡的快取，重啟後照樣能按。
- Modal：「等下一句」的 8 種輸入（remember、search、task、deep、remind、alert、watch、city）
  在 Discord 改成按鈕跳輸入框。按鈕 custom_id＝"modal:<動作>"；gateway 收到時 3 秒內直接回 type 9（不先 defer），
  送出（type 5）後包成一筆內部 job（MODAL_JOB 開頭），worker 取出時 unwrap_job 換回「等下一句＋那段文字」，
  之後照 LINE 原本的 pending 流程走（line_menu.set_pending → process_turn 的 pop_pending）。
- select menu：卡片裡掛在列（box）上的 postback（模型清單）畫成 select，每個最多 25 個選項；
  選項的 value 用和按鈕一樣的 custom_id（太長就是短 key，存在 sqlite 的 discord_say_cache）。
- 心情和狀態卡：只挑 line_control_status.collect 的心情標籤、燈號、幾個現況；timeline（含她主動傳的原句）、
  心情原因這類內在文字一律不放。只送 #設定。
- 這個模組不 import discord、不 import transport（transport 會 import 這裡）。
"""
import json

import line_menu

MODAL_PREFIX = "modal:"
MODAL_JOB = "\x01modal "   # 內部 job 標記；文字訊息開頭是 \x01 的 gateway 早就丟掉，不能假冒
MODAL_FIELD = "text"
CONSOLE_PREFIX = "con:"
SELECT_PREFIX = "pick:"
SELECT_MAX = 25            # Discord：一個 select 最多 25 個選項
SELECT_LABEL = 100         # 選項文字上限
EMBED_TITLE = 256
EMBED_DESCRIPTION = 4096
EMBED_TOTAL = 6000
EMBED_FIELDS = 25
EMBED_FIELD_NAME = 256
EMBED_FIELD_VALUE = 1024
EMBED_COLOR = 0x2F8F6F
EPHEMERAL = 64             # interaction 回覆 flags：只有按的人看得到

# 會觸發「等下一句」的按鈕指令 → Modal 動作（和 line_menu.PENDING_ACTIONS 同一份）
MODAL_COMMANDS = {
    line_menu.TASK_PANEL: "task",
    f"{line_menu.MEMORY_PANEL} remember": "remember",
    f"{line_menu.MEMORY_PANEL} search": "search",
    f"{line_menu.DEEP_PANEL} ask": "deep",
    f"{line_menu.UI_PANEL} remind add": "remind",
    f"{line_menu.UI_PANEL} alert add": "alert",
    f"{line_menu.UI_PANEL} morning watch": "watch",
    f"{line_menu.UI_PANEL} morning city": "city",
}
# 動作 → (標題 ≤45, 欄位名稱 ≤45, 提示 ≤100, 樣式 1＝一行／2＝多行, 最多幾字)
MODALS = {
    "remember": ("🧠 記住", "要記住的事", "例如：我不吃香菜", 2, 1000),
    "search": ("🔎 搜尋記憶", "要搜尋的關鍵字", "例如：生日", 1, 200),
    "task": ("📨 交辦工作", "要交辦的內容", "要動電腦的，先開工作模式", 2, 2000),
    "deep": ("🔬 深度研究", "要深度研究的問題", "會花比較多 token，約 2–5 分鐘", 2, 1000),
    "remind": ("⏰ 提醒我", "提醒什麼、什麼時候", "例如：明天早上 8 點繳電話費／30 分鐘後關瓦斯", 2, 300),
    "alert": ("📈 新增到價", "股票或貨幣和價格", "例如：台積電 2400／日圓低於 0.2", 1, 100),
    "watch": ("📰 早報關注清單", "股票或貨幣（用空白隔開）", "例如：2330 鴻海 NVDA 美元 日圓", 1, 200),
    "city": ("🌤 早報天氣城市", "城市", "例如：基隆、花蓮、東京、首爾", 1, 40),
}

# 控制台：(文字, 種類, 值)。command 走 LINE 同一份白名單（modal 的那兩顆會畫成 modal:…）；console＝con: 白名單
CONSOLE_TEXT = ("🎛 控制台\n常用的都在這裡：按「提醒我」「記住」會跳出輸入框；卡片和狀態都放在這個頻道。\n"
                "要玩遊戲按「🎮 我在玩遊戲」把顯卡讓出來，玩完按「🖥️ 顯卡可以用」；bot 的狀態欄會跟著顯示。\n"
                "設定頁開了「自動讓路」又不想被它切，按「📌 顯卡強制可用」。")
# 顯卡開關（旗標檔 line_gpu_flag），gateway 直接切、ephemeral 回目前狀態，不排隊
# 三段＝我在玩遊戲（讓出）／顯卡可以用（平常）／強制可用（自動讓路偵測到也不讓）
GPU_GAME = "con:gpu-game"
GPU_FREE = "con:gpu-free"
GPU_FORCE = "con:gpu-force"
GPU_MODES = {GPU_GAME: "yield", GPU_FREE: "auto", GPU_FORCE: "free"}
CONSOLE_BUTTONS = (
    ("⏰ 提醒我", "command", f"{line_menu.UI_PANEL} remind add"),
    ("🧠 記住", "command", f"{line_menu.MEMORY_PANEL} remember"),
    ("☰ 全部功能", "console", "con:menu"),
    ("🛠 工作模式", "console", "con:work"),
    ("🙂 心情和狀態", "console", "con:mood"),
    ("⚙️ 設定頁", "console", "con:panel"),
    ("🎮 我在玩遊戲（顯卡讓出）", "console", GPU_GAME),
    ("🖥️ 顯卡可以用", "console", GPU_FREE),
    ("📌 顯卡強制可用", "console", GPU_FORCE),
)
CONSOLE_PROMPTS = {"con:menu": line_menu.MENU_PANEL, "con:work": line_menu.DSH_PANEL}  # 按了照一般按鈕排隊
CONSOLE_DIRECT = ("con:mood", "con:panel", GPU_GAME, GPU_FREE, GPU_FORCE)  # gateway 直接回（狀態卡、ephemeral 網址、顯卡），不排隊
CONSOLE_IDS = frozenset(CONSOLE_PROMPTS) | frozenset(CONSOLE_DIRECT)
PANEL_OPENING = "⚙️ 正在開設定頁。快的話十秒，慢的時候要幾分鐘，好了這裡會變成按鈕。"
PANEL_LINK = ("⚙️ 網頁設定頁好了（只有你看得到）。\n"
              "{minutes} 分鐘沒用會自己關，到時候連結就失效，要用再按一次「⚙️ 設定頁」。")
PANEL_NONE = ("設定頁現在打不開：可能是新網址還沒通（慢的時候要二十幾分鐘），也可能是家裡網路不穩。過幾分鐘再按一次，會接著等；"
              "急的話在電腦上對桌寵按右鍵，從那裡開設定頁。")
STATUS_MOVED = "心情和狀態已放到 #設定 ↗"
STATUS_FAILED = "狀態卡現在拿不到，等一下再按一次。"
STATUS_NO_ROOM = "要先登記 #設定 頻道，狀態卡才有地方放（設定頁 → Discord）。"
LEVEL_DOT = {"ok": "🟢", "warn": "🟡", "bad": "🔴", "off": "⚪"}


# ---------- Modal ----------

def modal_command(command):
    """按鈕指令（不含 buddy: 前綴）→ Modal 動作；不是「等下一句」那 8 種回 None。"""
    return MODAL_COMMANDS.get(str(command or "").strip())


def modal_action(custom_id):
    """"modal:<動作>" → 動作；不認得的回 None（偽造的 custom_id 擋掉）。"""
    if not isinstance(custom_id, str) or not custom_id.startswith(MODAL_PREFIX):
        return None
    action = custom_id[len(MODAL_PREFIX):]
    return action if action in MODALS else None


def modal_payload(action):
    """interaction callback 的 body：type 9（MODAL），一個文字欄位（舊版 action row 形狀，不用 Components）。"""
    title, label, placeholder, style, limit = MODALS[action]
    return {"type": 9, "data": {
        "custom_id": MODAL_PREFIX + action, "title": title[:45],
        "components": [{"type": 1, "components": [{
            "type": 4, "custom_id": MODAL_FIELD, "style": style, "label": label[:45],
            "placeholder": placeholder[:100], "required": True, "min_length": 1, "max_length": limit,
        }]}],
    }}


def modal_text(data):
    """MODAL_SUBMIT 的 data → 使用者填的字。認兩種形狀：action row 包 text input、Label（type 18）的 component。"""
    def walk(items):
        for item in items or ():
            if not isinstance(item, dict):
                continue
            if item.get("type") == 4 and item.get("custom_id") == MODAL_FIELD:
                return item.get("value")
            nested = item.get("components")
            if nested is None and isinstance(item.get("component"), dict):
                nested = [item["component"]]
            found = walk(nested)
            if found is not None:
                return found
        return None
    value = walk((data or {}).get("components"))
    return value if isinstance(value, str) else ""


def modal_job(action, text):
    """送出的 Modal → 排隊用的內部 prompt（worker 取出時 unwrap_job 換回來）。"""
    return MODAL_JOB + json.dumps({"action": action, "text": text}, ensure_ascii=False)


def parse_modal_job(prompt):
    """MODAL_JOB 開頭的內部 prompt → (動作, 填的字)；不是 Modal 的、壞掉的（動作不認得、沒填字）回 (None, "")。
    舊 worker（unwrap_job）和收發站共用。"""
    if not (isinstance(prompt, str) and prompt.startswith(MODAL_JOB)):
        return None, ""
    try:
        meta = json.loads(prompt[len(MODAL_JOB):])
        action, text = str(meta.get("action") or ""), str(meta.get("text") or "").strip()
    except (ValueError, AttributeError):
        return None, ""
    if action not in MODALS or not text or text.startswith("\x01"):
        return None, ""
    return action, text


def unwrap_job(job):
    """worker 取出的 job：是 Modal 送出的就記下「等下一句」動作、prompt 換成填的那段字（之後照 LINE 的流程走）。
    不是就原樣回；壞掉的（動作不認得、沒填字）回 None（呼叫的人略過這筆）。None 進來也回 None。"""
    if job is None:
        return None
    prompt = job["prompt"]
    if not (isinstance(prompt, str) and prompt.startswith(MODAL_JOB)):
        return job
    action, text = parse_modal_job(prompt)
    if action is None:
        return None
    line_menu.set_pending(job["channel"], job["sender"], action)
    row = {key: job[key] for key in job.keys()}
    row["prompt"] = text
    return row


# ---------- select menu ----------

def select_items(message):
    """LINE 卡片裡掛在「列」（不是 button）上的 postback → [(選項文字, 指令, 是不是目前選的)]。
    模型卡每一列是 box＋action；文字用那一列的字（「✓ 」開頭＝目前選的）。"""
    out, seen = [], set()

    def text_of(node):
        if isinstance(node, dict):
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                return node["text"]
            for value in node.values():
                if isinstance(value, (dict, list)):
                    found = text_of(value)
                    if found:
                        return found
        elif isinstance(node, list):
            for item in node:
                found = text_of(item)
                if found:
                    return found
        return ""

    def walk(node):
        if isinstance(node, dict):
            if _select_row(node):
                action = node["action"]
                data = str(action.get("data") or "")
                command = data.removeprefix(line_menu.POSTBACK_PREFIX)
                if command not in seen:
                    seen.add(command)
                    label = text_of(node.get("contents")) or action.get("label") or command
                    chosen = label.startswith("✓ ")
                    out.append((label.removeprefix("✓ ").strip(), command, chosen))
            for key, value in node.items():
                if key != "action" and isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    if isinstance(message, dict):
        walk(message.get("contents"))
    return out


def _select_row(node):
    """select_items 會抽走的那種列：不是 button、帶 postback、指令認得。"""
    if not isinstance(node, dict):
        return False
    action = node.get("action")
    if node.get("type") in ("button", None) or not isinstance(action, dict) or action.get("type") != "postback":
        return False
    data = str(action.get("data") or "")
    return bool(data.removeprefix(line_menu.POSTBACK_PREFIX)) and line_menu.postback_prompt(data) is not None


def without_select_rows(message):
    """卡片拿掉會變成 select 的列，說明文字就不會把模型清單再列一次。
    只給 Discord 有 selects 時用（app.deliver_discord）；原卡片不動（回傳新的），LINE 畫法不變。"""
    def strip(node):
        if isinstance(node, dict):
            return {k: (strip(v) if k != "action" else v) for k, v in node.items()}
        if isinstance(node, list):
            return [strip(item) for item in node if not _select_row(item)]
        return node

    return strip(message) if isinstance(message, dict) else message


# ---------- embed ----------

def _cut(text, limit):
    text = str(text or "")
    return text if len(text) <= limit else text[:max(0, limit - 1)] + "…"


def embed(text, *, color=EMBED_COLOR):
    """卡片文字 → embed：第一行當標題，其他當描述（上限照 Discord：標題 256、描述 4096、總共 6000）。"""
    lines = str(text or "").strip().split("\n")
    title = _cut(lines[0].strip(), EMBED_TITLE)
    description = _cut("\n".join(lines[1:]).strip(), min(EMBED_DESCRIPTION, EMBED_TOTAL - len(title)))
    out = {"title": title, "color": color}
    if description:
        out["description"] = description
    return out


def fits(item):
    """embed 有沒有在 Discord 的上限內（測試、送出前檢查用）。"""
    fields = item.get("fields") or []
    total = len(item.get("title") or "") + len(item.get("description") or "") + \
        len((item.get("footer") or {}).get("text") or "") + \
        sum(len(f.get("name") or "") + len(f.get("value") or "") for f in fields)
    return (len(item.get("title") or "") <= EMBED_TITLE and len(item.get("description") or "") <= EMBED_DESCRIPTION
            and len(fields) <= EMBED_FIELDS and total <= EMBED_TOTAL
            and all(len(f.get("name") or "") <= EMBED_FIELD_NAME and len(f.get("value") or "") <= EMBED_FIELD_VALUE
                    for f in fields))


# ---------- 心情和狀態卡 ----------

def status_embed(view):
    """line_control_status.collect 的結果 → embed。白名單欄位：心情（標籤、強度、多久、何時回平常）、燈號、現況。
    timeline（含她主動傳的原句）、心情原因、花費明細一律不放。"""
    view = view if isinstance(view, dict) else {}
    mood = view.get("mood") if isinstance(view.get("mood"), dict) else {}
    lines = []
    if mood:
        head = f"{mood.get('emoji') or '🙂'} {mood.get('headline') or ''}".strip()
        extra = "・".join(str(mood[key]) for key in ("level_text", "since") if mood.get(key))
        lines.append(head + (f"（{extra}）" if extra else ""))
        if mood.get("fades"):
            lines.append(str(mood["fades"]))
    fields = []
    for item in view.get("lights") or ():
        if not isinstance(item, dict) or len(fields) >= 12:
            continue
        name = f"{LEVEL_DOT.get(item.get('level'), '⚪')} {item.get('name') or ''}".strip()
        fields.append({"name": _cut(name, EMBED_FIELD_NAME), "value": _cut(item.get("text") or "—", 200),
                       "inline": True})
    for pair in view.get("facts") or ():
        if not isinstance(pair, (list, tuple)) or len(pair) < 2 or len(fields) >= EMBED_FIELDS - 1:
            continue
        fields.append({"name": _cut(pair[0], EMBED_FIELD_NAME), "value": _cut(pair[1] or "—", 200), "inline": False})
    out = {"title": "🙂 心情和狀態", "color": EMBED_COLOR,
           "description": _cut("\n".join(lines) or "心情功能關著", 1000), "fields": fields}
    if view.get("checked"):
        out["footer"] = {"text": f"更新 {view['checked']}"}
    return out
