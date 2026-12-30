"""記憶體資料庫、假 Open WebUI、評估 JSON。不連模型。
舊心情模型（record／log_rows／all_off）拿掉了，心情事件的測試在 test_b3c_mood_events。"""
import json
import sqlite3
import sys
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_inner  # noqa: E402
import line_mood  # noqa: E402

T0 = 1_800_000_000.0
HOUR = 3600.0


def memdb():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    return db


def appraisal(label="開心", dv=0.3, da=0, cause="被他誇可愛", evidence="好可愛", user_state="平常", **extra):
    return {"label": label, "dv": dv, "da": da, "cause": cause, "evidence": evidence, "user_state": user_state,
            **extra}


class FakeContext:
    def __init__(self):
        self.usage = []

    def record_usage(self, model, usage, now=None, purpose=""):
        self.usage.append((model, purpose))


class FakeWebUI:
    """只回 /api/chat/completions；記下送出的內容和用量用途。reply 可以是例外（模擬逾時）。"""

    def __init__(self, reply="{}"):
        self.reply, self.bodies, self.context = reply, [], FakeContext()

    async def call(self, method, path, **kwargs):
        assert path == "/api/chat/completions", path
        self.bodies.append(kwargs.get("json"))
        if isinstance(self.reply, BaseException):
            raise self.reply
        text = self.reply if isinstance(self.reply, str) else json.dumps(self.reply, ensure_ascii=False)
        return {"choices": [{"message": {"content": text}}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}

    def prompt(self, index=-1):
        return self.bodies[index]["messages"][0]["content"]
