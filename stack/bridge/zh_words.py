"""中文斷詞：jieba＋繁體大字典。只給「挑舊記憶」和「詞界詞」用，索引維持雙字（line_facts.bigram_tokens）。

抄誰：jieba（https://github.com/fxsjy/jieba ，MIT）＋ 它的 dict.txt.big（繁簡都收）。
- 字典：runtime/models/jieba/dict.txt.big（LINE_JIEBA_DICT 可改）。用自己的 jieba.Tokenizer，不動 jieba 的全域預設。
- 字典不在：用 jieba 內建字典（簡體為主，繁體詞少一些）；jieba 沒裝：cut() 回 None，呼叫端退回原本的雙字做法。
  兩種情況各只記一次 INFO（不誤擋：退回的是舊做法，不是不給結果）。
- 第一次用要載字典約 1 秒（之後 jieba 會在系統暫存區留快取）；斷一句約 0.1 ms。
"""
import logging
import os
import threading
from pathlib import Path

LOG = logging.getLogger("line.zh_words")  # line.* 才會被 app.wire_loggers 接進 line-app.log
ROOT = Path(__file__).resolve().parents[2]

_lock = threading.Lock()
_tok = None
_missing = False


_REL = Path("runtime") / "models" / "jieba" / "dict.txt.big"


def dict_path() -> Path:
    if os.environ.get("LINE_JIEBA_DICT"):
        return Path(os.environ["LINE_JIEBA_DICT"])
    for base in (ROOT, *ROOT.parents):  # git worktree（.claude/worktrees/<名字>）裡沒有 runtime，往上找專案的
        if (base / _REL).is_file():
            return base / _REL
    return ROOT / _REL


def tokenizer():
    """載好的 jieba.Tokenizer；jieba 沒裝回 None。"""
    global _tok, _missing
    if _tok is not None or _missing:
        return _tok
    with _lock:
        if _tok is None and not _missing:
            try:
                import jieba  # noqa: PLC0415
            except ImportError:
                _missing = True
                LOG.info("jieba not installed; word matching falls back to bigrams")
                return None
            jieba.setLogLevel(logging.WARNING)
            path = dict_path()
            if path.is_file():
                tok = jieba.Tokenizer(dictionary=str(path))
            else:
                LOG.info("jieba dictionary %s not found; using jieba's built-in dictionary", path.name)
                tok = jieba.Tokenizer()
            tok.initialize()
            _tok = tok
    return _tok


def _cjk(ch):
    return "㐀" <= ch <= "鿿" or "豈" <= ch <= "﫿"


def cut(text, glue_stop=None):
    """斷詞結果（list，含標點和空白）；jieba 不能用時回 None。

    glue_stop 給字元集合時，連續的單字（字典沒收的台灣用詞常被切碎：涼麵→涼／麵、麻糬→麻／糬）
    黏回一個詞；遇到 glue_stop 裡的字（虛字、代詞）就斷開。"""
    tok = tokenizer()
    if tok is None:
        return None
    pieces = tok.lcut(text or "", HMM=True)
    if glue_stop is None:
        return pieces
    out, run = [], []

    def flush():
        if run:
            out.append("".join(run))
            run.clear()

    exploded = []
    for piece in pieces:  # HMM 猜出來的生詞夾著虛字（年假要去→「假要」）：拆回單字再黏
        if len(piece) > 1 and all(_cjk(c) for c in piece) and not tok.FREQ.get(piece)                 and any(c in glue_stop for c in piece):
            exploded.extend(piece)
        else:
            exploded.append(piece)
    for piece in exploded:
        if len(piece) == 1 and _cjk(piece) and piece not in glue_stop:
            run.append(piece)
            continue
        flush()
        out.append(piece)
    flush()
    return out


def subwords(word):
    """詞裡面字典也收的兩字以上子詞（「章魚燒」→「章魚」），不含自己；jieba 不能用時回空 list。"""
    tok = tokenizer()
    if tok is None or len(word) < 3:
        return []
    out = []
    for size in range(2, len(word)):
        for i in range(len(word) - size + 1):
            part = word[i:i + size]
            if tok.FREQ.get(part):
                out.append(part)
    return list(dict.fromkeys(out))
