"""做到一半他傳訊息：在乾淨的地方停下來先回他。引擎這一側，dsh_service 用；同資料夾只用標準函式庫。

xl-host 在這一輪跑著的時候每秒來問一次（POST /turn）：她中途說了什麼（馬上送給他，不用等整件做完）；
他又傳話的話就說一聲「讓他先」。停在哪裡有兩種，都由外掛 xl-give-way 動手（stack/dsh-plugins/），這裡只寫開關檔：
- 手上這一步做完、下一步開始前停。平常都是這種，做過的都留在對話裡。
- 手上這一步等了 wait 秒還沒完，而且正在跑的工具全都只是在看、在等 → 停掉這一步，之後重做一次沒有後果。
  會改東西的、認不出來的（寫檔、送出、跑程式、派出去的分身）不停，等它做完。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import xl_helpers
import xl_work

GIVE_WAY, STOP_STEP = "give_way.json", "stop_step.json"
WAIT_S = 8.0
# xl_work 的「只看不改」名單裡，這幾個其實會寫她自己的筆記（重來一次沒事，但不能停在一半）
_WRITES = frozenset({"mind_note", "read_later", "mood_note", "bond_note", "bond_fix", "now_doing", "diary", "name_map",
                     "voice_reply", "look_note", "map_button"})
_SLEEP = re.compile(r"(?:^|(?<=[;\n&|]))\s*(?:start-sleep|sleep)\b(?:\s+-(?:s|seconds|m|milliseconds))?\s+[\d.]+s?\s*(?=$|[;\n&|])",
                    re.I)


def stoppable(tool, command="") -> bool:
    """這個工具停在一半有沒有後果：只看、只等的回 True；會改東西或看不出來的回 False。"""
    bare = xl_work._bare(tool)  # noqa: SLF001
    if bare in xl_work.SHELL_TOOL_NAMES:
        text = str(command or "")
        rest = _SLEEP.sub(" ", text).strip(" ;\n&|")
        return bool(text.strip()) and (not rest or xl_work._only_looks(rest))  # noqa: SLF001
    return (bare in xl_work.LOOK_TOOL_NAMES and bare not in _WRITES) or bool(xl_work._LOOK_SERVERS.search(str(tool or "")))  # noqa: SLF001


def _message(data) -> dict:
    return data["message"] if isinstance(data.get("message"), dict) else data


def _written(data) -> tuple:
    """一則 assistant/message → (她寫的字, 有沒有接著叫工具)。"""
    content = _message(data).get("content")
    blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
    return ("".join(str(b.get("text") or "") for b in blocks if b.get("type") == "text").strip(),
            any(b.get("type") == "tool-call" for b in blocks))


class Turn:
    """正在跑的這一輪。note_* 由讀事件的執行緒叫，ask 由 HTTP 執行緒叫；都只碰自己的小清單。"""

    def __init__(self, folder, request_id, session_id, *, clock=time.monotonic, clean=str) -> None:
        self.folder, self.request_id, self.session_id = Path(folder), str(request_id or ""), str(session_id)
        self.clock = clock
        self.said: list[str] = []      # 她在叫工具之前說的話，照順序
        self.open: dict[str, bool] = {}  # 正在跑的工具呼叫 id → 能不能停在一半
        self.blind = False              # 有一個工具呼叫沒有 id：不知道它完了沒，就不停
        self.asked_at: float | None = None
        self.stopping = False
        self.why = ""                   # 為什麼先停：空的＝他傳訊息來、long＝對話太長要換一段
        self._written = None
        self.first_at = self.word_at = None  # 引擎第一次吐出東西、第一個字的時間（秒，time.time；xl_times 用）
        self.tools: dict[str, int] = {}  # 這一輪叫過的工具（TaskGuard 的那一份），給 App 看做到哪
        self.helpers = xl_helpers.Helpers(self._put, clean)
        self.clear()

    def note_message(self, data) -> None:
        """一則 assistant/message：同一則裡又叫了工具的，就是做事中間說的話。"""
        if not isinstance(data, dict) or data.get("interrupted"):
            return
        text, calls = _written(data)
        if text and calls:
            self.said.append(text)

    def note_stream(self, data) -> None:
        """一則 assistant/message 帶著每一塊是幾點來的（毫秒）：記第一塊、第一塊字。只看時間，不看內容。"""
        if self.word_at is not None:
            return
        for one in data.get("stream") or () if isinstance(data, dict) else ():
            at = one.get("time") if isinstance(one, dict) else None
            if type(at) not in (int, float):
                continue
            self.first_at = self.first_at or at / 1000.0
            chunk = one.get("chunk")
            if isinstance(chunk, dict) and chunk.get("type") == "block-start" and chunk.get("blockType") == "text":
                self.word_at = at / 1000.0
                return

    def ends_midway(self, events) -> bool:
        """這一輪最後那段字，是不是叫工具之前就寫的那句。她叫完工具就停、沒有再寫的時候，引擎會拿前面那句當最後的回答；
        那句當場已經送給他了。看的是那則訊息後面有沒有接工具，不看字一不一樣：她真的可以同一句說兩次。"""
        for event in reversed(events or ()):
            data = event.get("data") if event.get("type") == "assistant/message" else None
            if not isinstance(data, dict) or not isinstance(_message(data).get("content"), list):
                continue
            text, calls = _written(data)
            return bool(text and calls and self.said) and not data.get("interrupted")
        return False

    def note_call(self, call_id, tool, command) -> None:
        if call_id:
            self.open[str(call_id)] = stoppable(tool, command)
        else:
            self.blind = True

    def note_result(self, call_id) -> None:
        self.open.pop(str(call_id or ""), None)

    def ask(self, *, give_way=False, now=False, wait=WAIT_S, why="") -> None:
        """xl-host 說讓他先；why＝long 是引擎自己看到對話太長。now＝這一輪停在哪裡都沒關係（寫便條），馬上停。"""
        if not give_way:
            return
        if self.asked_at is None:
            self.asked_at, self.why = self.clock(), why
            self._put(GIVE_WAY, {"session": self.session_id})
        calls = dict(self.open)
        late = now or self.clock() - self.asked_at >= max(0.0, float(wait))
        if late and not self.blind and all(calls.values()) and (calls or now):
            want = {"session": self.session_id, "calls": sorted(calls), "any": bool(now)}
            if want != self._written and self._put(STOP_STEP, want):
                self._written, self.stopping = want, True

    def gave_way(self, finish) -> bool:
        """這一輪是不是我們自己停的（不是壞掉）。"""
        return self.asked_at is not None and (finish == "blocked" or (self.stopping and finish in ("aborted", "cancelled")))

    def _put(self, name, value) -> bool:
        path = self.folder / name
        temp = path.with_name(f"{name}.{os.getpid()}.tmp")
        try:
            temp.write_text(json.dumps(value), encoding="utf-8")
            os.replace(temp, path)
            return True
        except OSError:  # 外掛剛好在讀：下一秒再寫
            if name == GIVE_WAY:
                self.asked_at = None
            return False

    def clear(self) -> None:
        """這一輪開始、結束都清：留著會讓下一輪一開始就停。"""
        for name in (GIVE_WAY, STOP_STEP, xl_helpers.STOP_HELPER):
            try:
                (self.folder / name).unlink(missing_ok=True)
            except OSError:
                pass
