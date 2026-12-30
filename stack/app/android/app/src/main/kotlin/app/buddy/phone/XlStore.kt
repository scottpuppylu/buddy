package app.buddy.phone

import android.content.Context
import androidx.room.ColumnInfo
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Entity
import androidx.room.Index
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.PrimaryKey
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.Transaction
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase

/**
 * 畫面上看過的一則訊息。手機只存這個，別的都不存。
 *
 * 排序用 [gen]、[pos]、[id]：[gen] 是電腦收件匣的代數（收件匣重建或重新配對就加一），[pos] 是那一代裡的順序；
 * 還沒送到的放在 [PENDING] 代，永遠在最下面。
 */
@Entity(tableName = "message", indices = [Index("key", unique = true), Index("gen", "pos", "id")])
data class XlMessage(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val key: String,
    val gen: Int,
    val pos: Long,
    val seq: Long? = null,
    val role: String,
    val kind: String,
    val text: String,
    val at: Long,
    val send: Int = STORED,
    val why: String? = null,
    val label: String? = null,
    val token: String? = null,
    val approval: Int = OPEN,
    /** 之後的種類也先照存；現在只有 `message` 會成為一列，其他種類只改別列。 */
    @ColumnInfo(defaultValue = "message") val type: String = MESSAGE,
    @ColumnInfo(defaultValue = CHAT) val room: String = CHAT,
    /** 其他東西（引用、檔案、按鈕、卡片、表情……）的 JSON。加新欄位不用再搬資料庫。 */
    @ColumnInfo(defaultValue = "{}") val extra: String = "{}",
) {
    companion object {
        const val PENDING = Int.MAX_VALUE
        const val STORED = 0
        const val WAITING = 1
        const val FAILED = 2
        const val OPEN = 0
        const val APPROVED = 1
        const val EXPIRED = 2
        const val MESSAGE = "message"
        const val CHAT = "chat"
        const val SYSTEM = "system"
        const val DAILY = "daily"
    }
}

@Dao
interface XlMessages {
    @Query("SELECT * FROM message WHERE room = :room ORDER BY gen DESC, pos DESC, id DESC LIMIT :limit")
    suspend fun newest(limit: Int, room: String = XlMessage.CHAT): List<XlMessage>

    @Query("SELECT * FROM message WHERE `key` = :key")
    suspend fun find(key: String): XlMessage?

    @Query("SELECT * FROM message WHERE send = ${XlMessage.WAITING} ORDER BY id LIMIT 1")
    suspend fun firstWaiting(): XlMessage?

    /** 還沒看過的TA的訊息，舊到新。系統通知和TA的日常另外放，不算在這裡。 */
    @Query(
        "SELECT * FROM (SELECT * FROM message WHERE gen = :gen AND pos > :read AND role = 'her' AND room = 'chat' " +
            "ORDER BY pos DESC, id DESC LIMIT :limit) ORDER BY pos, id",
    )
    suspend fun unread(gen: Int, read: Long, limit: Int): List<XlMessage>

    @Insert
    suspend fun insert(message: XlMessage)

    @Query("UPDATE message SET gen = :gen, pos = :pos, seq = :seq, send = 0, why = NULL WHERE `key` = :key")
    suspend fun delivered(key: String, gen: Int, pos: Long, seq: Long?)

    /** 只改還沒送到的：同一則剛好從 events 回來時，不會被改回失敗。 */
    @Query("UPDATE message SET send = :send, why = :why WHERE `key` = :key AND send != 0")
    suspend fun setSend(key: String, send: Int, why: String?)

    @Query("DELETE FROM message WHERE `key` = :key AND send = ${XlMessage.FAILED}")
    suspend fun discard(key: String)

    @Query("UPDATE message SET approval = :state WHERE `key` = :key")
    suspend fun setApproval(key: String, state: Int)

    @Query("UPDATE message SET kind = :kind, seq = :seq, text = :text, label = :label, token = :token, approval = :approval, " +
        "extra = :extra WHERE `key` = :key")
    suspend fun rewrite(key: String, kind: String, seq: Long?, text: String, label: String?, token: String?, approval: Int, extra: String)

    /** 改 [key] 那一則；已經不在手機上就算了。 */
    @Transaction
    suspend fun change(key: String, edit: (XlMessage) -> XlMessage) {
        val old = find(key) ?: return
        val new = edit(old)
        if (new != old) rewrite(key, new.kind, new.seq, new.text, new.label, new.token, new.approval, new.extra)
    }

    @Query("DELETE FROM message WHERE `key` = :key")
    suspend fun retract(key: String)

    /** 有幾則還用得到這個檔案。 */
    @Query("SELECT COUNT(*) FROM message WHERE extra LIKE '%' || :sha256 || '%'")
    suspend fun mentions(sha256: String): Int

    @Query("DELETE FROM message")
    suspend fun clear()

    /** 整批存好才算收到。同一個 key 已經有了就不多一則，回傳真的新增的。改別則的事件照順序套上去。 */
    @Transaction
    suspend fun receive(items: List<XlItem>): List<XlMessage> {
        val fresh = linkedMapOf<String, XlMessage>()
        for (item in items) {
            when (item) {
                is XlItem.Row -> {
                    val row = item.message
                    val old = find(row.key)
                    when {
                        old == null -> { insert(row); fresh[row.key] = row }
                        old.send != XlMessage.STORED -> delivered(row.key, row.gen, row.pos, row.seq)
                    }
                }
                is XlItem.Edit -> change(item.ref, item.edit)
                is XlItem.Retract -> { retract(item.ref); fresh.remove(item.ref) }
                is XlItem.View, is XlItem.Presence, XlItem.Skip -> Unit
            }
        }
        return fresh.values.toList()
    }
}

/**
 * 手機端擋下的次數：只有類型、次數、最後時間，沒有內容也沒有網址。
 *
 * [batch] 是空字串的那幾列還在累積；要送時整批換上一個編號，之後新增的又從空字串算起。
 * 重送、重開 App 都還是同一批同一個編號，電腦說收到那個編號才刪。
 */
@Entity(tableName = "guard", primaryKeys = ["batch", "kind"])
data class XlGuard(val batch: String, val kind: String, val count: Int, val at: Long) {
    companion object {
        /** 電腦回的內容解不開，或缺了一定要有的欄位。 */
        const val RESPONSE = "bad_response"
        /** 掃到或貼上的不是能用的配對連結。 */
        const val PAIR_LINK = "bad_pair_link"
        /** 換網址的連結解不開、不合格或過期。 */
        const val ADDRESS_LINK = "bad_addr_link"
        /** 收到的一則格式不對，跳過了。 */
        const val ITEM = "bad_item"
        /** 通知裡的驗證碼，送出前遮掉了幾串。 */
        const val NOTICE_CODE = "notice_code"
        val KINDS = listOf(RESPONSE, PAIR_LINK, ADDRESS_LINK, ITEM, NOTICE_CODE)
        const val MAX = 100_000
    }
}

@Dao
interface XlGuards {
    @Query("SELECT * FROM guard")
    suspend fun all(): List<XlGuard>

    @Query("UPDATE guard SET count = MIN(count + :count, ${XlGuard.MAX}), at = :at WHERE batch = '' AND kind = :kind")
    suspend fun more(kind: String, count: Int, at: Long): Int

    @Insert
    suspend fun insert(guard: XlGuard)

    @Transaction
    suspend fun note(kind: String, count: Int, at: Long) {
        if (more(kind, count, at) == 0) insert(XlGuard("", kind, count.coerceAtMost(XlGuard.MAX), at))
    }

    @Query("SELECT * FROM guard WHERE batch != ''")
    suspend fun sealed(): List<XlGuard>

    @Query("UPDATE guard SET batch = :id WHERE batch = ''")
    suspend fun seal(id: String)

    /** 要送的那一批。上一批還沒確認就給同一批，沒有就把累積的封成一批；都沒有是空的。 */
    @Transaction
    suspend fun batch(newId: String): List<XlGuard> = sealed().ifEmpty { seal(newId); sealed() }

    @Query("DELETE FROM guard WHERE batch = :id AND batch != ''")
    suspend fun done(id: String)
}

/**
 * 他對TA做的一件事（摸TA、陪TA玩、叫TA出來、聽TA的語音……），還沒送到電腦的。
 *
 * [id] 就是送出去的那個 id：斷線、關 App、重開都用同一個再送，電腦不會記兩次。送到就刪。
 */
@Entity(tableName = "deed")
data class XlDeed(@PrimaryKey val id: String, val path: String, val body: String, val at: Long) {
    companion object {
        /** 一直連不上時最多留這麼多，擠掉最舊的。 */
        const val MOST = 500
    }
}

@Dao
interface XlDeeds {
    @Insert(onConflict = OnConflictStrategy.IGNORE)
    suspend fun insert(deed: XlDeed)

    @Query("SELECT * FROM deed ORDER BY at, rowid LIMIT 1")
    suspend fun first(): XlDeed?

    @Query("DELETE FROM deed WHERE id = :id")
    suspend fun done(id: String)

    @Query("DELETE FROM deed WHERE id NOT IN (SELECT id FROM deed ORDER BY at DESC, rowid DESC LIMIT ${XlDeed.MOST})")
    suspend fun trim()

    @Query("DELETE FROM deed")
    suspend fun clear()

    @Transaction
    suspend fun keep(deed: XlDeed) { insert(deed); trim() }
}

@Database(entities = [XlMessage::class, XlGuard::class, XlDeed::class], version = 4, exportSchema = false)
abstract class XlDatabase : RoomDatabase() {
    abstract fun messages(): XlMessages
    abstract fun guards(): XlGuards
    abstract fun deeds(): XlDeeds

    companion object {
        fun open(context: Context): XlDatabase =
            Room.databaseBuilder(context, XlDatabase::class.java, "buddy.db").addMigrations(GUARD, KINDS, DEEDS).build()

        /** 0.1.0 的資料庫沒有被擋紀錄；訊息原樣留著。 */
        private val GUARD = object : Migration(1, 2) {
            override fun migrate(db: SupportSQLiteDatabase) = db.execSQL("CREATE TABLE IF NOT EXISTS `guard` (" +
                "`batch` TEXT NOT NULL, `kind` TEXT NOT NULL, `count` INTEGER NOT NULL, `at` INTEGER NOT NULL, " +
                "PRIMARY KEY(`batch`, `kind`))")
        }

        /** 0.5.0 以前沒送到的互動只在記憶體，沒有舊資料要搬。 */
        private val DEEDS = object : Migration(3, 4) {
            override fun migrate(db: SupportSQLiteDatabase) = db.execSQL("CREATE TABLE IF NOT EXISTS `deed` (" +
                "`id` TEXT NOT NULL, `path` TEXT NOT NULL, `body` TEXT NOT NULL, `at` INTEGER NOT NULL, PRIMARY KEY(`id`))")
        }

        /** 0.1.x 的訊息都是聊天，補上預設值，一則都不動。 */
        private val KINDS = object : Migration(2, 3) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL("ALTER TABLE `message` ADD COLUMN `type` TEXT NOT NULL DEFAULT 'message'")
                db.execSQL("ALTER TABLE `message` ADD COLUMN `room` TEXT NOT NULL DEFAULT 'chat'")
                db.execSQL("ALTER TABLE `message` ADD COLUMN `extra` TEXT NOT NULL DEFAULT '{}'")
            }
        }
    }
}
