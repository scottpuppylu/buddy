"""作者記號。全部用假 id。
"""
import sys
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1]
if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import line_audience  # noqa: E402

HIM = "U_owner_fake"
HIS_DC = "dc_owner_fake"
GUEST = "U_guest_fake"


class ClassifyTests(unittest.TestCase):
    """作者記號只看平台 id。"""

    def test_owner_standby_chat_is_owner(self):
        self.assertEqual(line_audience.classify({"channel": "line", "sender_id": HIM, "owner_ids": HIM}), "owner")

    def test_owner_with_several_platform_ids_is_owner(self):
        event = {"channel": "discord", "sender_id": HIS_DC, "owner_ids": [HIM, HIS_DC]}
        self.assertEqual(line_audience.classify(event), "owner")

    def test_someone_else_in_group_is_other(self):
        event = {"channel": "discord", "sender_id": GUEST, "owner_ids": [HIM, HIS_DC]}
        self.assertEqual(line_audience.classify(event), "other")

    def test_owner_quoting_someone_else_is_mixed(self):
        event = {"channel": "discord", "sender_id": HIS_DC, "owner_ids": [HIS_DC], "context_ids": [GUEST]}
        self.assertEqual(line_audience.classify(event), "mixed")

    def test_owner_quoting_unidentified_author_is_mixed(self):
        # 認不出的話算別人的話（fish-sessionless routing.md）
        event = {"channel": "discord", "sender_id": HIS_DC, "owner_ids": [HIS_DC], "context_ids": [None]}
        self.assertEqual(line_audience.classify(event), "mixed")

    def test_owner_quoting_himself_stays_owner(self):
        event = {"channel": "discord", "sender_id": HIS_DC, "owner_ids": [HIS_DC], "context_ids": [HIS_DC]}
        self.assertEqual(line_audience.classify(event), "owner")

    def test_batch_with_one_other_message_is_other(self):
        event = {"channel": "discord", "owner_ids": [HIS_DC],
                 "messages": [{"sender_id": HIS_DC}, {"sender_id": GUEST}, {"sender_id": HIS_DC}]}
        self.assertEqual(line_audience.classify(event), "other")

    def test_batch_of_owner_messages_is_owner(self):
        event = {"channel": "line", "owner_ids": HIM, "messages": [{"sender_id": HIM}, {"sender_id": HIM}]}
        self.assertEqual(line_audience.classify(event), "owner")

    def test_missing_sender_id_is_unknown(self):
        self.assertEqual(line_audience.classify({"channel": "line", "owner_ids": HIM}), "unknown")
        self.assertEqual(line_audience.classify({"channel": "line", "sender_id": "", "owner_ids": HIM}), "unknown")

    def test_missing_owner_is_unknown(self):
        self.assertEqual(line_audience.classify({"channel": "line", "sender_id": HIM}), "unknown")
        self.assertEqual(line_audience.classify({"channel": "line", "sender_id": HIM, "owner_ids": []}), "unknown")

    def test_not_a_dict_is_unknown(self):
        for bad in (None, "BOSS", 42, ["x"]):
            self.assertEqual(line_audience.classify(bad), "unknown")

    def test_same_nickname_different_id_is_other(self):
        # dsh-fish #180：認錯人。暱稱一樣也不算主人。
        event = {"channel": "discord", "sender_id": GUEST, "sender_name": "阿哲",
                 "owner_ids": [HIS_DC], "owner_name": "阿哲"}
        self.assertEqual(line_audience.classify(event), "other")

    def test_numeric_ids_are_compared_as_text(self):
        event = {"channel": "discord", "sender_id": 1234567890, "owner_ids": ["1234567890"]}
        self.assertEqual(line_audience.classify(event), "owner")


if __name__ == "__main__":
    unittest.main()
