package app.buddy.phone

import android.content.Context
import androidx.room.Room
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.File
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList

/** 傳檔案給TA：斷線、忙、過期、取消、舊電腦。電腦是 [FakePc] 加三支上傳。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class UploadTest {
    private val context: Context = RuntimeEnvironment.getApplication()
    private val pc = FakePc()
    private val db = Room.inMemoryDatabaseBuilder(context, XlDatabase::class.java).build()
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private lateinit var link: XlLink

    /** 電腦收到的：檔案編號對到每一塊。 */
    private val held = ConcurrentHashMap<String, ConcurrentHashMap<Int, ByteArray>>()
    private val about = ConcurrentHashMap<String, Json>()
    private val puts = CopyOnWriteArrayList<Int>()

    /** 這一塊不照收，就回別的。 */
    @Volatile private var onPut: (Int) -> Json? = { null }
    private val bytes = ByteArray(XlFiles.PART.toInt() * 3 + 77) { (it * 31 / 7).toByte() }

    @Before fun start() = runBlocking<Unit> {
        pc.server.start()
        link = XlLink(context, XlConfig(context, PlainVault()), db.messages(), db.guards(), db.deeds(),
            notify = { _, _ -> }, scope = scope, retrySeconds = listOf(1, 1, 1, 60), fileRetryMs = 5)
        pc.ops["blob_begin"] = {
            val id = "f_u" + it["id"]
            about[id] = it
            val parts = held.getOrPut(id) { ConcurrentHashMap() }
            val all = ((it["size"] as Number).toLong() + XlFiles.PART - 1) / XlFiles.PART
            mapOf("ok" to true, "file" to id, "missing" to (0 until all.toInt()).filterNot(parts::containsKey))
        }
        pc.ops["blob_put"] = {
            val part = (it["part"] as Number).toInt()
            puts.add(part)
            onPut(part) ?: held[it["file"] as String]?.let { parts ->
                parts[part] = java.util.Base64.getDecoder().decode(it["data"] as String)
                mapOf("ok" to true)
            } ?: mapOf("ok" to false, "why" to "not_found")
        }
        pc.ops["blob_end"] = {
            val id = it["file"] as String
            if (held.containsKey(id)) mapOf("ok" to true, "file" to about.getValue(id) + mapOf("id" to id, "thumb" to null))
            else mapOf("ok" to false, "why" to "not_found")
        }
        assertNull(link.pair(pc.link(pc.url)))
        link.hold("screen", true)
        eventually("連上") { link.status == XlStatus.CONNECTED }
    }

    @After fun stop() {
        scope.cancel()
        pc.server.close()
        db.close()
    }

    private fun attach(bytes: ByteArray, name: String = "報告.pdf", mime: String = "application/pdf"): Json {
        val source = File.createTempFile("pick", null).apply { writeBytes(bytes) }
        val taken = link.files.take(source, name, mime)
        source.delete()
        @Suppress("UNCHECKED_CAST")
        return taken["file"] as Json
    }

    private fun received(file: Any?): ByteArray =
        held.getValue(file as String).toSortedMap().values.fold(ByteArray(0)) { all, part -> all + part }

    private fun sent() = pc.said.single()["files"] as List<*>

    private suspend fun last() = db.messages().newest(1).single()

    @Test fun `files go up first, then the message with their numbers`() = runBlocking<Unit> {
        val progress = CopyOnWriteArrayList<Long>()
        link.listeners.add(object : XlLink.Listener {
            override fun messagesChanged() = Unit
            override fun stateChanged() = Unit
            override fun sending(key: String, sent: Long, size: Long) { progress.add(sent * 100 / size) }
        })
        link.send("", files = listOf(attach(bytes), attach(ByteArray(9) { 4 }, "筆記 🐈.txt", "text/plain")))
        eventually("送到") { last().send == XlMessage.STORED }
        val files = sent()
        assertEquals(2, files.size)
        assertArrayEquals(bytes, received(files[0]))
        assertEquals("筆記 🐈.txt", about.getValue(files[1] as String)["name"])
        assertEquals(100L, progress.last())
        eventually("換成電腦的編號") { files == last().more().list("files").map { (it as Map<*, *>)["id"] } }
    }

    @Test fun `a cut upload sends only the parts the computer misses`() = runBlocking<Unit> {
        onPut = { if (it >= 2) mapOf("ok" to false, "why" to "busy") else null }
        link.send("看這個", files = listOf(attach(bytes)))
        eventually("前兩塊到了") { held.values.any { it.keys.containsAll(listOf(0, 1)) } }
        eventually("一直忙") { puts.count { it >= 2 } > 5 }
        assertEquals("還在等，不是失敗", XlMessage.WAITING, last().send)
        onPut = { null }
        eventually("送到", 30) { last().send == XlMessage.STORED }
        assertEquals("已經到的不重傳", listOf(1, 1), listOf(puts.count { it == 0 }, puts.count { it == 1 }))
        assertArrayEquals(bytes, received(sent().single()))
    }

    @Test fun `a number that ran out starts over by itself`() = runBlocking<Unit> {
        var gone = true
        onPut = { if (gone) { gone = false; held.clear(); mapOf("ok" to false, "why" to "not_found") } else null }
        link.send("", files = listOf(attach(bytes)))
        eventually("送到") { last().send == XlMessage.STORED }
        assertArrayEquals(bytes, received(sent().single()))
    }

    @Test fun `the same picture twice is two files`() = runBlocking<Unit> {
        val one = attach(ByteArray(50) { 1 })
        link.send("", files = listOf(one, one))
        eventually("送到") { last().send == XlMessage.STORED }
        assertEquals(2, sent().toSet().size)
    }

    @Test fun `he can stop it halfway and send it again`() = runBlocking<Unit> {
        onPut = { Thread.sleep(150); null }
        link.send("", files = listOf(attach(bytes)))
        eventually("在傳") { puts.isNotEmpty() }
        val key = last().key
        link.cancel(key)
        link.send("先講別的")
        eventually("後面的照走") { pc.said.any { it["text"] == "先講別的" } }   // 一次只送一則：輪到它，前面那則就是真的停了
        assertEquals("停掉的那則沒有送出去", 1, pc.said.size)
        assertEquals(listOf(XlMessage.FAILED, "stopped"), db.messages().find(key)!!.let { listOf(it.send, it.why) })
        link.retry(key)
        eventually("再送一次就到") { pc.said.size == 2 }
    }

    @Test fun `what the computer refuses is told in its own words`() = runBlocking<Unit> {
        val begin = pc.ops.remove("blob_begin")!!
        link.send("看", files = listOf(attach(bytes)))
        eventually("舊電腦") { last().why == "unsupported" }
        assertEquals("電腦那邊還不能收檔案", last().more()["say"])
        pc.ops["blob_begin"] = { mapOf("ok" to false, "why" to "too_big", "say" to "太大了，20 MB 以內才收得下。") }
        link.retry(last().key)
        eventually("太大") { last().why == "too_big" }
        assertEquals("太大了，20 MB 以內才收得下。", last().more()["say"])
        pc.ops["blob_begin"] = begin
        link.retry(last().key)
        eventually("換了電腦就送得出去") { last().send == XlMessage.STORED }
        assertNull(last().more()["say"])
    }

    @Test fun `too big, empty and unreadable are said before sending`() {
        fun why(bytes: ByteArray?): Any? {
            val source = File.createTempFile("pick", null)
            if (bytes == null) source.delete() else source.writeBytes(bytes)
            return link.files.take(source, "a.bin", "application/octet-stream")["why"].also { source.delete() }
        }
        assertEquals(listOf("too_big", "empty", "missing"),
            listOf(why(ByteArray(XlUpload.LIMIT.toInt() + 1)), why(ByteArray(0)), why(null)))
        assertNull("剛好 20 MB 可以", why(ByteArray(XlUpload.LIMIT.toInt())))
        assertFalse(File(context.filesDir, "files").list()!!.any { it.endsWith(".part") })
    }

    @Test fun `long names keep the extension and whole emoji`() {
        assertEquals("報告.pdf", XlFiles.shortName("報告.pdf"))
        val family = "👨‍👩‍👧"
        val short = XlFiles.shortName(family.repeat(40) + ".pdf")
        assertTrue(short, short.length <= 100 && short.endsWith("$family.pdf"))
        assertEquals(0, (short.length - 4) % family.length)
    }

    @Test fun `webp loses its notes and nothing else`() {
        fun chunk(name: String, body: ByteArray) = name.toByteArray() + java.nio.ByteBuffer.allocate(4)
            .order(java.nio.ByteOrder.LITTLE_ENDIAN).putInt(body.size).array() + body + ByteArray(body.size and 1)
        fun riff(vararg chunks: ByteArray) =
            chunk("RIFF", chunks.fold("WEBP".toByteArray()) { all, next -> all + next })
        val rest = byteArrayOf(0, 0, 0, 9, 0, 0, 9, 0, 0)
        val picture = chunk("VP8 ", ByteArray(31) { 6 })
        val out = XlImages.webpWithoutNotes(riff(chunk("VP8X", byteArrayOf(0x1C) + rest), picture,
            chunk("EXIF", "GPS 25.03,121.5".toByteArray()), chunk("XMP ", ByteArray(8))))
        assertArrayEquals(riff(chunk("VP8X", byteArrayOf(0x10) + rest), picture), out)
        assertNull(XlImages.webpWithoutNotes("not a picture at all".toByteArray()))
    }

    @Test fun `pictures are never made bigger and keep their shape`() {
        assertEquals(1080 to 2400, XlImages.fit(1080, 2400))
        assertEquals(1920 to 2560, XlImages.fit(3000, 4000))
        assertEquals(1 to 2560, XlImages.fit(1, 9000))
    }
}
