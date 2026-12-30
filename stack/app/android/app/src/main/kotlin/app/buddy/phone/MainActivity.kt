package app.buddy.phone

import io.flutter.embedding.android.FlutterFragmentActivity
import io.flutter.embedding.engine.FlutterEngine

// 解鎖畫面（androidx.biometric）要 FragmentActivity。
class MainActivity : FlutterFragmentActivity() {
    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        flutterEngine.plugins.add(XlLinkPlugin())
        flutterEngine.plugins.add(XlWebPlugin())
        flutterEngine.plugins.add(XlRoomPlugin())
        flutterEngine.plugins.add(XlFilesPlugin())
    }

    // 深層連結由 XlLinkPlugin 處理，Flutter 不要當成頁面路徑。
    override fun shouldHandleDeeplinking(): Boolean = false

    override fun onStart() {
        super.onStart()
        XlLinkPlugin.shown(this, true)
    }

    override fun onResume() {
        super.onResume()
        XlLinkPlugin.front(this)
    }

    override fun onStop() {
        XlLinkPlugin.shown(this, false)
        super.onStop()
    }
}
