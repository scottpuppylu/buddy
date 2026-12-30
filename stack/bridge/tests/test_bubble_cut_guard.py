"""Self-split bubbles: a last bubble without end punctuation is hers; only a reply the engine cut at the output limit is trimmed."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import xl_finish  # noqa: E402


def sent(text, finish="completed"):
    return xl_finish.finish_reply(text, channel="discord", prompt="嗨", finish=finish)["text"]


class BubbleCutGuard(unittest.TestCase):
    def test_her_bubbles_are_kept_whatever_they_end_with(self):
        long_tail = "我昨天去了那家店然後老闆跟我說他們下個月要搬到另外一條街去開新的店面而且"
        head = "好喔。" + "我跟你說那家店真的很好吃" * 20 + "。"
        for text in ("哈哈哈\n\n那家我也想吃", "笑死\n\n你真的很扯", "好喔\n\n等等跟你說結果", "哈哈哈\n\n那家我也想吃，",
                     "好喔。\n\n" + long_tail, head + "\n\n那家我也想吃", "我今天去看了電影。結局有點出乎意料而且"):
            self.assertEqual(sent(text), text)

    def test_cut_at_the_output_limit_goes_back_to_the_last_whole_part(self):
        for text, want in (("哈哈哈\n\n那家我也想吃，", "哈哈哈"),
                           ("好喔。\n\n我昨天去了那家店然後老闆跟我說他們下個月要搬到", "好喔。"),
                           ("我今天去看了電影。結局有點出乎意料而且", "我今天去看了電影。")):
            self.assertEqual(sent(text, "max-tokens"), want)


if __name__ == "__main__":
    unittest.main()
