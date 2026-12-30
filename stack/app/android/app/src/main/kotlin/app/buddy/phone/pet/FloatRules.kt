package app.buddy.phone.pet

import app.buddy.phone.Json
import app.buddy.phone.XlMessage
import app.buddy.phone.list
import app.buddy.phone.more
import java.util.Calendar

/** 浮著的TA什麼時候在、泡泡上放哪幾顆。都不碰畫面。 */
internal object FloatRules {
    /**
     * 現在該不該看得到TA。[full] 是狀態列和導覽列都被收起來：遊戲或全螢幕影片。
     * 橫著看、分割畫面、鍵盤打開時那兩條還在，不算。[called] 是他剛叫TA出來，全螢幕也照出來。
     */
    fun shown(on: Boolean, snoozedUntil: Long, now: Long, inApp: Boolean, locked: Boolean, full: Boolean, called: Boolean): Boolean =
        !inApp && !locked && (called || on && now >= snoozedUntil && !full)

    /** 「今天先藏起來」到什麼時候（毫秒）：下一個清晨五點。 */
    fun tomorrow(now: Long): Long = Calendar.getInstance().apply {
        timeInMillis = now
        if (get(Calendar.HOUR_OF_DAY) >= DAWN) add(Calendar.DAY_OF_MONTH, 1)
        set(Calendar.HOUR_OF_DAY, DAWN)
        set(Calendar.MINUTE, 0)
        set(Calendar.SECOND, 0)
        set(Calendar.MILLISECOND, 0)
    }.timeInMillis

    /** 他把TA收起來的那兩項，要讓TA知道。其他三項各有自己的那一筆（說話、送圖、進房間）。 */
    fun putAway(item: PetMenuItem): Boolean = item == PetMenuItem.TUCK || item == PetMenuItem.SNOOZE

    /** 泡泡放多久（毫秒）：照字數，有按鈕的久一點。 */
    fun lasts(line: String, buttons: Boolean): Long =
        if (buttons) 60_000L else (4_000L + line.length * 180L).coerceIn(6_000L, 20_000L)

    /** 泡泡上的一顆。[approve] 是「照這樣做」；[once] 收到就算做完（TA說的、選一個）。 */
    data class Button(val label: String, val token: String, val once: Boolean = false, val danger: Boolean = false, val approve: Boolean = false)

    /** [more]：還有要到聊天才能做的（先解鎖、要填字、先問一次、有檔案），多放一顆「到聊天看」。 */
    data class Buttons(val list: List<Button>, val more: Boolean)

    /** [now] 是秒。 */
    fun buttons(message: XlMessage, askUnlock: Boolean, now: Long): Buttons {
        val more = message.more()
        val acts = more["acts"] as? Map<*, *> ?: emptyMap<Any, Any>()
        val out = mutableListOf<Button>()
        var rest = more.list("files").isNotEmpty() || more["card"] is Map<*, *>
        val token = message.token
        if (token != null && message.approval == XlMessage.OPEN) {
            if (askUnlock) rest = true else out += Button(message.label ?: "", token, approve = true)
        }
        fun state(action: Map<*, *>) = (acts[action["token"]] as? Map<*, *>)?.get("state") ?: action["state"]
        fun open(state: Any?) = state == null || state == "ready" || state == "failed"
        val actions = more.list("actions").filterIsInstance<Map<*, *>>()
        // 選一個的：選過了，剩下幾顆就不用再放。
        val chosen = actions.any { it["type"] == "choice" && !open(state(it)) }
        for (action in actions) {
            val id = action["token"] as? String
            val label = action["label"] as? String ?: continue
            if (action["type"] == "feedback") continue
            val direct = id != null && action["type"] in DIRECT && (action["confirm"] as? String).isNullOrEmpty() && action["unlock"] != true
            val late = (action["expires_at"] as? Number)?.let { it.toLong() <= now } == true
            when {
                !open(state(action)) || late || chosen && action["type"] == "choice" -> Unit
                direct -> out += Button(label, id!!, once = action["type"] != "command", danger = action["style"] == "danger")
                else -> rest = true
            }
        }
        return Buttons(out.take(MOST), rest || out.size > MOST)
    }

    private const val DAWN = 5
    private const val MOST = 3
    private val DIRECT = setOf("say", "choice", "command")
}

/** 連著摸、連著拖，停手後合成一筆（和 lib/room/touch.dart 一樣）。 */
internal class FloatTouch(private val send: (Json) -> Unit, private val later: (Runnable, Long) -> Unit, private val cancel: (Runnable) -> Unit,
                          private val now: () -> Long = { System.currentTimeMillis() / 1000 }, private val id: () -> String) {
    private var kind = ""
    private var count = 0
    private var since = 0L
    private val still = Runnable { take() }

    fun add(what: String) {
        if (count > 0 && what != kind) take()
        if (count == 0) since = now()
        kind = what
        count++
        cancel(still)
        later(still, SETTLE_MS)
    }

    fun take() {
        cancel(still)
        if (count == 0) return
        val body = mapOf("id" to id(), "part" to "body", "kind" to kind, "n" to count.coerceAtMost(99), "at" to since)
        count = 0
        send(body)
    }

    companion object { const val SETTLE_MS = 700L }
}
