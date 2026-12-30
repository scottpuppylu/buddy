"""假伺服器的房間（摸她、餵她、動作清單、開場話題、小工具）。台詞全是編的。格式見 APP1_PROTOCOL.md「房間」。"""
import time

import app_moves
import app_stage

LINES = {"head": "嗯…再摸一下。", "face": "臉會變形啦。", "tail": "尾巴不行！", "hug": "好暖。", "feed": "是{what}！我要一整份。"}
CAPS = ("feed", "face", "stay", "act", "steps")
OPENERS = list(app_stage.OPENERS)
STEPS = ["看檔案", "改檔案", "跑指令"]


class Room:
    """XlApp 的 asks：每一個方法收 xl_app.asked() 整理過的內容。"""

    def __init__(self, inbox, widget):
        self.inbox = inbox
        self.asks = {"moves": app_moves.Moves(inbox.db, time.time).ask, "openers": lambda _want: app_stage.openers(inbox.db),
                     "widget": widget}

    @staticmethod
    def say(part, kind, what):
        return "" if kind == "shake" else LINES.get("feed" if kind == "feed" else part, "").format(what=what or "點心")

    def act(self):
        """清單裡第一個開著的。"""
        return next(({"id": ident[len(app_moves.MARK):], "name": name}
                     for name, ident in (app_moves.offered(self.inbox.db) or {}).items()), None)
