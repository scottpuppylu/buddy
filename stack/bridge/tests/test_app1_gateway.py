"""門口。真的加解密、真的收件匣，HTTP 走 ASGI（不開埠）；最後一組真的開本機埠。"""
import asyncio
import json
import re
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import httpx

import app_crypto
import app_gateway
import guard_events
from tests.app1_fake_server import FakeBrain
from tests.app1_phone import PATH, Phone

ADDRESS = "https://first-test.trycloudflare.com"


class Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.now = time.time()
        self.notes = []
        patch = mock.patch.object(guard_events, "note", lambda *args, **kw: self.notes.append(args))
        patch.start()
        self.addCleanup(patch.stop)
        self.devices = app_crypto.Devices(self.folder / "devices.json", clock=lambda: self.now,
                                          wrap=lambda key: key, unwrap=lambda key: key)
        self.open()

    def open(self):
        self.db = sqlite3.connect(self.folder / "t.sqlite3")
        self.addCleanup(self.db.close)
        self.brain = FakeBrain(self.db, delay=0)
        self.brain.inbox.clock = lambda: self.now
        self.brain.inbox.set_address(ADDRESS)
        self.gateway = app_gateway.Gateway(self.devices, self.brain.inbox, self.brain.xl, clock=lambda: self.now,
                                           tick=0.01)
        self.http = self.client(self.gateway.public_app, "https://app.test")
        self.local = self.client(self.gateway.local_app, "http://127.0.0.1:15955")

    def client(self, app, base):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base)
        self.addAsyncCleanup(client.aclose)
        return client

    async def paired(self, **kw):
        phone = Phone(self.http, **kw)
        link, _until = self.devices.start_pairing([ADDRESS])
        status, _body = await phone.pair(link)
        self.assertEqual(status, 200)
        phone.number = 1
        return phone

    async def settle(self):
        while self.brain.tasks:
            await asyncio.gather(*self.brain.tasks)


class DoorTests(Case):
    async def test_everything_else_is_404(self):
        for method in ("GET", "POST"):
            for path in ("/", "/panel", "/health", "/receive", "/webhooks/line", "/app", "/app/v1", "/app/v1/",
                         "/app/v1/nothing", "/app/v1/messages/", "/app/v1/../../health", "/app/v1/apk/x", "/docs",
                         "/openapi.json", "/pair", "/app/v1/%2e%2e/panel"):
                answer = await self.http.request(method, path, content=b"x")
                self.assertEqual((answer.status_code, answer.json()), (404, {"error": "not_found"}), (method, path))
        self.assertEqual((await self.http.get("/app/v1/messages")).status_code, 404)

    async def test_unpaired_is_refused_and_noted_without_content(self):
        stranger = Phone(self.http)
        for op in ("messages", "events", "ack", "approve", "status", "pair"):
            self.assertEqual(await stranger.call(op, id="1", text="秘密"), (401, {"error": "unpaired"}))
        self.assertEqual(self.brain.said, [])
        self.assertIn(("app_unpaired", "unknown", "block", "app.messages", 1), self.notes)
        self.assertNotIn("秘密", repr(self.notes))

    async def test_same_answer_for_unknown_phone_and_wrong_key(self):
        phone = await self.paired()
        right = phone.key
        phone.key = app_crypto.new_key()
        wrong_key = await phone.call("status")
        phone.key, phone.device_id = right, "d.somebody"
        self.assertEqual(await phone.call("status"), wrong_key)

    async def test_request_for_one_path_cannot_be_used_on_another(self):
        phone = await self.paired()
        token = app_crypto.seal(phone.key, phone.device_id, app_crypto.REQUEST, PATH + "status", {"upto": 99})
        self.assertEqual((await self.http.post(PATH + "ack", content=token)).status_code, 401)

    async def test_too_big_body_is_413(self):
        self.assertEqual((await self.http.post(PATH + "messages", content=b"a" * 1_000_001)).status_code, 413)

    async def test_floods_are_counted_not_written_one_by_one(self):
        for _ in range(50):
            await self.http.post(PATH + "status", content=b"junk")
        self.now += 61
        await self.http.post(PATH + "status", content=b"junk")
        self.assertEqual([note[-1] for note in self.notes], [1, 50])

    async def test_no_plain_text_on_the_wire(self):
        phone = await self.paired()
        await phone.say("我明天要去看牙")
        await self.settle()
        self.assertEqual(await phone.poll(), ["我明天要去看牙", "你說「我明天要去看牙」", "我聽到了。"])
        wire = "\n".join(phone.sent + phone.received)
        for secret in ("看牙", "我聽到了", json.dumps("看牙")[1:-1], app_crypto.b64(phone.key), "reply", "last_seq"):
            self.assertNotIn(secret, wire)

    async def test_bad_content_is_refused_politely(self):
        phone = await self.paired()
        bad = (200, {"ok": False, "why": "bad_request", "say": "這個送不過去。"})
        for op, body in (("messages", {"id": "1"}), ("messages", {"id": "", "text": "x"}),
                         ("messages", {"id": "1", "text": "  "}), ("events", {"after": -1}), ("events", {"after": "0"}),
                         ("events", {"after": True}), ("ack", {}), ("ack", {"upto": 2 ** 70}),
                         ("approve", {"seq": 1}), ("approve", {"seq": True, "token": "x"})):
            self.assertEqual(await phone.call(op, **body), bad, (op, body))


class PairTests(Case):
    async def test_second_phone_cannot_reuse_the_qr_but_the_first_can_retry(self):
        link, _until = self.devices.start_pairing([ADDRESS])
        first, second = Phone(self.http), Phone(self.http)
        one = await first.pair(link)
        self.assertEqual(await first.pair(link), one)
        self.assertEqual((await second.pair(link))[0], 401)
        self.assertEqual((await first.call("status"))[1]["brain"], "ok")

    async def test_expired_qr(self):
        link, _until = self.devices.start_pairing([ADDRESS])
        self.now += 300
        self.assertEqual((await Phone(self.http).pair(link))[0], 401)

    async def test_removed_phone_is_cut_off_at_once_even_while_waiting(self):
        phone = await self.paired()
        waiting = asyncio.create_task(phone.call("events", box=phone.box, after=phone.last, wait=20, addr_n=1))
        await asyncio.sleep(0.05)
        self.devices.remove(phone.device_id)
        self.brain.inbox.put("k", "移除後才來的")
        self.assertEqual((await asyncio.wait_for(waiting, 2))[0], 401)
        self.assertEqual((await phone.say("還在嗎"))[0], 401)

    # 不誤擋：沒配對的裝置
    async def test_wrong_phone_clock_still_works(self):
        phone = await self.paired()
        status, body = await phone.say("時鐘慢三小時", sent_at=int((self.now - 3 * 3600) * 1000))
        self.assertTrue(body["ok"])
        self.assertTrue((await phone.say("時鐘快三小時", sent_at=int((self.now + 3 * 3600) * 1000)))[1]["ok"])

    async def test_changing_network_still_works(self):
        phone = await self.paired()
        moved = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.gateway.public_app, client=("203.0.113.9", 5)),
                                  base_url="https://second.test", headers={"user-agent": "other"})
        self.addAsyncCleanup(moved.aclose)
        phone.http = moved
        self.assertTrue((await phone.say("換成行動網路"))[1]["ok"])

    async def test_half_a_year_later_still_works_after_restart(self):
        phone = await self.paired()
        self.now += 183 * 86400
        self.devices = app_crypto.Devices(self.folder / "devices.json", clock=lambda: self.now,
                                          wrap=lambda key: key, unwrap=lambda key: key)
        self.open()
        phone.http = self.http
        self.assertTrue((await phone.say("好久沒開"))[1]["ok"])


class EventsTests(Case):
    async def test_waits_then_answers_as_soon_as_she_speaks(self):
        phone = await self.paired()
        waiting = asyncio.create_task(phone.poll(wait=20))
        await asyncio.sleep(0.05)
        self.assertFalse(waiting.done())
        self.brain.xl.proactive("p1", "在嗎")
        self.assertEqual(await asyncio.wait_for(waiting, 1), ["在嗎"])

    async def test_empty_after_waiting(self):
        phone = await self.paired()
        started = time.monotonic()
        self.assertEqual(await phone.poll(wait=1), [])
        self.assertGreaterEqual(time.monotonic() - started, 0.9)

    async def test_lost_response_is_sent_again_not_lost_not_doubled(self):
        phone = await self.paired()
        self.brain.inbox.put("a", "一")
        before = phone.last
        await phone.call("events", box=phone.box, after=phone.last)  # 回應在路上丟了，手機沒存
        self.assertEqual(phone.last, before)
        self.assertEqual(await phone.poll(), ["一"])
        self.assertEqual(await phone.poll(), [])

    async def test_long_offline_catches_up_in_order(self):
        phone = await self.paired()
        for n in range(130):
            self.brain.inbox.put(f"k{n}", str(n))
        got = await phone.poll()
        while phone.more:
            got += await phone.poll(wait=20)
        self.assertEqual(got, [str(n) for n in range(130)])

    async def test_restart_before_ack(self):
        phone = await self.paired()
        await phone.say("嗨")
        await self.settle()
        before = await phone.poll(ack=False)
        self.brain.inbox.put("late", "重開前才寫的")
        self.db.close()
        self.open()
        phone.http = self.http
        self.assertEqual(before, ["嗨", "你說「嗨」", "我聽到了。"])
        self.assertEqual(await phone.poll(), ["重開前才寫的"])
        phone.last = 0  # 手機也沒存到：從頭重拿，照 key 不重複
        self.assertEqual(await phone.poll(), [])
        self.assertEqual(len(phone.saved), 4)

    async def test_typing_and_new_address_come_early(self):
        phone = await self.paired()
        self.brain.working = 1
        _status, body = await asyncio.wait_for(
            phone.call("events", box=phone.box, after=phone.last, wait=20, typing=False, addr_n=1), 1)
        self.assertEqual((body["typing"], body["addr"]), (True, None))
        waiting = asyncio.create_task(
            phone.call("events", box=phone.box, after=phone.last, wait=20, typing=True, addr_n=1))
        await asyncio.sleep(0.05)
        self.brain.inbox.set_address("https://second-test.trycloudflare.com")
        _status, body = await asyncio.wait_for(waiting, 1)
        self.assertEqual(body["addr"], {"url": "https://second-test.trycloudflare.com", "n": 2})

    async def test_address_still_moves_after_the_database_was_rolled_back(self):
        phone = await self.paired()
        await phone.call("events", box=phone.box, after=phone.last, addr_n=9)
        self.assertEqual(self.brain.inbox.set_address("https://x.test")["n"], 10)

    async def test_only_https_addresses_are_given_to_the_phone(self):
        phone = await self.paired()
        for number, url in enumerate(("https://good-words.trycloudflare.com", "https://buddy.example.com",
                                      "https://buddy.example.com:8443"), 2):
            self.brain.inbox.set_address(url)
            _status, body = await phone.call("events", box=phone.box, after=phone.last, addr_n=number - 1)
            self.assertEqual(body["addr"], {"url": url, "n": number})
        self.assertEqual(self.notes, [])
        for url in ("http://plain.trycloudflare.com", "http://127.0.0.1:15954"):
            self.notes.clear()
            self.brain.inbox.set_address(url)
            for _ in range(5):
                _status, body = await phone.call("events", box=phone.box, after=phone.last, addr_n=1)
                self.assertIsNone(body["addr"])
            self.assertEqual([note[:2] for note in self.notes], [("app_address", "not_https")])  # 問幾次都只記一筆
            page = (await self.local.post("/pair", headers={"Origin": "http://127.0.0.1:15955"})).text
            self.assertNotIn("<svg", page)


class PhoneGuardTests(Case):
    """手機端擋下的次數跟著 events 帶過來。"""
    ID = "7d9f2b64-5c1e-4b7a-9f10-2a6e8c3d4b55"

    async def ask(self, phone, **more):
        status, body = await asyncio.wait_for(
            phone.call("events", box=phone.box, after=phone.last, addr_n=1, **more), 2)
        self.assertEqual(status, 200)
        self.assertIn("items", body)
        return body

    async def test_counts_are_written_once_and_answered_at_once(self):
        phone = await self.paired()
        guard = {"id": self.ID, "counts": {"bad_response": 2, "bad_pair_link": 0, "bad_addr_link": 1, "bad_item": 3},
                 "last_at": int(self.now) - 60}
        self.assertEqual((await self.ask(phone, wait=20, guard=guard))["guard_ok"], self.ID)
        want = [("app_phone", "bad_response", "block", "phone", 2), ("app_phone", "bad_addr_link", "block", "phone", 1),
                ("app_phone", "bad_item", "block", "phone", 3)]
        self.assertEqual([note[:5] for note in self.notes], want)
        for _ in range(3):  # 沒收到回覆，同一批再送
            self.assertEqual((await self.ask(phone, guard=guard))["guard_ok"], self.ID)
        self.assertEqual(len(self.notes), 3)
        other = str(uuid.uuid4())
        self.assertEqual((await self.ask(phone, guard={"id": other, "counts": {"bad_item": 1}}))["guard_ok"], other)
        self.assertEqual(len(self.notes), 4)

    async def test_an_old_phone_gets_no_new_field(self):
        phone = await self.paired()
        self.assertNotIn("guard_ok", await self.ask(phone))
        self.assertEqual(self.notes, [])

    async def test_broken_guard_never_stops_messages(self):
        phone = await self.paired()
        self.brain.inbox.put("k1", "在嗎")
        for guard in (None, "x", 5, [], {}, {"id": 7}, {"id": "not-a-uuid", "counts": {"bad_item": 1}}):
            body = await self.ask(phone, guard=guard)
            self.assertEqual([item["text"] for item in body["items"]], ["在嗎"], guard)
            self.assertNotIn("guard_ok", body)
        self.assertEqual(self.notes, [])
        for counts in (None, [], {"new_kind": 4}, {"bad_item": -1}, {"bad_item": 100_001}, {"bad_item": True},
                       {"bad_item": "3"}, {"bad_item": 1.5}):
            ident = str(uuid.uuid4())
            body = await self.ask(phone, guard={"id": ident, "counts": counts, "last_at": "昨天"})
            self.assertEqual((body["guard_ok"], len(body["items"])), (ident, 1), counts)
        self.assertEqual(self.notes, [])
        body = await self.ask(phone, guard={"id": self.ID, "counts": {"bad_item": -1, "bad_response": 100_000, "x": 1}})
        self.assertEqual([note[:5] for note in self.notes], [("app_phone", "bad_response", "block", "phone", 100_000)])

    async def test_a_locked_database_does_not_stop_messages(self):
        phone = await self.paired()
        self.brain.inbox.put("k1", "在嗎")
        with mock.patch.object(self.brain.inbox, "first_time", side_effect=sqlite3.OperationalError("locked")):
            body = await self.ask(phone, guard={"id": self.ID, "counts": {"bad_item": 1}})
        self.assertEqual((len(body["items"]), "guard_ok" in body, self.notes), (1, False, []))


class LocalPageTests(Case):
    async def test_pair_page_works_end_to_end(self):
        apk = self.folder / "app.apk"
        apk.write_bytes(b"PK-test")
        self.gateway.apk_path = apk
        self.assertIn("還沒有", (await self.local.get("/")).text)
        page = (await self.local.post("/pair", headers={"Origin": "http://127.0.0.1:15955"})).text
        self.assertEqual(page.count("<svg"), 2)
        import html
        link = html.unescape(re.search(r"<textarea[^>]*>(.*?)</textarea>", page)[1])
        phone = Phone(self.http)
        self.assertEqual((await phone.pair(link))[0], 200)
        self.assertIn("Pixel 8", (await self.local.get("/")).text)
        path = PATH + "apk/" + self.gateway._apk[0]
        answer = await self.http.get(path)
        self.assertEqual((answer.content, answer.headers["content-type"]),
                         (b"PK-test", "application/vnd.android.package-archive"))
        self.now += 600
        self.assertEqual((await self.http.get(path)).status_code, 404)
        await self.local.post("/remove", content=f"id={phone.device_id}", headers={"Origin": "http://127.0.0.1:15955"})
        self.assertEqual((await phone.call("status"))[0], 401)

    async def test_other_sites_and_the_tunnel_cannot_open_it(self):
        for method, headers in (("GET", {"Host": "evil.test"}), ("GET", {"Cf-Ray": "1"}), ("POST", {}),
                                ("POST", {"Origin": "https://evil.test"}), ("POST", {"Origin": "null"})):
            answer = await self.local.request(method, "/pair" if method == "POST" else "/", headers=headers)
            self.assertEqual(answer.status_code, 404, (method, headers))
        self.assertIsNone(self.devices._pairing)

    async def test_open_page_keeps_the_token_out_of_the_server(self):
        answer = await self.http.get(PATH + "open")
        self.assertEqual(answer.status_code, 200)
        self.assertIn("location.hash", answer.text)
        self.assertNotIn("http", answer.text.replace("http-equiv", ""))


class RealPortTests(Case):
    async def test_two_ports_on_loopback_and_a_busy_port_does_not_kill_the_process(self):
        stop = asyncio.Event()
        port, local = free_port(), free_port()
        task = asyncio.create_task(app_gateway.serve(self.gateway, port, local, stop))
        async with httpx.AsyncClient(trust_env=False) as http:
            for _ in range(100):
                with __import__("contextlib").suppress(httpx.ConnectError):
                    self.assertEqual((await http.get(f"http://127.0.0.1:{port}/health")).status_code, 404)
                    await http.get(f"http://127.0.0.1:{local}/")
                    break
                await asyncio.sleep(0.02)
            self.assertEqual((await http.get(f"http://127.0.0.1:{local}/")).status_code, 200)
            self.assertEqual((await http.get(f"http://127.0.0.1:{port}/")).status_code, 404)
            with self.assertRaises(OSError):
                await app_gateway.serve(self.gateway, port, free_port())
            phone = Phone(httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False))
            self.addAsyncCleanup(phone.http.aclose)
            link, _ = self.devices.start_pairing([ADDRESS])
            await phone.pair(link)
            phone.number = 1
            inside, flush = asyncio.Event(), self.gateway.xl.flush
            self.gateway.xl.flush = lambda: (inside.set(), flush())[1]
            waiting = asyncio.create_task(phone.poll(wait=20, ack=False))  # 門口關了，後面的 ack 本來就連不上
            await asyncio.wait_for(inside.wait(), 20)  # 真的等在裡面了才關（電腦忙的時候 0.2 秒還沒連上）
            await asyncio.sleep(0.05)
            stop.set()  # 關的時候，等著的那個馬上回，不拖 20 秒
            self.assertEqual(await asyncio.wait_for(waiting, 5), [])
        await asyncio.wait_for(task, 10)


def free_port():
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


if __name__ == "__main__":
    unittest.main()
