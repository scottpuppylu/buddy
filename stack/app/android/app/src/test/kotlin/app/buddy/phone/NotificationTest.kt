package app.buddy.phone

import android.app.Notification
import android.app.NotificationManager
import android.content.Context
import androidx.core.app.NotificationCompat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class NotificationTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val manager = context.getSystemService(NotificationManager::class.java)
    init { shadowOf(context as android.app.Application).grantPermissions(android.Manifest.permission.POST_NOTIFICATIONS) }

    private fun message(text: String, key: String) =
        XlMessage(key = key, gen = 1, pos = 1, seq = 1, role = "her", kind = "reply", text = text, at = 1_797_600_000)
    private val two = listOf(message("第一則", "a"), message("第二則", "b"))

    /** 通知裡每一個看得到的字。 */
    private fun words(notification: Notification): String = notification.extras.keySet()
        .joinToString { key -> @Suppress("DEPRECATION") notification.extras.get(key).let { if (it is Array<*>) it.joinToString() else "$it" } }

    @Test fun `locked screen shows that she wrote, not what`() {
        val locked = XlNotification.render(context, two, alert = true, hidden = true)
        assertFalse("第" in words(locked))
        assertEquals(context.getString(R.string.message_hidden), locked.extras.getString(Notification.EXTRA_TEXT))
        val open = XlNotification.render(context, two, alert = true, hidden = false)
        assertEquals(Notification.VISIBILITY_PRIVATE, open.visibility)
        assertFalse("第" in words(open.publicVersion))
        val style = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(open)!!
        assertEquals(listOf("第一則", "第二則"), style.messages.map { it.text.toString() })
    }

    @Test fun `the name on it is the one he paired with`() {
        fun title() = XlNotification.render(context, two, alert = true, hidden = false).extras.getString(Notification.EXTRA_TITLE)
        val before = title()
        context.getSharedPreferences("link", Context.MODE_PRIVATE).edit().putString("name", "測試夥伴").commit()
        assertEquals("測試夥伴", title())
        assertEquals("測試夥伴", XlNotification.resident(context, XlStatus.CONNECTED).extras.getString(Notification.EXTRA_TITLE))
        context.getSharedPreferences("link", Context.MODE_PRIVATE).edit().remove("name").commit()
        assertEquals(before, title())
    }

    @Test fun `resident is quiet, messages ring`() {
        XlNotification.messages(context, two, alert = true)
        XlNotification.showResident(context, XlStatus.CONNECTED)
        assertEquals(NotificationManager.IMPORTANCE_LOW, manager.getNotificationChannel(XlNotification.RESIDENT_CHANNEL).importance)
        assertEquals(NotificationManager.IMPORTANCE_HIGH, manager.getNotificationChannel(XlNotification.MESSAGE_CHANNEL).importance)
        assertEquals(2, manager.activeNotifications.size)
        val again = XlNotification.render(context, two, alert = false, hidden = false)
        assertTrue("重畫不出聲", again.flags and Notification.FLAG_ONLY_ALERT_ONCE != 0)
        val fresh = XlNotification.render(context, two, alert = true, hidden = false)
        assertTrue("新的一則會響", fresh.flags and Notification.FLAG_ONLY_ALERT_ONCE == 0)
    }

    @Test fun `resident says what she is doing, but a broken link comes first`() {
        fun text(status: XlStatus, her: String) =
            XlNotification.resident(context, status, her).extras.getString(Notification.EXTRA_TEXT)
        assertEquals("在滑脆", text(XlStatus.CONNECTED, "在滑脆"))
        assertEquals(context.getString(R.string.link_on), text(XlStatus.CONNECTED, ""))
        assertEquals(context.getString(R.string.link_offline), text(XlStatus.OFFLINE, "在滑脆"))
    }

    @Test fun `the only thing to press is reply, and never while locked`() {
        val ask = message("我要刪掉舊備份，可以嗎", "c").copy(kind = "approve", token = "t", label = "照這樣做")
        val open = XlNotification.render(context, two + ask, alert = true, hidden = false)
        assertEquals(listOf("回TA"), open.actions.map { it.title.toString() })
        assertEquals(listOf(XlReplyReceiver.TEXT), open.actions.single().remoteInputs.map { it.resultKey })
        assertNull(XlNotification.render(context, two + ask, alert = true, hidden = true).actions)
        assertNull(open.publicVersion.actions)
    }

    @Test fun `after replying the shade shows my line, quietly, and closes by itself`() {
        val mine = message("好啊", "self:1").copy(role = "me", kind = "self", seq = null)
        XlNotification.replied(context, two + mine)
        assertEquals("已經滑掉的不放回去", 0, manager.activeNotifications.size)
        XlNotification.messages(context, two, alert = true)
        XlNotification.replied(context, two + mine)
        val shown = manager.activeNotifications.single().notification
        val style = NotificationCompat.MessagingStyle.extractMessagingStyleFromNotification(shown)!!
        assertEquals(listOf("第一則", "第二則", "好啊"), style.messages.map { it.text.toString() })
        assertNull("自己說的", style.messages.last().person?.name?.takeIf { it != context.getString(R.string.me) })
        assertTrue(shown.flags and Notification.FLAG_ONLY_ALERT_ONCE != 0)
        assertTrue(shown.timeoutAfter > 0)
    }

    @Test fun `tapping goes to that message`() {
        val tap = shadowOf(XlNotification.render(context, two, alert = true, hidden = false).contentIntent).savedIntent
        assertEquals("b", tap.getStringExtra(XlNotification.OPEN_KEY))
        assertEquals(MainActivity::class.java.name, tap.component!!.className)
        val resident = shadowOf(XlNotification.resident(context, XlStatus.CONNECTED).contentIntent).savedIntent
        assertNull(resident.getStringExtra(XlNotification.OPEN_KEY))
    }

    @Test fun `swiped away stays away until something new, and reading clears it`() {
        XlNotification.messages(context, two, alert = false)
        assertEquals(0, manager.activeNotifications.size)
        XlNotification.messages(context, two, alert = true)
        assertEquals(1, manager.activeNotifications.size)
        XlNotification.messages(context, emptyList(), alert = false)
        assertEquals(0, manager.activeNotifications.size)
    }

    private fun posted(id: Int) = shadowOf(manager).getNotification(id)

    @Test fun `asked not to disturb, it is there but makes no sound`() {
        XlNotification.messages(context, two, alert = true, quiet = true)
        assertTrue("第二則" in words(posted(XlNotification.MESSAGE_ID)))
        // 靜音的通知放在自己一個人的「靜音群組」，系統就不出聲、不跳出來。
        assertEquals(Notification.GROUP_ALERT_SUMMARY, posted(XlNotification.MESSAGE_ID).groupAlertBehavior)
        XlNotification.messages(context, two, alert = true)
        assertEquals(Notification.GROUP_ALERT_ALL, posted(XlNotification.MESSAGE_ID).groupAlertBehavior)
    }

    @Test fun `system notes have their own quiet channel, are hidden while locked, and go when seen`() {
        val notes = listOf(message("備份好了", "s1"), message("花到一半了", "s2"))
        XlNotification.system(context, notes, alert = true)
        assertEquals(NotificationManager.IMPORTANCE_LOW, manager.getNotificationChannel(XlNotification.SYSTEM_CHANNEL).importance)
        assertTrue("花到一半了" in words(posted(XlNotification.SYSTEM_ID)))
        assertFalse("花到" in words(posted(XlNotification.SYSTEM_ID).publicVersion))
        assertNull(posted(XlNotification.MESSAGE_ID))
        shadowOf(context.getSystemService(android.app.KeyguardManager::class.java)).setKeyguardLocked(true)
        XlNotification.system(context, notes, alert = false)
        assertFalse("花到" in words(posted(XlNotification.SYSTEM_ID)))
        XlNotification.system(context, emptyList(), alert = false)
        assertNull(posted(XlNotification.SYSTEM_ID))
        XlNotification.system(context, notes, alert = false)
        assertNull("滑掉的不自己跑回來", posted(XlNotification.SYSTEM_ID))
    }
}
