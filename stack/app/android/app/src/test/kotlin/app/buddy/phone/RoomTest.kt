package app.buddy.phone

import android.app.Application
import android.appwidget.AppWidgetManager
import android.content.Context
import android.view.View
import android.widget.TextView
import androidx.room.Room
import com.nimbusds.jose.util.JSONObjectUtils
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/** 房間要的：動作標記、摸TA、小工具。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class)
class RoomTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val pc = FakePc()
    private val db = Room.inMemoryDatabaseBuilder(context, XlDatabase::class.java).build()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    @After fun stop() {
        scope.cancel()
        pc.server.close()
        db.close()
    }

    private suspend fun rows() = db.messages().newest(500).reversed()

    @Test fun `what she does goes with the time it was told, also on a line that was changed`() = runBlocking<Unit> {
        pc.server.start()
        val link = XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(),
            notify = { _, _ -> }, scope = scope, retrySeconds = listOf(1, 1, 1, 60))
        assertNull(link.pair(pc.link(pc.url)))
        link.hold("screen", true)
        eventually("連上") { link.status == XlStatus.CONNECTED }
        pc.put(mapOf("key" to "a", "text" to "想一下", "at" to 1_000))
        eventually("收到") { rows().size == 1 }
        assertNull(rows().single().more()["act"])
        pc.put(mapOf("type" to "edit", "ref" to "a", "text" to "好，轉一圈", "at" to 1_009,
            "act" to mapOf("id" to "m:轉圈"), "extra" to mapOf("steps" to listOf("想好了"))))
        eventually("改了字") { rows().single().text == "好，轉一圈" }
        val act = rows().single().more()["act"] as Map<*, *>
        assertEquals("m:轉圈", act["id"])
        assertEquals(1_009L, (act["at"] as Number).toLong())
        assertEquals(listOf("想好了"), (rows().single().more()["extra"] as Map<*, *>)["steps"])

        pc.ops["touch"] = { mapOf("ok" to true, "say" to "癢。") }
        assertEquals("癢。", link.call("touch", mapOf("id" to "t1", "part" to "head", "kind" to "tap", "n" to 1))["say"])
    }

    /** 小工具畫出來的三行字；沒有字的那行收起來。 */
    private fun shown(now: Map<String, Any?>?): List<String?> {
        val prefs = context.getSharedPreferences(XlRoomWidget.STORE, Context.MODE_PRIVATE).edit()
        if (now == null) prefs.clear() else prefs.putString(XlRoomWidget.NOW, JSONObjectUtils.toJSONString(now))
        prefs.commit()
        val shadow = shadowOf(AppWidgetManager.getInstance(context))
        if (id == 0) id = shadow.createWidget(XlRoomWidget::class.java, R.layout.room_widget)
        XlRoomWidget.draw(context)
        val view = shadow.getViewFor(id)
        assertTrue(view.findViewById<View>(R.id.room_widget_root).hasOnClickListeners())
        return listOf(R.id.room_widget_name, R.id.room_widget_status, R.id.room_widget_line)
            .map { view.findViewById<TextView>(it) }.map { if (it.visibility == View.VISIBLE) it.text.toString() else null }
    }

    private var id = 0

    @Test fun `the widget says what the computer said and nothing when it sends nothing`() {
        val soon = System.currentTimeMillis() / 1000 - 60
        val name = shown(null)[0]
        assertEquals(listOf(name, "點一下去看TA", null), shown(null))
        assertEquals(listOf(name, "在滑脆", "早安"), shown(mapOf("state" to "home", "doing" to "在滑脆", "text" to "早安", "at" to soon)))
        assertEquals(listOf(name, "睡著了", "晚安"), shown(mapOf("state" to "asleep", "doing" to "", "text" to "晚安", "at" to soon)))
        for ((said, seen) in listOf("**重點**先看 `這裡`" to "重點先看 這裡", "看[這篇](https://a.b/c)" to "看這篇",
            "**被截斷的" to "被截斷的", "2 * 3 = 6 -_-" to "2 * 3 = 6 -_-", "# 標題" to "標題"))
            assertEquals(seen, XlRoomWidget.plain(said))
        assertEquals("太舊的那句不放", listOf(name, "在滑脆", null),
            shown(mapOf("state" to "home", "doing" to "在滑脆", "text" to "早安", "at" to soon - 13 * 3600)))
        assertEquals("電腦給空的就全是空的", listOf(name, null, null), shown(mapOf("state" to "", "doing" to "", "text" to "", "at" to 0)))
    }
}
