package app.buddy.phone

import android.content.Context
import androidx.room.Room
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File

/**
 * 對著電腦端的假伺服器（app1_fake_server.py：門口、加密、配對、收件匣都是真的）跑整個流程。
 * 沒有設 XL_PAIR_FILE 就跳過。
 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class RealGatewayTest {
    private val context: Context = RuntimeEnvironment.getApplication()

    @Test fun `whole conversation with the real gateway`() = runBlocking<Unit> {
        val file = System.getProperty("xl.pair.file")
        assumeTrue("XL_PAIR_FILE", file != null)
        val text = File(file!!).readText()
        // 配對連結只收 https，假伺服器是本機的 http，所以網址在測試裡另外給。
        val parsed = XlPairLink.parse(text)!!
        assertEquals(emptyList<String>(), parsed.addresses)
        val url = android.net.Uri.parse(text).getQueryParameter("a")!!
        val db = Room.inMemoryDatabaseBuilder(context, XlDatabase::class.java).build()
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        val link = XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(),
            notify = { _, _ -> }, scope = scope)
        suspend fun rows() = db.messages().newest(200).reversed()
        suspend fun say(what: String, answer: String) {
            link.send(what)
            eventually("$what → $answer", 30) { rows().any { it.role == "her" && answer in it.text } }
        }
        try {
            assertNull(link.pair(XlPairLink(parsed.key, parsed.code, parsed.name, listOf(url))))
            // 掃錯的 QR 記了一筆，跟著第一次 events 送：舊的假伺服器不理它，新的要回 guard_ok 才會清掉。
            assertEquals("link", link.pair("https://example.com/menu"))
            link.hold("screen", true)
            eventually("連上") { link.status == XlStatus.CONNECTED }
            link.send("你好 👋")
            eventually("在打字", 20) { link.typing }
            eventually("回了", 20) { rows().any { it.text == "我聽到了。" } }
            assertEquals(listOf("你好 👋", "你說「你好 👋」", "我聽到了。"), rows().map { it.text })
            say("長文", "這是一段很長的話。".repeat(600))
            say("按鈕", "可以嗎")
            val button = rows().last { it.token != null }
            assertTrue(button.label, button.label!!.startsWith("✅ 照這樣做"))
            assertNull(link.approve(button.key))
            eventually("做完了", 20) { rows().any { it.text == "好，做完了。" } }
            say("主動", "很胖的貓")
            assertEquals("proactive", rows().last { "很胖的貓" in it.text }.kind)
            assertTrue(rows().all { it.send == XlMessage.STORED })
            assertEquals(rows().size, rows().map { it.key }.toSet().size)
            val seqs = rows().mapNotNull { it.seq }
            assertEquals(seqs.sorted(), seqs)
            link.send("忙")
            kotlinx.coroutines.delay(500)
            assertEquals(XlMessage.WAITING, rows().last().send)
            eventually("ack 送出去了") { link.config.ackedUpto == link.config.lastSeq }
            val left = db.guards().all()
            if (System.getProperty("xl.guard") == "1") {
                assertEquals("新電腦收到就清掉", emptyList<XlGuard>(), left)
                link.openAddress("garbage")
                assertEquals(1, db.guards().all().size)
                link.retryNow()
                eventually("第二批也清掉") { db.guards().all().isEmpty() }
            } else {
                assertEquals("舊電腦：留著，上面整段照常", listOf(XlGuard.PAIR_LINK to 1), left.map { it.kind to it.count })
            }
        } finally {
            scope.cancel()
            db.close()
        }
    }
}
