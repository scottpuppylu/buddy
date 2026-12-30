"""測試用的假聊天通道：不分平台的流程要有個地方送，這裡把送出的東西記成一個 POST。

真的 LINE 已經關掉，transport.TRANSPORTS 沒有 "line"；要用 app.Channel("line", …) 測共用流程的測試在 setUp 呼叫 install(self)。
訊息長相沿用以前測試看的那一種（messages＝[{"type": "text", …}]，按鈕在最後一則的 quickReply）。
"""
from unittest import mock

import transport

URL = "https://chat.test/reply"


class StubTransport(transport.Transport):
    name = "line"
    limits = transport.LINE_LIMITS

    def messages(self, body, title, *, buttons=(), pin=None, settings=None, attachments=(), names=()):
        if isinstance(body, dict):
            messages = [dict(body)]
        else:
            parts = body if isinstance(body, list) else transport.message_parts(
                body, self.limits.part, None if isinstance(body, transport.DeepAnswer) else title, self.limits.unit)
            messages = [{"type": "text", "text": part} for part in parts]
        for message, name in zip(messages, names or ()):
            name = transport.sender_label(name)
            if name and message.get("type") == "text":
                message["sender"] = name.payload()
        items = [transport.item_of(button) for button in (pin, *(buttons or ()), settings) if button is not None]
        if items:
            messages[-1]["quickReply"] = {"items": items}
        messages += [{"type": a.kind, "originalContentUrl": a.url} for a in attachments or ()]
        return messages

    async def send(self, http, job, body, title, *, buttons=(), pin=None, settings=None, attachments=(), names=(), **_):
        response = await http.post(URL, headers=self.headers(), json={"messages": self.messages(
            body, title, buttons=buttons, pin=pin, settings=settings, attachments=attachments, names=names)})
        if response.status_code == 400:
            return False  # 對方不收：呼叫的人留著
        response.raise_for_status()
        return True


def install(case):
    patch = mock.patch.dict(transport.TRANSPORTS, {"line": StubTransport})
    patch.start()
    case.addCleanup(patch.stop)


def waiting(db):
    """Discord 沒接上時，提醒、通知會先放進重試佇列；這裡看放了哪些（不會不見）。"""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='discord_outbox'").fetchone():
        return []
    return [row[0] for row in db.execute("SELECT text FROM discord_outbox ORDER BY id")]
