// 搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go
// app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/share/ShareActivity.kt、SharePlugin.kt，commit da15c4d81。
// 改動：取出文字和檔案的兩段放在同一個檔；不在這裡複製檔案，網址交給輸入框（XlIncoming 收）。
package app.buddy.phone

import android.app.Activity
import android.content.ClipData
import android.content.Intent
import android.net.Uri
import android.os.Bundle

/**
 * 分享選單裡的這個 App。別的 App 會把這個畫面開在它自己的工作裡，所以只轉手：
 * 把東西交給 [MainActivity] 就結束，不會在對方那邊多疊一個聊天畫面。
 */
class ShareActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val forward = Intent(intent).apply {
            setClass(this@ShareActivity, MainActivity::class.java)
            action = ACTION
            // 讀檔的授權跟著 ClipData 走；對方沒放就補上。
            if (clipData == null) {
                val streams = streamsOf(intent)
                if (streams.isNotEmpty()) {
                    clipData = ClipData.newRawUri(null, streams.first()).also { clip ->
                        streams.drop(1).forEach { clip.addItem(ClipData.Item(it)) }
                    }
                }
            }
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or
                Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_GRANT_READ_URI_PERMISSION
        }
        try {
            startActivity(forward)
        } catch (_: SecurityException) {
            // 對方沒有給授權：不帶授權再交一次，讀得到的照收，讀不到的輸入框會講。
            forward.flags = forward.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION.inv()
            forward.clipData = null
            runCatching { startActivity(forward) }
        }
        finish()
    }

    companion object {
        const val ACTION = "app.buddy.phone.action.SHARE"

        /** 太長的文字電腦本來就不收，這裡先截住，免得整個塞進輸入框卡住。 */
        private const val MAX_TEXT = 20_000

        /** 分享的檔案：`EXTRA_STREAM`（一個或一串），沒有就看 ClipData。 */
        @Suppress("DEPRECATION")
        fun streamsOf(intent: Intent): List<Uri> {
            val found = LinkedHashSet<Uri>()
            when (val extra = runCatching { intent.extras?.get(Intent.EXTRA_STREAM) }.getOrNull()) {
                is Uri -> found += extra
                is ArrayList<*> -> extra.filterIsInstanceTo(found)
            }
            val clip = intent.clipData
            if (found.isEmpty() && clip != null) for (i in 0 until clip.itemCount) clip.getItemAt(i).uri?.let { found += it }
            return found.toList()
        }

        fun textOf(intent: Intent): String {
            val parts = ArrayList<String>()
            intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.let { parts += it.toString() }
            if (parts.isEmpty()) intent.getCharSequenceArrayListExtra(Intent.EXTRA_TEXT)?.forEach { parts += it.toString() }
            val clip = intent.clipData
            if (parts.isEmpty() && clip != null) for (i in 0 until clip.itemCount) {
                clip.getItemAt(i).let { item -> if (item.uri == null) item.text?.let { parts += it.toString() } }
            }
            return parts.map(String::trim).filter(String::isNotEmpty).joinToString("\n\n").take(MAX_TEXT)
        }
    }
}
