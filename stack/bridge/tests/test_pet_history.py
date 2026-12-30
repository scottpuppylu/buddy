"""設定頁「💬 桌寵聊天紀錄」：從 LINE／桌寵共用的對話挑出桌寵那幾段，兩個設定頁都看得到。"""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import app as A  # noqa: E402
import line_pet_history as PH  # noqa: E402
import line_web_panel  # noqa: E402
from test_g19_http_smoke import OWNER, ManualStateMixin, client  # noqa: E402


def user(text, at=100):
    return {"role": "user", "content": text, "timestamp": at}


def bot(text, at=101):
    return {"role": "assistant", "content": text, "timestamp": at}


CHAIN = [
    user("LINE 上說的", 10), bot("LINE 的回話", 11),
    user(PH.MARK + "你好", 20), bot("<details type=\"reasoning\">想一想</details>\n嗨嗨", 21),
    user(PH.MARK + PH.SAID, 30), bot("我自己冒出來的", 31),
    {"role": "user", "content": [{"type": "text", "text": PH.MARK + "看這張"}, {"type": "image_url", "image_url": {}}],
     "timestamp": 1_763_800_000_123},  # 毫秒的也要對
    bot("看到了", 41),
    user(PH.MARK + "沒回的那句", 50),
]


class Parse(unittest.TestCase):
    def test_only_pet_lines_newest_first(self):
        got = PH.items(CHAIN)
        self.assertEqual([x["said"] for x in got], ["沒回的那句", "看這張", "", "你好"])
        self.assertEqual([x["reply"] for x in got], ["", "看到了", "我自己冒出來的", "嗨嗨"])
        self.assertEqual([x["auto"] for x in got], [False, False, True, False])
        self.assertEqual(got[1]["at"], 1_763_800_000)
        self.assertNotIn("想一想", got[3]["reply"])

    def test_without_bubbles_and_limit(self):
        self.assertEqual([x["said"] for x in PH.items(CHAIN, bubbles=False)], ["沒回的那句", "看這張", "你好"])
        self.assertEqual(len(PH.items(CHAIN, limit=2)), 2)
        self.assertEqual(len(PH.items(CHAIN, limit=0)), 4)  # 0／空 → 預設
        many = [user(PH.MARK + str(i), i) for i in range(500)]
        self.assertEqual(len(PH.items(many, limit=9999)), PH.LIMIT)

    def test_counts_and_junk(self):
        self.assertEqual(PH.counts(CHAIN), {"chats": 3, "bubbles": 1})
        self.assertEqual(PH.items(None), [])
        self.assertEqual(PH.items(["x", None, {"role": "user"}, user("〔別的〕x")]), [])


class FakeWebui:
    """功能宿主：紀錄讀封存（context.recent_turns），不問 Open WebUI。"""
    model = "m"

    def __init__(self, messages=None, fail=False):
        self.messages, self.fail, self.asked, self.context = messages or [], fail, [], self

    def recent_turns(self, chat_id, count):
        self.asked.append((chat_id, count))
        if self.fail:
            raise RuntimeError("down")
        return self.messages


class Endpoint(ManualStateMixin, unittest.TestCase):
    def post(self, body, key=None):
        key = line_web_panel.key_for(self.db, OWNER) if key is None else key

        async def scenario():
            async with client() as c:
                return await c.post("/panel/api/pet_chats", json=body, headers={"x-panel-key": key})
        self.db.execute("INSERT OR REPLACE INTO chats (channel, sender, chat_id) VALUES ('line', ?, 'chat-1')", (OWNER,))
        return asyncio.run(scenario())

    def test_owner_gets_items_and_counts(self):
        A.app.state.webui = FakeWebui(CHAIN)
        r = self.post({"n": 2, "bubbles": False})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["cache-control"], "no-store")
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertEqual([x["said"] for x in data["items"]], ["沒回的那句", "看這張"])
        self.assertEqual(data["counts"], {"chats": 3, "bubbles": 1})
        self.assertEqual(A.app.state.webui.asked, [("chat-1", PH.SCAN)])

    def test_needs_key_and_survives_an_unreadable_archive(self):
        A.app.state.webui = FakeWebui(CHAIN)
        self.assertEqual(self.post({}, key="bad").status_code, 403)
        A.app.state.webui = FakeWebui(fail=True)
        r = self.post({"n": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"items": [], "counts": {"chats": 0, "bubbles": 0}, "ok": False})
        A.app.state.webui = None
        self.assertFalse(self.post({}).json()["ok"])


if __name__ == "__main__":
    unittest.main()
