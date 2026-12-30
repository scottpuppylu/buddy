"""主會話每輪前面固定有一格【現場】的現在時間。"""
import re

HIS = re.compile(r"^【這句】\n", re.M)  # 他的話前面的標記（人設最後那段說的「才是他剛剛說的」）
NOW = re.compile(r"\A【現場】[^\n]*\n【現在時間】[^\n]*\n(?:日子對照：[^\n]*\n)?\n")  # 日子對照＝下週一、月底是幾號，一天帶一次（xl_days）
HOW = re.compile(r"\A【工具】我做事用得到的\n(?:[^\n]+\n)+\n")  # 會話第一則前面固定的說明（xl_skills）


def no_how(prompt):
    """只去掉會話開頭那段固定的說明。"""
    return HOW.sub("", prompt, count=1)


def said(prompt):
    """去掉會話開頭的說明、只有現在時間的那一格和【這句】標記，剩下的逐字比對；多了別的附註就去不掉、測試會失敗。"""
    return HIS.sub("", NOW.sub("", no_how(prompt), count=1), count=1)
