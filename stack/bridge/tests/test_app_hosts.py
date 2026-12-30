"""手機程式會連的主機只有他的電腦那條通道。看原始碼，不連網。

新加套件、網址或連線的地方，這支會紅：先查它會不會自己連外，再改下面的清單。
"""
import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
MAIN = APP / "android" / "app" / "src" / "main"
KOTLIN = MAIN / "kotlin" / "app/buddy/phone"

# 不會真的去連的：設定頁內容用的假網址（.invalid 保證不存在），內容由 App 自己給
NOT_A_HOST = {"page.buddy.invalid"}
# 能開連線的東西 → 准許出現的檔。XlLink 建 OkHttp、XlProtocol.XlApi 送出；page_server 是手機自己的 127.0.0.1
OPENERS = {"OkHttpClient": {"XlLink.kt", "XlProtocol.kt"}, "newCall(": {"XlProtocol.kt"}, "HttpServer": {"page_server.dart"},
           **dict.fromkeys(("HttpURLConnection", "openConnection(", "WebSocket", "Socket(", "DownloadManager", "HttpClient(", "NetworkImage",
                            "Image.network", "package:http/", "package:dio", ".setUrl(", "AudioSource.uri", "setNetworkSource", "java.net.URL\n"), set())}
# 查過的套件：只有畫面、本機檔案、系統功能，或像 mobile_scanner 那樣把統計拿掉了（test_no_statistics）
PACKAGES = {"flutter", "flutter_localizations", "mobile_scanner", "flutter_linkify", "url_launcher", "gpt_markdown", "re_highlight",
            "webview_flutter", "webview_flutter_android", "image_picker", "file_picker", "android_file_picker", "just_audio",
            "audio_session", "path_provider_android", "local_auth", "local_auth_android"}
LIBRARIES = {"androidx.core:core-ktx", "androidx.room:room-ktx", "androidx.work:work-runtime-ktx", "com.google.crypto.tink:tink-android",
             "com.nimbusds:nimbus-jose-jwt", "com.squareup.okhttp3:okhttp", "com.squareup.okhttp3:okhttp-coroutines",
             "org.jetbrains.kotlinx:kotlinx-coroutines-android"}


def sources():
    for path in [*sorted((APP / "lib").rglob("*.dart")), *sorted(KOTLIN.rglob("*.kt"))]:
        text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        yield path, "\n".join(re.sub(r"(?<![:'\"])//.*", "", line) for line in text.splitlines())


class Hosts(unittest.TestCase):
    def test_no_other_host_is_written_anywhere(self):
        found = {}
        for path, text in sources():
            for host in re.findall(r"(?:https?|wss?)://([A-Za-z0-9.-]+\.[A-Za-z]{2,}|[0-9.]{7,})", text):
                if host not in NOT_A_HOST:
                    found.setdefault(host, []).append(path.name)
        found.pop("127.0.0.1", None)   # 手機自己
        print(f"\n其他主機 {len(found)} 個 {found}")
        self.assertEqual(found, {})

    def test_only_the_link_to_his_computer_opens_connections(self):
        for path, text in sources():
            for word, where in OPENERS.items():
                if word in text:
                    self.assertIn(path.name, where, f"{path.name} 用了 {word}")

    def test_every_request_goes_to_the_paired_address(self):
        link = (KOTLIN / "XlLink.kt").read_text(encoding="utf-8")
        bases = re.findall(r"(?<!fun )\bask\(([^,()]+),", link)
        self.assertGreater(len(bases), 3)
        self.assertLessEqual(set(bases), {"config.address", "base", "address"}, "位址只能是配對的那一個（配對時是 QR 裡的）")
        api = (KOTLIN / "XlProtocol.kt").read_text(encoding="utf-8")
        self.assertIn(".url(base + htu)", api)
        self.assertIn("followRedirects(false)", link, "不跟轉址去別的主機")

    def test_pages_inside_the_app_may_not_reach_out(self):
        shell = (APP / "lib" / "web" / "web_shell.dart").read_text(encoding="utf-8")
        policy = (APP / "lib" / "web" / "page_server.dart").read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", shell)
        self.assertRegex(policy, r"default-src \$own data: blob:")
        self.assertRegex(policy, r"connect-src \$own data: blob:")

    def test_new_packages_are_looked_at_first(self):
        spec = (APP / "pubspec.yaml").read_text(encoding="utf-8").split("dependencies:", 1)[1].split("dev_dependencies:")[0]
        self.assertEqual(set(re.findall(r"^  ([a-z_0-9]+):", spec, re.M)), PACKAGES)
        gradle = "\n".join(p.read_text(encoding="utf-8") for p in (APP / "android" / "app").glob("build.gradle*"))
        self.assertEqual({":".join(one.split(":")[:2]) for one in re.findall(r'^\s*implementation\("([^"]+)"', gradle, re.M)}, LIBRARIES)

    def test_no_statistics_and_no_pressing_for_him(self):
        manifest = (MAIN / "AndroidManifest.xml").read_text(encoding="utf-8")
        for name in ("TransportBackendDiscovery", "JobInfoSchedulerService", "AlarmManagerSchedulerBroadcastReceiver"):
            self.assertRegex(manifest, name + r'" tools:node="remove"', "掃 QR 的套件帶的 Google 統計")
        self.assertRegex(manifest, r'WebView\.MetricsOptOut" android:value="true"')
        self.assertNotIn("ACCESSIBILITY", manifest.upper(), "不要無障礙權限：她不代按手機")


if __name__ == "__main__":
    unittest.main()
