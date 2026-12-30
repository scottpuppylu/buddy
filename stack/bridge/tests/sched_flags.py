"""啟動排程宿主（schedule_host.start / app lifespan）的測試共用：模組跑完把排程模組開關還原。

schedule_host.start 會把 排程模組的 ENABLED 打開（正式服務本來就該開）。
測試裡不還原的話，後面別的檔案一跑排程 tick 就會真的開每週評測子程序，asyncio.run 收尾收不掉、整套卡住。
用法：在測試檔加 `from sched_flags import setUpModule, tearDownModule  # noqa: F401`。
"""
import importlib


MODULES = ("line_evals", "line_ownlife", "social_feed")
_SAVED = []


def setUpModule():
    _SAVED[:] = [(m, m.ENABLED) for m in map(importlib.import_module, MODULES)]


def tearDownModule():
    for module, value in _SAVED:
        module.ENABLED = value
