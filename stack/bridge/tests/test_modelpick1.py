"""她的大腦選一個模型、一個思考程度，她做的每件事都跟著它。不打模型、不讀金鑰，設定檔都在暫存區。"""

from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
import sys
import threading
from unittest import mock

import test_dsh_service  # noqa: F401  # 先裝好 deepseek_harness 替身
from test_dsh_onebrain import FAKE_KEY, Base, FakeHarness, rows_of, turn

import dsh
import dsh_service
import guard_events
import line_spend
import ob_brain
import xl_host
import xl_idle
import xl_quick
import xl_rethink

HAIKU, SONNET, DEEPSEEK = "claude-haiku-5-5", "claude-sonnet-5-6", "deepseek-flash"
LIMITS = {"max_seconds": 60, "max_tools": 10, "long_guard_tokens": 0}


class PickBase(Base):
    def setUp(self) -> None:
        super().setUp()
        self.options = self.tmp / "opt" / "options.json"
        self.noted = []
        for patcher in (mock.patch.dict(os.environ, {"DSH_LINE_OB_OPTIONS": str(self.options)}),
                        mock.patch.dict(dsh_service._OB_KEYS, {"deepseek": FAKE_KEY + "d"}),
                        mock.patch.object(guard_events, "note", lambda *a, **k: self.noted.append(a)),
                        mock.patch.object(dsh_service, "engine_jobs", lambda pid, unknown=True: False)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def raw(self, **values) -> None:
        self.options.parent.mkdir(parents=True, exist_ok=True)
        self.options.write_text(json.dumps(values), encoding="utf-8")

    def runtime(self, name="main"):
        ob = self.profiles()
        return ob.runtime(ob.specs[name])

    def ask(self, runtime, **more):
        return runtime.run({**turn(), **more}, "嗨", None, LIMITS)


class ChooseTests(PickBase):
    def test_catalogue_is_what_he_asked_for(self) -> None:
        self.assertEqual({m: r["efforts"] for m, r in ob_brain.MODELS.items()},
                         {HAIKU: ("low", "medium", "high"), SONNET: ("low", "medium", "high"),
                          DEEPSEEK: ("low", "high", "max")})
        self.assertEqual(ob_brain.effective(), (HAIKU, "high"))

    def test_the_chat_choice_carries_over_and_the_old_keys_go(self) -> None:
        """以前分聊天、工作兩組：接聊天那組的值；再存一次，兩個舊鍵就一起刪。"""
        self.raw(brain_chat={"model": SONNET, "effort": "low", "rev": "1"},
                 brain_work={"model": DEEPSEEK, "effort": "max", "rev": "2"}, brain_other="low")
        self.assertEqual(ob_brain.effective(), (SONNET, "low"))
        ob_brain.choose(effort="medium")
        self.assertEqual(sorted(json.loads(self.options.read_text(encoding="utf-8"))), ["brain", "brain_other"])
        self.assertEqual(ob_brain.effective(), (SONNET, "medium"))

    def test_old_values_move_to_the_nearest(self) -> None:
        for model, value, want in ((HAIKU, "off", "low"), (SONNET, "max", "high"), (HAIKU, "xhigh", "high"),
                                   (DEEPSEEK, "medium", "high"), (DEEPSEEK, "off", "low")):
            self.raw(brain={"model": model, "effort": value, "rev": "1"})
            self.assertEqual(ob_brain.effective(), (model, want))

    def test_changing_the_model_says_what_the_effort_became(self) -> None:
        ob_brain.choose(HAIKU, "medium")
        text = ob_brain.choose(DEEPSEEK)
        self.assertIn("沒有「中」", text)
        self.assertIn("最接近的「高」", text)
        self.assertEqual(ob_brain.effective(), (DEEPSEEK, "high"))

    def test_only_two_things_are_blocked_and_both_are_logged(self) -> None:
        self.assertIn("要先存 DeepSeek 金鑰", ob_brain.choose(DEEPSEEK, keys={"anthropic": True, "deepseek": False}))
        self.assertIn("只有低、高、最高", ob_brain.choose(DEEPSEEK, "medium"))
        self.assertEqual([row[0] for row in self.noted], ["brain_no_key", "brain_effort"])
        self.assertEqual(ob_brain.picked(), {})

    def test_normal_choices_are_not_blocked(self) -> None:
        for model, effort, keys in ((DEEPSEEK, "max", {"anthropic": True, "deepseek": True}), (HAIKU, "medium", None),
                                    (DEEPSEEK, "low", {}), (SONNET, "high", {"anthropic": True, "deepseek": False})):
            self.assertIn("背景開好就換過去", ob_brain.choose(model, effort, keys=keys))
            self.assertEqual(ob_brain.effective(), (model, effort))
        self.assertEqual(self.noted, [])

    def test_cost_words(self) -> None:
        self.assertIn("最省", ob_brain.times_text(HAIKU))
        for model in (SONNET, DEEPSEEK):
            self.assertRegex(ob_brain.times_text(model), r"Haiku 的 \d+ 倍|和 Haiku 差不多")
        self.assertEqual(line_spend.price_of(line_spend.DEFAULT_PRICES, SONNET, "claude")[:3], [2.0, 0.1, 10.0])
        for model, said in ((SONNET, True), (HAIKU, False), (DEEPSEEK, False)):  # 選 Sonnet 才寫每則花費
            ob_brain.choose(model)
            hint = ob_brain.panel_state()["hint"]
            self.assertEqual("US$0.03–0.06" in hint, said)
            self.assertIn("醒來", hint)


class EngineTests(PickBase):
    def test_patch_carries_model_effort_and_compat(self) -> None:
        for model, effort, provider in ((SONNET, "medium", "anthropic"), (DEEPSEEK, "max", "deepseek"), (HAIKU, "low", "anthropic")):
            ob_brain.choose(model, effort)
            base = dsh_service.OneBrain(self.tmp / "none.json", self.root).specs["main"]
            spec = dsh_service.wanted_spec(base)
            self.assertEqual((spec.model, spec.effort, spec.provider), (model, effort, provider))
            text = json.dumps(rows_of(dsh_service.build_ob_patch(spec, self.root)), ensure_ascii=False)
            self.assertIn(f'"reasoning": "{effort}"', text)
            self.assertEqual("forceAdaptiveThinking" in text, model == SONNET)
            self.assertEqual('"max": "max"' in text, model == DEEPSEEK)
            for same in ("cwd", "session_prefix", "mode", "group", "persona_files"):
                self.assertEqual(getattr(spec, same, None), getattr(base, same, None))

    def test_every_profile_that_is_her_follows_the_menu(self) -> None:
        """聊天、醒來、深查、別人說話時的受限版都是她：一起換。"""
        ob_brain.choose(DEEPSEEK, "low")
        ob = self.profiles(self.second_profiles())
        for name, spec in ob.specs.items():
            hers = name in ("main", "idle", "limited", "deep")
            self.assertEqual(dsh_service.wanted_spec(spec).model == DEEPSEEK and name != "backup", hers, name)
            if not hers:
                self.assertEqual(dsh_service.wanted_spec(spec), spec, name)
        self.assertEqual(ob.public()["profiles"]["main"]["model"], DEEPSEEK)
        self.assertEqual(ob.public()["keys"], {"anthropic": True, "deepseek": True})

    def test_everything_she_does_uses_the_one_model(self) -> None:
        """他換一次，聊天、交辦、醒來、背景整理、每輪聊完的短抽取都換過去。"""
        asked = []

        class Service:
            profile = "main"

            def run(self, turn):
                asked.append({**turn, **dsh.brain_fields(turn.get("profile", self.profile))})
                return {"ok": True, "text": ""}
        ob = self.profiles()
        idle, main = ob.runtime(ob.specs["idle"]), ob.runtime(ob.specs["main"])
        for model in (SONNET, DEEPSEEK, HAIKU):
            ob_brain.choose(model, "high")
            xl_host.Host(Service(), db=None, owner_ids=["U_fake"]).wake({"wake_id": "w1", "kind": "wake", "facts": "現在下午三點"})
            self.assertEqual((asked[-1].get("profile", "main"), "brain" in asked[-1]), ("main", False))
            result = idle.run({**turn(), "session_id": "obi-1"}, "醒來", None, LIMITS)
            self.assertEqual((result["model"], idle.spec.model), (model, model))
            main.follow()
            self.assertEqual(self.ask(main)["model"], model)
            self.assertEqual(dsh.gate_model("http://127.0.0.1:1", "idle"), model)
            self.assertEqual(dsh.gate_model("http://127.0.0.1:1", "main"), model)
            for task in ("extract", "consolidate", "episodes", "rate", "inner"):
                self.assertEqual(xl_quick.housekeeping_model(object(), None, True, task), model, task)

    def test_a_model_that_cannot_see_gets_no_picture_from_her_tools(self) -> None:
        """滑到的圖：三個模型都看得到；之後選到看不了圖的型號才只給文字。"""
        def row(spec):
            with mock.patch.object(dsh_service, "shot_guard_paths", return_value=(Path(sys.executable), None, self.options)):
                return json.dumps(dsh_service.mylog_row(spec))

        for model in (HAIKU, SONNET, DEEPSEEK):
            ob_brain.choose(model, "high")
            spec = dsh_service.wanted_spec(dsh_service.OneBrain(self.tmp / "none.json", self.root).specs["idle"])
            self.assertNotIn("--no-images", row(spec), model)
        self.assertIn("--no-images", row(dataclasses.replace(spec, inputs=("text",))))

    def test_same_session_carries_on_with_the_new_model(self) -> None:
        runtime = self.runtime()
        self.assertEqual(self.ask(runtime)["model"], HAIKU)
        ob_brain.choose(SONNET, "low")
        runtime.follow()
        done = self.ask(runtime)
        self.assertEqual((done["model"], done["error"]), (SONNET, None))
        self.assertEqual(len(FakeHarness.instances), 2)
        self.assertTrue(FakeHarness.instances[0].closed)
        self.assertEqual(FakeHarness.instances[1].run_calls[0][1], "ob-1")  # 同一個會話 id，引擎認得就接回來

    def test_the_old_engine_answers_while_the_new_one_opens(self) -> None:
        """電腦滿載時開引擎要一兩分鐘。開的途中來的訊息馬上由原本的回，開好才換手。"""
        runtime = self.runtime()
        self.ask(runtime)
        runtime.follow()
        self.assertEqual(len(FakeHarness.instances), 1)  # 沒換就不動
        ob_brain.choose(SONNET, "low")
        inside, go, real = threading.Event(), threading.Event(), FakeHarness.start

        def slow(harness):
            inside.set()
            go.wait(5)
            return real(harness)

        with mock.patch.object(FakeHarness, "start", slow):
            opening = threading.Thread(target=runtime.follow)
            opening.start()
            self.assertTrue(inside.wait(5))
            during = self.ask(runtime)
            self.assertTrue(opening.is_alive())
            self.assertEqual((during["model"], during["error"]), (HAIKU, None))
            self.assertEqual(ob_brain.good(), None)  # 原本的回的，不算新選的成績
            go.set()
            opening.join(5)
        after = self.ask(runtime)
        self.assertEqual((after["model"], after["error"]), (SONNET, None))
        self.assertEqual(len(FakeHarness.instances), 2)
        self.assertTrue(FakeHarness.instances[0].closed)
        patches = [Path(item.kwargs["patches"][0]).name for item in FakeHarness.instances]
        self.assertEqual(len(set(patches)), 2)  # 新的不能蓋掉還在用的那份設定
        used = Path(FakeHarness.instances[1].kwargs["patches"][0]).read_text(encoding="utf-8")
        self.assertEqual(runtime.patch.read_text(encoding="utf-8"), used)  # 換好後 patch.yml 是現在這個的內容

    def test_a_slow_start_is_tried_again_before_giving_up(self) -> None:
        runtime = self.runtime()
        self.ask(runtime)
        ob_brain.choose(SONNET, "low")
        with mock.patch.object(FakeHarness, "start", side_effect=TimeoutError("initialize timed out")), \
                mock.patch.object(dsh_service, "BRAIN_PREPARE_RETRY", (0.0, 0.0)):
            for left in (2, 1, 0):
                self.assertEqual(ob_brain.failed(), {}, left)
                runtime.follow()
                self.assertEqual(self.ask(runtime)["model"], HAIKU)  # 開不起來也一直有人回
        self.assertEqual(ob_brain.failed()["reason"], "startup")
        self.assertEqual(ob_brain.effective(), (HAIKU, "high"))

    def test_waits_between_tries(self) -> None:
        runtime = self.runtime()
        self.ask(runtime)
        ob_brain.choose(SONNET, "low")
        with mock.patch.object(FakeHarness, "start", side_effect=TimeoutError("initialize timed out")) as start:
            for _ in range(5):
                runtime.follow()
        self.assertEqual(start.call_count, 1)
        ob_brain.choose(SONNET, "high")  # 他改選別的：馬上試，不用等
        runtime.follow()
        self.assertEqual((runtime.spec.model, runtime.spec.effort), (SONNET, "high"))

    def test_changing_his_mind_while_it_opens(self) -> None:
        runtime = self.runtime()
        self.ask(runtime)
        ob_brain.choose(SONNET, "low")
        real = FakeHarness.start

        def changed(harness):
            ob_brain.choose(HAIKU, "high")
            return real(harness)

        with mock.patch.object(FakeHarness, "start", changed):
            runtime.follow()
        self.assertEqual(runtime.spec.model, HAIKU)
        self.assertEqual([item.closed for item in FakeHarness.instances], [False, True])  # 用不到的那個要關掉
        self.assertEqual(self.ask(runtime)["model"], HAIKU)

    def test_waking_switches_before_it_starts(self) -> None:
        """醒來沒有人在等：下一次醒來前直接換好，不用先拿舊的頂著；換不過去就用上一個，醒來照樣發生。"""
        ob = self.profiles()
        idle = ob.runtime(ob.specs["idle"])
        wake = {**turn(), "session_id": "obi-1"}
        self.assertEqual(idle.run(wake, "醒來", None, LIMITS)["model"], HAIKU)
        ob_brain.choose(SONNET, "low")
        self.assertEqual(idle.run(wake, "醒來", None, LIMITS)["model"], SONNET)
        dsh_service._OB_KEYS.pop("deepseek")
        ob_brain.choose(DEEPSEEK, "low")
        done = idle.run(wake, "醒來", None, LIMITS)
        self.assertEqual((done["model"], done["error"]), (SONNET, None))
        self.assertEqual(ob_brain.failed()["reason"], "nokey")

    def test_new_plugin_versions_close_the_old_engine_first(self) -> None:
        """舊引擎會鎖住外掛的檔案：這時候照舊先關再開，不並存。"""
        runtime = self.runtime()
        self.ask(runtime)
        ob_brain.choose(SONNET, "low")
        runtime._launch = (*runtime._launch[:3], "older plugins")
        seen, real = [], FakeHarness.start

        def start(harness):
            seen.append(FakeHarness.instances[0].closed)
            return real(harness)

        with mock.patch.object(FakeHarness, "start", start):
            runtime.follow()
        self.assertEqual((seen, runtime.spec.model), ([True], SONNET))

    def test_closing_also_closes_the_one_being_opened(self) -> None:
        runtime = self.runtime()
        self.ask(runtime)
        ob_brain.choose(SONNET, "low")
        inside, go, real = threading.Event(), threading.Event(), FakeHarness.start

        def slow(harness):
            inside.set()
            go.wait(5)
            return real(harness)

        with mock.patch.object(FakeHarness, "start", slow):
            opening = threading.Thread(target=runtime.follow)
            opening.start()
            self.assertTrue(inside.wait(5))
            runtime.close()
            go.set()
            opening.join(5)
        self.assertEqual([item.closed for item in FakeHarness.instances], [True, True])

    def test_following_does_not_interrupt(self) -> None:
        runtime = self.runtime()
        self.ask(runtime)
        ob_brain.choose(SONNET, "high")
        with runtime._turn:
            runtime.follow()
        self.assertEqual(runtime.spec.model, HAIKU)  # 有一輪在跑：下次再看
        runtime.follow()
        self.assertEqual(runtime.spec.model, SONNET)

    def test_a_background_job_is_not_killed_by_the_switch(self) -> None:
        runtime = self.runtime()
        self.ask(runtime)
        ob_brain.choose(SONNET, "low")
        with mock.patch.object(dsh_service, "engine_jobs", lambda pid, unknown=True: True), \
                mock.patch.object(FakeHarness, "client", mock.Mock(_proc=mock.Mock(pid=1, poll=lambda: None)), create=True):
            runtime.follow()
            self.assertEqual(self.ask(runtime)["model"], HAIKU)
            self.assertEqual(len(FakeHarness.instances), 1)
        runtime._tries = (None, 0, 0.0)  # 過了一分鐘
        runtime.follow()
        self.assertEqual(self.ask(runtime)["model"], SONNET)

    def test_failed_choice_goes_back_and_says_why(self) -> None:
        dsh_service._OB_KEYS.pop("deepseek")
        ob_brain.choose(DEEPSEEK, "low")
        runtime = self.runtime()
        done = self.ask(runtime)
        self.assertEqual((done["model"], done["error"]), (HAIKU, None))
        self.assertEqual(done["brain_failed"], {"model": DEEPSEEK, "reason": "nokey"})
        self.assertIn("還沒有金鑰", ob_brain.failed_line())
        self.assertEqual(ob_brain.effective(), (HAIKU, "high"))
        rev, text = ob_brain.failed_news("")
        self.assertIn("沒有成功", text)
        self.assertIsNone(ob_brain.failed_news(rev))  # 同一次選擇只說一次
        ob_brain.choose(DEEPSEEK, "low")  # 再選一次就再試
        self.assertEqual(ob_brain.effective(), (DEEPSEEK, "low"))

    def test_no_way_back_when_the_other_account_is_full(self) -> None:
        dsh_service._OB_KEYS.pop("deepseek")
        ob_brain.choose(DEEPSEEK, "low")
        done = self.ask(self.runtime(), brain_back=False)
        self.assertEqual(done["error_class"], "nokey")
        self.assertEqual(ob_brain.failed(), {})


class GateTests(PickBase):
    URL = "http://127.0.0.1:1"

    def test_gate_looks_at_the_model_that_will_be_used(self) -> None:
        self.assertEqual(dsh.gate_model(self.URL, "main"), HAIKU)
        ob_brain.choose(DEEPSEEK, "high")
        for profile in ("main", "idle"):
            self.assertEqual(dsh.gate_model(self.URL, profile), DEEPSEEK)

    def test_claude_cap_does_not_stop_deepseek(self) -> None:
        ob_brain.choose(DEEPSEEK, "high")
        gate = lambda db, model, est=0.0, now=None: (not model.startswith("claude"), "block", "Claude 到上限了")  # noqa: E731
        with mock.patch.object(dsh, "_SPEND_TARGET", object()), mock.patch.object(line_spend, "turn_gate", gate), \
                mock.patch.object(line_spend, "estimate_usd", lambda *a, **k: 0.0):
            self.assertFalse(dsh.cap_check(self.URL, "嗨", None, "main"))
            self.assertEqual(dsh.brain_fields("main"), {"brain_back": False})  # 退回的那個帳戶滿了，不准退
            ob_brain.choose(SONNET, "high")
            self.assertTrue(dsh.cap_check(self.URL, "嗨", None, "main"))
        self.assertEqual(dsh.brain_fields("main"), {})
        self.assertEqual(dsh.brain_fields("backup"), {})

    def test_when_he_asks_her_to_do_something(self) -> None:
        """用講的由她自己聽懂（動手了工具紀錄看得到）；這裡只認按鈕和授權。"""
        for text in ("幫我寫一個程式算質數", "請你吃飯，順便修電腦", "照我剛剛說的弄出來", "你剛剛幫我做了什麼？檔名叫什麼？"):
            self.assertFalse(xl_rethink.asks_for_work({"text": text}), text)
        self.assertTrue(xl_rethink.asks_for_work({"text": "看一下", "hint": "【交辦】他把這件事當成工作交給你"}))
        self.assertTrue(xl_rethink.asks_for_work({"text": "好", "authz": {"block": "【本輪授權 #1】他按了「✅ 照這樣做」，只准做下面這幾件", "tail": "x"}}))
        self.assertFalse(xl_rethink.asks_for_work({"text": "嗨", "hint": "【現場】他在用手機",
                                                      "authz": {"block": "【本輪授權 #1】無：只能讀取", "tail": "x"}}))
