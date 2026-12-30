package app.buddy.phone

import com.nimbusds.jose.util.Base64URL
import com.nimbusds.jose.util.JSONObjectUtils
import mockwebserver3.Dispatcher
import mockwebserver3.MockResponse
import mockwebserver3.MockWebServer
import mockwebserver3.RecordedRequest
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.random.Random

/** 測試用的電腦，照 APP1_PROTOCOL.md 的行為做。真的門口另外用假伺服器測（RealGatewayTest）。 */
class FakePc : Dispatcher() {
    val server = MockWebServer().also { it.dispatcher = this }
    val pairKey = Random.nextBytes(32)
    val key = Random.nextBytes(32)
    val device = "d.TEST"
    @Volatile var box = "box-1"
    @Volatile var status = 200

    /** 用 [status] 回了幾次不是 200 的。 */
    @Volatile var refused = 0

    /** 沒有新的時，一次收訊最多掛多久（毫秒）。 */
    @Volatile var hangs = 1500L
    /** 掛著等的時候每看一次加一：變大＝現在有一次收訊掛著。 */
    @Volatile var rounds = 0
    @Volatile var busy = 0
    /** 收到但不存：回的沒有 seq。 */
    @Volatile var unkept = false
    @Volatile var late = false
    @Volatile var loseAnswers = 0
    @Volatile var typing = false
    /** 認得 guard 的新電腦。預設是舊的：收到也不理，也不回 guard_ok。 */
    @Volatile var knowsGuard = false
    /** 記好了，但這幾次回應在路上不見。 */
    @Volatile var loseGuardAnswers = 0
    /** 換掉整個 events 回應的內容。 */
    @Volatile var eventsAnswer: Json? = null
    /** 200，但內容是別人的。 */
    @Volatile var garbage = 0
    val guards = CopyOnWriteArrayList<Json>()
    @Volatile var addr: Json? = null
    /** 舊電腦只回這些；新電腦多 `caps`、`her`……。 */
    @Volatile var about: Json = mapOf("brain" to "ok", "queue" to 0, "version" to "1")
    val looks = CopyOnWriteArrayList<Json>()
    /** 第二階段的介面，要哪個自己放。沒放的回 404，和舊電腦一樣。 */
    val ops = java.util.concurrent.ConcurrentHashMap<String, (Json) -> Json>()
    val posts = CopyOnWriteArrayList<Pair<String, Json>>()
    val items = CopyOnWriteArrayList<Json>()
    val said = CopyOnWriteArrayList<Json>()
    val acks = CopyOnWriteArrayList<Json>()
    val asked = CopyOnWriteArrayList<Json>()
    val approved = CopyOnWriteArrayList<Json>()
    val raw = CopyOnWriteArrayList<String>()
    val pairs = CopyOnWriteArrayList<Json>()
    /** TA想看手機上的什麼：手機說會（can 有 wants）才給，回了就拿掉。 */
    val wants = CopyOnWriteArrayList<Json>()

    val url get() = server.url("/").toString().removeSuffix("/")

    fun link(vararg addresses: String = arrayOf(url)) = XlPairLink(pairKey, "code", "夥伴", addresses.toList())

    @Synchronized fun add(text: String, key: String = "k${items.size + 1}", role: String = "her", kind: String = "reply",
                          at: Long = System.currentTimeMillis() / 1000, actions: List<Json> = emptyList()): Long {
        val seq = items.size + 1L
        items.add(mapOf("seq" to seq, "key" to key, "role" to role, "kind" to kind, "request_id" to null, "text" to text,
            "part" to 0, "total" to 1, "actions" to actions, "files" to emptyList<Any>(), "at" to at))
        return seq
    }

    /** 原樣放一個事件，號碼自己補。 */
    @Synchronized fun put(item: Json): Long {
        val seq = items.size + 1L
        items.add(mapOf<String, Any?>("seq" to seq, "key" to "e$seq", "role" to "her", "kind" to "reply",
            "at" to System.currentTimeMillis() / 1000) + item)
        return seq
    }

    override fun dispatch(request: RecordedRequest): MockResponse {
        val path = request.url.encodedPath
        val token = request.body!!.utf8()
        raw.add(token)
        if (status != 200) { refused++; return MockResponse(status, body = "{}") }
        val header = JSONObjectUtils.parse(Base64URL(token.substringBefore('.')).decodeToString())
        val kid = header["kid"] as String
        val jti = header["jti"] as String
        val secret = if (path.endsWith("/pair")) pairKey else key
        val body = XlEnvelope.open(secret, kid, XlEnvelope.REQUEST, path, jti, token)
        if (garbage > 0) { garbage--; return MockResponse(200, body = "<html>login</html>") }
        val answer = when (path.substringAfterLast('/')) {
            "pair" -> { pairs.add(body); mapOf("device_id" to device, "key" to Base64URL.encode(key).toString(), "box" to box, "last_seq" to items.size) }
            "messages" -> message(body)
            "events" -> events(body)
            "ack" -> { acks.add(body); if (body["box"] == box) mapOf("ok" to true) else mapOf("ok" to false, "why" to "box") }
            "approve" -> { approved.add(body); if (body["token"] == "good") mapOf("ok" to true) else mapOf("ok" to false, "why" to "expired") }
            "status" -> { looks.add(body); about }
            else -> {
                val op = path.substringAfterLast('/')
                posts.add(op to body)
                ops[op]?.invoke(body) ?: return MockResponse(404, body = "{}")
            }
        }
        if (path.endsWith("/messages") && loseAnswers-- > 0) return MockResponse(502, body = "")
        if (body["guard"] != null && loseGuardAnswers > 0) { loseGuardAnswers--; return MockResponse(502, body = "") }
        return MockResponse(200, body = XlEnvelope.seal(secret, kid, XlEnvelope.RESPONSE, path, jti, answer))
    }

    private fun message(body: Json): Json {
        if (busy-- > 0) return mapOf("ok" to false, "why" to "busy")
        if (late) return mapOf("ok" to false, "why" to "expired", "say" to "過時了")
        if ((body["text"] as String).length > 20_000) return mapOf("ok" to false, "why" to "too_long")
        val old = said.any { it["id"] == body["id"] }
        if (!old) said.add(body)
        if (unkept) return mapOf("ok" to true, "duplicate" to old, "seq" to null)
        val key = "self:${body["id"]}"
        val seq = items.firstOrNull { it["key"] == key }?.get("seq") ?: add(body["text"] as String, key, "me", "self")
        return mapOf("ok" to true, "duplicate" to old, "seq" to seq)
    }

    private fun events(body: Json): Json {
        asked.add(body)
        eventsAnswer?.let { eventsAnswer = null; return it }
        @Suppress("UNCHECKED_CAST")
        val guard = (body["guard"] as? Json)?.takeIf { knowsGuard }
        if (guard != null && guards.none { it["id"] == guard["id"] }) guards.add(guard)
        val began = System.currentTimeMillis()
        val wait = (body["wait"] as Number).toLong() * 1000
        var found: List<Json>
        var after: Long
        do {
            after = if (body["box"] == box) (body["after"] as Number).toLong() else 0
            found = items.filter { (it["seq"] as Long) > after }.take(50)
            if (wants.isNotEmpty() || found.isNotEmpty() || typing != body["typing"] || addr != null) break
            rounds++
            Thread.sleep(20)
        } while (System.currentTimeMillis() - began < minOf(wait, hangs))
        val last = found.lastOrNull()?.get("seq") ?: minOf(after, items.size.toLong())
        val answer = mapOf("box" to box, "items" to found, "more" to (found.size == 50), "last_seq" to last,
            "typing" to typing, "addr" to addr?.takeIf { (it["n"] as Long) > (body["addr_n"] as Number).toLong() }) +
            if (wants.isNotEmpty() && "wants" in (body["can"] as List<*>)) mapOf("wants" to wants.toList()) else emptyMap()
        return if (guard == null) answer else answer + ("guard_ok" to guard["id"])
    }
}
