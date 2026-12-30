// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/companion/CompanionWidget.kt
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: what it shows is asked from the owner's own computer (`widget` in APP1_PROTOCOL.md); no bond, memory archive or hour-based guesses; her picture is the App's own avatar.
package app.buddy.phone

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.PowerManager
import android.os.SystemClock
import android.view.View
import android.widget.RemoteViews
import androidx.core.content.edit
import com.nimbusds.jose.util.JSONObjectUtils
import java.text.ParseException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** 桌面小工具：TA的樣子、在做什麼、最後說的一句。點一下進房間。 */
class XlRoomWidget : AppWidgetProvider() {
    override fun onUpdate(context: Context, manager: AppWidgetManager, ids: IntArray) {
        val app = context.applicationContext
        draw(app)
        val done: PendingResult? = goAsync()
        scope.launch { try { withTimeoutOrNull(8_000) { ask(app) } } finally { done?.finish() } }
    }

    companion object {
        internal const val STORE = "room_widget"
        internal const val NOW = "now"

        /** TA說的那句在小工具上留多久。 */
        private const val LINE_SECONDS = 12 * 3600L
        private const val GLANCE_MS = 15_000L
        private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        private var asking: Job? = null
        @Volatile private var askedAt = 0L

        private fun ids(context: Context) = AppWidgetManager.getInstance(context)
            .getAppWidgetIds(ComponentName(context, XlRoomWidget::class.java))

        /** TA那邊有新的，問一次再重畫。桌面上沒放就什麼都不做；連續好幾件只問一次。 */
        @Synchronized
        fun refresh(context: Context) {
            val app = context.applicationContext
            if (ids(app).isEmpty()) return
            asking?.cancel()
            asking = scope.launch {
                delay(1500)
                ask(app)
            }
        }

        /** 電腦那邊不要放在桌面上的時候不會另外通知手機：桌面亮著時，收訊息那一趟（最久 25 秒）順便看一次，不自己排時間。 */
        fun glance(context: Context) {
            if (SystemClock.elapsedRealtime() - askedAt < GLANCE_MS) return
            if (context.getSystemService(PowerManager::class.java).isInteractive) refresh(context)
        }

        /** 連不上就留著上次的。那段時間電腦回空的，照樣存起來，上一句就不見了。 */
        private suspend fun ask(context: Context) {
            askedAt = SystemClock.elapsedRealtime()
            val link = XlLink.get(context)
            if ("widget" in link.config.caps) {
                val now = link.call("widget", emptyMap())
                if (now["ok"] == true) context.getSharedPreferences(STORE, Context.MODE_PRIVATE)
                    .edit { putString(NOW, JSONObjectUtils.toJSONString(now)) }
            }
            draw(context)
        }

        private val LINK = Regex("\\[([^\\]\n]+)]\\(https?:[^)\\s]+\\)")
        private val MARKS = Regex("(?m)^\\s*(?:```.*|#{1,6}\\s+|>\\s+|[-*]\\s+)|\\*\\*|~~|`")

        /** 小工具只有字：拿掉 Markdown 記號。字被截斷時記號會只剩一邊，所以單獨出現也拿掉。 */
        internal fun plain(text: String) = text.replace(LINK, "$1").replace(MARKS, "").trim()

        internal fun draw(context: Context) {
            val kept = context.getSharedPreferences(STORE, Context.MODE_PRIVATE).getString(NOW, null)
            val now = try { kept?.let(JSONObjectUtils::parse) } catch (_: ParseException) { null }
            val status = when {
                now == null -> context.getString(R.string.room_widget_visit)
                now["state"] == "asleep" -> context.getString(R.string.room_widget_asleep)
                else -> now["doing"] as? String ?: ""
            }
            val age = System.currentTimeMillis() / 1000 - ((now?.get("at") as? Number)?.toLong() ?: 0)
            val line = (now?.get("text") as? String)?.takeIf { age < LINE_SECONDS }?.let(::plain) ?: ""
            val her = XlNotification.Character.load(context)
            val open = PendingIntent.getActivity(context, 0,
                Intent(context, MainActivity::class.java).setAction(XlRoomPlugin.ROOM)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP),
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
            val manager = AppWidgetManager.getInstance(context)
            for (id in ids(context)) {
                val views = RemoteViews(context.packageName, R.layout.room_widget)
                views.setTextViewText(R.id.room_widget_name, her.name)
                views.setTextViewText(R.id.room_widget_status, status)
                views.setViewVisibility(R.id.room_widget_status, if (status.isEmpty()) View.GONE else View.VISIBLE)
                views.setTextViewText(R.id.room_widget_line, line)
                views.setViewVisibility(R.id.room_widget_line, if (line.isEmpty()) View.GONE else View.VISIBLE)
                if (her.picture != null) views.setImageViewBitmap(R.id.room_widget_her, her.picture)
                else views.setImageViewResource(R.id.room_widget_her, R.mipmap.ic_launcher)
                views.setOnClickPendingIntent(R.id.room_widget_root, open)
                manager.updateAppWidget(id, views)
            }
        }
    }
}
