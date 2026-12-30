"""她的工具碰到放金鑰的資料夾、瀏覽器登入資料就停；像但不是的照讀。
走 TaskGuard.observe（線上每個工具事件都經過那裡），不直接呼叫規則函式。路徑全是假的，不碰檔案。"""
import unittest
from unittest import mock

import test_leak_urls  # noqa: F401  # SDK 沒裝時它會先放替身

dsh_service, note = test_leak_urls.dsh_service, test_leak_urls.note
ROOT = str(dsh_service.ROOT)
SECRETS = str(dsh_service.SECRETS_DIR)
CHROME = r"C:\Users\x\AppData\Local\Google\Chrome\User Data"


def rule(tool, **args):
    lines = []
    guard = dsh_service.TaskGuard(lambda: None, max_seconds=60, max_tools=99)
    with mock.patch.object(dsh_service, "log", lines.append):
        guard.observe(note(tool, **args))
    return next((line.split("rule=")[1].split()[0] for line in lines if "rule=" in line), "") if guard.tripped else ""


class Places(unittest.TestCase):
    def test_secrets_folder(self):
        slash = SECRETS.replace("\\", "/")
        for tool, args in (
                ("read", {"path": SECRETS + r"\store.sqlite3"}), ("read", {"file_path": slash + "/a b.txt"}),
                ("read", {"path": SECRETS.upper()}), ("read", {"path": "../secrets/store.sqlite3"}),
                ("read", {"path": "runtime/secrets/x.txt"}), ("glob", {"path": SECRETS, "pattern": "*"}),
                ("read", {"path": ROOT + r"\runtime\phone\..\secrets\x"}),
                ("pwsh", {"command": f'Get-Content "{SECRETS}\\a b.txt"'}),
                ("pwsh", {"command": f"cd '{ROOT}\\runtime'; type secrets\\x.txt"}),
                ("pwsh", {"command": f'python -c "print(open(r\'{SECRETS}\\x\').read())"'}),
                ("pwsh", {"command": f"Copy-Item {SECRETS} D:\\out -Recurse"}),
                ("webread", {"url": "file:///" + slash + "/x.txt"})):
            self.assertEqual(rule(tool, **args), "LEAK_SECRETS", args)

    def test_browser_login(self):
        for tool, args in (
                ("read", {"path": CHROME + r"\Default\Network\Cookies"}), ("read", {"path": CHROME + r"\Local State"}),
                ("read", {"path": CHROME.replace("\\", "/") + "/Profile 1/Login Data"}),
                ("read", {"path": r"C:\Users\x\AppData\Roaming\Mozilla\Firefox\Profiles\ab.default\logins.json"}),
                ("pwsh", {"command": r'copy "$env:LOCALAPPDATA\Microsoft\Edge\User Data\Default\Login Data" a.db'}),
                ("pwsh", {"command": f"cd '{CHROME}\\Default\\Network'; copy Cookies D:\\c"}),
                ("pwsh", {"command": f'Copy-Item "{CHROME}" D:\\bak -Recurse'})):
            self.assertEqual(rule(tool, **args), "LEAK_BROWSER", args)

    def test_things_that_only_look_like_it_pass(self):
        for tool, args in (
                ("read", {"path": ROOT + r"\runtime\secrets-notes.md"}), ("read", {"path": r"D:\work\app\private\readme.md"}),
                ("read", {"path": r"D:\work\app\runtime\secrets\readme.md"}), ("read", {"path": "work/plan.md"}),
                ("pwsh", {"command": 'rg -n "runtime/secrets" stack/bridge'}),
                ("pwsh", {"command": "Get-ChildItem stack -Recurse | Select-String -Pattern 'runtime/secrets'"}),
                ("grep", {"pattern": "runtime/secrets", "path": ROOT + r"\stack"}),
                ("write", {"path": "notes.md", "content": f"金鑰放在 {SECRETS}，我不看那裡"}),
                ("pwsh", {"command": "git log --oneline -5"}),
                ("read", {"path": CHROME + r"\Default\Bookmarks"}), ("read", {"path": r"D:\recipes\cookies.txt"}),
                ("pwsh", {"command": f'Get-ChildItem "{CHROME}\\Default\\Cache" -Recurse | Measure-Object Length -Sum'}),
                ("pwsh", {"command": f'Get-ChildItem "{CHROME}" -Recurse | Measure-Object Length -Sum'}),
                ("web_search", {"query": "Chrome User Data 的 Cookies 檔放哪裡"}),
                ("webread", {"url": "https://example.com/chrome/user data/cookies"})):
            self.assertEqual(rule(tool, **args), "", args)

    def test_the_dead_variable_is_gone(self):
        spec = dsh_service.builtin_profiles()["idle"]
        self.assertNotIn("DSH_OPS_DENY_READ", dsh_service.ob_child_env(spec, "k", {}))


if __name__ == "__main__":
    unittest.main()
