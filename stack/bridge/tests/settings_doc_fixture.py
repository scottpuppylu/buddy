"""設定說明表測試用：在沙盒資料庫上組出設定頁都會畫出來的完整狀態，交給 node 實際渲染。
只用假資料：記憶體資料庫＋系統暫存區的 LineContext，不連 LINE、不連模型。"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))
HARNESS = Path(__file__).with_name("panel_ops_harness.js")

import discord_routes  # noqa: E402
import her_name  # noqa: E402
import line_context as LC  # noqa: E402
import line_control_page as C  # noqa: E402
import line_control_status as S  # noqa: E402
import line_memory_backup  # noqa: E402
import line_nightly  # noqa: E402
import line_web_panel as P  # noqa: E402
import ob_brain  # noqa: E402
import transport  # noqa: E402
from test_control_panel import Done, Dsh, Pet, Scheduler, Voice, database  # noqa: E402
from test_line_care import CareWeb  # noqa: E402
from test_line_web_panel import Hooks  # noqa: E402


def node():
    return shutil.which("node")


class PanelHooks(Hooks):
    """test_line_web_panel.Hooks 再補上頁面會畫出控制項的那些 hook（思考深度、DSH、Discord、首頁狀態）。"""

    def __init__(self, db, webui, log):
        super().__init__()

        async def reasoning(sender):
            return {"levels": [["low", "低"], ["medium", "中"], ["high", "高"]], "current": "", "default": "中"}

        async def dsh_state():
            return {"online": True, "busy": False}

        async def brain(sender):
            return {"line": "她現在用的模型：Claude Haiku 5.5", **ob_brain.panel_state({"anthropic": True, "deepseek": True})}

        async def discord_state():
            return {"on": True, "saved": "1", "locked": False, "env": "", "state": "connected",
                    "state_label": "已連線", "connected": True, "registered": True, "live": True}

        async def discord_routes_state():
            return {"chat": "1", "settings": "2", "registered": True, "owner": True,
                    "can_pair": True, "pair_open": False,
                    "labels": {name: spec[0] for name, spec in discord_routes.SETTINGS.items()},
                    **{name: spec[2] for name, spec in discord_routes.SETTINGS.items()},
                    "choices": {name: list(spec[1]) for name, spec in discord_routes.SETTINGS.items()}}

        async def status(sender):
            src = {"workers": [Done()], "scheduler": Scheduler(), "dsh": Dsh(), "pet": Pet(),
                   "pet_running": lambda: True, "deep_job": {}, "voice_pending": {}, "voice_engine": Voice(),
                   "tunneled": False, "http": None, "watchdog_log": log}
            return await S.collect(db, webui, sender, src, now=time.time())

        self.update(reasoning=reasoning, dsh_state=dsh_state, brain=brain, discord_state=discord_state,
                    discord_routes_state=discord_routes_state, status=status, pet=lambda: Pet())


def full_state():
    """回傳 P.state() 的結果（JSON 可序列化）。
    測試一律選「她」（tests/__init__）；這裡要的是還沒選過稱呼的樣子。"""
    with tempfile.TemporaryDirectory() as tmp:
        db = database()
        ctx = LC.LineContext(os.path.join(tmp, "ctx.sqlite3"))
        try:
            ctx.db.executescript(line_nightly.SCHEMA)
            webui = CareWeb()
            webui.context = ctx
            log = os.path.join(tmp, "watchdog.log")
            Path(log).write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {"HER_WORD": her_name.ANY}), \
                    mock.patch.object(line_memory_backup, "FOLDER", Path(tmp) / "no-backups"), \
                    mock.patch.object(transport, "discord_enabled", lambda db=None: True):
                S.reset_cache()
                state = asyncio.run(P.state(db, webui, "u1", PanelHooks(db, webui, log)))
            return json.loads(json.dumps(state, ensure_ascii=False, default=str))
        finally:
            ctx.db.close()
            db.close()


def variants(state):
    """同一份狀態再加一份「條件才出現的欄位都打開」的版本：DSH 研究員引擎、她心裡的事有未收尾／收尾／觀察線。"""
    alt = json.loads(json.dumps(state, ensure_ascii=False))
    alt["deepcfg"]["engine"] = "dsh"
    mood = alt["inner"]["mood"]
    event = {"id": 1, "what": "假資料：他晚上沒回", "closure": "還在意", "size": "小", "origin": "her",
             "at": "11/01 22:00", "quiet_days": 4}  # 心情是她記的事件（沒有公式和開關了）
    mood["open"] = [event]
    mood["closed"] = [dict(event, id=2, closure="放下了", quiet_days=0)]
    mood["watch"] = [{"id": 1, "why": "假資料：一週主動提起 3 次"}]
    alt["inner"]["reachout"] = "off"  # 主動找你關著的畫面
    spend = alt["status"]["spend"]  # 價錢設定：有用量的模型才會畫出輸入框和「清掉」按鈕
    spend["models"] = [["deepseek-flash", 1000, 100, 200]]
    spend["prices"] = {"deepseek-flash": [0.27, 0.07, 1.1]}
    if alt.get("memview"):  # 待確認和「過期的」清單有東西才畫出記下／丟掉按鈕
        item = {"id": 1, "text": "假資料：週末去爬山", "at": "11/01", "reason": "主詞對不上", "quote": "假資料"}
        alt["memview"]["held"] = [item]
        alt["memview"]["held_expired"] = [dict(item, id=2)]
    if alt.get("memreuse"):  # 小卡「失敗待重試」「沒有可合成的」有東西才畫出來
        alt["memreuse"]["episodes"] = {"on": True, "cards": [{"day": "2026-11-19", "text": "假資料：一起查資料"}],
                                       "failed": [{"day": "2026-11-20", "tries": 2, "why": "回覆太長被截斷"}],
                                       "none": 3}
    return [state, alt]


def rendered_ops(state=None):
    """用 node 實際渲染設定頁，回傳 {"ops": set, "errors": [...], "titles": {op: 提示}, "docs": set}：
    畫得出來、會送給後端的名字；標了 data-doc 的控制項和它們拿到的 title。
    沒有 node 回傳 None（測試就 skip）。"""
    exe = node()
    if not exe:
        return None
    state = state if state is not None else variants(full_state())
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp, "page.html")
        page.write_text(C.PAGE, encoding="utf-8")
        st = Path(tmp, "state.json")
        st.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        out = subprocess.run([exe, str(HARNESS), str(page), str(st)],
                             capture_output=True, text=True, encoding="utf-8", timeout=120, creationflags=flags)
        if out.returncode != 0:
            raise RuntimeError("panel_ops_harness 失敗：" + (out.stderr or out.stdout)[-2000:])
        data = json.loads(out.stdout)
        return {"ops": set(data["ops"]), "errors": data.get("errors", []),
                "titles": data.get("titles", {}), "docs": set(data.get("docs", []))}


if __name__ == "__main__":  # 手動看：python -X utf8 tests/settings_doc_fixture.py
    result = rendered_ops()
    print(json.dumps({k: sorted(v) if isinstance(v, set) else v for k, v in result.items()},
                     ensure_ascii=False, indent=1))
