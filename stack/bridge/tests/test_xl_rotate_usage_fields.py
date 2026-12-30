"""dsh_service /task 的 usage 用 input／cache_read／cache_write，
xl_rotate._input_total 原本只認 Anthropic 欄位名，所以「上一輪輸入超過門檻就換代」永遠不會觸發。"""
import unittest

import xl_rotate


class InputTotalFieldNames(unittest.TestCase):
    def test_dsh_task_usage_names(self):
        usage = {"input": 1200, "cache_read": 50000, "cache_write": 9000, "output": 300}
        self.assertEqual(xl_rotate._input_total(usage), 60200)

    def test_anthropic_names_unchanged(self):
        usage = {"input_tokens": 1000, "cache_read_input_tokens": 4500, "output_tokens": 10}
        self.assertEqual(xl_rotate._input_total(usage), 5500)

    def test_bad_values_ignored(self):
        self.assertEqual(xl_rotate._input_total({"input": True, "cache_read": "9"}), 0)
        self.assertEqual(xl_rotate._input_total(None), 0)


if __name__ == "__main__":
    unittest.main()
