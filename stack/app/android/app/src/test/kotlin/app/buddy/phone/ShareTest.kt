package app.buddy.phone

import android.content.ClipData
import android.content.Intent
import android.net.Uri
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/** 分享選單送來的各種寫法，和轉給聊天畫面的那一手。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class ShareTest {
    private val a = Uri.parse("content://media/1")
    private val b = Uri.parse("content://media/2")

    @Test fun readsTextAndFilesHoweverTheyCome() {
        val one = Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM, a).putExtra(Intent.EXTRA_TEXT, " 看這個 ")
        assertEquals(listOf(a), ShareActivity.streamsOf(one))
        assertEquals("看這個", ShareActivity.textOf(one))
        val many = Intent(Intent.ACTION_SEND_MULTIPLE).putParcelableArrayListExtra(Intent.EXTRA_STREAM, arrayListOf(a, b, a))
        assertEquals(listOf(a, b), ShareActivity.streamsOf(many))
        val clip = Intent(Intent.ACTION_SEND).apply { clipData = ClipData.newRawUri(null, b) }
        assertEquals(listOf(b), ShareActivity.streamsOf(clip))
        assertEquals("", ShareActivity.textOf(Intent(Intent.ACTION_SEND)))
        assertEquals(20_000, ShareActivity.textOf(Intent().putExtra(Intent.EXTRA_TEXT, "字".repeat(30_000))).length)
    }

    /** 權限視窗蓋著時點配對連結，系統會再開一個畫面：新的先出現，舊的才退場，這時還有人在看。 */
    @Test fun oldScreenLeavingDoesNotCountAsGone() {
        assertTrue(XlLinkPlugin.onScreen("舊", true))
        assertTrue(XlLinkPlugin.onScreen("新", true))
        assertTrue(XlLinkPlugin.onScreen("舊", false))
        assertEquals(listOf(true, false), listOf("新", "舊").map(XlLinkPlugin::speaks))
        assertTrue(XlLinkPlugin.onScreen("新", true))
        assertEquals(false, XlLinkPlugin.onScreen("新", false))
        assertTrue(XlLinkPlugin.speaks("新"))
    }

    @Test fun handsItToTheChatAndLeaves() {
        val activity = Robolectric.buildActivity(ShareActivity::class.java,
            Intent(Intent.ACTION_SEND).setType("image/jpeg").putExtra(Intent.EXTRA_STREAM, a)).create().get()
        val next = shadowOf(activity).nextStartedActivity
        assertEquals(MainActivity::class.java.name, next.component!!.className)
        assertEquals(ShareActivity.ACTION, next.action)
        assertEquals("image/jpeg", next.type)
        assertEquals(a, next.clipData!!.getItemAt(0).uri)
        assertTrue(next.flags and Intent.FLAG_GRANT_READ_URI_PERMISSION != 0)
        assertTrue(activity.isFinishing)
    }
}
