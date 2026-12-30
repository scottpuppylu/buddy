"""講到要去的地方，在那一則下面放一顆地圖按鈕（手機 App）。
誰做的：給不給、給哪裡，由她本人決定（聊天中的她叫 map_button，用設定頁選的聊天模型）；程式不從字裡猜地點。
在哪裡調：設定頁「手機 App」關著時沒有這個工具。
他按了才開地圖，不會自動開，也不用他的位置。做法照 xl_voice：選的先記一筆，跟著這一輪最後一個泡泡交出去。"""
import json
import time

import xl_app_run

TOOL = "map_button"
LIMIT = 100

SPEC = {
    "name": TOOL,
    "description": "在我這則回話下面放一顆「在地圖打開」：他要去我說的那個地方時用。手機 App 才看得到，他按了才開地圖。",
    "inputSchema": {"type": "object", "properties": {
        "place": {"type": "string", "description": "地圖要搜尋的店名或地址，寫到找得到，例如帶上城市"},
        "label": {"type": "string", "description": "按鈕上寫的名字（選填，不寫就用 place）"}},
        "required": ["place"], "additionalProperties": False}}


def usable(db, owner) -> bool:
    return bool(owner) and xl_app_run.setting(db, owner, "xl_app_on") == "開"


def tool(db, owner, args):
    """→ (說給她聽的話, 是不是失敗)"""
    place, label = (" ".join(str(args.get(name) or "").split()) for name in ("place", "label"))
    why = ("手機 App 現在是關著的，放不了地圖按鈕。" if not usable(db, owner) else "要給哪裡？寫店名或地址。" if not place
           else f"太長了，店名或地址寫 {LIMIT} 字以內。" if max(len(place), len(label)) > LIMIT else "")
    picked_place = None if why else json.dumps({"q": place, "label": label or place}, ensure_ascii=False)
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS xl_map_pick (id INTEGER PRIMARY KEY CHECK (id=1), place TEXT, at REAL)")
        db.execute("INSERT OR REPLACE INTO xl_map_pick VALUES (1, ?, ?)", (picked_place, time.time()))
    return why or f"好。這次回的話下面會有「在地圖打開 {label or place}」，他在手機 App 看得到，在 Discord 看不到。", bool(why)


def picked(db, names):
    """這一輪（names＝這一輪叫過的工具）她給的地方 {"q", "label"}；沒給回 None。"""
    if not any(str(name or "").rsplit("__", 1)[-1] == TOOL for name in names or ()):
        return None
    row = db.execute("SELECT place FROM xl_map_pick WHERE id=1").fetchone()
    return json.loads(row[0]) if row and row[0] else None
