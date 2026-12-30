"""每一輪【現場】附註的共用零件（一個大腦上線後只剩 xl_host 在用的這幾樣）。

- channel_line：這輪從哪個通道來、誰在聽（xl_channel）；
- errors_block：最近說錯、被他糾正的事實（xl_host；設定 ob_errors_days／ob_errors_n）；
- clip：截斷（xl_host 新會話第一輪的核心；設定 ob_core_chars）；
- HEADS：附註標題（xl_host）；SCREENS：他用什麼畫面看（stack/evals/tool_regress 也用）。

0 次模型呼叫、不查網路。
"""
from __future__ import annotations

import time

CHANNELS = {"line": "LINE", "discord": "Discord", "pet": "桌面（桌寵）", "app": "手機 App", "ig": "IG 私訊", "web": "電腦上的聊天網頁"}
# 他是用什麼畫面看的（只說畫面，不規定怎麼說話）。想法參考 aporb/dsh-discord（MIT，
# src/features/discord-guidance.ts「mobile-first chat surface」）；那邊的「要短、別用表格」是規定寫法，沒有抄。
SCREENS = {"discord": "他多半用手機看，畫面窄、寬表格會擠成一團。", "app": "他用手機看，畫面窄、寬表格會擠成一團。"
           "想讓他點一下就能回時，最後一行寫〔選項：第一個｜第二個〕會變成按鈕（最多三個，每個二十四個字以內）。", "web": "他在電腦前用瀏覽器看，畫面寬，程式碼會照原樣排。"
           "想讓他點一下就能回時，最後一行寫〔選項：第一個｜第二個〕會變成按鈕（最多三個，每個二十四個字以內）。"}

# name: (設定頁標題, 選項, 預設)
SETTINGS = {
    "ob_errors_days": ("【現場】說錯的事：只帶幾天內的", ("7", "14", "30", "60"), "14"),
    "ob_errors_n": ("【現場】說錯的事：最多帶幾條", ("3", "5", "8"), "5"),
    "ob_core_chars": ("新一代第一輪：核心記憶最多幾字", ("4000", "8000", "12000", "24000"), "8000"),
}
HINTS = {
    "ob_errors_days": "比這個天數舊的更正不帶（記錄本身不刪、不淡化，只是這段不放）",
    "ob_errors_n": "只帶最新的幾條；整段最多 300 字",
    "ob_core_chars": "核心記憶只在新一代會話第一輪帶一次（之後會話自己記得）",
}


# ---------- 設定 ----------
def setting(db, sender, name):
    import line_inner  # noqa: PLC0415
    default = SETTINGS[name][2]
    if db is None:
        return default
    try:
        value = str(line_inner.setting(db, sender, name, "") or "") or default
    except Exception:  # noqa: BLE001
        return default
    return value if value in SETTINGS[name][1] else default


def set_option(db, sender, name, value):
    import line_inner  # noqa: PLC0415
    if name not in SETTINGS:
        return "不認得這個設定。"
    value = "" if value is None else str(value).strip()
    if value not in SETTINGS[name][1]:
        return "不認得這個選項。"
    line_inner.set_setting(db, sender, name, value)
    return f"{SETTINGS[name][0]}：{value}。"


def panel_state(db, sender):
    return {name: setting(db, sender, name) for name in SETTINGS} | {
        "labels": {name: spec[0] for name, spec in SETTINGS.items()},
        "hints": dict(HINTS),
        "choices": {name: list(spec[1]) for name, spec in SETTINGS.items()}}


# ---------- 截斷 ----------
def clip(text, cap, keep_tail=True):
    """超過上限：保留頭和尾，中間換成「…（中間省略）…」。keep_tail=False 只留頭。"""
    text = (text or "").strip()
    if cap <= 0 or not text:
        return ""
    if len(text) <= cap:
        return text
    mark = "…（中間省略）…" if keep_tail else "…"
    room = cap - len(mark)
    if room <= 0:
        return text[:cap]
    if not keep_tail:
        return text[:room] + mark
    head = room * 2 // 3
    return text[:head] + mark + text[len(text) - (room - head):]


# ---------- 各格的內容 ----------
def errors_block(rows, *, days=14, n=5, now=None, cap=300):
    """recent_errors → 【現場】的一格。只收 fact，和整理時她標成 can 的（我以為自己不能、其實可以）；
    work（口氣、做法）不帶，帳上查得到；
    超過 days 天的不帶（記錄不刪）；最新的 n 條；整格 ≤cap 字（新的在前，從尾巴截）。"""
    now = now or time.time()
    picked = []
    for row in sorted(rows or (), key=lambda r: (r.get("ts") or 0, r.get("id") or 0), reverse=True):
        if now - float(row.get("ts") or 0) > days * 86400:
            continue
        kind = str(row.get("kind") or "fact")
        if kind not in ("fact", "can"):
            continue
        picked.append(row)
        if len(picked) >= n:
            break
    if not picked:
        return ""
    lines = ["我最近說錯、被他糾正過的事（正確的是右邊這個）："]
    for row in picked:
        wrong, right = str(row.get("wrong") or "").strip(), str(row.get("right") or "").strip()
        lines.append(f"- 我說過「{wrong}」→ 其實是：{right}" if wrong else f"- 其實是：{right}")
    return clip("\n".join(lines), cap, keep_tail=False)


def channel_line(channel="line", audience="owner", speaker=None):
    where = CHANNELS.get(channel, channel)
    who = "只有他" if audience == "owner" else f"有別人（這句是{speaker or '別人'}說的）"
    return f"這輪從 {where} 來；在聽的是{who}。{SCREENS.get(channel, '')}"


CHOICE_WAY = "〔選項：第一個｜第二個〕寫在回話最後一行會變成按鈕（最多三個，每個二十四個字以內）。"  # 桌寵；解析在 pet_ask.parse_choices
HEADS = {
    "inner": "【現場】（我自己知道的事，不是他說的話）",
    "system": "【現場】（我這邊看得到的事，不是他說的話）",
    "plain": "【現場】",
}
