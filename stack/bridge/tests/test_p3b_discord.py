"""Discord：聊天泡泡分段慢慢送（像真人打字）。
- 第一則馬上送；之後每則先 POST /typing，再等「字數 × 每字毫秒」（夾在每則最少／最多秒數之間，±10% 浮動），全部加起來不超過上限。
- 按鈕只在最後一則。
- 「輸入中」失敗、429、逾時都不擋訊息，也不照 retry_after 等；429／401／403 之後這份回覆不再送輸入中。
- 主人在這則問題之後又傳了訊息（note_incoming），或有別的回覆在排隊等同一個頻道（lane）：剩下的不再等、直接送完，不穿插。
- 設定頁五個項目（開關、每字毫秒、最少、最多、總上限），LINE 不帶 pace。
全部用假 ID、httpx.MockTransport；等待一律換成假的（不會真的睡），真的 pause 只測「被叫醒」那條路。"""
import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("LINE_SEMANTIC", "0")

import app  # noqa: E402
import discord_gateway as gw  # noqa: E402
import discord_routes as routes  # noqa: E402
import line_inner  # noqa: E402
import line_web_panel  # noqa: E402
import transport  # noqa: E402
from test_p2_finish import LINE_OWNER, line_chan  # noqa: E402
from test_p3_discord import CHAT, OTHER, SETTINGS, Base, SeqWire, components, discord_chan, job  # noqa: E402

T0 = 1_800_000_000.0
FLAT = transport.Pacing(ms_per_char=100, min_s=1.0, max_s=3.0, total_s=10.0, jitter=0.0)


class Recorder:
    """假的 pause：記下要等幾秒，不真的等。on_pause(第幾次) 可以模擬等的時候主人又傳了訊息。"""

    def __init__(self, on_pause=None):
        self.waits, self.on_pause = [], on_pause

    async def __call__(self, address, seconds):
        self.waits.append((address, round(seconds, 3)))
        if self.on_pause is not None:
            self.on_pause(len(self.waits))


async def no_wait(_self, _seconds):
    return None


async def never_sleep(_self, seconds):
    raise AssertionError(f"retry sleep({seconds}) should not happen while pacing")


def run(coro_factory, wire, pause=None, sleep=no_wait):
    async def go():
        async with wire.client() as http:
            return await coro_factory(http)
    with mock.patch.object(transport.DiscordTransport, "sleep", sleep), \
            mock.patch.object(transport.DiscordTransport, "pause", pause or Recorder()):
        return asyncio.run(go())


def kinds(wire):
    """請求簡寫：('msg', 內容) 或 ('typing',)。"""
    out = []
    for method, path, body in wire.calls():
        if path.endswith("/typing"):
            out.append(("typing",))
        elif method == "POST":
            out.append(("msg", (body or {}).get("content")))
        else:
            out.append((method, path))
    return out


def pjob(**kw):
    kw.setdefault("event_id", "m7001")
    out = job(**kw)
    out["received_at"] = T0
    return out


class PacingMath(unittest.TestCase):
    def test_delay_is_per_char_and_clamped(self):
        self.assertEqual(FLAT.delay("短"), 1.0)                    # 1 字 × 0.1 秒 → 最少 1 秒
        self.assertAlmostEqual(FLAT.delay("一" * 20), 2.0)        # 20 字 × 0.1 秒
        self.assertEqual(FLAT.delay("一" * 200), 3.0)             # 最多 3 秒
        self.assertEqual(FLAT.delay("  一二  "), 1.0)             # 前後空白不算

    def test_jitter_stays_within_ten_percent(self):
        pace = transport.Pacing(ms_per_char=100, min_s=1.0, max_s=3.0, total_s=10.0)
        rng = mock.Mock()
        rng.uniform.side_effect = lambda a, b: b
        self.assertAlmostEqual(pace.delay("一" * 20, rng), 2.2)
        rng.uniform.side_effect = lambda a, b: a
        self.assertAlmostEqual(pace.delay("一" * 20, rng), 1.8)
        for _ in range(200):
            self.assertTrue(0.9 <= pace.delay("短") <= 1.1)

    def test_min_above_max_uses_min(self):
        self.assertEqual(transport.Pacing(ms_per_char=10, min_s=2, max_s=1, total_s=5, jitter=0).delay("一"), 2.0)


class PacedSend(Base):
    def send(self, http, body, *, pace=FLAT, buttons=(), edit=None, reply=CHAT):
        return self.tp().send(http, pjob(reply=reply), body, routes.TITLE, buttons=buttons, pace=pace, edit=edit)

    def test_first_bubble_goes_now_then_typing_and_wait_before_each_next(self):
        wire, pause = SeqWire(), Recorder()
        bubbles = transport.Bubbles(["嗨", "今天" + "好" * 18, "掰"])
        # 時鐘固定。原本用真的時鐘加 0.05 秒誤差，機器一忙（很多測試一起跑）「輸入中」POST 花得更久，
        # 等的秒數就掉出誤差（負載高時更多）。和下面 total_cap 那題一樣固定時鐘，結果就是確定值。
        with mock.patch.object(transport.DiscordTransport, "clock", staticmethod(lambda: T0)):
            run(lambda http: self.send(http, bubbles), wire, pause)
        self.assertEqual(kinds(wire), [("msg", "嗨"), ("typing",), ("msg", "今天" + "好" * 18), ("typing",), ("msg", "掰")])
        # 第二則 20 字＝2 秒；第三則 1 字＝最少 1 秒
        self.assertEqual([w[0] for w in pause.waits], [CHAT, CHAT])
        self.assertEqual([w[1] for w in pause.waits], [2.0, 1.0])
        self.assertEqual(wire.calls()[1][1], f"/channels/{CHAT}/typing")

    def test_buttons_stay_on_the_last_bubble_only(self):
        wire = SeqWire()
        run(lambda http: self.send(http, transport.Bubbles(["一", "二", "三"]),
                                   buttons=[transport.Button.say("再說一次")]), wire)
        posts = [c for c in wire.calls() if not c[1].endswith("/typing")]
        self.assertEqual([bool(components(c[2])) for c in posts], [False, False, True])
        self.assertEqual(components(posts[-1][2])[0]["label"], "再說一次")

    def test_total_cap_limits_the_sum_and_then_sends_without_typing(self):
        wire, pause = SeqWire(), Recorder()
        pace = transport.Pacing(ms_per_char=100, min_s=1.0, max_s=3.0, total_s=5.0, jitter=0.0)
        long = "一" * 40  # 每則 3 秒（最多）
        # 時鐘固定：「輸入中」那個 POST 在忙的機器上偶爾跨過一格 Windows 時鐘（16 ms），等的秒數會變 1.984
        with mock.patch.object(transport.DiscordTransport, "clock", staticmethod(lambda: T0)):
            run(lambda http: self.send(http, transport.Bubbles([long] * 5), pace=pace), wire, pause)
        self.assertEqual([w[1] for w in pause.waits], [3.0, 2.0])  # 3 + 2（剩下的額度）＝ 5，之後不等
        self.assertLessEqual(sum(w[1] for w in pause.waits), 5.0)
        self.assertEqual(kinds(wire), [("msg", long), ("typing",), ("msg", long), ("typing",), ("msg", long),
                                       ("msg", long), ("msg", long)])

    def test_no_pace_or_plain_text_sends_back_to_back(self):
        wire = SeqWire()
        run(lambda http: self.send(http, transport.Bubbles(["一", "二"]), pace=None), wire)
        self.assertEqual(kinds(wire), [("msg", "一"), ("msg", "二")])
        wire = SeqWire()
        long = ("很長的一段話。" * 400).strip()  # 不是泡泡：照 2000 字切的長文不算分段聊天，不等
        run(lambda http: self.send(http, long), wire)
        self.assertTrue(len(wire.calls()) > 1)
        self.assertFalse(any(c[1].endswith("/typing") for c in wire.calls()))

    def test_interim_is_edited_into_the_first_bubble_then_paced(self):
        wire, pause = SeqWire(), Recorder()
        run(lambda http: self.send(http, transport.Bubbles(["一", "二"]), edit="900000000000000555"), wire, pause)
        self.assertEqual([c[:2] for c in wire.calls()], [
            ("PATCH", f"/channels/{CHAT}/messages/900000000000000555"),
            ("POST", f"/channels/{CHAT}/typing"), ("POST", f"/channels/{CHAT}/messages")])
        self.assertEqual(len(pause.waits), 1)

    def test_typing_429_never_waits_or_blocks_and_stops_typing_for_this_reply(self):
        def route(request):
            if request.url.path.endswith("/typing"):
                return httpx.Response(429, json={"retry_after": 30})
            return None
        wire, pause = SeqWire(route), Recorder()
        run(lambda http: self.send(http, transport.Bubbles(["一", "二", "三"])), wire, pause, sleep=never_sleep)
        self.assertEqual(kinds(wire), [("msg", "一"), ("typing",), ("msg", "二"), ("msg", "三")])
        self.assertEqual(len(pause.waits), 2)  # 還是照節奏等（不照 retry_after 的 30 秒）

    def test_typing_errors_and_timeouts_are_swallowed(self):
        for failure in (httpx.ConnectError("down"), asyncio.TimeoutError(), RuntimeError("weird")):
            with self.subTest(failure=type(failure).__name__):
                def route(request, failure=failure):
                    if request.url.path.endswith("/typing"):
                        raise failure
                    return None
                wire = SeqWire(route)
                out = run(lambda http: self.send(http, transport.Bubbles(["一", "二", "三"])), wire)
                self.assertEqual(out.ids, ["900000000000000001", "900000000000000002", "900000000000000003"])
                # 一般錯誤下一則再試一次輸入中
                self.assertEqual(sum(1 for c in wire.calls() if c[1].endswith("/typing")), 2)

    def test_typing_500_is_not_retried(self):
        wire = SeqWire(lambda r: httpx.Response(500) if r.url.path.endswith("/typing") else None)
        run(lambda http: self.send(http, transport.Bubbles(["一", "二"])), wire, sleep=never_sleep)
        self.assertEqual(kinds(wire), [("msg", "一"), ("typing",), ("msg", "二")])

    def test_new_message_mid_send_finishes_the_rest_without_waiting(self):
        pause = Recorder(on_pause=lambda n: transport.note_incoming(CHAT, T0 + 5))
        wire = SeqWire()
        run(lambda http: self.send(http, transport.Bubbles(["一", "二", "三", "四"])), wire, pause)
        self.assertEqual(kinds(wire), [("msg", "一"), ("typing",), ("msg", "二"), ("msg", "三"), ("msg", "四")])
        self.assertEqual(len(pause.waits), 1)

    def test_message_already_newer_than_the_question_means_no_waiting_at_all(self):
        transport.note_incoming(CHAT, T0 + 1)
        wire, pause = SeqWire(), Recorder()
        run(lambda http: self.send(http, transport.Bubbles(["一", "二", "三"])), wire, pause)
        self.assertEqual(kinds(wire), [("msg", "一"), ("msg", "二"), ("msg", "三")])
        self.assertEqual(pause.waits, [])

    def test_own_message_and_other_channels_do_not_hurry(self):
        transport.note_incoming(CHAT, T0)          # 就是這則問題本身（同一個時間）
        transport.note_incoming(OTHER, T0 + 99)    # 別的頻道
        wire, pause = SeqWire(), Recorder()
        run(lambda http: self.send(http, transport.Bubbles(["一", "二"])), wire, pause)
        self.assertEqual(len(pause.waits), 1)

    def test_pace_is_ignored_for_cards(self):
        wire, pause = SeqWire(), Recorder()
        import line_menu
        run(lambda http: self.send(http, line_menu.main_menu_card(), reply=SETTINGS), wire, pause)
        self.assertEqual(pause.waits, [])
        self.assertFalse(any(c[1].endswith("/typing") for c in wire.calls()))


class RealPauseAndLane(Base):
    """真的 pause／lane：每次都在「被叫醒」的路上，不會真的等滿；外面再包一層 5 秒的保險。"""
    SLOW = transport.Pacing(ms_per_char=0, min_s=60, max_s=60, total_s=600, jitter=0)

    def go(self, coro, wire):
        async def main():
            async with wire.client() as http:
                return await asyncio.wait_for(coro(http), timeout=5)
        with mock.patch.object(transport.DiscordTransport, "sleep", no_wait):
            return asyncio.run(main())

    async def until_waiting(self, address=CHAT):
        for _ in range(1000):
            if transport.DISCORD_WAKE.get(address):
                return
            await asyncio.sleep(0)
        raise AssertionError("pause never started")

    def test_pause_wakes_up_when_the_owner_speaks(self):
        wire = SeqWire()

        async def scenario(http):
            tp = self.tp()
            task = asyncio.create_task(tp.send(http, pjob(), transport.Bubbles(["一", "二", "三"]), routes.TITLE,
                                               pace=self.SLOW))
            await self.until_waiting()
            transport.note_incoming(CHAT, T0 + 3)
            return await task
        out = self.go(scenario, wire)
        self.assertEqual(len(out.ids), 3)
        self.assertEqual(kinds(wire), [("msg", "一"), ("typing",), ("msg", "二"), ("msg", "三")])
        self.assertFalse(transport.DISCORD_WAKE)

    def test_second_reply_waits_its_turn_and_hurries_the_first(self):
        wire = SeqWire()

        async def scenario(http):
            tp = self.tp()
            first = asyncio.create_task(tp.send(http, pjob(), transport.Bubbles(["一", "二", "三"]), routes.TITLE,
                                                pace=self.SLOW))
            await self.until_waiting()
            second = asyncio.create_task(tp.send(http, pjob(event_id="m7002"), "插隊的快速回覆", routes.TITLE))
            return await first, await second
        first, second = self.go(scenario, wire)
        self.assertEqual(kinds(wire), [("msg", "一"), ("typing",), ("msg", "二"), ("msg", "三"), ("msg", "插隊的快速回覆")])
        self.assertEqual((len(first.ids), len(second.ids)), (3, 1))
        self.assertEqual(transport.DISCORD_WAITING, {})

    def test_other_channel_is_not_blocked_by_a_paced_reply(self):
        wire = SeqWire()

        async def scenario(http):
            tp = self.tp()
            first = asyncio.create_task(tp.send(http, pjob(), transport.Bubbles(["一", "二"]), routes.TITLE,
                                                pace=self.SLOW))
            await self.until_waiting()
            await tp.send(http, pjob(reply=SETTINGS, event_id="m7003"), "別的頻道", routes.TITLE)
            done_early = not first.done()
            transport.note_incoming(CHAT, T0 + 1)
            await first
            return done_early
        self.assertTrue(self.go(scenario, wire))
        self.assertEqual(kinds(wire), [("msg", "一"), ("typing",), ("msg", "別的頻道"), ("msg", "二")])

    def test_pause_zero_returns_and_timeout_path_cleans_up(self):
        async def scenario(_http):
            tp = self.tp()
            await tp.pause(CHAT, 0)
            await tp.pause(CHAT, -1)
            await tp.pause(CHAT, 0.001)  # 真的 1 毫秒：逾時那條路要把 event 收乾淨
            return dict(transport.DISCORD_WAKE)
        self.assertEqual(self.go(scenario, SeqWire()), {})

    def test_typing_elapsed_time_is_taken_out_of_the_wait(self):
        ticks = iter([100.0, 100.4])
        wire, pause = SeqWire(), Recorder()
        with mock.patch.object(transport.DiscordTransport, "clock", staticmethod(lambda: next(ticks))):
            run(lambda http: self.tp().send(http, pjob(), transport.Bubbles(["一", "二"]), routes.TITLE, pace=FLAT),
                wire, pause)
        self.assertEqual(pause.waits, [(CHAT, 0.6)])  # 1 秒減掉輸入中花的 0.4 秒


class AppWiring(Base):
    def answer(self, text):
        out = app.Suggested(text)
        out.bubbles = True
        return out

    def captured(self, answer, **kw):
        seen = {}

        async def fake_send(http, channel, job_, payload, title, **kwargs):
            seen.update(kwargs, payload=payload)
            return transport.Delivered(CHAT, ["900000000000000001"])
        with mock.patch.object(app, "send", fake_send):
            status = asyncio.run(app.discord_chat(self.db, None, self.channel, pjob(**kw), answer, routes.TITLE,
                                                  "done", False))
        return status, seen

    def test_old_worker_no_longer_splits_or_paces_discord_replies(self):
        """Discord 的聊天交大腦（泡泡、節奏在 xl_channel._gap → transport.pace_gap，
        discord_routes.pacing 同一組設定）；舊 worker 的 discord_chat 只送指令層的回覆，不切泡泡、不帶 pace。
        取代 test_discord_chat_passes_the_panel_pacing_for_bubbles／test_pacing_off_or_single_message_means_no_pace。"""
        status, seen = self.captured(self.answer("第一段想說的話。\n\n第二段想說的話。\n\n第三段。"))
        self.assertEqual(status, "done")
        self.assertNotIsInstance(seen["payload"], transport.Bubbles)
        self.assertEqual(str(seen["payload"]), "第一段想說的話。\n\n第二段想說的話。\n\n第三段。")
        self.assertNotIn("pace", seen)

    def test_panel_values_reach_pacing(self):
        for name, value in (("discord_pace_ms", "100"), ("discord_pace_min", "1.5"), ("discord_pace_max", "2"),
                            ("discord_pace_total", "20"), ("discord_pace_jitter", "30")):
            line_inner.set_setting(self.db, LINE_OWNER, name, value)
        self.assertEqual(routes.pacing(self.db, LINE_OWNER),
                         transport.Pacing(ms_per_char=100, min_s=1.5, max_s=2.0, total_s=20.0, jitter=0.3))
        line_inner.set_setting(self.db, LINE_OWNER, "discord_pace_min", "999")  # 選單外的值：用預設
        self.assertEqual(routes.pacing(self.db, LINE_OWNER).min_s, 0.8)

    def test_jitter_knob_sets_the_swing(self):
        import random
        self.assertEqual(routes.pacing(self.db, LINE_OWNER).jitter, transport.PACE_JITTER)  # 預設 10%
        line_inner.set_setting(self.db, LINE_OWNER, "discord_pace_jitter", "0")
        pace = routes.pacing(self.db, LINE_OWNER)
        self.assertEqual({pace.delay("一" * 40, random.Random(seed)) for seed in range(20)}, {2.4})  # 0＝每則一樣
        line_inner.set_setting(self.db, LINE_OWNER, "discord_pace_jitter", "30")
        pace = routes.pacing(self.db, LINE_OWNER)
        delays = [pace.delay("一" * 40, random.Random(seed)) for seed in range(200)]
        self.assertTrue(all(2.4 * 0.7 - 1e-9 <= d <= 2.4 * 1.3 + 1e-9 for d in delays))
        self.assertGreater(max(delays) - min(delays), 2.4 * 0.4)  # 真的有拉開到接近 ±30%

    def test_full_deliver_sends_one_message_on_the_wire(self):
        """取代 test_full_deliver_paces_on_the_wire——舊 worker 送 Discord 一則就是一則，中間不再打字等。"""
        routes.set_route(self.db, LINE_OWNER, "chat", CHAT)
        wire, pause = SeqWire(), Recorder()
        answer = self.answer("第一段想說的話。\n\n第二段想說的話。\n\n第三段。")
        run(lambda http: app.deliver(self.db, http, self.channel, pjob(), answer, routes.TITLE, False, "done"),
            wire, pause)
        self.assertEqual([k[0] for k in kinds(wire)], ["msg"])
        self.assertEqual(pause.waits, [])

    def test_redact_keeps_bubbles_but_line_lists_stay_plain(self):
        import line_guard
        out = line_guard.redact_outgoing(transport.Bubbles(["一", "二"]))
        self.assertIs(type(out), transport.Bubbles)  # 以前這裡變回一般 list，泡泡被合成一則
        self.assertEqual(out, ["一", "二"])
        self.assertIs(type(line_guard.redact_outgoing(["一", "二"])), list)

class GatewayHeard(Base):
    def test_accept_marks_the_channel_with_the_same_time_as_the_job(self):
        stamps = []
        channels = {"line": line_chan(), "discord": discord_chan()}
        transport.link(self.db, LINE_OWNER, "discord", "444444444444444444")
        gateway = gw.Gateway(self.db, channels, lambda db, ch, ev, now: stamps.append(now), None,
                             clock=lambda: T0 + 7)
        self.assertTrue(gateway.accept(("m1", "444444444444444444", "嗨", CHAT, 0)))
        self.assertEqual(stamps, [T0 + 7])
        self.assertEqual(transport.DISCORD_HEARD.get(CHAT), T0 + 7)
        self.assertFalse(transport.hurried(CHAT, T0 + 7))
        self.assertTrue(transport.hurried(CHAT, T0))

    def test_failed_enqueue_does_not_mark(self):
        channels = {"line": line_chan(), "discord": discord_chan()}
        transport.link(self.db, LINE_OWNER, "discord", "444444444444444444")

        def boom(*_):
            raise RuntimeError("full")
        gateway = gw.Gateway(self.db, channels, boom, None, clock=lambda: T0)
        self.assertFalse(gateway.accept(("m1", "444444444444444444", "嗨", CHAT, 0)))
        self.assertNotIn(CHAT, transport.DISCORD_HEARD)


class PanelKnobs(Base):
    def setUp(self):
        super().setUp()
        self.saved = dict(app.DISCORD), transport.DISCORD_ENV
        transport.DISCORD_ENV = "1"
        app.DISCORD.update(channels={"line": line_chan(), "discord": self.channel}, http=None, task=None)

    def tearDown(self):
        app.DISCORD.clear()
        app.DISCORD.update(self.saved[0])
        transport.DISCORD_ENV = self.saved[1]
        super().tearDown()

    def act(self, op, value):
        hooks = app.panel_hooks(self.db, None, None)

        async def go():
            notice = await line_web_panel.act(self.db, None, LINE_OWNER, {"op": op, "value": value}, hooks)
            return {"notice": notice, "state": await line_web_panel.state(self.db, None, LINE_OWNER, hooks)}
        with mock.patch.object(app, "discord_start", lambda: False):
            return asyncio.run(go())

    def test_defaults_labels_and_choices_are_in_the_state(self):
        state = self.act("discord_pace_ms", "60")["state"]["discord_routes"]
        self.assertEqual([state[k] for k in routes.PACE_SETTINGS], ["開", "60", "0.8", "4", "10", "10"])
        for key in routes.PACE_SETTINGS:
            self.assertIn(key, state["labels"])
            self.assertIn(state[key], state["choices"][key])

    def test_set_each_knob_and_refuse_unknown_values(self):
        self.assertEqual(self.act("discord_pace", "關")["notice"], "聊天分段慢慢送：關。")
        self.assertIsNone(routes.pacing(self.db, LINE_OWNER))
        self.act("discord_pace", "開")
        out = self.act("discord_pace_total", "15")
        self.assertEqual(out["state"]["discord_routes"]["discord_pace_total"], "15")
        self.assertEqual(self.act("discord_pace_ms", "77")["notice"], "不認得這個選項。")
        self.assertEqual(routes.pacing(self.db, LINE_OWNER).total_s, 15.0)
        self.assertEqual(self.act("discord_pace_jitter", "20")["notice"], "分段：每則等待上下浮動幾 %：20。")
        self.assertEqual(routes.pacing(self.db, LINE_OWNER).jitter, 0.2)
        self.assertEqual(self.act("discord_pace_jitter", "50")["notice"], "不認得這個選項。")

    def test_knobs_refused_when_discord_is_off(self):
        transport.DISCORD_ENV = "0"
        self.assertEqual(asyncio.run(app.discord_op(self.db, "discord_pace", "關")),
                         "Discord 沒有打開，先在上面打開 Discord。")

    def test_the_page_renders_the_knobs(self):
        import line_control_page
        page = line_control_page.PAGE
        for key in routes.PACE_SETTINGS:
            self.assertIn(f'keep("{key}")', page)


if __name__ == "__main__":
    unittest.main()
