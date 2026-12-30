"""她這一輪派出去的幫手，各做到哪、停掉其中一個。引擎這一側，dsh_service 用；同資料夾只用標準函式庫。

看的是引擎本來就會送的事件：`subagent/catalog`（她給幫手取的名字）、`subagent.started`／`subagent.finished`，和幫手自己會話裡的
`tool/call`。只留工具換成的白話，不留指令、路徑和內容。停一個幫手由外掛 xl-give-way 動手，這裡只寫開關檔；別的幫手和她自己照做。
"""
from __future__ import annotations

import xl_work

STOP_HELPER = "stop_helper.json"
MOST, NAME_MAX = 20, 40


class Helpers:
    """note_* 由讀事件的執行緒叫，list／stop 由 HTTP 執行緒叫。"""

    def __init__(self, put, clean=str) -> None:
        self._put, self._clean = put, clean      # put(檔名, 內容)：寫開關檔；clean：遮掉像金鑰的字
        self._rows: dict[str, dict] = {}

    def _row(self, child) -> dict | None:
        child = str(child or "")
        if child and child not in self._rows and len(self._rows) >= MOST:
            return None
        return self._rows.setdefault(child, {"name": "", "doing": "", "state": "doing"}) if child else None

    def note(self, name, payload, data, tool) -> None:
        if name == "subagent/catalog":
            row = self._row(data.get("childId"))
            if row is not None:
                row["name"] = self._clean(" ".join(str(data.get("label") or data.get("name") or "").split()))[:NAME_MAX]
        elif name == "subagent.started":
            row = self._row(payload.get("childSessionId"))
            if row is not None:   # 做完又被叫回去做的，也會再來一次
                row["state"] = "doing"
        elif name == "subagent.finished":
            row = self._rows.get(str(payload.get("childSessionId") or ""))
            if row is not None:
                why = str(payload.get("stopReason") or payload.get("status") or "")
                row["state"] = {"completed": "done", "aborted": "stopped"}.get(why, "failed")
        elif name == "tool/call" and payload.get("sessionId") in self._rows and tool:
            self._rows[payload["sessionId"]]["doing"] = xl_work.tool_summary([tool])

    def list(self) -> list:
        return [{"id": child, **row, "can": ["stop"] if row["state"] == "doing" else []} for child, row in list(self._rows.items())]

    def stop(self, child) -> str | None:
        """請他停。回幫手的名字（可能是空的）；不在、或已經結束回 None。真的停下來是等 subagent.finished。"""
        row = self._rows.get(str(child or ""))
        if row is None or row["state"] != "doing" or not self._put(STOP_HELPER, {"session": str(child)}):
            return None
        return row["name"]
