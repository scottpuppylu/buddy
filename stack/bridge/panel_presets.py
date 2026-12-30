"""設定頁第一層：6 張情境卡用到的資料，和「預設組」一次改好幾個鍵的後端檢查。

- SCENES：6 張情境卡（常改的排前面）。
  每張卡只放說明表（settings_doc ROWS）已經有的鍵，不新增鍵。
- PRESETS：預設組（兩三檔）。每一檔只是「好幾個既有的鍵各設成什麼」；套用時後端逐項走原本的動作
  （line_web_panel.act），所以每個鍵原本的檢查、範圍、副作用都照舊。
- page_js()：嵌進控制頁的 `const L1=…;`（卡片、預設組、第一層各鍵的預設值，給「改過」記號用）。
- parse()／summary()：後端 preset_apply 用：只收白名單裡的鍵、最多 MAX_ITEMS 項。
"""
import json
import re

import ob_brain
import settings_doc

# (id, 圖示, 卡片標題, 說明表類別, 細調在哪一頁, 細調跳到哪個控制, 卡片上的鍵, 預設組 id)
SCENES = (
    ("talk", "💁", "她怎麼說話", "她怎麼說話", "chat", "style_cut_guard",
     ("voice",), "human"),
    ("reach", "💬", "她多常找你", "多常找你、怎麼送", "chat", "reachout",
     ("reachout",), "reach"),
    ("work", "🛠", "做事和工具", "做事和查資料", "chat", "work",
     ("work", "brain_model"), None),
    ("mem", "🧠", "她記多少", "記多少、帶多少", "mem", "style_core_mode",
     ("style_core_mode", "style_core_total", "style_history_mode", "style_certainty"), None),
    ("spend", "💰", "花多少錢", "花多少錢", "sys", "spend_warn",
     ("spend_cap_claude", "spend_cap_claude_sonnet", "spend_warn_claude_sonnet", "spend_cap_deepseek", "spend_warn"), None),
    ("life", "🌱", "她自己的生活", "她自己的生活", "sys", "ownlife_on",
     ("ownlife_on", "life_on"), None),
)

# 預設組：id → (標題, [(檔 id, emoji, 名稱, {鍵: 值})])。值用各鍵原本送出的格式（字串）。
PRESETS = {
    "reach": ("她多常找你", (
        ("quiet", "🌙", "安靜一點", {"dlv_proactive_daily": "1", "dlv_proactive_gap": "240"}),
        ("normal", "☀️", "平常", {"dlv_proactive_daily": "0", "dlv_proactive_gap": "0"}),
    )),
    "human": ("回話像不像真人", (
        ("plain", "📝", "一次講完", {"dlv_chat_split": "off", "rp_quote_reply": "off",
                                 "discord_rp_timing": "關"}),
        ("normal", "☀️", "平常", {"dlv_chat_split": "on", "rp_quote_reply": "off",
                               "discord_rp_timing": "關"}),
        ("human", "🧍", "像真人", {"dlv_chat_split": "on", "rp_quote_reply": "on",
                                "discord_rp_timing": "開"}),
    )),
}

# 預設組下面那一行「這一檔的實際內容」：從值產生，不另外手寫（值改了說明跟著變）。
SHORT = {
    "dlv_proactive_daily": "一天最多 {v} 則",
    "dlv_proactive_gap": "至少隔 {v} 分鐘",
    "dlv_chat_split": "拆泡泡{v}",
    "rp_quote_reply": "引用你那則{v}",
    "discord_rp_timing": "等你講完再回{v}",
}
# 值是 0 時的說法（0＝不限，傳幾則由她自己決定）
ZERO = {"dlv_proactive_daily": "不限", "dlv_proactive_gap": "不限"}
ZERO_SHORT = {"dlv_proactive_daily": "一天幾則不限", "dlv_proactive_gap": "間隔不限"}
UNITS = {"dlv_proactive_daily": " 則", "dlv_proactive_gap": " 分鐘"}
MAX_ITEMS = 8
# 跟兩頁 act() 判斷「沒成功」用的同一組字
BAD = re.compile(r"沒有打開|還沒配對|不能|要有|格式|找不到|太長|不認得|不對|失敗")


def describe(values):
    return "、".join(ZERO_SHORT[op] if str(v) == "0" and op in ZERO_SHORT
                    else SHORT[op].format(v=settings_doc.plain(v)) for op, v in values.items())


def allowed_ops():
    """預設組可以改的鍵（白名單）：所有預設組用到的鍵。"""
    return frozenset(op for _title, levels in PRESETS.values() for *_x, values in levels for op in values)


def layer1_ops():
    """第一層畫面上直接出現的鍵（卡片上的控制＋預設組用到的鍵）。"""
    out = []
    for scene in SCENES:
        out += list(scene[6])
        if scene[7]:
            out += [op for *_x, values in PRESETS[scene[7]][1] for op in values]
    return tuple(dict.fromkeys(out))


def _count(category):
    return sum(1 for op, row in settings_doc.ROWS.items() if row[0] == category)


def data():
    scenes = []
    for sid, icon, title, category, tab, anchor, ops, preset in SCENES:
        extra = [op for *_x, values in PRESETS[preset][1] for op in values] if preset else []
        scenes.append([sid, icon, title, list(dict.fromkeys(list(ops) + extra)), tab, anchor, _count(category)])
    presets = {pid: {"title": title, "levels": [[k, emoji, label, values, describe(values)]
                                                for k, emoji, label, values in levels]}
               for pid, (title, levels) in PRESETS.items()}
    defaults = {op: settings_doc.ROWS[op][2] for op in layer1_ops()
                if op in settings_doc.ROWS and op not in settings_doc.DYNAMIC}
    all_defaults = {}
    try:
        import xl_scene  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        xl_scene = None
    for op, row in settings_doc.ROWS.items():
        if op in settings_doc.DYNAMIC:
            continue
        if row[3] in (settings_doc.TEXT, settings_doc.WORDS, ""):
            continue
        default = str(row[2] or "").strip()
        if not default or default in ("—", "空白") or default.startswith("（"):
            continue
        if xl_scene is not None and op in xl_scene.SETTINGS:
            default = str(xl_scene.SETTINGS[op][2])
        all_defaults[op] = default
    for table in (defaults, all_defaults):  # 頁面比對和「改回預設」都用代號；說明表寫的是給人看的名字
        if "brain_model" in table:
            table["brain_model"] = ob_brain.DEFAULT[0]
    # 名稱本身有全形冒號的鍵（提示是「名稱：說明」，頁面切第一個冒號會切錯）：直接給名稱
    names = {op: row[1] for op, row in settings_doc.ROWS.items() if "：" in row[1]}
    return {"scenes": scenes, "presets": presets, "units": UNITS, "zero": ZERO, "def": defaults, "all_def": all_defaults,
            "all_def_alt": shared_key_defaults(all_defaults), "names": names}


# 會用同一個鍵名、各自有 SETTINGS 表（名稱, 選項, 預設）的模組（照 settings_doc.live() 不加前綴的那幾張表）
_SETTINGS_MODULES = ("discord_routes", "line_authz", "xl_persona", "xl_scene", "xl_host", "xl_turn",
                     "xl_guard", "ob_options", "xl_life", "xl_reach", "xl_interest", "xl_mind", "xl_want", "self_view", "xl_app_run")


def shared_key_defaults(all_defaults):
    """兩個模組用了同一個鍵名、預設又不同（目前沒有；留著防以後再撞）。

    頁面上這個鍵會有兩個控制項，各自停在自己的預設；「只看改過的」要每個控制項都比對，
    所以把另一個模組的預設也給頁面，免得沒改過也被當成改過。回 {op: [其他預設, ...]}。
    """
    import importlib  # noqa: PLC0415
    seen = {}
    for name in _SETTINGS_MODULES:
        try:
            table = getattr(importlib.import_module(name), "SETTINGS", None) or {}
        except Exception:  # noqa: BLE001
            continue
        for op, spec in table.items():
            try:
                seen.setdefault(op, []).append(str(spec[2]))
            except (TypeError, IndexError):
                continue
    out = {}
    for op, values in seen.items():
        if len(values) < 2 or op not in all_defaults:  # 只管真的撞名的鍵
            continue
        base = settings_doc.plain(all_defaults[op])
        alt = sorted({v for v in values if settings_doc.plain(v) != base})
        if alt:
            out[op] = alt
    return out


def page_js():
    """嵌進控制頁的 const L1=…;（只有控制頁用；SETTINGS_DOC 兩頁一樣，這個不放進去）。"""
    text = json.dumps(data(), ensure_ascii=False, sort_keys=True).replace("</", "<\\/")
    return "const L1=" + text + ";\n"


def parse(value):
    """檢查 preset_apply 送來的值：{"label": "…", "items": [[鍵, 值], …]}。
    回傳 (名稱, [(鍵, 值字串)])；不對就回傳一句給頁面看的話（含「格式」「不認得」，頁面會當成沒成功）。"""
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        return "預設組的格式不對。"
    label = " ".join(str(value.get("label") or "預設組").split())[:20] or "預設組"
    items = value["items"]
    if not 1 <= len(items) <= MAX_ITEMS:
        return f"預設組的格式不對：一次要改 1～{MAX_ITEMS} 項。"
    allowed, out, seen = allowed_ops(), [], set()
    for item in items:
        if not (isinstance(item, (list, tuple)) and len(item) == 2):
            return "預設組的格式不對。"
        op, v = item
        if not isinstance(op, str) or op not in allowed:
            return f"預設組不認得這個設定：{str(op)[:40]}"
        if op in seen:
            return "預設組的格式不對：同一個設定出現兩次。"
        if isinstance(v, bool) or not isinstance(v, (str, int)) or len(str(v)) > 20:
            return "預設組的格式不對：值要是短的文字或整數。"
        seen.add(op)
        out.append((op, str(v)))
    return label, out


def failed(notice):
    return bool(BAD.search(str(notice or "")))


def summary(label, done, bad):
    """套用結果一句話。全部成功不能含 BAD 的字；有失敗就一定含「失敗」。"""
    name = lambda op: settings_doc.ROWS.get(op, ("", op))[1]  # noqa: E731
    if not bad:
        return f"已套用「{label}」：改了 {len(done)} 項。"
    head = f"「{label}」有 {len(bad)} 項失敗：" + "；".join(f"{name(op)}（{str(said)[:60]}）" for op, said in bad)
    return head + (f"。其他 {len(done)} 項改好了。" if done else "。")
