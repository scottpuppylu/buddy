"""簡體 → 繁體（台灣用語），照 OpenCC s2twp 的做法：自己寫的最長詞優先比對，資料用 OpenCC 的字表和詞表。

資料（同資料夾，取自 BYVoid/OpenCC，Apache-2.0，見 LICENSE）：
1. STPhrases.txt＋STCharacters.txt：簡→繁，詞優先（「头发」→「頭髮」、「出发」→「出發」），一對多的字取第一個。
2. TWPhrases.txt：繁體詞換成台灣用語（「軟件」→「軟體」、「視頻」→「影片」）。
3. TWVariants.txt：台灣異體字（「着」系列等）。
只給評測資料轉換用，不進 bridge。

用法：from s2twp import convert；或 python -I -X utf8 s2twp.py "要转换的字"
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def _read(name):
    table = {}
    with open(os.path.join(HERE, name), encoding="utf-8") as fh:
        for line in fh:
            if not line.strip() or line.startswith("#"):
                continue
            key, _, values = line.rstrip("\n").partition("\t")
            if key and values.split():
                table[key] = values.split()[0]
    return table


class _Longest:
    def __init__(self, table):
        self.table = table
        self.longest = max((len(k) for k in table), default=1)

    def __call__(self, text):
        out, i, n = [], 0, len(text)
        while i < n:
            for size in range(min(self.longest, n - i), 0, -1):
                piece = text[i:i + size]
                hit = self.table.get(piece)
                if hit is not None:
                    out.append(hit)
                    i += size
                    break
            else:
                out.append(text[i])
                i += 1
        return "".join(out)


_STAGES = None

# 本專案的例外詞：這幾個詞照 OpenCC 詞表轉會變成台灣口語不會這樣說的字，
# 整段保護起來，不進後面三關。鍵是簡體原文，值是要的台灣寫法。只放確定錯的，不拿來改用語偏好。
EXCEPTIONS = {
    "窗口": "窗口",          # TWPhrases 把它當電腦「視窗」；聊天裡多半是「對口窗口、櫃台窗口」，台灣也寫窗口
    "把窗口": "把視窗",      # 真的在講電腦視窗的說法（題庫裡出現過的）照舊轉：比「窗口」長，最長詞優先先吃掉
    "开太多窗口": "開太多視窗",
    "干点啥": "幹點啥",      # STPhrases「干点」→「乾點」（乾貨那個乾）；這裡是「做點什麼」
    "干点什么": "幹點什麼",
}
_EXC_LONGEST = max(len(k) for k in EXCEPTIONS)


def _stages():
    global _STAGES
    if _STAGES is None:
        st = _read("STCharacters.txt")
        st.update(_read("STPhrases.txt"))
        _STAGES = (_Longest(st), _Longest(_read("TWPhrases.txt")), _Longest(_read("TWVariants.txt")))
    return _STAGES


def _convert_plain(text):
    for stage in _stages():
        text = stage(text)
    return text


def convert(text):
    if not isinstance(text, str) or not text:
        return text
    out, buf, i, n = [], [], 0, len(text)
    while i < n:
        for size in range(min(_EXC_LONGEST, n - i), 1, -1):
            hit = EXCEPTIONS.get(text[i:i + size])
            if hit is not None:
                out.append(_convert_plain("".join(buf)))
                out.append(hit)
                buf, i = [], i + size
                break
        else:
            buf.append(text[i])
            i += 1
    out.append(_convert_plain("".join(buf)))
    return "".join(out)


def convert_obj(obj):
    """JSON 物件裡所有字串（含 key）都轉。"""
    if isinstance(obj, str):
        return convert(obj)
    if isinstance(obj, list):
        return [convert_obj(x) for x in obj]
    if isinstance(obj, dict):
        return {convert_obj(k): convert_obj(v) for k, v in obj.items()}
    return obj


if __name__ == "__main__":
    print(convert(" ".join(sys.argv[1:])))
