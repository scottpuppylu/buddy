"""測試用的假手機，照 APP1_PROTOCOL.md 做。收到的先存、再 ack、用 key 去重。"""
import base64
import hashlib
import secrets
import uuid

import app_crypto

PATH = "/app/v1/"
PART = 512 * 1024


# 新手機會說它處理得了什麼；最早那版的手機不帶。
CAN = ["edit", "retract", "react", "card_update", "action_done", "presence", "system", "daily", "card", "quote", "say",
       "image", "file", "voice", "chart", "link_card", "map", "act", "choice", "command", "feedback", "input", "select", "link", "open", "page"]


class Phone:
    can = None  # 設成 CAN 就是新手機

    def __init__(self, http, install=None):
        self.http, self.install = http, install or str(uuid.uuid4())
        self.device_id = self.key = self.box = None
        self.last = self.number = 0
        self.saved = {}       # key → item
        self.sent = []        # 送出去的原始 body，檢查明文用
        self.received = []

    async def raw(self, op, body, kid, key):
        token = app_crypto.seal(key, kid, app_crypto.REQUEST, PATH + op, body)
        self.sent.append(token)
        answer = await self.http.post(PATH + op, content=token, headers={"Content-Type": "application/jose"})
        self.received.append(answer.text)
        if answer.status_code != 200:
            return answer.status_code, answer.json()
        jti = app_crypto.peek(token)["jti"]
        return 200, app_crypto.open_sealed(key, answer.text, app_crypto.RESPONSE, PATH + op, kid=kid, jti=jti)[0]

    async def pair(self, link):
        parsed = app_crypto.parse_pair_link(link)
        status, body = await self.raw("pair", {"install": self.install, "device": "Pixel 8"},
                                      app_crypto.PAIR_PREFIX + parsed["code"], parsed["key"])
        if status == 200:
            self.device_id, self.key = body["device_id"], app_crypto.unb64(body["key"])
            self.box, self.last = body["box"], body["last_seq"]
        return status, body

    async def call(self, op, /, **body):
        return await self.raw(op, body, self.device_id or "d.none", self.key or secrets.token_bytes(32))

    async def say(self, text, ident=None, **more):
        return await self.call("messages", id=ident or str(uuid.uuid4()), text=text,
                               **{"quote": None, "files": [], **more})

    async def upload(self, name, data, mime="application/octet-stream", kind="file", ident=None):
        """傳一個檔，回它的樣子。斷線了就用同一個 ident 再叫一次，只會補缺的。"""
        _, begun = await self.call("blob_begin", id=ident or str(uuid.uuid4()), kind=kind, name=name, mime=mime,
                                   size=len(data), sha256=hashlib.sha256(data).hexdigest())
        assert begun["ok"], begun
        for part in begun["missing"]:
            piece = base64.b64encode(data[part * PART:(part + 1) * PART]).decode("ascii")
            _, answer = await self.call("blob_put", file=begun["file"], part=part, data=piece)
            assert answer["ok"], answer
        _, ended = await self.call("blob_end", file=begun["file"])
        assert ended["ok"], ended
        return ended["file"]

    async def download(self, file):
        """把一個檔拿完、比對過，回內容。"""
        data, part, parts = b"", 0, 1
        while part < parts:
            _, answer = await self.call("blob_get", id=file["id"], part=part)
            assert answer["ok"], answer
            data, part, parts = data + base64.b64decode(answer["data"]), part + 1, answer["parts"]
        assert hashlib.sha256(data).hexdigest() == file["sha256"]
        return data

    async def poll(self, wait=0, ack=True, **more):
        """問一次，存起來，ack。回這次新存的文字。"""
        status, body = await self.call("events", box=self.box, after=self.last, wait=wait, addr_n=self.number,
                                       **({"can": self.can} if self.can else {}), **more)
        assert status == 200, (status, body)
        new = []
        for item in body["items"]:
            if item["key"] not in self.saved:
                self.saved[item["key"]] = item
                new.append(item["text"])
        self.box, self.last = body["box"], body["last_seq"]
        if body["addr"] and body["addr"]["n"] > self.number:
            self.number = body["addr"]["n"]
        if ack:
            await self.call("ack", box=self.box, upto=self.last)
        self.more = body["more"]
        return new
