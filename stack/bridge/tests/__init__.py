"""在 stack/bridge 用 `python -m unittest tests.test_xxx` 跑單一檔時，也找得到同資料夾的共用測試模組。
正式全套照舊是 `python -m unittest discover -s tests -t tests`。"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
os.environ.setdefault("HER_WORD", "她")  # 沒選稱呼時是「TA」；測試裡寫的是「她」
