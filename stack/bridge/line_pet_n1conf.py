"""dsh-pet 自己的「桌寵設置」頁那些外觀／手感設定，搬進夥伴的設定頁，不用去 dsh-pet 的視窗改。

- 設定存在夥伴這邊（presence.SETTINGS 的 n1_*，兩個設定頁都看得到）；背景工作把它寫回 dsh-pet（PUT /config）。
- 只寫「他在我們設定頁選過」的項目；沒選過的照 dsh-pet 原本的值，不拿預設值蓋掉。
- 第一次連上時把 dsh-pet 現在的值抄進來（剛好是選項之一才抄），設定頁顯示的就是她現在的樣子。
- dsh-pet 頁面上其他東西（AI 模型和金鑰、dsh-pet 的碎碎念、餘額、工作狀態、通知、dsh-pet 語音、天氣城市、對話配圖／動作聯動、
  名字、人設、顯示位置）已經由夥伴自己做，這裡不碰：送回去的是 dsh-pet 原本的值。
- 例外：dsh-pet 自己的碎碎念、dsh-pet 語音四種、dsh-pet 通知固定關（PINNED／GLOBAL_PINNED），桌寵不會自己出聲。
- 存檔會讓 dsh-pet 的桌面程式重開一次（寵物視窗重建），所以只有真的不一樣才送。
"""

# name: (位置, 種類, {選項: dsh-pet 的值}（只有 enum 用）)
# 位置：("pet", 欄位…) 套到每一隻寵物；其他是 main 底下的路徑
FIELDS = {
    "n1_size": (("pet", "size"), "int", None),
    "n1_corner": (("pet", "position", "corner"), "str", None),
    "n1_margin_x": (("pet", "position", "marginX"), "int", None),
    "n1_margin_y": (("pet", "position", "marginY"), "int", None),
    "n1_fixed": (("pet", "fixedEnabled"), "bool", None),
    "n1_font": (("font", "size"), "int", None),
    "n1_font_follow": (("font", "followPet"), "bool", None),
    "n1_click_sound": (("clickSoundEnabled",), "bool", None),
    "n1_confine": (("confineToScreen",), "bool", None),
    "n1_tray": (("trayEnabled",), "bool", None),
    "n1_walk": (("animationWeights", "move"), "enum", {"less": 2, "normal": 5, "more": 12}),
    "n1_throw": (("physics", "throwPower"), "float", None),
    "n1_bounce": (("physics", "restitution"), "float", None),
    "n1_gravity": (("physics", "gravity"), "int", None),
    "n1_friction": (("physics", "groundFriction"), "float", None),
    "n1_ceiling": (("physics", "ceilingBounce"), "bool", None),
}
CORNERS = ("bottom-right", "bottom-left", "top-right", "top-left")
# dsh-pet 自己的碎碎念／夢話一律關：
# 開著的話 dsh-pet 會自己定時發，碎碎念該由夥伴那邊過 bubble_gate 再說。預設就是關，所以平常不會多寫一次。
PINNED = {"whisperEnabled": False}  # 每一隻寵物（pets[*]）上的欄位
# 桌寵不准自己出聲：dsh-pet 自己的語音四種（一般／碎碎念／待辦／通知）
# 和 dsh-pet 的系統通知一律關。她要出聲只走夥伴這邊、而且只在他先開口或按按鈕之後（line_desk_voice）。
# 這裡把它釘成關：有人在 dsh-pet 頁面打開，下次同步就關回去。
GLOBAL_PINNED = {"voiceEnabled": False, "voiceWhisperEnabled": False, "voiceTodoEnabled": False,
                 "voiceNotifyEnabled": False, "notificationsEnabled": False}
# PUT /config 的白名單（跟 dsh-pet 設定頁 petsBody() 一樣）；physics 另外處理
GLOBALS = ("notificationsEnabled", "notifyWhenFocused", "clickSoundEnabled", "whisperImageEnabled", "chatImageEnabled",
           "chatAnimationEnabled", "confineToScreen", "trayEnabled", "voiceEnabled", "voiceName", "voiceVolume",
           "voiceWhisperEnabled", "voiceTodoEnabled", "voiceNotifyEnabled", "environmentCity", "font",
           "chatMemoryRounds", "chatImageLimit", "animationWeights")


def to_n1(name, option):
    """設定頁選項字串 → dsh-pet 的值。"""
    kind, table = FIELDS[name][1], FIELDS[name][2]
    if kind == "bool":
        return option == "on"
    if kind == "int":
        return int(option)
    if kind == "float":
        return float(option)
    if kind == "enum":
        return table[option]
    return option


def from_n1(name, value, options):
    """dsh-pet 的值 → 設定頁選項（剛好是選項之一才算；不是就 None）。"""
    for option in options:
        try:
            if _same(to_n1(name, option), value):
                return option
        except (KeyError, TypeError, ValueError):
            continue
    return None


def _same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return a == b


def _get(main, path):
    if path[0] == "pet":
        pets = main.get("pets") or []
        node = pets[0] if pets and isinstance(pets[0], dict) else {}
        path = path[1:]
    else:
        node = main
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _put(node, path, value):
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = node[key] = {}
        node = child
    node[path[-1]] = value


def current(main, options):
    """dsh-pet 現在的值換成設定頁選項：{name: 選項或 None}。options：{name: 選項清單}。"""
    return {name: from_n1(name, _get(main, FIELDS[name][0]), options[name]) for name in FIELDS}


def body(main, wanted):
    """照 dsh-pet 設定頁的 petsBody() 組 PUT /config 的內容：dsh-pet 原本的值，蓋上 wanted（{name: 選項}）。"""
    main = main if isinstance(main, dict) else {}
    pets = [dict(p, position=dict(p.get("position") or {})) for p in (main.get("pets") or []) if isinstance(p, dict)]
    out = {"pets": pets}
    for key in GLOBALS:
        if key in main:
            value = main[key]
            out[key] = dict(value) if isinstance(value, dict) else value
    if main.get("speechProvider"):  # 空的不送（dsh-pet 頁面也一樣，免得用猜的值蓋掉）
        out["speechProvider"] = main["speechProvider"]
    out["physics"] = dict(main.get("physics") or {})
    for pet in pets:
        pet.update(PINNED)
    out.update(GLOBAL_PINNED)
    for name, option in wanted.items():
        if name not in FIELDS or option is None:
            continue
        path, value = FIELDS[name][0], to_n1(name, option)
        if path[0] == "pet":
            for pet in pets:
                _put(pet, path[1:], value)
                if path[1] == "size":
                    pet.pop("sizePercent", None)  # 有「占螢幕寬度 %」時 dsh-pet 會用那個；他選了像素就照像素
        else:
            _put(out, path, value)
    return out


def pinned_off(main):
    """dsh-pet 現在有沒有把釘住的欄位打開了（寵物自己的碎碎念、dsh-pet 語音、dsh-pet 通知）：回欄位名稱清單。"""
    main = main if isinstance(main, dict) else {}
    pets = main.get("pets") or []
    return [key for key, value in PINNED.items()
            if any(isinstance(p, dict) and key in p and not _same(p[key], value) for p in pets)
            ] + [key for key, value in GLOBAL_PINNED.items() if key in main and not _same(main[key], value)]


def changes(main, wanted):
    """wanted 裡跟 dsh-pet 現在不一樣的項目名稱（加上被打開、要關回去的 PINNED 欄位）。"""
    return [name for name, option in wanted.items()
            if name in FIELDS and option is not None and not _same(to_n1(name, option), _get(main, FIELDS[name][0]))
            ] + pinned_off(main)
