package app.buddy.phone

import com.nimbusds.jose.util.JSONObjectUtils

/** 電腦送來的一個事件，看完之後要做什麼。格式見 APP1_PROTOCOL.md。 */
sealed interface XlItem {
    /** 多一則。 */
    data class Row(val message: XlMessage) : XlItem

    /** 改 [ref] 那一則，不多一則。 */
    class Edit(val ref: String, val edit: (XlMessage) -> XlMessage) : XlItem

    /** 收掉 [ref] 那一則。 */
    data class Retract(val ref: String) : XlItem

    /** 給開著的那張 `view:` 卡，不存。 */
    data class View(val value: Json) : XlItem

    /** TA在做什麼變了。只有最新的有用。 */
    data class Presence(val her: Json) : XlItem

    /** 格式對，但沒有東西要放上畫面：種類不認得，或整則是空的。不算擋下。 */
    data object Skip : XlItem

    companion object {
        /** 原樣放進 extra 的欄位；畫面看不懂的就不畫。 */
        private val HELD = listOf("format", "from", "quote", "files", "card", "request_id", "part", "total", "map")
        private const val VIEW = "view:"

        /** 格式不對（沒有號碼或沒有 key）回 null，由 [XlLink] 記一筆。 */
        fun of(raw: Any?, gen: Int): XlItem? {
            val value = raw as? Map<*, *> ?: return null
            val seq = (value["seq"] as? Number)?.toLong() ?: return null
            val key = value["key"] as? String ?: return null
            val ref = value["ref"] as? String
            return when (val type = value["type"] ?: XlMessage.MESSAGE) {
                XlMessage.MESSAGE -> row(value, key, seq, gen)
                "presence" -> Presence(value.map("extra") + ("say" to (value["text"] as? String ?: "")))
                "edit", "card_update", "retract", "react", "action_done" -> when {
                    ref == null -> Skip
                    ref.startsWith(VIEW) ->
                        View(listOf("type", "ref", "text", "card", "actions", "extra").associateWith { value[it] })
                    type == "retract" -> Retract(ref)
                    type == "react" -> Edit(ref) { it.react(value) }
                    type == "action_done" -> Edit(ref) { it.actionDone(value) }
                    // 網址卡是補在TA的話下面的：那一筆的 text 是給不會畫卡的地方看的，TA的字、按鈕、種類都不動。
                    (value["card"] as? Map<*, *>)?.get("kind") == "link" && type == "card_update" ->
                        Edit(ref) { it.put("card" to value["card"]) }
                    // 換了新的內容，舊按鈕按過什麼就不算了。
                    else -> Edit(ref) { old -> old.with(value, seq).put("acts" to null, "result" to null) }
                }
                else -> Skip
            }
        }

        private fun row(value: Map<*, *>, key: String, seq: Long, gen: Int): XlItem {
            val text = value["text"] as? String ?: ""
            if (text.isEmpty() && value.list("files").isEmpty() && value["card"] !is Map<*, *> && value["map"] !is Map<*, *>) return Skip
            val blank = XlMessage(key = key, gen = gen, pos = seq, seq = seq,
                role = if (value["role"] == "me") "me" else "her", kind = "reply",
                text = text, at = (value["at"] as? Number)?.toLong() ?: (System.currentTimeMillis() / 1000),
                room = value["room"] as? String ?: XlMessage.CHAT)
            return Row(blank.with(value, seq))
        }

        /** 只動 [value] 有帶的欄位；沒帶的照舊。 */
        private fun XlMessage.with(value: Map<*, *>, seq: Long): XlMessage {
            val held = more().toMutableMap()
            for (name in HELD) if (value.containsKey(name)) held[name] = value[name]
            (value["extra"] as? Map<*, *>)?.let { held["extra"] = it }
            // 只有剛到的才做，改了舊的那則時要看這次的時間。
            (value["act"] as? Map<*, *>)?.let { held["act"] = it + ("at" to value["at"]) }
            var next = copy(text = value["text"] as? String ?: text, kind = value["kind"] as? String ?: kind)
            if (value["actions"] is List<*>) {
                val actions = value.list("actions").filterIsInstance<Map<*, *>>().filter { it["type"] is String }
                val approve = actions.firstOrNull { it["type"] == "approve" && it["token"] is String }
                held["actions"] = actions.filter { it["type"] != "approve" }
                // 同意要帶送來那顆按鈕的那一筆的號碼。
                next = next.approve(approve).let { if (approve == null) it else it.copy(seq = seq) }
            }
            return next.extra(held)
        }

        private fun XlMessage.approve(action: Map<*, *>?): XlMessage {
            val given = action?.get("token") as? String
            return copy(label = action?.get("label") as? String, token = given, approval = when (action?.get("state")) {
                "done" -> XlMessage.APPROVED
                "expired", "off" -> XlMessage.EXPIRED
                else -> if (given == token) approval else XlMessage.OPEN
            })
        }

        private fun XlMessage.react(value: Map<*, *>): XlMessage {
            val extra = value.map("extra")
            val emoji = extra["emoji"] as? String ?: return this
            return reacted(if (value["role"] == "me") "me" else "her", emoji, extra["on"] != false)
        }

        /** 按的那顆標成做完，結果放在這一則下面。 */
        private fun XlMessage.actionDone(value: Map<*, *>): XlMessage {
            val extra = value.map("extra")
            val acts = more().map("acts").mapValues { (_, act) ->
                val old = act as? Map<*, *> ?: return@mapValues act
                if (old["id"] == extra["id"]) old + ("state" to (extra["state"] ?: "done")) else old
            }
            return put("acts" to acts, "result" to mapOf("text" to value["text"], "actions" to value["actions"]))
        }
    }
}

internal fun Map<*, *>.list(name: String): List<*> = this[name] as? List<*> ?: emptyList<Any>()

private fun Map<*, *>.map(name: String): Json =
    (this[name] as? Map<*, *>).orEmpty().entries.associate { it.key.toString() to it.value }

/** [XlMessage.extra] 解開；壞掉就當沒有，文字照樣看得到。 */
fun XlMessage.more(): Json = if (extra == "{}") emptyMap() else try {
    JSONObjectUtils.parse(extra)
} catch (_: java.text.ParseException) { emptyMap() }

private fun XlMessage.extra(held: Map<String, Any?>): XlMessage {
    val kept = held.filterValues { it != null && it != false && !(it is Collection<*> && it.isEmpty()) && !(it is Map<*, *> && it.isEmpty()) }
    return copy(extra = if (kept.isEmpty()) "{}" else JSONObjectUtils.toJSONString(kept))
}

/** 換掉 extra 裡的幾項；給 null 就是拿掉。 */
fun XlMessage.put(vararg pairs: Pair<String, Any?>): XlMessage = extra(more() + pairs)

/** [who]（`me` 或 `her`）按上或收回一個表情。 */
fun XlMessage.reacted(who: String, emoji: String, on: Boolean): XlMessage {
    val reacts = more().map("reacts")
    val had = reacts.list(who).filter { it != emoji }
    return put("reacts" to (reacts + (who to if (on) had + emoji else had)).filterValues { (it as? List<*>)?.isNotEmpty() == true })
}

/** 這一則上的 [token] 那顆按到哪了；[id] 重送時不換。[value] 是選了或填了什麼。 */
fun XlMessage.acted(token: String, id: String, state: String, at: Long, value: String? = null): XlMessage =
    put("acts" to more().map("acts") + (token to mapOf("id" to id, "state" to state, "at" to at) + listOfNotNull(value?.let { "value" to it })))

/** 用一句話講這一則是什麼（通知、引用）：有字用字，只有檔案或地點就講是什麼。 */
fun XlMessage.gist(): String = text.ifEmpty {
    val more = more()
    val files = more.list("files").filterIsInstance<Map<*, *>>().joinToString(" ") {
        when (it["kind"]) {
            "image", "chart" -> "[圖片]"
            "voice" -> "[語音]"
            else -> "[檔案] ${it["name"] ?: ""}".trimEnd()
        }
    }
    files.ifEmpty { (more.map("map")["label"] as? String)?.let { "[地圖] $it" } ?: "" }
}
