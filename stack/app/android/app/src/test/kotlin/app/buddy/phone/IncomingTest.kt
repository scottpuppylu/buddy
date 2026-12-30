package app.buddy.phone

import android.content.Context
import android.net.Uri
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import java.io.ByteArrayInputStream
import java.io.InputStream

/** 別的 App 給的檔案：哪些收、多大收、讀不到怎麼辦。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class)
class IncomingTest {
    private val context: Context = RuntimeEnvironment.getApplication()

    private fun give(address: String, stream: InputStream): XlIncoming {
        val uri = Uri.parse(address)
        shadowOf(context.contentResolver).registerInputStreamSupplier(uri) { stream }
        return XlIncoming(context, uri)
    }

    private fun leftovers() = context.cacheDir.listFiles { f -> f.name.startsWith("in-") }!!.size

    @Test fun otherAppsFilesAreTakenAndOursAreNot() {
        fun ok(address: String) = XlIncoming.readable(Uri.parse(address), "app.buddy.phone")
        // 應該收的：相簿、檔案管理、雲端硬碟、名字很像但不是自己的、工作資料夾那邊的。
        assertTrue(ok("content://media/external/images/media/42"))
        assertTrue(ok("content://com.android.providers.downloads.documents/document/7"))
        assertTrue(ok("content://com.google.android.apps.docs.storage/document/a"))
        assertTrue(ok("content://app.buddy.phonele/x"))
        assertTrue(ok("content://10@media/external/images/media/42"))
        // 不收的：自己的檔案、直接給路徑的。
        assertFalse(ok("content://app.buddy.phone.files/blobs/key"))
        assertFalse(ok("content://0@app.buddy.phone.files/blobs/key"))
        assertFalse(ok("file:///data/data/app.buddy.phone/databases/xl.db"))
    }

    @Test fun copiesWhatTheOtherAppGives() {
        val bytes = ByteArray(200_000) { (it % 251).toByte() }
        val file = give("content://other/a", ByteArrayInputStream(bytes)).copy("application/pdf")
        assertArrayEquals(bytes, file.readBytes())
        file.delete()
    }

    /** 沒先講多大、讀到一半才發現超過：停下來，不留半個檔。 */
    @Test fun stopsAtTheLimitAndLeavesNothing() {
        val endless = object : InputStream() {
            override fun read() = 1
            override fun read(b: ByteArray, off: Int, len: Int) = len
        }
        assertThrows(XlIncoming.TooBig::class.java) { give("content://other/b", endless).copy("video/mp4") }
        assertEquals(0, leftovers())
    }

    @Test fun namesTheOnesWithoutAName() {
        val one = give("content://other/share/123", ByteArrayInputStream(ByteArray(1)))
        assertTrue(one.name("image/jpeg").startsWith("123"))
        assertEquals("application/octet-stream", one.mime("image/*"))
        assertEquals("image/png", one.mime("image/png"))
    }
}
