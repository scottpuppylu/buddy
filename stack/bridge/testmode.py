"""這個行程是不是在跑測試。

這裡只回答「是不是測試」「是不是正式服務」，擋不擋由各處自己決定。

判斷：這個行程載入了本 repo stack/ 底下的測試檔（檔名 test_*.py），或載入了 pytest。
不看怎麼啟動（`-m unittest`、discover、script 包 unittest.main、直接跑 tests/test_x.py 都一樣），
因為不管哪種方式，測試檔一定已經在 sys.modules 裡；正式入口（Line.ps1 的 `-m uvicorn app:app`、
LineWatchdog.ps1 的 `pythonw -I xl_host.py`、dsh_service.py）從不載入測試檔。
以前的猜法（__main__.__spec__ 是 unittest、sys.argv[0] 含 unittest）在 script 包一層時會猜錯，已刪。

照 pytest 官方建議的精神（由測試那邊留記號，而不是猜啟動方式）：
https://docs.pytest.org/en/stable/example/simple.html#detect-if-running-from-within-a-pytest-run
"""
import os
import sys

STACK = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # …/stack
_seen = False  # 測試檔載入了就不會再卸掉：判斷成測試一次就記住，之後不用再掃


def _is_repo_test(name, module):
    """sys.modules 裡這一個是不是本 repo stack/ 底下的 test_*.py（名字先篩，再看檔案位置）。"""
    if not (name == "__main__" or name.rpartition(".")[2].startswith("test_")):
        return False
    path = getattr(module, "__file__", None)
    if not path or not os.path.basename(path).startswith("test_"):
        return False
    path = os.path.normcase(os.path.abspath(path))
    return path.startswith(STACK + os.sep)


def is_service() -> bool:
    """這個行程是不是正式服務：bridge（`-m uvicorn app:app`），或直接跑 stack/bridge/ 裡的程式
    （xl_host.py、dsh_service.py、她的工具 *_mcp.py…）。評測、臨時腳本、python -c 都不是。"""
    path = getattr(sys.modules.get("__main__"), "__file__", None)
    if not path:
        return False
    folder, name = os.path.split(os.path.normcase(os.path.abspath(path)))
    return folder == os.path.join(STACK, "bridge") or (os.path.basename(folder), name) == ("uvicorn", "__main__.py")


def under_tests() -> bool:
    """這個行程是不是在跑測試。只讀 sys.modules，不看環境變數、不看啟動參數。"""
    global _seen
    if _seen:
        return True
    if "pytest" in sys.modules or any(_is_repo_test(name, module)
                                      for name, module in list(sys.modules.items())):  # 複本：別的執行緒同時 import 不出錯
        _seen = True
    return _seen
