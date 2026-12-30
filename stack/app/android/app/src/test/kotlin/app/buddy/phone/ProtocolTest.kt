package app.buddy.phone

import com.nimbusds.jose.util.Base64URL
import com.nimbusds.jose.util.JSONObjectUtils
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.io.IOException

/** 和電腦端共用的測試向量（test/app1_vectors.json，和 stack/bridge/tests/app1_vectors.json 同一份）：每一條都要真的解開或拒絕。 */
@Suppress("UNCHECKED_CAST")
class ProtocolTest {
    private val vectors = JSONObjectUtils.parse(File("../../test/app1_vectors.json").readText())
    private fun rows(name: String) = (vectors[name] as List<Json>).also { assertTrue(name, it.isNotEmpty()) }
    private fun bytes(text: Any?) = Base64URL(text as String).decode()

    @Test fun `every sealed message opens or is refused`() {
        var opened = 0
        var refused = 0
        for (row in rows("open")) {
            fun open() = XlEnvelope.open(bytes(row["key"]), row["kid"] as String, row["typ"] as String,
                row["htu"] as String, row["jti"] as String?, row["token"] as String)
            if (row["ok"] == true) {
                assertEquals(row["name"] as String, row["payload"], open())
                opened++
            } else {
                assertThrows(row["name"] as String, IOException::class.java) { open() }
                refused++
            }
        }
        println("VECTORS open ok=$opened refused=$refused")
        assertTrue(opened >= 6 && refused >= 5)
    }

    @Test fun `pairing links`() {
        for (row in rows("pair_links")) {
            val link = XlPairLink.parse(row["text"] as String)
            if (row["ok"] != true) { assertNull(row["text"] as String, link); continue }
            assertNotNull(link)
            assertArrayEquals(bytes(row["key"]), link!!.key)
            assertEquals(row["code"], link.code)
            assertEquals(row["name"], link.name)
            assertEquals(row["addresses"], link.addresses)
        }
    }

    @Test fun `address links`() {
        for (row in rows("address_updates")) {
            val got = XlAddress.open(bytes(row["key"]), row["device_id"] as String,
                (row["known_n"] as Number).toLong(), row["token"] as String)
            val want = (row["result"] as Json?)?.let { it["url"] to (it["n"] as Number).toLong() }
            assertEquals(row["name"] as String, want, got)
        }
    }

    @Test fun `what we seal has the six header fields and opens again unchanged`() {
        val key = ByteArray(32) { it.toByte() }
        // TA和他說的話一個字都不能變：空白、換行、表情、引號、HTML 符號。
        val text = "  第一行\n\n\t「引號」\"\\ <b>&amp;</b> 👩‍👩‍👧‍👦🐟\u2028 "
        val body = mapOf("text" to text, "quote" to null, "files" to emptyList<Any>(), "wait" to 25L, "typing" to false)
        val token = XlEnvelope.seal(key, "d.x", XlEnvelope.REQUEST, "/app/v1/messages", "j", body)
        val header = JSONObjectUtils.parse(Base64URL(token.substringBefore('.')).decodeToString())
        assertEquals(setOf("alg", "enc", "kid", "typ", "htu", "jti"), header.keys)
        assertEquals("", token.split('.')[1])
        assertEquals(body, XlEnvelope.open(key, "d.x", XlEnvelope.REQUEST, "/app/v1/messages", "j", token))
        assertThrows(IOException::class.java) {
            XlEnvelope.open(key, "d.x", XlEnvelope.RESPONSE, "/app/v1/messages", "j", token)
        }
        assertThrows(IOException::class.java) {
            XlEnvelope.open(key, "d.x", XlEnvelope.REQUEST, "/app/v1/messages", "other", token)
        }
    }

    @Test fun `only a plain https host is an address`() {
        for (ok in listOf("https://a-b-c.trycloudflare.com", "https://chat.example.com/", "https://host.example:8443",
            " https://EXAMPLE.com ")) assertNotNull(ok, httpsOrigin(ok))
        for (bad in listOf("http://a.com", "https://a.com/x", "https://a.com?x=1", "https://u:p@a.com", "https://a.com#f",
            "javascript:alert(1)", "", null)) assertNull(bad, httpsOrigin(bad))
        assertEquals("https://host.example:8443", httpsOrigin("https://host.example:8443/"))
    }

    /** 只擋不是配對碼的；寫法不同但正常的都要收。 */
    @Test fun `pairing link takes every normal spelling and nothing else`() {
        val k = Base64URL.encode(ByteArray(32) { it.toByte() }).toString()
        val a = "a=https%3A%2F%2Fone.example"
        for ((why, link) in mapOf(
            "copied with blanks and a line break" to " \n buddy://pair?v=1&k=$k&s=abc&n=x&$a \n",
            "other order, and a field we do not know yet" to "buddy://pair?$a&z=9&n=x&s=abc&k=$k&v=1",
            "no name" to "buddy://pair?v=1&k=$k&s=abc&$a",
            "name with emoji and a space" to "buddy://pair?v=1&k=$k&s=abc&n=%E5%A4%A5%E4%BC%B4%20%F0%9F%90%9F&$a",
            "one of two addresses unusable" to "buddy://pair?v=1&k=$k&s=abc&a=http%3A%2F%2Fhome,https%3A%2F%2Fone.example",
        )) assertEquals(why, listOf("https://one.example"), XlPairLink.parse(link)?.addresses)
        for (link in listOf("https://example.com", "buddy://addr?t=x", "buddy://pair?v=2&k=$k&s=abc&$a",
            "buddy://pair?v=1&k=${k.dropLast(2)}&s=abc&$a", "buddy://pair?v=1&k=$k&$a")) {
            assertNull(link, XlPairLink.parse(link))
        }
    }
}
