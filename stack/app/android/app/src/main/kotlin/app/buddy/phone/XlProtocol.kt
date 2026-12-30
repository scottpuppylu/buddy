package app.buddy.phone

import com.nimbusds.jose.EncryptionMethod
import com.nimbusds.jose.JOSEObjectType
import com.nimbusds.jose.JWEAlgorithm
import com.nimbusds.jose.JWEHeader
import com.nimbusds.jose.JWEObject
import com.nimbusds.jose.Payload
import com.nimbusds.jose.crypto.DirectDecrypter
import com.nimbusds.jose.crypto.DirectEncrypter
import com.nimbusds.jose.util.Base64URL
import com.nimbusds.jose.util.JSONObjectUtils
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.coroutines.executeAsync
import java.io.IOException
import java.net.URI
import java.net.URLDecoder
import java.util.UUID
import javax.crypto.spec.SecretKeySpec

/** 電腦回了一個不是內容的狀態：401 沒配對、413 太大、404／5xx 當連不上。 */
class XlHttpError(val code: Int) : IOException("http $code")

/** 電腦回了 200，內容卻解不開或缺欄位。連不上、讀到一半斷掉不算。 */
class XlBadResponse(what: String, cause: Throwable? = null) : IOException(what, cause)

typealias Json = Map<String, Any?>

/** 加密信封：JWE compact、dir、A256GCM。加解密全部交給 nimbus，這裡只核對表頭。格式見 stack/bridge/APP1_PROTOCOL.md。 */
object XlEnvelope {
    const val REQUEST = "xl1+req"
    const val RESPONSE = "xl1+res"
    const val ADDRESS = "xl1+addr"
    private val fields = setOf("alg", "enc", "kid", "typ", "htu", "jti")

    fun seal(key: ByteArray, kid: String, typ: String, htu: String, jti: String, payload: Json): String {
        val header = JWEHeader.Builder(JWEAlgorithm.DIR, EncryptionMethod.A256GCM)
            .keyID(kid).type(JOSEObjectType(typ))
            .customParam("htu", htu).customParam("jti", jti).build()
        return JWEObject(header, Payload(JSONObjectUtils.toJSONString(payload)))
            .apply { encrypt(DirectEncrypter(SecretKeySpec(key, "AES"))) }.serialize()
    }

    /** 解不開、表頭多一欄少一欄、或用途對不上就丟例外。[jti] 是 null 時不核對（換網址的連結）。 */
    fun open(key: ByteArray, kid: String, typ: String, htu: String, jti: String?, token: String): Json {
        try {
            val jwe = JWEObject.parse(token)
            val header = jwe.header.toJSONObject()
            require(header.keys == fields && header.values.all { it is String }) { "header" }
            require(header["alg"] == "dir" && header["enc"] == "A256GCM" && token.split('.')[1].isEmpty()) { "alg" }
            require(header["kid"] == kid && header["typ"] == typ && header["htu"] == htu) { "binding" }
            require(jti == null || header["jti"] == jti) { "jti" }
            jwe.decrypt(DirectDecrypter(SecretKeySpec(key, "AES")))
            return JSONObjectUtils.parse(jwe.payload.toString())
        } catch (error: Exception) {
            throw IOException("envelope", error)
        }
    }
}

/** 只有主機的 https 網址，尾端不帶斜線；其他一律 null。模擬器測試包多收一種：轉到電腦的 127.0.0.1。 */
internal fun httpsOrigin(text: String?): String? {
    val url = text?.trim()?.toHttpUrlOrNull() ?: return null
    if (!url.isHttps && !(BuildConfig.EMULATOR && url.host == "127.0.0.1")) return null
    if (url.encodedPath != "/" || url.query != null || url.fragment != null) return null
    if (url.username.isNotEmpty() || url.password.isNotEmpty()) return null
    return url.toString().removeSuffix("/")
}

/** 配對連結。流程照 DSH Go 的 pair_link.dart（b3922cc8，AGPL-3.0）：每一項都要對，錯一項就當不是。 */
class XlPairLink(val key: ByteArray, val code: String, val name: String, val addresses: List<String>) {
    companion object {
        fun parse(text: String): XlPairLink? {
            val uri = try { URI(text.trim()) } catch (_: Exception) { return null }
            if (uri.scheme != "buddy" || uri.host != "pair") return null
            val query = uri.rawQuery?.split('&')?.associate {
                it.substringBefore('=') to try {
                    URLDecoder.decode(it.substringAfter('=', ""), "UTF-8")
                } catch (_: IllegalArgumentException) { return null }
            } ?: return null
            if (query["v"] != "1") return null
            val key = canonical(query["k"])?.takeIf { it.size == 32 } ?: return null
            val code = query["s"]?.takeIf { it.isNotEmpty() && it.length <= 128 && canonicalText(it) } ?: return null
            val addresses = query["a"].orEmpty().split(',').mapNotNull(::httpsOrigin).distinct()
            return XlPairLink(key, code, query["n"].orEmpty().trim().take(40), addresses)
        }

        private fun canonicalText(text: String) = text.all { it.isLetterOrDigit() && it.code < 128 || it == '-' || it == '_' }

        /** 標準寫法的 base64url：解開再編回去要一模一樣。 */
        fun canonical(text: String?): ByteArray? {
            if (text == null || !canonicalText(text)) return null
            val bytes = Base64URL(text).decode()
            return bytes.takeIf { Base64URL.encode(it).toString() == text }
        }
    }
}

/** 換網址的連結。只信用自己的金鑰解開的內容，連結外面的網址不看。 */
object XlAddress {
    private const val GONE = "［連結已拿掉］"
    private val LINK = Regex("""(/app/v1/open#)([A-Za-z0-9_.-]+)""")

    /** 一段字裡，更新連結（Discord 那則）加密的那幾串。是不是給這支手機的還要 [open] 才知道。 */
    fun tokens(text: String): List<String> = LINK.findAll(text).map { it.groupValues[2] }.toList()

    /** 同一段字，那幾串拿掉。別的連結不動。 */
    fun hide(text: String): String = LINK.replace(text) { it.groupValues[1] + GONE }

    fun open(key: ByteArray, deviceId: String, known: Long, token: String): Pair<String, Long>? = try {
        accept(XlEnvelope.open(key, deviceId, XlEnvelope.ADDRESS, "addr", null, token), known)
    } catch (_: IOException) { null }

    fun accept(value: Json, known: Long): Pair<String, Long>? {
        val n = (value["n"] as? Number)?.toLong() ?: return null
        val url = httpsOrigin(value["url"] as? String) ?: return null
        return if (n > known) url to n else null
    }
}

/** 一次加密的請求。沒有加密的回應只看狀態碼，不看內容。 */
class XlApi(private val http: OkHttpClient) {
    suspend fun call(base: String, path: String, key: ByteArray, kid: String, body: Json): Json {
        val htu = "/app/v1/$path"
        val jti = UUID.randomUUID().toString()
        val request = Request.Builder().url(base + htu)
            .post(XlEnvelope.seal(key, kid, XlEnvelope.REQUEST, htu, jti, body).toRequestBody(type)).build()
        val text = http.newCall(request).executeAsync().use { response ->
            if (response.code != 200) throw XlHttpError(response.code)
            val source = response.body.source()
            if (source.request(LIMIT + 1)) throw XlBadResponse("response too large")
            source.readUtf8()
        }
        return try {
            XlEnvelope.open(key, kid, XlEnvelope.RESPONSE, htu, jti, text.trim())
        } catch (error: IOException) {
            throw XlBadResponse("envelope", error)
        }
    }

    private companion object {
        /** 一次最多 50 則，每則 2 萬字；再大就不是他的電腦回的。 */
        const val LIMIT = 16L * 1024 * 1024
        val type = "application/jose".toMediaType()
    }
}
