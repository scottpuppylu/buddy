"""假伺服器的交代的事、她派出去的幫手、明信片。全是編的。格式見 APP1_PROTOCOL.md「交代的事」「明信片」。"""
import time

from xl_app import fail

CAPS = ("helpers", "quiet")
HELPERS = (("查價錢", "看了 3 家"), ("找評價", "在看第 2 頁"))
CARDS = (("滑到一隻很像你說的那隻貓，忍不住先寄給你。", "滑脆看到的", (230, 160, 80)),
         ("今天那段想起來還是會笑。", "想起我們聊過的", None),
         ("這片天空的顏色，你應該會喜歡。", "滑 IG 看到的", (120, 160, 220)))


class Work:
    """XlApp 的 asks。say(event_id, text)：等於他又說了這句。"""

    def __init__(self, photo, submit):
        self.photo, self.submit, now = photo, submit, time.time()
        self.rows = [self.row("w0", "asking", "幫我比較三家咖啡館", now - 7200, "在等你回"),
                     self.row("w1", "waiting", "幫我把上週的照片照日期分資料夾", now - 60),
                     *(self.row(f"w{n + 10}", "done", f"第 {n + 1} 件交代的小事", now - n * 3600 - 7200) for n in range(25)),
                     self.row("w2", "failed", "幫我查明天高鐵還有沒有位子", now - 900, "模型那邊等太久沒回"),
                     self.row("w3", "partial", "把這三份報告整理成一份", now - 5400, "碰到每輪的上限", due=int(now + 86400))]
        self.cards = [{"id": str(n + 1), "at": int(now - (3 - n) * 86400), "text": text, "about": about,
                       "image": color and photo("明信片", *color), "kept": n == 1, "read": n == 1}
                      for n, (text, about, color) in enumerate(CARDS)]
        self.asks = {"work": self.work, "work_act": self.act, "postcards": self.postcards, "postcard_act": self.card_act}

    @staticmethod
    def row(ident, state, text, at, why="", due=0, steps=(), helpers=()):
        return {"id": ident, "state": state, "text": text, "at": int(at), "from": "app", "why": why, "due": due,
                "steps": list(steps), "helpers": list(helpers)}

    @staticmethod
    def shown(row):
        can = {"doing": ["cancel", "due"], "waiting": ["cancel", "due"], "asking": ["cancel", "due"], "done": []}.get(row["state"], ["retry", "due"])
        return {**row, "can": can}

    def start(self, ident, text):
        """她開始做一件要派幫手的事。"""
        self.rows.insert(0, self.row(ident, "doing", text, time.time(), steps=["上網查"], helpers=[
            {"id": f"h{n + 1}", "name": name, "doing": doing, "state": "doing", "can": ["stop"]}
            for n, (name, doing) in enumerate(HELPERS)]))

    def finish(self, ident):
        for row in self.rows:
            if row["id"] == ident and row["state"] == "doing":
                row.update(state="done", steps=["上網查", "整理"], helpers=[{**each, "state": "stopped" if each["state"] == "stopped" else "done",
                                                                  "can": []} for each in row["helpers"]])

    def work(self, want):
        live = [row for row in self.rows if row["state"] in ("asking", "doing", "waiting")]
        ended = sorted((row for row in self.rows if row not in live), key=lambda row: -row["at"])
        start = int(want["before"] or 0)
        page = ended[start:start + want["limit"]]
        more = start + want["limit"] < len(ended)
        return {"items": [self.shown(row) for row in ([] if start else live) + page], "more": more,
                "next": str(start + want["limit"]) if more else ""}

    def act(self, want):
        row = next((row for row in self.rows if row["id"] == want["work"]), None)
        if row is None:
            return fail("not_found")
        if want["op"] == "stop":
            helper = next((each for each in row["helpers"] if each["id"] == want["helper"] and each["can"]), None)
            if helper is None:
                return fail("not_found")
            helper.update(state="stopped", can=[])
            return {"say": f"「{helper['name']}」停下來了。"}
        if want["op"] not in self.shown(row)["can"]:
            return fail("used", "這件現在不能這樣做。")
        if want["op"] == "due":
            row["due"] = int(want["due"])
            return {"say": "記下期限了。" if row["due"] else "期限拿掉了。"}
        if want["op"] == "cancel":
            row.update(state="cancelled", why="你取消的", helpers=[])
            return {"say": "取消了。"}
        self.submit("tap:" + want["id"], row["text"], time.time() * 1000)
        return {"say": "重新交給她了。", "said": row["text"]}

    def write(self, text, about, color):
        card = {"id": str(len(self.cards) + 1), "at": int(time.time()), "text": text, "about": about,
                "image": color and self.photo("明信片", *color), "kept": False, "read": False}
        self.cards.append(card)
        return card

    def postcards(self, want):
        cards = [card for card in reversed(self.cards) if card["kept"] or not want["kept"]]
        left = [card for card in cards if not want["before"] or int(card["id"]) < int(want["before"])]
        page = left[:want["limit"]]
        more = len(left) > len(page)
        return {"items": page, "more": more, "next": page[-1]["id"] if more else "",
                "unread": sum(not card["read"] for card in self.cards)}

    def card_act(self, want):
        card = next((card for card in self.cards if card["id"] == want["card"]), None)
        if card is None:
            return fail("not_found")
        card.update({"keep": {"kept": True, "read": True}, "unkeep": {"kept": False}, "read": {"read": True}}[want["op"]])
        return {"say": {"keep": "收進手帳了。", "unkeep": "從收藏拿掉了。"}.get(want["op"], "")}
