"""DSH 稽核的工具參數摘要不能留下環境變數的值、不能留下使用者原文鍵名。"""
from __future__ import annotations

import json
import types
import unittest

if __package__:
    from tests import test_dsh_service  # noqa: F401
else:
    import test_dsh_service  # noqa: F401
import dsh_service


def _note(args):
    return types.SimpleNamespace(payload={"event": {"type": "tool.start", "data": {"toolName": "bash", "args": args}}})


class EnvPrefixCommandTests(unittest.TestCase):
    CASES = [
        ("PGPASSWORD=hunter2pwvalue psql -h db -U me", "psql", None, "hunter2pwvalue"),
        ("API_TOKEN=abc123secretvalue curl https://x", "curl", None, "abc123secretvalue"),
        ("A=1 B='two words secretpart' git status", "git", "status", "secretpart"),
        ("env FOO=barsecretbar python3 run.py", "python3", None, "barsecretbar"),
        ('$env:API_TOKEN="zzsecretzz"; curl https://x', "curl", None, "zzsecretzz"),
        ("export TOKEN=qqsecretqq; npm test", "npm", "test", "qqsecretqq"),
        ("set TOKEN=wwsecretww&& npm test", "npm", "test", "wwsecretww"),
        ('DB_PASS="p a s s" OTHER=x  psql', "psql", None, "p a s s"),
    ]

    def test_env_assignment_prefix_skipped_and_value_never_logged(self):
        for command, cmd, sub, secret in self.CASES:
            with self.subTest(command=command):
                info = dsh_service.tool_arg_summary(_note({"command": command}))
                self.assertEqual(info["cmd"], cmd)
                self.assertEqual(info.get("subcmd"), sub)
                raw = json.dumps(info, ensure_ascii=False)
                self.assertNotIn(secret, raw)
                self.assertNotIn("=", raw)
                for name in ("PGPASSWORD", "API_TOKEN", "TOKEN", "DB_PASS"):
                    self.assertNotIn(name, raw)

    def test_quoted_path_with_spaces_keeps_basename(self):
        info = dsh_service.tool_arg_summary(_note({"command": '"C:\\Program Files\\Git\\bin\\git.exe" status'}))
        self.assertEqual(info["cmd"], "git.exe")
        self.assertEqual(info["subcmd"], "status")

    def test_unparseable_head_logged_as_question_mark(self):
        for command in ("姑婆住院=好難過", "我的日記.sh 參數", "KEY=only_value_no_command"):
            with self.subTest(command=command):
                info = dsh_service.tool_arg_summary(_note({"command": command}))
                self.assertEqual(info["cmd"], "?")
                raw = json.dumps(info, ensure_ascii=False)
                self.assertNotIn("姑婆", raw)
                self.assertNotIn("only_value", raw)

    def test_plain_commands_unchanged(self):
        info = dsh_service.tool_arg_summary(_note({"command": "git status --short"}))
        self.assertEqual((info["cmd"], info["subcmd"]), ("git", "status"))
        info = dsh_service.tool_arg_summary(_note({"command": "ls -la"}))
        self.assertEqual(info["cmd"], "ls")
        self.assertNotIn("subcmd", info)


class ArgKeyFilterTests(unittest.TestCase):
    def test_user_text_and_secret_like_keys_hashed(self):
        args = {
            "command": "ls",
            "公車又誤點了我好煩這是使用者原文": 1,
            "sk_" "live_0123456789abcdefghijklmnop": 2,
            "sk-abcdefghijklmnopqrstuvwxyz": 3,
            "a very long key with spaces": 4,
            "file_path": "x.txt",
        }
        info = dsh_service.tool_arg_summary(_note(args))
        keys = info["keys"]
        self.assertIn("command", keys)
        self.assertIn("file_path", keys)
        self.assertEqual(len(keys), len(args))
        hashed = [k for k in keys if k.startswith("#")]
        self.assertEqual(len(hashed), 4)
        for k in hashed:
            self.assertRegex(k, r"^#[0-9a-f]{8}$")
        raw = json.dumps(info, ensure_ascii=False)
        for leak in ("姑婆", "sk_live", "sk-abc", "very long"):
            self.assertNotIn(leak, raw)

    def test_hash_is_stable_within_process(self):
        self.assertEqual(dsh_service._safe_arg_key("使用者原文"), dsh_service._safe_arg_key("使用者原文"))
        self.assertNotEqual(dsh_service._safe_arg_key("使用者原文"), dsh_service._safe_arg_key("另一段"))
        self.assertEqual(dsh_service._safe_arg_key("command"), "command")


if __name__ == "__main__":
    unittest.main()
