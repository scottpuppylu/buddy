"""jieba＋繁體大字典斷詞（zh_words）、寫入時挑舊記憶（line_memory.relevant_memories）、詞界詞（line_context.boundary_words）。
不打 API、不讀真實記憶；記憶全是合成句。"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import line_context  # noqa: E402
import line_memory  # noqa: E402
import need  # noqa: E402
import zh_words  # noqa: E402

# 合成的舊記憶（日常主題，刻意放很多跟「最近」「今天」「喜歡」「學」沾邊的句子當干擾）
DISTRACTORS = [
    "最近工作很忙，常常值班到十點", "最近在追一部韓劇", "最近迷上手沖咖啡", "最近睡不好，常常半夜醒來",
    "最近常去河濱公園跑步", "最近在減肥，晚餐只吃沙拉", "最近換了新手機", "最近跟同事去吃燒肉",
    "喜歡吃辣，火鍋一定點麻辣鍋", "喜歡貓，家裡養一隻橘貓叫麻糬", "喜歡看展覽，偏愛攝影展", "喜歡下雨天待在家",
    "週末常去爬山，上次爬了七星山", "住在台北市信義區", "老家在台南，過年會回去", "大學念歷史系",
    "在花店上班，負責婚禮布置", "不吃香菜，買麵都會提醒老闆", "對海鮮過敏，吃到蝦會起疹子", "每天早上喝一杯拿鐵",
    "姊姊住在高雄，有兩個小孩", "媽媽生日是三月十二號", "去年去大阪玩，很喜歡章魚燒", "想存錢買一台新電腦",
    "打算明年考多益", "以前學過游泳，但現在不太會換氣", "小時候學過書法", "學生時代是籃球校隊",
    "常用 iPhone 拍照", "上個月剛搬家，新家離捷運站很近", "朋友小婷在台中當老師", "養了一盆多肉植物",
    "晚上習慣看 YouTube 放鬆", "不喜歡太吵的餐廳", "喜歡聽五月天的歌", "最近想學做甜點",
    "家裡的冷氣壞了，還沒找人修", "每週三晚上去健身房", "牙齒矯正中，每個月回診", "車子是白色的 Toyota",
    "最怕蟑螂", "很喜歡冬天", "想去冰島看極光", "公司離捷運站很近",
    "常常熬夜打電動", "愛喝珍珠奶茶，半糖少冰", "鋼琴放在客廳，很久沒彈了", "在網路上買了一把電吉他的琴弦",
]


# 真實規模（記憶約兩百條）時常見的「最近在…」句：雙字只會對到「最近」「近在」「在學」這類跨詞片段
EXTRA = [f"最近在{thing}" for thing in (
    "看推理小說", "整理房間", "找新工作", "存旅費", "練習早起", "準備搬家", "追排球聯賽", "研究基金",
    "吃中藥調身體", "幫朋友顧貓", "學開車", "做重訓", "看房子", "戒含糖飲料", "畫水彩", "寫日記",
    "準備婚禮", "幫爸媽換手機", "種番茄", "玩寶可夢", "看紀錄片", "減少滑手機", "練瑜伽", "存錢買機車",
    "準備證照考試", "整理舊照片", "排隊買演唱會門票", "學拍照", "改善睡眠", "練跑半馬")]


def _mems(target, extra=False):
    rows = [{"id": f"d{i}", "content": text} for i, text in enumerate(DISTRACTORS + (EXTRA if extra else []))]
    rows.insert(17, {"id": "target", "content": target})
    return rows


def _rank(rows, said):
    picked = line_memory.relevant_memories(rows, [{"role": "user", "content": said}])
    ids = [row["id"] for row in picked]
    return ids.index("target") + 1 if "target" in ids else None


class JiebaTokenizerTests(unittest.TestCase):
    @need.dictionary
    def test_traditional_dictionary_loaded_and_glue_oov(self):
        self.assertIsNotNone(zh_words.tokenizer())
        self.assertIn("吉他", zh_words.cut("我最近在學吉他"))
        # 字典沒收的台灣用詞（涼麵、麻糬）黏回一個詞；虛字（嗎）斷開
        glued = zh_words.cut("台北有推薦的涼麵嗎", glue_stop=set("的嗎有"))
        self.assertIn("涼麵", glued)
        self.assertIn("章魚", zh_words.subwords("章魚燒"))

    def test_missing_dictionary_uses_builtin_and_missing_jieba_returns_none(self):
        with mock.patch.object(zh_words, "_tok", None), mock.patch.object(zh_words, "_missing", False), \
                mock.patch.dict(os.environ, {"LINE_JIEBA_DICT": str(Path(__file__).with_name("no-such-dict.txt"))}), \
                self.assertLogs("line.zh_words", "INFO") as logs:
            self.assertIsNotNone(zh_words.tokenizer())
        self.assertTrue(any("not found" in line for line in logs.output))
        with mock.patch.object(zh_words, "_tok", None), mock.patch.object(zh_words, "_missing", False), \
                mock.patch.dict("sys.modules", {"jieba": None}), self.assertLogs("line.zh_words", "INFO"):
            self.assertIsNone(zh_words.cut("在學吉他"))
            self.assertIsNone(line_memory.memory_words("在學吉他"))
            # jieba 不能用時退回舊的雙字做法，照樣有結果（不誤擋）
            rows = _mems("想學樂器")
            self.assertEqual(len(line_memory.relevant_memories(rows, [{"role": "user", "content": "在學吉他"}])), 24)
            self.assertEqual(line_context.boundary_words("小婷目前在哪裡工作"), ["小婷", "工作"])


class RelevantMemoriesTests(unittest.TestCase):
    @need.dictionary
    def test_learning_guitar_and_instrument_pick_each_other(self):
        # 前面只會是其他「學」或「吉他」的記憶（電吉他琴弦、想學做甜點），不是無關的「最近…」
        for extra in (False, True):
            for target, said in (("想學樂器", "我最近在學吉他"), ("在學吉他", "想學樂器")):
                rows = _mems(target, extra)
                rank = _rank(rows, said)
                self.assertLessEqual(rank, 6)
                picked = line_memory.relevant_memories(rows, [{"role": "user", "content": said}])
                for row in picked[:rank - 1]:
                    self.assertTrue("學" in row["content"] or "吉他" in row["content"], row["content"])

    def test_old_bigram_order_missed_it(self):
        """改之前（雙字重疊）：「在學吉他」對「想學樂器」零重疊，真實規模時被一堆「最近在…」擠到 24 名外。"""
        with mock.patch.object(line_memory, "memory_words", return_value=None):
            self.assertIsNone(_rank(_mems("想學樂器", True), "我最近在學吉他"))
        for a, b in (("在學吉他", "想學樂器"), ("我最近在學吉他", "想學樂器")):
            ka, kb = line_memory.memory_key(a), line_memory.memory_key(b)
            self.assertEqual({ka[i:i + 2] for i in range(len(ka) - 1)} & {kb[i:i + 2] for i in range(len(kb) - 1)}, set())

    def test_direct_word_overlap_still_first(self):
        self.assertEqual(_rank(_mems("在台中當老師的朋友小婷要結婚了"), "小婷下個月結婚"), 1)
        self.assertEqual(_rank(_mems("家裡的電視是 55 吋"), "我在看電視"), 1)
        self.assertEqual(_rank(_mems("麻糬最近變胖了"), "麻糬有沒有變胖"), 1)

    def test_casual_chat_does_not_score_more_memories(self):
        """閒聊（沒有實義詞）不該因為 jieba 而對到更多記憶：分數 > 0 的筆數不比雙字多。"""
        rows = _mems("想學樂器")
        for said in ("早安", "哈哈好喔", "嗯嗯", "好啊", "晚安囉", "你在幹嘛", "今天好累", "我要去洗澡了"):
            words = set(line_memory.memory_words(said) or ())
            hits_words = sum(1 for row in rows if words & set(line_memory.memory_words(row["content"]) or ()))
            key = line_memory.memory_key(said)
            pairs = {key[i:i + 2] for i in range(len(key) - 1)}
            hits_bigram = sum(1 for row in rows if any(p in line_memory.memory_key(row["content"]) for p in pairs))
            self.assertLessEqual(hits_words, max(hits_bigram, 1), said)


class BoundaryWordsTests(unittest.TestCase):
    @need.dictionary
    def test_jieba_boundary_words(self):
        bw = line_context.boundary_words
        self.assertEqual(bw("我在大阪吃了章魚燒"), ["大阪", "章魚燒"])
        self.assertEqual(bw("台北有推薦的涼麵嗎"), ["台北", "推薦", "涼麵"])
        self.assertEqual(bw("麻糬有沒有變胖"), ["麻糬"])
        self.assertEqual(bw("我要去"), [])
        self.assertIn("電視", bw("我在看電視"))

    @need.dictionary
    def test_subword_counts_once(self):
        ok = line_context.lex_need2_ok
        self.assertTrue(ok("我在大阪吃了章魚燒", "去年去大阪玩，很喜歡章魚"))  # 章魚燒→章魚 算一個詞
        self.assertFalse(ok("我在看電視", "家裡的電視和看電視的沙發"))  # 只有一個詞，子詞不重複算


if __name__ == "__main__":
    unittest.main()
