package app.buddy.phone

import android.content.Context
import android.content.SharedPreferences
import android.util.Base64
import androidx.core.content.edit
import com.google.crypto.tink.Aead
import com.google.crypto.tink.integration.android.AndroidKeystore
import com.nimbusds.jose.util.JSONObjectUtils
import java.text.ParseException
import java.util.UUID

/** 把長期金鑰包起來再存。包金鑰的那一把在 Android Keystore 裡，拿不出來。 */
interface XlVault {
    fun wrap(key: ByteArray): ByteArray
    fun unwrap(box: ByteArray): ByteArray
    fun forget()
}

class KeystoreVault : XlVault {
    private val aead: Aead
        get() {
            if (!AndroidKeystore.hasKey(ALIAS)) AndroidKeystore.generateNewAes256GcmKey(ALIAS)
            return AndroidKeystore.getAead(ALIAS)
        }

    override fun wrap(key: ByteArray): ByteArray = aead.encrypt(key, AAD)
    override fun unwrap(box: ByteArray): ByteArray = aead.decrypt(box, AAD)
    override fun forget() = AndroidKeystore.deleteKey(ALIAS)

    private companion object {
        const val ALIAS = "buddy-link"
        val AAD = "buddy-link-key".toByteArray()
    }
}

/**
 * 配對和位置。位置（[lastSeq]）在訊息存好之後才寫，所以中途被關掉最多是重收一次，用 key 去重。
 */
class XlConfig(context: Context, private val vault: XlVault) {
    private val prefs: SharedPreferences = context.getSharedPreferences("link", Context.MODE_PRIVATE)
    @Volatile private var opened: ByteArray? = null

    /** 首次開啟產生並留著，同一次配對重送時電腦認得出是同一支。 */
    val install: String
        get() = prefs.getString("install", null)
            ?: UUID.randomUUID().toString().also { prefs.edit(commit = true) { putString("install", it) } }

    val deviceId: String? get() = prefs.getString("device", null)
    val name: String get() = prefs.getString("name", "").orEmpty()
    val address: String get() = prefs.getString("address", "").orEmpty()
    var addressN: Long by LongPref("address_n")
        private set
    var box: String
        get() = prefs.getString("box", "").orEmpty()
        private set(value) = prefs.edit { putString("box", value) }
    var gen: Int
        get() = prefs.getInt("gen", 0)
        private set(value) = prefs.edit { putInt("gen", value) }
    var lastSeq: Long by LongPref("last_seq")
    var read: Long by LongPref("read")
    var ackedUpto: Long by LongPref("acked_upto")
    var ackedRead: Long by LongPref("acked_read")
    var lastContact: Long by LongPref("last_contact")
    /** 按「同意」和打開工作模式前先解鎖手機。 */
    var askUnlock: Boolean
        get() = prefs.getBoolean("ask_unlock", true)
        set(value) = prefs.edit { putBoolean("ask_unlock", value) }

    var alwaysOn: Boolean
        get() = prefs.getBoolean("always_on", false)
        set(value) = prefs.edit(commit = true) { putBoolean("always_on", value) }

    /** TA浮在別的 App 上。 */
    var floating: Boolean
        get() = prefs.getBoolean("floating", false)
        set(value) = prefs.edit(commit = true) { putBoolean("floating", value) }

    /** 「今天先藏起來」：到這個時候（毫秒）才再出來。 */
    var floatAt: Long by LongPref("float_at")

    /** App 關掉後還要留著服務：一直連著，或TA浮著。 */
    val stays: Boolean get() = alwaysOn || floating

    /** 「現在別吵我」到什麼時候（秒）。過了就不算。 */
    var quietUntil: Long by LongPref("quiet_until")
    val quiet: Boolean get() = System.currentTimeMillis() / 1000 < quietUntil

    // ---- 手機上的事給不給TA知道 ----

    /** 「先不要讓TA看我的手機」：四樣都停，這段時間的也不補。 */
    var phonePaused: Boolean
        get() = prefs.getBoolean("phone_paused", false)
        set(value) = prefs.edit(commit = true) { putBoolean("phone_paused", value) }

    /** 他挑的不要給TA看的 App（通知和使用時間都不送）。 */
    var phoneSkip: Set<String>
        get() = prefs.getStringSet("phone_skip", null).orEmpty().toSet()
        set(value) = prefs.edit(commit = true) { putStringSet("phone_skip", value) }

    /** 通知讀到哪個時間（毫秒）：手機重開後，還掛著的那幾則不再送一次。 */
    var noticeUpto: Long by LongPref("notice_upto")
    var usage: XlUsage.State
        get() = XlUsage.State.of(prefs.getString("usage", null))
        set(value) = prefs.edit { putString("usage", value.text()) }

    /** 電腦上次回的 `status`。沒問過或舊電腦就是少幾欄。 */
    var about: Json
        get() = try { JSONObjectUtils.parse(prefs.getString("about", null) ?: "{}") } catch (_: ParseException) { emptyMap() }
        set(value) = prefs.edit { putString("about", JSONObjectUtils.toJSONString(value)) }

    /** 電腦有的功能；舊電腦是空的，畫面就不放那些入口。 */
    val caps: Set<String> get() = (about["caps"] as? List<*>).orEmpty().filterIsInstance<String>().toSet()

    /** TA現在在做的那句，給常駐通知用。TA睡了、不方便說時電腦給空的。 */
    val her: String
        get() {
            val now = about["her"] as? Map<*, *> ?: return ""
            return listOf("say", "doing").firstNotNullOfOrNull { (now[it] as? String)?.ifBlank { null } }.orEmpty()
        }

    /** 系統通知、TA的日常看到哪一則（房間 → key）。 */
    val seen: Map<String, String>
        get() = ROOMS.mapNotNull { room -> prefs.getString("seen_$room", null)?.let { room to it } }.toMap()

    fun see(room: String, key: String) { if (room in ROOMS) prefs.edit { putString("seen_$room", key) } }

    /** 上次告訴TA「打開 App」的時間。 */
    var toldOpen: Long by LongPref("told_open")

    /** 解不開時（換手機還原、系統清掉 Keystore）當作沒有金鑰，要重新配對。 */
    val key: ByteArray?
        get() = opened ?: prefs.getString("key", null)?.let {
            try { vault.unwrap(Base64.decode(it, Base64.NO_WRAP)) } catch (_: Exception) { null }
        }?.also { opened = it }

    fun pair(deviceId: String, key: ByteArray, name: String, address: String, box: String, lastSeq: Long) {
        val wrapped = Base64.encodeToString(vault.wrap(key), Base64.NO_WRAP)
        prefs.edit(commit = true) {
            putString("device", deviceId)
            putString("key", wrapped)
            putString("name", name)
            putString("address", address)
            putLong("address_n", 0)
        }
        opened = key
        newBox(box, lastSeq, read = lastSeq)
    }

    /** 收件匣換了一個：順序重新算，舊的訊息留在前一代。 */
    fun newBox(box: String, lastSeq: Long, read: Long = 0) = prefs.edit(commit = true) {
        putString("box", box)
        putInt("gen", gen + 1)
        putLong("last_seq", lastSeq)
        putLong("read", read)
        putLong("acked_upto", 0)
        putLong("acked_read", 0)
    }

    /** 號碼只增不減：電腦說的和通知裡讀到的同時來，舊的蓋不掉新的。 */
    @Synchronized fun move(url: String, n: Long) {
        if (n <= addressN) return
        prefs.edit(commit = true) {
            putString("address", url)
            putLong("address_n", n)
        }
    }

    /** 「一直連著」是他對這支手機的選擇，重新配對後照舊。 */
    fun unpair() {
        prefs.edit(commit = true) {
            for (name in listOf("device", "key", "name", "address", "address_n", "box", "last_seq", "read",
                "acked_upto", "acked_read", "last_contact", "about", "told_open", "quiet_until", "notice_upto", "usage")) remove(name)
        }
        opened = null
        runCatching { vault.forget() }
    }

    companion object {
        private val ROOMS = listOf(XlMessage.SYSTEM, XlMessage.DAILY)

        /** 配對來的名字；還沒配對是空的。 */
        fun herName(context: Context): String = context.getSharedPreferences("link", Context.MODE_PRIVATE).getString("name", "").orEmpty()

        private fun look(context: Context) = context.getSharedPreferences("look", Context.MODE_PRIVATE)

        /** 畫面用的角色，通知跟著用。 */
        fun character(context: Context): String = look(context).getString("character", null) ?: "whale-girl"
        fun setCharacter(context: Context, id: String) = look(context).edit { putString("character", id) }
    }

    private inner class LongPref(private val name: String) {
        operator fun getValue(owner: Any?, property: Any?): Long = prefs.getLong(name, 0)
        operator fun setValue(owner: Any?, property: Any?, value: Long) = prefs.edit { putLong(name, value) }
    }
}
