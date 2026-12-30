// 重連的迴圈和間隔改自 ntfy-android：https://github.com/binwiederhier/ntfy-android
// app/src/main/java/io/heckel/ntfy/service/JsonConnection.kt，commit 63fc4c2114e15bb8b069cda166ff2d267a556e09，
// Copyright Philipp C. Heckel，Apache-2.0（見 stack/third_party/NOTICES.md）。
// 改動：串流改成長輪詢、間隔延到 5 分鐘、網路恢復時馬上再試、收發與「收到」分開跑。
package app.buddy.phone

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.os.Build
import com.nimbusds.jose.util.JSONObjectUtils
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.OkHttpClient
import app.buddy.phone.pet.XlFloat
import java.io.File
import java.io.IOException
import java.text.ParseException
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArraySet
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

enum class XlStatus { UNPAIRED, CONNECTING, CONNECTED, OFFLINE, REJECTED }

/** 和電腦之間唯一的連線。畫面開著或「一直連著」的服務在跑時才連。 */
class XlLink(
    private val context: Context,
    val config: XlConfig,
    val messages: XlMessages,
    private val guards: XlGuards,
    private val deeds: XlDeeds,
    private val notify: (unread: List<XlMessage>, alert: Boolean) -> Unit,
    private val http: OkHttpClient = client(),
    private val scope: CoroutineScope = CoroutineScope(SupervisorJob() + Dispatchers.IO),
    private val retrySeconds: List<Long> = RETRY_SECONDS,
    private val fileRetryMs: Long = 2_000,
    private val notifySystem: (unseen: List<XlMessage>, alert: Boolean) -> Unit = { _, _ -> },
) {
    interface Listener {
        fun messagesChanged()
        fun stateChanged()

        /** 開著的那張 `view:` 卡變了（[XlItem.View]）。 */
        fun viewChanged(value: Json) = Unit

        /** 一個檔案又拿到一塊。 */
        fun fileMoved(sha256: String, got: Long, size: Long) = Unit

        /** 還沒送出去的那則，它的檔案又送了一塊。 */
        fun sending(key: String, sent: Long, size: Long) = Unit
    }

    private val api = XlApi(http)

    /** 他手機上的事：用了哪個 App、照片、行程。 */
    val phone = XlPhone(context, config)

    /** 設定頁的動作（備份、「現在看早報」）要做一陣子。 */
    private val slow by lazy { XlApi(http.newBuilder().readTimeout(65, TimeUnit.SECONDS).callTimeout(65, TimeUnit.SECONDS).build()) }
    private val lifecycle = Mutex()
    private val soon = AtomicBoolean(false)
    private val showing: MutableSet<String> = ConcurrentHashMap.newKeySet()
    private val holds = mutableSetOf<String>()
    private var job: Job? = null

    /** 加一：不等了，現在就再試（網路回來、換網址、按了「現在再試」）。 */
    private val kick = MutableStateFlow(0)
    private val outbox = MutableStateFlow(0)
    private val acks = MutableStateFlow(0)

    /** 加一：有他對TA做的事要告訴電腦（[did]）。 */
    private val told = MutableStateFlow(0)

    /** 加一：再問一次電腦的狀態（剛連上、打開畫面）。 */
    private val looks = MutableStateFlow(0)
    private var looked = 0

    val listeners = CopyOnWriteArraySet<Listener>()

    val files = XlFiles(File(context.filesDir, "files"), scope, fileRetryMs, ::blob) { sha256, got, size ->
        listeners.forEach { it.fileMoved(sha256, got, size) }
    }

    @Volatile var status = if (paired) XlStatus.CONNECTING else XlStatus.UNPAIRED
        private set
    @Volatile var typing = false
        private set
    @Volatile var visible = false
        private set

    /** 畫面或服務在的時候才有連線。 */
    val connecting get() = job?.isActive == true

    val paired get() = config.deviceId != null && config.key != null

    // ---- 開和關 ----

    /** [reason] 是「畫面」或「服務」；有任何一個在就連，都不在就斷。 */
    fun hold(reason: String, on: Boolean) {
        synchronized(holds) { if (on) holds.add(reason) else holds.remove(reason) }
        scope.launch { sync() }
    }

    private suspend fun sync() = lifecycle.withLock {
        val want = paired && synchronized(holds) { holds.isNotEmpty() }
        if (want && job?.isActive != true) start() else if (!want) stop()
    }

    private fun start() {
        setStatus(XlStatus.CONNECTING)
        job = scope.launch {
            launch { keepTrying(::failed) { tellUsed(); receive(if (status == XlStatus.CONNECTED) WAIT else 0) } }
            launch { keepTrying { deliver() ?: outbox.waitPast(it.outbox) } }
            launch { keepTrying { if (!acknowledge()) acks.waitPast(it.acks) } }
            launch { keepTrying { look() } }
            launch { keepTrying { if (!tell()) told.waitPast(it.told) } }
        }
    }

    private suspend fun stop() {
        job?.cancelAndJoin()
        job = null
        typing = false
        if (!paired) setStatus(XlStatus.UNPAIRED)
    }

    private class Seen(val kick: Int, val outbox: Int, val acks: Int, val told: Int)

    private suspend fun MutableStateFlow<Int>.waitPast(seen: Int) {
        first { it != seen }
    }

    /** 失敗就等一下再做，越等越久。連得上連不上只看收的那一條（[failed]），送和 ack 失敗不改畫面上的狀態。 */
    private suspend fun keepTrying(failed: (Exception, Int) -> Unit = { _, _ -> }, step: suspend (Seen) -> Unit) {
        var errors = 0
        while (true) {
            val seen = Seen(kick.value, outbox.value, acks.value, told.value)
            try {
                step(seen)
                errors = 0
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                failed(error, seen.kick)
                val seconds = retrySeconds.getOrElse(errors++) { retrySeconds.last() }
                if (withTimeoutOrNull(seconds * 1000) { kick.waitPast(seen.kick) } != null) errors = 0
            }
        }
    }

    private fun failed(error: Exception, kickSeen: Int) {
        if (kick.value != kickSeen) return setStatus(XlStatus.CONNECTING)
        typing = false
        setStatus(if (error is XlHttpError && error.code == 401) XlStatus.REJECTED else XlStatus.OFFLINE)
    }

    /** 馬上再試：正在等的那幾個請求也放掉，舊網路上的連線不再用。 */
    fun retryNow() {
        kick.update { it + 1 }
        http.dispatcher.cancelAll()
        http.connectionPool.evictAll()
    }

    fun watchNetwork() {
        context.getSystemService(ConnectivityManager::class.java)
            .registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
                private var last: Network? = null

                override fun onAvailable(network: Network) {
                    if (network != last && last != null || status == XlStatus.OFFLINE) retryNow()
                    last = network
                }

                /** 整支手機沒網路了：不等掛著的那一次收訊自己逾時，馬上試一次，畫面才會早點寫連不上。 */
                override fun onLost(network: Network) = retryNow()
            })
    }

    // ---- 被擋紀錄 ----

    /** 記一筆擋下的，只有類型和次數。記不進去就算了，不影響收發。 */
    private suspend fun blocked(kind: String, count: Int = 1) {
        try {
            guards.note(kind, count, System.currentTimeMillis() / 1000)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) { }
    }

    /** 跟著下一次 events 送的那一批；沒有就是 null，那一欄不帶。 */
    private suspend fun guardBatch(): Json? = try {
        guards.batch(UUID.randomUUID().toString()).takeIf { it.isNotEmpty() }?.let { batch ->
            mapOf("id" to batch.first().batch, "last_at" to batch.maxOf { it.at },
                "counts" to XlGuard.KINDS.associateWith { kind -> batch.firstOrNull { it.kind == kind }?.count ?: 0 })
        }
    } catch (error: CancellationException) {
        throw error
    } catch (_: Exception) { null }

    /** 電腦回的編號和剛送的一樣才刪那一批。舊的電腦不會回，就留著下次再帶。 */
    private suspend fun guardDone(sent: Json?, answer: Any?) {
        if (sent == null || answer != sent["id"]) return
        try {
            guards.done(answer as String)
        } catch (error: CancellationException) {
            throw error
        } catch (_: Exception) { }
    }

    /** 問電腦一次。回的內容解不開就記一筆再丟出去。 */
    private suspend fun ask(base: String, path: String, key: ByteArray, kid: String, body: Json, over: XlApi = api): Json = try {
        over.call(base, path, key, kid, body)
    } catch (error: XlBadResponse) {
        blocked(XlGuard.RESPONSE)
        throw error
    }

    private suspend fun missing(field: String): Nothing {
        blocked(XlGuard.RESPONSE)
        throw XlBadResponse(field)
    }

    /** 畫面掃到或貼上的東西不是配對連結，還沒送到這裡就擋下了。 */
    suspend fun notPairLink() = blocked(XlGuard.PAIR_LINK)

    // ---- 收 ----

    private suspend fun receive(wait: Int) {
        val (key, device) = session() ?: throw IOException("unpaired")
        val guard = guardBatch()
        val body = mapOf("box" to config.box, "after" to config.lastSeq, "wait" to wait, "typing" to typing,
            "addr_n" to config.addressN, "can" to CAN)
        val reply = ask(config.address, "events", key, device, if (guard == null) body else body + ("guard" to guard))
        guardDone(guard, reply["guard_ok"])
        val box = reply["box"] as? String ?: missing("box")
        val last = reply.long("last_seq") ?: missing("last_seq")
        if (box != config.box) config.newBox(box, 0)
        val gen = config.gen
        val sent = (reply["items"] as? List<*>).orEmpty()
        val items = sent.mapNotNull { XlItem.of(it, gen) }
        val fresh = messages.receive(items)
        if (items.size < sent.size) blocked(XlGuard.ITEM, sent.size - items.size)
        for (item in items) if (item is XlItem.View) listeners.forEach { it.viewChanged(item.value) }
        items.filterIsInstance<XlItem.Presence>().lastOrNull()?.let { config.about = config.about + ("her" to it.her) }
        config.lastSeq = last
        config.lastContact = System.currentTimeMillis()
        (reply["addr"] as? Map<*, *>)?.let { addr ->
            @Suppress("UNCHECKED_CAST")
            XlAddress.accept(addr as Json, config.addressN)?.let { (url, n) -> config.move(url, n) }
        }
        val nowTyping = reply["typing"] == true
        val back = status != XlStatus.CONNECTED
        val changed = nowTyping != typing || back || items.any { it is XlItem.Presence }
        typing = nowTyping
        if (changed) setStatus(XlStatus.CONNECTED, force = true)
        if (sent.isNotEmpty()) changedMessages()
        if (visible) config.read = last
        else if (fresh.any { it.role == "her" && it.room == XlMessage.CHAT }) notifyUnread(alert = true)
        if (fresh.any { it.room == XlMessage.SYSTEM } && !visible) showSystem(alert = true)
        acks.update { it + 1 }
        if (fresh.isNotEmpty() || items.any { it is XlItem.Presence }) XlRoomWidget.refresh(context)
        else XlRoomWidget.glance(context)
        for (ask in (reply["wants"] as? List<*>).orEmpty()) @Suppress("UNCHECKED_CAST") (ask as? Json)?.let(::show)
        // 剛連回來或換了網址：還在等下一次重試的送出，現在就送。
        if (back) {
            kick.update { it + 1 }
            looks.update { it + 1 }
        }
    }

    /** 問電腦有哪些功能、現在的樣子。舊電腦不回的欄位就是沒有，聊天照常。 */
    private suspend fun look() {
        looks.first { it != looked }
        val now = looks.value
        session()?.let { (key, device) -> config.about = ask(config.address, "status", key, device, emptyMap()) }
        looked = now
        setStatus(status, force = true)
        tellOpen()
    }

    /** 他打開 App 了。只是給TA知道的一件事，送不到就算了；十分鐘內進進出出算一次。 */
    private suspend fun tellOpen() {
        val at = System.currentTimeMillis() / 1000
        if (!visible || "facts" !in config.caps || at - config.toldOpen < OPEN_AGAIN) return
        config.toldOpen = at
        post("facts", mapOf("id" to UUID.randomUUID().toString(), "items" to listOf(mapOf("kind" to "app_open", "at" to at))))
    }

    /** 沒開著「一直連著」時，背景只來得及看一眼：把待送的送掉、收一次。 */
    suspend fun once() = lifecycle.withLock {
        if (!paired || job?.isActive == true) return@withLock
        while (deliver() != null) Unit
        tellUsed()
        while (tell()) Unit
        receive(0)
        acknowledge()
        status = XlStatus.CONNECTING
    }

    private suspend fun acknowledge(): Boolean {
        val (key, device) = session() ?: return false
        val box = config.box
        val upto = config.lastSeq
        val read = config.read
        if (upto <= config.ackedUpto && read <= config.ackedRead) return false
        ask(config.address, "ack", key, device, mapOf("box" to box, "upto" to upto, "read" to read))
        // box 不同時電腦什麼都不動；下一次 events 會拿到新的 box。
        if (box == config.box) {
            config.ackedUpto = upto
            config.ackedRead = read
        }
        return true
    }

    // ---- 送 ----

    /** 畫面要的一頁，舊到新。 */
    suspend fun page(limit: Int, room: String): List<XlMessage> = messages.newest(limit, room).asReversed()

    /** [quote] 是引用的那一則的 key。 */
    suspend fun send(text: String, quote: String? = null, files: List<Json> = emptyList()) {
        val id = UUID.randomUUID().toString()
        val quoted = quote?.let { messages.find(it) }
        messages.insert(XlMessage(key = "self:$id", gen = XlMessage.PENDING, pos = 0, role = "me", kind = "self",
            text = text, at = System.currentTimeMillis() / 1000, send = XlMessage.WAITING)
            .put("quote" to quoted?.let { mapOf("key" to it.key, "role" to it.role, "text" to it.gist().take(QUOTE_CHARS)) },
                // 每個檔一個新編號：同一張圖再傳一次，是另外一次。
                "files" to files.take(XlUpload.MOST).map { it.filterKeys(FILE::contains) + ("id" to UUID.randomUUID().toString()) }))
        changedMessages()
        outbox.update { it + 1 }
    }

    /** 檔案還在傳，他說不送了。已經送到的不動。 */
    suspend fun cancel(key: String) {
        messages.setSend(key, XlMessage.FAILED, "stopped")
        changedMessages()
    }

    suspend fun retry(key: String) {
        messages.change(key) { it.put("say" to null) }
        messages.setSend(key, XlMessage.WAITING, null)
        changedMessages()
        outbox.update { it + 1 }
    }

    /** 還沒送出去的那則：超過 [at]（秒）就別做；null 是拿掉期限。已經送到的不動。 */
    suspend fun expire(key: String, at: Long?) {
        messages.change(key) { if (it.send == XlMessage.WAITING) it.put("expires_at" to at) else it }
        changedMessages()
        if (at != null) scope.launch {
            delay(at * 1000 - System.currentTimeMillis())
            lapse(key)
        }
    }

    /** 期限到了還沒送到：電腦連不上或一直忙時不會有人回「過時」，手機自己標。其實送到了的話，下一次 events 會改回來。 */
    private suspend fun lapse(key: String) {
        val message = messages.find(key) ?: return
        val at = message.more().long("expires_at") ?: return
        if (message.send != XlMessage.WAITING || at * 1000 > System.currentTimeMillis()) return
        messages.setSend(key, XlMessage.FAILED, "expired")
        changedMessages()
    }

    suspend fun discard(key: String) {
        messages.discard(key)
        changedMessages()
    }

    /** 送最早的一則待送。沒有待送的回 null。同一則重送都用同一個 id，電腦會去重。 */
    private suspend fun deliver(): Unit? {
        val message = messages.firstWaiting() ?: return null
        return try {
            deliver(message)
        } catch (error: XlUpload.Refused) {
            refuse(message.key, error.why, error.say)
            Unit
        } catch (_: XlUpload.Stopped) {
            Unit
        } catch (error: IOException) {
            lapse(message.key)
            throw error
        }
    }

    private suspend fun refuse(key: String, why: String, say: String?) {
        messages.change(key) { it.put("say" to say) }
        messages.setSend(key, XlMessage.FAILED, why)
        changedMessages()
    }

    /** 先把這一則的檔案傳好，回電腦給的那幾個。 */
    private suspend fun upload(message: XlMessage, files: List<Json>, key: ByteArray, device: String): List<Json> {
        val kept = files.map { it to (this.files.kept(it["sha256"] as? String ?: "") ?: throw XlUpload.Refused("missing", "檔案不在手機上了，重新選一次")) }
        return XlUpload(fileRetryMs, { path, body -> ask(config.address, path, key, device, body, slow) },
            going = { messages.find(message.key)?.send == XlMessage.WAITING },
            moved = { sent, size -> listeners.forEach { it.sending(message.key, sent, size) } }).send(kept)
    }

    private suspend fun deliver(message: XlMessage, again: Boolean = false): Unit? {
        val (key, device) = session() ?: return null
        val more = message.more()
        val files = more.list("files").mapNotNull { @Suppress("UNCHECKED_CAST") (it as? Json) }
        val sent = if (files.isEmpty()) emptyList() else upload(message, files, key, device)
        val body = mapOf("id" to message.key.removePrefix("self:"), "text" to message.text,
            "quote" to (more["quote"] as? Map<*, *>)?.let { mapOf("key" to it["key"]) }, "files" to sent.map { it["id"] },
            "sent_at" to message.at)
        val reply = try {
            ask(config.address, "messages", key, device,
                more.long("expires_at")?.let { body + ("expires_at" to it) } ?: body)
        } catch (error: XlHttpError) {
            if (error.code != 413) throw error
            mapOf("ok" to false, "why" to "too_long")
        }
        if (reply["ok"] == true) {
            val seq = reply.long("seq")
            // 已經從 events 回來的話位置以那邊為準。沒有 seq（電腦不存的）就排在現在最後。
            if (messages.find(message.key)?.send != XlMessage.STORED) {
                messages.delivered(message.key, config.gen, seq ?: config.lastSeq, seq)
            }
            // 之後換成電腦的編號：手機清掉了還能再跟它拿。
            if (sent.isNotEmpty()) messages.change(message.key) { it.put("files" to sent) }
        } else {
            val why = reply["why"] as? String ?: "unknown"
            if (why == "busy") throw XlBusy()
            // 傳好的檔剛好被電腦清掉：整則再走一次，[upload] 只會補缺的。
            if (why == "not_found" && sent.isNotEmpty() && !again) return deliver(message, again = true)
            refuse(message.key, why, reply["say"] as? String)
        }
        changedMessages()
        return Unit
    }

    // ---- 他對TA做的事 ----

    /**
     * 他對TA做了一件事（叫TA出來、換房間、聽語音……，what 見 his_acts.py 的 ACTS）。先存起來再送，斷線、關 App 都還在。
     * 電腦沒報 `acts` 就不送。
     */
    suspend fun did(what: String, name: String = "", n: Int = 1, at: Long = System.currentTimeMillis() / 1000) {
        if (!paired || "acts" !in config.caps) return
        val item = mapOf("kind" to "act", "what" to what, "n" to n.coerceIn(1, 99), "at" to at) +
            if (name.isBlank()) emptyMap() else mapOf("name" to name.trim().take(NAME_CHARS))
        keep("facts", mapOf("id" to UUID.randomUUID().toString(), "items" to listOf(item)), at)
    }

    /** [did]，不用等的地方用（服務、小工具）。 */
    fun note(what: String, name: String = "", n: Int = 1) { scope.launch { did(what, name, n) } }

    /** 他手機收到的通知，驗證碼已經遮了 [hidden] 串。先存起來再送。沒有「一直連著」時，過一下送一次。 */
    fun notices(items: List<Json>, hidden: Int) {
        scope.launch {
            if (hidden > 0) blocked(XlGuard.NOTICE_CODE, hidden)
            if (!paired || "phone" !in config.caps || config.phonePaused) return@launch
            keep("facts", mapOf("id" to UUID.randomUUID().toString(), "items" to items), items.minOf { it.long("at") ?: 0 })
            sendSoon()
        }
    }

    /** 他用了哪些 App。收訊息時順便看一次，有新的才送。 */
    private suspend fun tellUsed() {
        if (!paired || "phone" !in config.caps) return
        for (some in phone.used().chunked(MOST_FACTS)) keep("facts",
            mapOf("id" to UUID.randomUUID().toString(), "items" to some), some.first().long("until") ?: 0)
    }

    /** 沒有連線時，最多一分鐘送一次。 */
    private suspend fun sendSoon() {
        if (connecting || !soon.compareAndSet(false, true)) return
        try {
            delay(SOON)
        } finally {
            soon.set(false)
        }
        try { once() } catch (_: IOException) { }   // 送不出去就留著，下次連上再送
    }

    /** TA要看相簿或行事曆。同一個編號只做一次；電腦沒收到會再要，那就再做。 */
    private fun show(ask: Json) {
        val id = ask["id"] as? String ?: return
        if (!showing.add(id)) return
        scope.launch {
            try {
                post("phone_answer", mapOf("id" to id, "answer" to phone.answer(ask)))
            } catch (error: CancellationException) {
                throw error
            } catch (_: Exception) {
            } finally {
                showing.remove(id)
            }
        }
    }

    /** 摸TA、陪TA玩。連得上就馬上回TA說的那句；連不上就存起來，之後用同一個 id 再送。 */
    suspend fun touch(body: Json): Json {
        if (body["kind"] in PLAY && "play" !in config.caps) return mapOf("ok" to false, "why" to "unsupported")
        val reply = post("touch", body)
        if (reply["ok"] != true && reply["why"] in LATER) keep("touch", body, body.long("at") ?: (System.currentTimeMillis() / 1000))
        return reply
    }

    private suspend fun keep(path: String, body: Json, at: Long) {
        deeds.keep(XlDeed(body["id"] as String, path, JSONObjectUtils.toJSONString(body), at))
        told.update { it + 1 }
    }

    /** 送最早的一件。沒有要送的回 false。電腦收了（或說這件不收）就刪；連不上、在忙就留著。 */
    private suspend fun tell(): Boolean {
        val deed = deeds.first() ?: return false
        val (key, device) = session() ?: return false
        val body = try { JSONObjectUtils.parse(deed.body) } catch (_: ParseException) { null }
        if (body != null) {
            val reply = try { ask(config.address, deed.path, key, device, body) } catch (error: XlHttpError) {
                if (error.code !in REFUSED) throw error
                emptyMap()
            }
            if (reply["why"] == "busy") throw XlBusy()
        }
        deeds.done(deed.id)
        return true
    }

    /** 成功回 null；過期回 expired，送不到回 network。 */
    suspend fun approve(key: String): String? {
        val message = messages.find(key)
        val seq = message?.seq
        val token = message?.token
        if (seq == null || token == null) return "expired"
        val (secret, device) = session() ?: return "network"
        val reply = try {
            ask(config.address, "approve", secret, device, mapOf("seq" to seq, "token" to token))
        } catch (_: IOException) { return "network" }
        val ok = reply["ok"] == true
        messages.setApproval(key, if (ok) XlMessage.APPROVED else XlMessage.EXPIRED)
        changedMessages()
        return if (ok) null else "expired"
    }

    /**
     * 按 [key] 那一則（或 `view:` 卡）上 [token] 那顆。[id] 是上次沒送到時的，沒有就給新的。
     * 回 `id`、`state` 和要給人看的 `say`。`sent` 是收到了、結果之後從 events 來；[once] 的收到就算做完。
     */
    suspend fun act(key: String, token: String, id: String?, value: String?, once: Boolean,
                    unlocked: Boolean = false): Json {
        val use = id ?: UUID.randomUUID().toString()
        suspend fun mark(state: String) {
            messages.change(key) { it.acted(token, use, state, System.currentTimeMillis() / 1000, value) }
            changedMessages()
        }
        mark(SENT)
        val body = mapOf("id" to use, "token" to token)
        val reply = post("action", body + listOfNotNull(value?.let { "value" to it }, if (unlocked) "unlocked" to true else null))
        val state = when {
            reply["ok"] == true -> if (once) DONE else SENT
            reply["why"] == "used" -> DONE
            reply["why"] == "expired" -> "expired"
            else -> "failed"
        }
        // 結果可能比這個回應早到，那邊已經改過了就不要蓋回去。
        if (state != SENT) mark(state)
        return mapOf("id" to use, "state" to state, "say" to if (reply["ok"] == true) null else reply["say"])
    }

    /** 按上或收回一個表情。先畫，送不到再拿掉。成功回 null。 */
    suspend fun react(key: String, emoji: String, on: Boolean): String? {
        messages.change(key) { it.reacted("me", emoji, on) }
        changedMessages()
        val reply = post("react", mapOf("id" to UUID.randomUUID().toString(), "key" to key, "emoji" to emoji, "on" to on))
        if (reply["ok"] == true) return null
        messages.change(key) { it.reacted("me", emoji, !on) }
        changedMessages()
        return reply["say"] as? String ?: NO_REPLY
    }

    /** 拿一張卡。 */
    suspend fun view(name: String): Json = post("view_get", mapOf("name" to name))

    /** 檔案的第 [part] 塊。 */
    suspend fun blob(id: String, part: Int): Json = post("blob_get", mapOf("id" to id, "part" to part))

    /** 舊對話、搜尋、設定頁這些只在打開時才問的。會送話、按按鈕、同意的各有自己的路，不走這裡。 */
    suspend fun call(path: String, body: Json): Json = when (path) {
        in PAGES -> post(path, body)
        "touch" -> touch(body)
        "panel_act", "look_get" -> post(path, body, slow)   // 電腦要做一陣子：備份、去工坊下載
        "panel_page" -> webPage(body["name"] as String)
        else -> throw IllegalArgumentException(path)
    }

    /** 設定頁、日記的畫面（約 320 KB）。電腦說沒變，或現在連不上，就用手機存的那份。 */
    private suspend fun webPage(name: String): Json {
        val file = File(File(context.filesDir, "pages").apply { mkdirs() }, "${name.filter { it in 'a'..'z' }}.json")
        val kept: Json? = try {
            JSONObjectUtils.parse(file.readText())
        } catch (_: IOException) { null } catch (_: ParseException) { null }
        val reply = post("panel_page", mapOf("name" to name, "have" to (kept?.get("version") ?: "")))
        if (reply["html"] is String) {
            file.writeText(JSONObjectUtils.toJSONString(mapOf("version" to reply["version"], "html" to reply["html"])))
            return reply
        }
        val same = reply["ok"] == true && reply["version"] == kept?.get("version") || reply["why"] == "network"
        return if (kept != null && same) kept + ("ok" to true) else if (reply["ok"] == true) mapOf("ok" to false) else reply
    }

    fun lookAgain() = looks.update { it + 1 }

    /** 畫面上的操作：連不上也回一個 `ok:false`，附上要給人看的話。 */
    private suspend fun post(path: String, body: Json, over: XlApi = api): Json {
        val (key, device) = session() ?: return mapOf("ok" to false, "why" to "unpaired", "say" to NO_REPLY)
        return try {
            ask(config.address, path, key, device, body, over)
        } catch (_: IOException) { mapOf("ok" to false, "why" to "network", "say" to NO_REPLY) }
    }

    // ---- 看過 ----

    suspend fun setVisible(on: Boolean) {
        visible = on
        if (!on || !paired) return
        glanced()
        looks.update { it + 1 }
    }

    /** 他看到現在為止的對話了（聊天頁，或浮著的TA旁邊那個對話框）。 */
    fun glanced() {
        if (!paired) return
        config.read = config.lastSeq
        notify(emptyList(), false)
        acks.update { it + 1 }
    }

    /** 他在通知上直接回了一句。通知裡看得到的那幾則算看過；[since] 是那張通知最早一則的時間。 */
    suspend fun reply(text: String, upto: Long, since: Long): List<XlMessage> {
        if (!paired || text.isBlank()) return emptyList()
        send(text)
        if (upto in config.read + 1..config.lastSeq) {
            config.read = upto
            acks.update { it + 1 }
        }
        return page(NOTIFY_LINES, XlMessage.CHAT).filter { it.at >= since || it.send != XlMessage.STORED }
    }

    /** 重畫通知：鎖上或打開螢幕時內容要藏起來或放回來，不出聲。 */
    suspend fun notifyUnread(alert: Boolean) {
        if (visible) return
        val unread = messages.unread(config.gen, config.read, NOTIFY_LINES)
        if (unread.isNotEmpty() || alert) notify(unread, alert)
        if (!alert) showSystem(alert = false)
    }

    /** 系統通知放另一張，看過的不放。 */
    private suspend fun showSystem(alert: Boolean) {
        val seen = config.seen[XlMessage.SYSTEM]
        notifySystem(messages.newest(NOTIFY_LINES, XlMessage.SYSTEM).takeWhile { it.key != seen }.reversed(), alert)
    }

    /** 他看了那一串（系統通知、TA的日常）到哪一則。 */
    fun see(room: String, key: String) {
        config.see(room, key)
        if (room == XlMessage.SYSTEM) notifySystem(emptyList(), false)
        listeners.forEach { it.stateChanged() }
    }

    /** 「現在別吵我」到 [until]（秒）；0 是可以吵了。手機自己靜音，也告訴TA。 */
    suspend fun quiet(until: Long) {
        config.quietUntil = until
        listeners.forEach { it.stateChanged() }
        if (!paired || "quiet" !in config.caps) return
        val at = System.currentTimeMillis() / 1000
        keep("facts", mapOf("id" to UUID.randomUUID().toString(),
            "items" to listOf(mapOf("kind" to "quiet", "at" to at, "until" to until))), at)
    }

    /** 離開畫面。服務沒在跑時連線會斷，還有沒送的就交代 [later]。 */
    fun leave(later: () -> Unit) {
        visible = false
        scope.launch { if (paired && messages.firstWaiting() != null) later() }
    }

    // ---- 配對 ----

    suspend fun pair(text: String): String? {
        val link = XlPairLink.parse(text)
        if (link != null && link.addresses.isNotEmpty()) return pair(link)
        blocked(XlGuard.PAIR_LINK)
        return if (link == null) "link" else "address"
    }

    internal suspend fun pair(link: XlPairLink): String? {
        val body = mapOf("install" to config.install, "device" to "${Build.MANUFACTURER} ${Build.MODEL}".trim())
        var why = "network"
        for (address in link.addresses) {
            val reply = try {
                ask(address, "pair", link.key, "pair.${link.code}", body)
            } catch (error: IOException) {
                if (error is XlHttpError && error.code == 401) why = "expired"
                continue
            }
            val device = reply["device_id"] as? String
            val key = XlPairLink.canonical(reply["key"] as? String)?.takeIf { it.size == 32 }
            val box = reply["box"] as? String
            if (device == null || key == null || box == null) {
                blocked(XlGuard.RESPONSE)
                return "reply"
            }
            lifecycle.withLock {
                stop()
                config.pair(device, key, link.name, address, box, reply.long("last_seq") ?: 0)
                setStatus(XlStatus.CONNECTING, force = true)
            }
            sync()
            return null
        }
        return why
    }

    suspend fun unpair(clear: Boolean) {
        lifecycle.withLock {
            config.unpair()
            stop()
            deeds.clear()
            if (clear) { messages.clear(); files.clear() }
        }
        notify(emptyList(), false)
        notifySystem(emptyList(), false)
        setStatus(XlStatus.UNPAIRED, force = true)
        changedMessages()
    }

    /** 打開換網址的連結。回傳有沒有換。 */
    suspend fun openAddress(token: String): Boolean {
        val next = session()?.let { (key, device) -> XlAddress.open(key, device, config.addressN - 1, token) }
        if (next == null) {
            blocked(XlGuard.ADDRESS_LINK)
            return false
        }
        // 已經自己換過去了，又按到同一個連結：沒有東西要換，也不算擋下。
        if (next == config.address to config.addressN) return false
        if (next.second == config.addressN) {
            blocked(XlGuard.ADDRESS_LINK)
            return false
        }
        moveTo(next)
        return true
    }

    /**
     * Discord 通知裡的更新連結 [tokens]：有給這支手機的新網址就換過去、馬上連；沒在連的交代 [later]。回哪幾串是給這支手機的。
     * 別支手機的、過期的在通知裡很平常，不換也不算擋下。
     */
    fun noticed(tokens: List<String>, later: () -> Unit): Set<String> {
        if (tokens.isEmpty()) return emptySet()
        val (key, device) = session() ?: return emptySet()
        val mine = tokens.mapNotNull { token -> XlAddress.open(key, device, config.addressN - 1, token)?.let { token to it } }
            .filter { (_, next) -> next.second > config.addressN || next == config.address to config.addressN }
        val newest = mine.map { it.second }.maxByOrNull { it.second }
        if (newest != null && newest.second > config.addressN) {
            moveTo(newest)
            if (!connecting) later()
        }
        return mine.map { it.first }.toSet()
    }

    private fun moveTo(next: Pair<String, Long>) {
        config.move(next.first, next.second)
        retryNow()
        setStatus(XlStatus.CONNECTING, force = true)
    }

    private fun session(): Pair<ByteArray, String>? {
        val key = config.key ?: return null
        return key to (config.deviceId ?: return null)
    }

    private fun setStatus(next: XlStatus, force: Boolean = false) {
        if (status == next && !force) return
        status = next
        listeners.forEach { it.stateChanged() }
    }

    private fun changedMessages() = listeners.forEach { it.messagesChanged() }

    private fun Json.long(name: String) = (this[name] as? Number)?.toLong()

    companion object {
        private const val WAIT = 25

        /** 這一版手機會處理的種類。電腦只送這裡有的。 */
        val CAN = listOf("edit", "retract", "card_update", "react", "action_done",
            "presence", "system", "daily", "card", "quote", "md",
            "say", "choice", "command", "feedback", "input", "select", "link", "open", "page",
            "image", "file", "chart", "voice", "link_card", "map", "act", "wants")

        /** [call] 放行的。 */
        private val PAGES = setOf("history", "search", "panel_state", "panel_status", "panel_diary", "panel_pet_chats",
            "bond", "calendar", "facts", "moves", "openers", "widget", "work", "work_act", "postcards", "postcard_act", "looks",
            "phone_muted")

        /** 要電腦報 `play` 才認得的（舊的電腦會當成點了一下）。 */
        private val PLAY = setOf("play", "rest", "drag", "orb")
        private val LATER = setOf("network", "busy")

        /** 電腦沒有這支介面，或說格式不對：再送也一樣。 */
        private val REFUSED = setOf(400, 404, 413)
        private const val NAME_CHARS = 20
        private const val SENT = "sent"
        private const val DONE = "done"
        private const val NO_REPLY = "連不上電腦，等一下再試"
        private const val QUOTE_CHARS = 300

        /** 他要傳的檔案，存在訊息裡的欄位。 */
        private val FILE = setOf("kind", "name", "mime", "size", "sha256", "w", "h")
        private const val OPEN_AGAIN = 600L
        private const val SOON = 60_000L
        private const val MOST_FACTS = 50
        const val NOTIFY_LINES = 8
        private val RETRY_SECONDS = listOf(5L, 10, 15, 20, 30, 45, 60, 120, 300)

        fun client(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(40, TimeUnit.SECONDS)
            .callTimeout(40, TimeUnit.SECONDS)
            .followRedirects(false)
            .build()

        @Volatile private var instance: XlLink? = null

        fun get(context: Context): XlLink = instance ?: synchronized(this) {
            instance ?: context.applicationContext.let { app ->
                val db = XlDatabase.open(app)
                val config = XlConfig(app, KeystoreVault())
                XlLink(app, config, db.messages(), db.guards(), db.deeds(),
                    notify = { unread, alert -> XlNotification.messages(app, unread, alert, config.quiet || XlFloat.speaks) },
                    notifySystem = { unseen, alert -> XlNotification.system(app, unseen, alert) })
                    .also {
                        it.watchNetwork()
                        XlNotification.watchScreen(app, it)
                        it.scope.launch { it.files.sweep { sha256 -> it.messages.mentions(sha256) > 0 } }
                    }
            }.also { instance = it }
        }
    }
}
