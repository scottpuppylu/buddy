"""第一次下載的人還沒裝齊時，要用到那樣東西的題就跳過，並且說缺什麼。

開發用的那一份不跳過：缺了照樣算失敗，擋下的題目不能靜靜沒跑。
"""
import unittest
from pathlib import Path

OURS = (Path(__file__).resolve().parents[2] / "tools" / "public" / "classify.csv").is_file()
GHREAD = "要先跑 stack\\core-rs\\build.ps1 產生 ghread.exe（要裝 Rust）"
DICTIONARY = "要先下載中文斷詞的大字典 dict.txt.big（跑 setup.ps1 會下載）"


def dictionary(test):
    """用到繁體大字典的題（裝飾器）。"""
    import zh_words  # noqa: PLC0415
    return unittest.skipUnless(OURS or zh_words.dict_path().is_file(), DICTIONARY)(test)
