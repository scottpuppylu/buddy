// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/islands/IslandsPlugin.kt and IslandWebViews.kt
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: only attach, pause, resume and destroy; no device report, memory budget, dark switch or text zoom (targetSdk 36 follows the App's theme and the system's font size by itself).
package app.buddy.phone

import android.graphics.Bitmap
import android.net.http.SslError
import android.os.Message
import android.view.KeyEvent
import android.view.ViewGroup
import android.webkit.ClientCertRequest
import android.webkit.HttpAuthHandler
import android.webkit.RenderProcessGoneDetail
import android.webkit.SslErrorHandler
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import io.flutter.embedding.engine.plugins.FlutterPlugin
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import io.flutter.plugins.webviewflutter.WebViewFlutterAndroidExternalApi

/** 內嵌網頁外掛沒做的事：畫網頁的行程不見時 App 不跟著關、看不到時停下來、用完就銷毀。 */
class XlWebPlugin : FlutterPlugin, MethodChannel.MethodCallHandler {
    private var binding: FlutterPlugin.FlutterPluginBinding? = null
    private var methods: MethodChannel? = null

    override fun onAttachedToEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        this.binding = binding
        methods = MethodChannel(binding.binaryMessenger, "app.buddy.phone/web").also { it.setMethodCallHandler(this) }
    }

    override fun onDetachedFromEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        methods?.setMethodCallHandler(null)
        methods = null
        this.binding = null
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        val id = (call.arguments as? Number)?.toLong()
        val web = binding?.let { b -> id?.let { runCatching { WebViewFlutterAndroidExternalApi.getWebView(b, it) }.getOrNull() } }
        when (call.method) {
            "attach" -> web?.let { view ->
                val current = view.webViewClient
                if (current !is GuardedWebViewClient) view.webViewClient = GuardedWebViewClient(current) { methods?.invokeMethod("gone", null) }
            }
            "pause" -> web?.onPause()
            "resume" -> web?.onResume()
            "destroy" -> web?.let { view ->
                (view.parent as? ViewGroup)?.removeView(view)
                view.stopLoading()
                view.destroy()
            }
            else -> return result.notImplemented()
        }
        result.success(null)
    }
}

/**
 * 其他都照轉給外掛的處理者，只接手 [onRenderProcessGone]：預設是整個 App 一起關掉。
 * App 裡的網頁共用同一個行程，所以一個不見就是全部不見。
 */
@Suppress("OVERRIDE_DEPRECATION", "DEPRECATION")
internal class GuardedWebViewClient(private val inner: WebViewClient, private val onGone: () -> Unit) : WebViewClient() {
    override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean { onGone(); return true }

    override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean = inner.shouldOverrideUrlLoading(view, request)
    override fun shouldOverrideUrlLoading(view: WebView, url: String): Boolean = inner.shouldOverrideUrlLoading(view, url)
    override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) = inner.onPageStarted(view, url, favicon)
    override fun onPageFinished(view: WebView, url: String) = inner.onPageFinished(view, url)
    override fun onLoadResource(view: WebView, url: String) = inner.onLoadResource(view, url)
    override fun onPageCommitVisible(view: WebView, url: String) = inner.onPageCommitVisible(view, url)
    override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? = inner.shouldInterceptRequest(view, request)
    override fun onReceivedError(view: WebView, code: Int, description: String, url: String) = inner.onReceivedError(view, code, description, url)
    override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) = inner.onReceivedError(view, request, error)
    override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) = inner.onReceivedHttpError(view, request, response)
    override fun onFormResubmission(view: WebView, dontResend: Message, resend: Message) = inner.onFormResubmission(view, dontResend, resend)
    override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) = inner.doUpdateVisitedHistory(view, url, isReload)
    override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) = inner.onReceivedSslError(view, handler, error)
    override fun onReceivedClientCertRequest(view: WebView, request: ClientCertRequest) = inner.onReceivedClientCertRequest(view, request)
    override fun onReceivedHttpAuthRequest(view: WebView, handler: HttpAuthHandler, host: String, realm: String) = inner.onReceivedHttpAuthRequest(view, handler, host, realm)
    override fun shouldOverrideKeyEvent(view: WebView, event: KeyEvent): Boolean = inner.shouldOverrideKeyEvent(view, event)
    override fun onUnhandledKeyEvent(view: WebView, event: KeyEvent) = inner.onUnhandledKeyEvent(view, event)
    override fun onScaleChanged(view: WebView, oldScale: Float, newScale: Float) = inner.onScaleChanged(view, oldScale, newScale)
    override fun onReceivedLoginRequest(view: WebView, realm: String, account: String?, args: String) = inner.onReceivedLoginRequest(view, realm, account, args)
}
