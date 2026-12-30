"""手機房間要的東西從哪裡來。都是讀電腦裡已經有的，這裡不另外猜，也不叫模型。

- 摸她時的一句：她自己先寫好的那份（pet_lines，和桌寵同一份、同一個開關「碰她時說一句」）；沒有合適的就不說。
- 她做事的步驟：工作帳（xl_work）記的工具，用它自己的白話對照。
- 她的臉：她自己記在事件上的表情（line_mood.pet_view）→ 設定頁那張「心情 → 動作」（和桌寵同一張）→ 舞台的情緒名。
"""
import random

import discord_routes
import line_mood
import line_pet_presence
import pet_lines
import xl_tasks
import xl_work

# 桌寵的 12 種心情 → DSH Go 舞台（stage.js）的情緒名；「平靜」就是平常的臉
FACE_OF = {"開心": "happy", "得意": "smug", "調皮": "smug", "害羞": "shy", "溫柔": "happy", "驚訝": "surprised",
           "思考": "confused", "擔心他": "worried", "賭氣": "angry", "有點悶": "sad", "睏": "sleepy"}
_ANIM_FACE = {anim: FACE_OF.get(name, "") for name, _, anim in
              (line.partition("=") for line in line_pet_presence.LISTS["mood_map"][1].splitlines()) if anim}

WIDGET_CHARS = 80
FRESH = 30.0    # 秒：離線補送的舊動作只記事實；人都走了才說話很怪

# DSH Go 空對話那三句（companionStarterDay、Plan、Tale，AGPL-3.0，見 NOTICES），換成繁體
OPENERS = ("想跟你說說我今天", "幫我理一理今天要做的事", "隨便講點什麼給我聽")


def line(db, owner, how, place, n, *, last="", age=0.0):
    """他這樣碰她，她現在說哪一句。空字串＝不說。"""
    if age > FRESH or line_pet_presence.setting(db, owner, "touch_say") != "on":
        return ""
    return pet_lines.pick(pet_lines.load(db), how, place, n, last=last, rng=random)


def steps(db, item):
    """她這一輪幫他做事的步驟，白話一行一個；沒做事、或還沒到最後一則就是空的。
    只看工作帳（xl_work）的工具名換成的白話，所以不會帶出路徑、指令和金鑰；用語音說、附地圖只是說話，不算。"""
    if item["seq"] < item["total"] - 1:
        return []
    row = xl_work.get(db, item["request_id"])
    return xl_tasks.steps((row or {}).get("tools"))


def openers(db):
    """還沒在 App 跟她聊過時，三個可以點的話題（是他要說的話，不是她的）。聊過就沒有。"""
    return {"items": [] if db.execute("SELECT 1 FROM app_in WHERE seq IS NOT NULL LIMIT 1").fetchone() else list(OPENERS)}


def widget(box, her):
    """桌面小工具要的：她現在的樣子和最後在聊天頁說的一句。收回的、「處理中…」不算；改過的給改後的字。standby 開著時由 XlApp.widget 擋。"""
    keys = box.db.execute("SELECT key FROM app_inbox WHERE role='her' AND type='message' AND room='chat' AND kind<>'notice' "
                          "ORDER BY seq DESC LIMIT 20").fetchall()
    said = next((row for row in (box.find(key) for (key,) in keys) if row and row["text"].strip()
                 and row["text"] != discord_routes.INTERIM), {"text": "", "at": 0})
    return {**{name: her[name] for name in ("state", "face", "doing")}, "text": " ".join(said["text"].split())[:WIDGET_CHARS],
            "at": int(said["at"])}


def face(db, owner, now):
    """她現在的臉；她沒有記表情、或那張表寫這種心情待機，就給空的（手機顯示平常的臉）。"""
    felt = line_mood.pet_view(db, owner, now).get("category")
    anim = felt and line_pet_presence.mood_anim({"mood_map": line_pet_presence.items(db, owner, "mood_map")}, felt)
    if not anim:
        return ""
    return FACE_OF.get(felt) or _ANIM_FACE.get(anim, "")  # 他在表裡自己加的字：照那個動作平常的意思
