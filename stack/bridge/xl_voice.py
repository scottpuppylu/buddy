"""
誰做的：要不要用說的，由她本人決定（聊天中的她叫 voice_reply，用設定頁選的聊天模型）；他傳語音來時預設用語音回，她可以說這次不要。
程式只把她這一輪已經送出的字念成一則語音；念的模型和聲音照設定頁「語音＋看螢幕」。
在哪裡調：設定頁「語音回覆」（off＝不能用）、「每天最多念幾則語音」（花費照 line_voice 現有的上限）。
做法照 line_voice、notify_route.speak_local、transport.voice_message 現有的，沒有另做一套。"""
import time

TOOL = "voice_reply"
WAIT = 90  # 秒：合成最多等多久；文字早就送出去了，等不到就算了

SPEC = {
    "name": TOOL,
    "description": "這則回話也念成語音給他聽。他傳語音來時不叫也會念；他不方便聽、要我打字就先叫 use=false。",
    "inputSchema": {"type": "object", "properties": {"use": {"type": "boolean"}}}}


def allowed(db, owner) -> bool:
    """設定頁「語音回覆」沒有關掉（auto、on 都是可以用）。"""
    import line_voice  # noqa: PLC0415
    return line_voice.mode(db, "line", owner) != "off"  # 設定只有一份，記在主人（line）名下


def room_left(db, owner) -> bool:
    """今天還能不能念：和 app.voice_plan 的 allowed 同一個算法。讀不到就當可以，合成那邊會再看一次。"""
    try:
        import line_fish  # noqa: PLC0415
        import line_pet_presence  # noqa: PLC0415
        limit = int(line_pet_presence.setting(db, owner, "voice_daily") or 0)
        return not limit or line_fish.today(db)["tts"]["count"] < limit
    except Exception:  # noqa: BLE001
        return True


# 只放事實：這一輪會怎樣、剛剛發生了什麼；要不要出聲還是她決定
WILL_SPEAK = "（他傳的是語音，這則回話會念成語音給他聽。只想打字就先叫 voice_reply，use=false。）"
NOT_MADE = "（你前面有一則回話的語音沒有送成，他那則只收到文字。）"


def tool(db, owner, args) -> str:
    want = args.get("use") is not False
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS xl_voice_pick (id INTEGER PRIMARY KEY CHECK (id=1), want INTEGER, at REAL)")
        db.execute("INSERT OR REPLACE INTO xl_voice_pick VALUES (1, ?, ?)", (int(want), time.time()))
    if not want:
        return "好，這次只送文字。"
    if not allowed(db, owner):
        return "語音回覆在設定頁是關著的，這次只會送文字。"
    if not room_left(db, owner):
        return "今天的語音則數用完了，這次只會送文字。"
    return "好。這次回的話，文字先送，語音跟著到（太長只念前面一段）。"


def picked(db, names):
    """這一輪（names＝這一輪叫過的工具）她選了什麼：True 要、False 不要、None 沒說。"""
    if not any(str(name or "").rsplit("__", 1)[-1] == TOOL for name in names or ()):
        return None
    row = db.execute("SELECT want FROM xl_voice_pick WHERE id=1").fetchone()
    return bool(row[0]) if row else None
