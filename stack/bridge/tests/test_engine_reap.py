"""閒著的 DSH 引擎收掉、再用到自動開。主對話的不收、正在跑的不收、對話沒存檔的不收、有背景工作的不收。"""
from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

from tests.test_dsh_onebrain import Base, FakeHarness, dsh_service

LIMITS = {"max_seconds": 60.0, "max_tools": 5, "long_guard_tokens": 90000, "est_tools_tokens": 0}
LONG_AGO = dsh_service.ENGINE_IDLE_SECONDS + 1


def turn_of(spec, sid="1"):
    return {"session_id": spec.session_prefix + sid, "profile": spec.name, "group": spec.group,
            "author": "owner", "request_id": None, "prompt": "哈囉"}


class ReapBase(Base):
    def setUp(self) -> None:
        super().setUp()
        mock.patch.dict(dsh_service._OB_KEYS, {"deepseek": "fake-deepseek-key-000000"}).start()
        children = mock.patch.object(dsh_service, "engine_jobs", return_value=False)
        self.jobs = children.start()
        self.addCleanup(mock.patch.stopall)
        self.ob = self.profiles()

    def used(self, name: str, ob=None):
        spec = (ob or self.ob).specs[name]
        runtime = (ob or self.ob).runtime(spec)
        runtime.run(turn_of(spec), "哈囉", None, LIMITS)
        return runtime

    def later(self, seconds: float = LONG_AGO) -> float:
        return time.monotonic() + seconds


class OneBrainReapTests(ReapBase):
    def test_idle_engine_is_closed_and_comes_back_with_the_same_session(self) -> None:
        runtime = self.used("idle")
        first = runtime._harness
        self.assertEqual(self.ob.reap(self.later()), ["idle"])
        self.assertTrue(first.closed)
        self.assertTrue(runtime.status()["asleep"])
        result = runtime.run(turn_of(runtime.spec), "還在嗎", None, LIMITS)
        self.assertIsNone(result["error"])
        self.assertIsNot(runtime._harness, first)
        self.assertFalse(runtime.status()["asleep"])
        self.assertTrue(runtime.status()["ready"])

    def test_every_other_saved_profile_is_closed(self) -> None:
        for name in ("idle", "limited"):
            self.used(name)
        self.assertEqual(sorted(self.ob.reap(self.later())), ["idle", "limited"])

    def test_main_is_never_closed(self) -> None:
        runtime = self.used("main")
        self.assertEqual(self.ob.reap(self.later(10 * 24 * 3600)), [])
        self.assertFalse(runtime._harness.closed)

    def test_not_long_enough_is_kept(self) -> None:
        runtime = self.used("idle")
        self.assertEqual(self.ob.reap(self.later(dsh_service.ENGINE_IDLE_SECONDS - 60)), [])
        self.assertFalse(runtime._harness.closed)

    def test_unsaved_conversation_is_kept(self) -> None:
        """不存檔的對話收掉就接不回來。"""
        data = self.second_profiles()
        data["profiles"]["second"]["rows_off"].append("session-persistence-jsonl")
        ob = self.profiles(data)
        runtime = self.used("second", ob)
        self.assertEqual(ob.reap(self.later()), [])
        self.assertFalse(runtime._harness.closed)

    def test_running_turn_is_kept_and_the_clock_starts_after_it(self) -> None:
        runtime = self.used("idle")
        harness = runtime._harness
        harness.gate = threading.Event()
        worker = threading.Thread(target=lambda: runtime.run(turn_of(runtime.spec), "做久一點", None, LIMITS))
        worker.start()
        while not runtime.status()["busy"]:
            time.sleep(0.01)
        self.assertEqual(self.ob.reap(self.later()), [])
        self.assertFalse(harness.closed)
        harness.gate.set()
        worker.join(5)
        self.assertEqual(self.ob.reap(self.later(-1)), [])
        self.assertFalse(harness.closed)

    def test_background_job_is_kept_for_another_full_wait(self) -> None:
        runtime = self.used("idle")
        self.jobs.return_value = True
        at = self.later()
        self.assertEqual(self.ob.reap(at), [])
        self.assertFalse(runtime._harness.closed)
        self.jobs.return_value = False
        self.assertEqual(self.ob.reap(at + 60), [])  # 工作剛做完，引擎可能正要把結果收回來
        self.assertEqual(self.ob.reap(at + LONG_AGO), ["idle"])

    def test_message_during_closing_waits_instead_of_409(self) -> None:
        runtime = self.used("idle")
        closing, go = threading.Event(), threading.Event()

        def slow_close() -> None:
            closing.set()
            go.wait(5)

        runtime._harness.close = slow_close
        reaper = threading.Thread(target=self.ob.reap, args=(self.later(),))
        reaper.start()
        self.assertTrue(closing.wait(5))
        out: list = []
        caller = threading.Thread(target=lambda: out.append(runtime.run(turn_of(runtime.spec), "在嗎", None, LIMITS)))
        caller.start()
        time.sleep(0.1)
        self.assertEqual(out, [])
        go.set()
        reaper.join(5)
        caller.join(5)
        self.assertIsNone(out[0]["error"])

    def test_never_started_or_already_closed_is_nothing_to_do(self) -> None:
        self.ob.runtime(self.ob.specs["idle"])
        self.assertEqual(self.ob.reap(self.later()), [])

    def test_zero_turns_it_off(self) -> None:
        self.used("idle")
        with mock.patch.object(dsh_service, "ENGINE_IDLE_SECONDS", 0):
            self.assertEqual(self.ob.reap(self.later()), [])


class WarmMainTests(ReapBase):
    """服務一起來就先開主對話的引擎；沒開起來再試；開到一半來的訊息等它，不回 409。"""

    def test_only_main_is_started(self) -> None:
        self.assertTrue(self.ob.warm_main(threading.Event()))
        self.assertIsNotNone(self.ob.runtime(self.ob.specs["main"])._harness)
        self.assertIsNone(self.ob.runtime(self.ob.specs["idle"])._harness)

    def test_failed_start_is_tried_again_then_given_up(self) -> None:
        runtime = self.ob.runtime(self.ob.specs["main"])
        with mock.patch.object(runtime, "ensure", side_effect=[TimeoutError("slow"), None]) as ensure:
            self.assertTrue(self.ob.warm_main(threading.Event(), delays=(0, 0)))
            self.assertEqual(ensure.call_count, 2)
        with mock.patch.object(runtime, "ensure", side_effect=TimeoutError("slow")) as ensure:
            self.assertFalse(self.ob.warm_main(threading.Event(), delays=(0, 0)))
            self.assertEqual(ensure.call_count, 3)

    def test_stopping_the_service_ends_the_retries(self) -> None:
        stop = threading.Event()
        stop.set()
        runtime = self.ob.runtime(self.ob.specs["main"])
        with mock.patch.object(runtime, "ensure", side_effect=TimeoutError("slow")) as ensure:
            self.assertFalse(self.ob.warm_main(stop))
            self.assertEqual(ensure.call_count, 1)

    def test_no_key_or_no_main_is_left_alone(self) -> None:
        with mock.patch.dict(dsh_service._OB_KEYS, {}, clear=True):
            self.assertFalse(self.ob.warm_main(threading.Event()))
        self.assertIsNone(self.ob.runtime(self.ob.specs["main"])._harness)

    def test_message_while_starting_waits_and_uses_the_same_engine(self) -> None:
        runtime = self.ob.runtime(self.ob.specs["main"])
        real, inside, go = runtime.ensure, threading.Event(), threading.Event()

        def slow():
            inside.set()
            go.wait(5)
            return real()

        with mock.patch.object(runtime, "ensure", side_effect=slow):
            warm = threading.Thread(target=runtime.warm)
            warm.start()
            self.assertTrue(inside.wait(5))
            box = {}
            turn = threading.Thread(target=lambda: box.update(
                runtime.run(turn_of(runtime.spec), "哈囉", None, LIMITS)))
            turn.start()
            time.sleep(0.3)  # 比一般的 0.05 秒久：沒有等的話這裡已經丟 BusyError
            self.assertTrue(turn.is_alive())
            go.set()
            warm.join(5)
            turn.join(5)
        self.assertIsNone(box["error"])


class EngineJobsTests(unittest.TestCase):
    TREE = {10: (1, "deepseek-harness-sdk-runtime-win-x64.exe"), 11: (10, "python.exe"), 12: (11, "python.exe"),
            13: (12, "windows-mcp.exe"), 14: (13, "conhost.exe"), 90: (1, "powershell.exe")}

    def jobs(self, extra=None, tree=True) -> bool:
        processes = {**self.TREE, **(extra or {})} if tree else None
        with mock.patch("line_gpu_guard.WindowsProbes.processes", return_value=processes):
            return dsh_service.engine_jobs(10)

    def test_plugins_alone_are_not_a_job(self) -> None:
        self.assertFalse(self.jobs())

    def test_shell_under_the_engine_is_a_job(self) -> None:
        # 背景 pwsh 在引擎底下是「引擎自己的 exe → powershell.exe」
        self.assertTrue(self.jobs({20: (10, "deepseek-harness-sdk-runtime-win-x64.exe"), 21: (20, "powershell.exe")}))
        self.assertTrue(self.jobs({20: (10, "pwsh.exe")}))

    def test_unknown_means_keep(self) -> None:
        self.assertTrue(self.jobs(tree=False))


if __name__ == "__main__":
    unittest.main()
