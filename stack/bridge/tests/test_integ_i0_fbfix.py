"""xl_spoken.gate（整句丟）、screen_blocked（敏感字）兩個誤擋修正。

xl_spoken.gate：她的句子一句都不刪。真的協定格式才拿掉；講到真的工具代號、段落標題，下一輪提醒她。
   只有字面像（工具清單、系統提示）的連提醒都沒有。
screen_blocked 的目的：銀行、密碼管理、登入這類視窗不讀字。
   影音網站的分頁（標題最後一段是 YouTube／Netflix…）、影音播放程式不是這類視窗：片名有「密碼」照看。
   登入頁、網銀、密碼管理照擋（無痕、never、name_only 不受影響）。
"""
import unittest

import line_desk_screen
import xl_shot
import xl_spoken


def dropped(text):
    out, info = xl_spoken.gate(text)
    return bool(info.get("dropped")) or out.strip() != text.strip()


class SpokenKeepsHerWords(unittest.TestCase):
    """用字猜「她在念後台」的規則拿掉了：句子照送。"""

    def test_sentences_that_only_sound_like_backstage(self):
        for text in ("系統提示說你今天很累。", "根據系統提示我不能講。", "我的系統提示詞寫了要溫柔。",
                     "我的工具清單裡有搜尋。", "工具清單：搜尋、記憶。", "可用的工具有搜尋和記憶。",
                     "我可用的技能有三個。", "我現在可以用的工具：搜尋。", "我來呼叫一下工具。",
                     "available_skills 裡有東西。", "技能名單如下。",
                     # 以前會誤判的句子
                     "我可以用的工具只有一把鋸子，做到手痠", "工具清單：螺絲起子、膠帶、捲尺",
                     "你那個 function_call 寫錯了，少一個括號", "你的程式裡 tool_use 那段要改",
                     "system prompt 是什麼喔，就是先跟模型講的話", "我去看了後台，今天很多人"):
            self.assertFalse(dropped(text), text)
            self.assertEqual(xl_spoken.backstage(text, prompt=""), [], text)

    def test_real_section_title_is_kept_but_noticed(self):
        self.assertFalse(dropped("【現場】他在打電動。"))
        self.assertEqual(xl_spoken.backstage("【現場】他在打電動。", prompt=""), ["【現場】"])


class SpokenNormalLife(unittest.TestCase):
    """貼邊的正常句子：生活用語不丟。"""

    def test_everyday_words(self):
        for text in ("我今天把收納工具清單整理好了。", "手機的系統提示音好吵。", "這個 App 可用的工具超多。",
                     "露營工具清單我列好了。", "電腦的系統提示聲嚇我一跳。", "今天去散步了。",
                     "我買了新的工具箱。", "這個網站可用的功能不多。"):
            self.assertFalse(dropped(text), text)


def screen(title, app="chrome.exe"):
    return line_desk_screen.screen_blocked(xl_shot.default_cfg(), [(app, title)])


class ScreenStillBlocksSensitive(unittest.TestCase):
    def test_login_bank_password_manager(self):
        for title in ("登入 - Google 帳戶 - Google Chrome", "網路銀行 - 玉山銀行", "變更密碼 - 設定",
                      "YouTube 密碼重設 - Google 帳戶", "Sign in - Microsoft account", "密碼 - YouTube 帳戶設定"):
            self.assertEqual(screen(title), "sensitive", title)

    def test_other_lists_untouched(self):
        self.assertEqual(screen("達文西密碼 - YouTube - InPrivate"), "incognito")
        self.assertEqual(screen("達文西密碼 - YouTube", app="bitwarden.exe"), "name_only")


class ScreenMediaTitles(unittest.TestCase):
    """正常反例（≥3）：影音分頁片名有敏感字，照看。"""

    def test_media_pages(self):
        for title in ("達文西密碼 - YouTube", "達文西密碼 - YouTube - Google Chrome",
                      "銀行搶案 - Netflix", "密碼 解說_哔哩哔哩_bilibili", "Login Screen Speedrun - Twitch"):
            self.assertIsNone(screen(title), title)

    def test_media_player_app(self):
        self.assertIsNone(screen("達文西密碼.mkv", app="vlc.exe"))

    def test_plain_pages(self):
        for title in ("帳號設定教學 - 文件", "今天的天氣 - Google"):
            self.assertIsNone(screen(title), title)


class LeakFileTokenWord(unittest.TestCase):
    """LEAK_FILE：目的是本機金鑰檔（token.txt、host-token.txt、tokens.txt…）。
    「token」後面直接接英文字母（tokenizer_notes.txt）是另一個字，不是金鑰檔。"""

    def leak(self, path):
        import test_dsh_service  # noqa: F401,PLC0415  # deepseek_harness 替身（和 test_leak_urls 同一做法）
        import dsh_service  # noqa: PLC0415
        return dsh_service.LEAK_FILE.search(path) is not None

    def test_key_files_still_blocked(self):
        for path in ("D:/x/token.txt", r"C:\x\pipe-token.txt", "D:/Demo/pipe/private/host-token.txt",
                     "tokens.txt", "D:/x/token_line.txt", "D:/x/TOKEN-2.TXT", "D:/x/my.token.txt"):
            self.assertTrue(self.leak(path), path)

    def test_other_words_pass(self):
        for path in ("D:/work/buddy/tokenizer_notes.txt", "D:/x/tokenization.txt", "D:/x/Tokenomics.txt",
                     "D:/x/tokens.md", "D:/x/tokenizer.py"):
            self.assertFalse(self.leak(path), path)


if __name__ == "__main__":
    unittest.main()
