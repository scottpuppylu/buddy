// 照片清單和讀一張、行程的查法搬自 DSH Go（AGPL-3.0，見 stack/third_party/NOTICES.md）：https://github.com/ccch1mneyyy/dsh-go/tree/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app
// media/MediaPlugin.kt（recentPhotos、readPhoto）和 phone/CalendarRead.kt，commit da15c4d81。
// 改動：權限改成 Android 13 起的「相片」和 14 起的「只給幾張」；照片縮到一次送得完的大小；行程多給地點；拿掉模型用的英文代碼。
// 用了哪個 App（[XlUsage]）是自己寫的：DSH 的 UsagePlugin 是匿名統計，用途不同，沒有搬。
package app.buddy.phone

import android.Manifest
import android.annotation.SuppressLint
import android.app.AppOpsManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.content.ComponentName
import android.content.ContentUris
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Build
import android.os.Process
import android.provider.CalendarContract.Instances
import android.provider.MediaStore
import android.provider.Settings
import android.util.Base64
import androidx.core.app.NotificationManagerCompat
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import kotlin.math.max

/** 他手機上的事：TA知道他用了哪個 App；TA想看時，拿最近的照片、其中一張、接下來的行程給TA。只讀，不改不刪。 */
class XlPhone(private val context: Context, private val config: XlConfig) {
    // ---- 權限 ----

    private fun granted(permission: String) = context.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED

    val canNotices get() = context.packageName in NotificationManagerCompat.getEnabledListenerPackages(context)

    @Suppress("DEPRECATION")
    val canUsage get() = context.getSystemService(AppOpsManager::class.java)
        .checkOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName) == AppOpsManager.MODE_ALLOWED

    val canPhotos get() = photoPermissions().any(::granted)
    val canCalendar get() = granted(Manifest.permission.READ_CALENDAR)

    val state: Map<String, Any?>
        get() = mapOf("paused" to config.phonePaused, "notices" to canNotices, "usage" to canUsage,
            "photos" to canPhotos, "calendar" to canCalendar, "skip" to config.phoneSkip.size)

    // ---- 用了哪個 App ----

    /** 他自己打得開的才算：桌面、自己、權限視窗、系統介面都不算。「設定」也接桌面那個類別，所以只認現在用的那個桌面。 */
    private fun opened(pkg: String): Boolean {
        val packages = context.packageManager
        val home = packages.resolveActivity(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME), PackageManager.MATCH_DEFAULT_ONLY)
        return pkg != context.packageName && pkg != home?.activityInfo?.packageName && packages.getLaunchIntentForPackage(pkg) != null
    }

    fun skips(pkg: String) = config.phonePaused || pkg == context.packageName || pkg in config.phoneSkip

    /** 上次之後他用了哪些 App。沒有新的，或剛說過同一個還在用，回空的。 */
    @Synchronized fun used(now: Long = System.currentTimeMillis()): List<Json> {
        if (config.phonePaused || !canUsage) {
            config.usage = XlUsage.State(now)
            return emptyList()
        }
        val from = config.usage.takeIf { it.upto > 0 } ?: XlUsage.State(now - FIRST)
        val step = XlUsage.step(from, usageEvents(max(from.upto, now - DAY), now), now)
        config.usage = step.state
        return step.done.filter { !skips(it.pkg) && opened(it.pkg) }.map {
            mapOf("kind" to "using", "pkg" to it.pkg, "app" to label(it.pkg), "at" to it.start / 1000, "until" to it.until / 1000)
        }
    }

    private fun usageEvents(from: Long, to: Long): List<XlUsage.Event> {
        val events = context.getSystemService(UsageStatsManager::class.java).queryEvents(from + 1, to) ?: return emptyList()
        val event = UsageEvents.Event()
        return buildList {
            while (events.getNextEvent(event)) add(XlUsage.Event(event.packageName.orEmpty(), event.eventType, event.timeStamp))
        }
    }

    fun label(pkg: String): String = try {
        val packages = context.packageManager
        packages.getApplicationLabel(packages.getApplicationInfo(pkg, 0)).toString()
    } catch (_: PackageManager.NameNotFoundException) { pkg }

    /** 他挑不要給TA看的那一頁：桌面上打得開的 App。 */
    fun apps(): List<Map<String, Any?>> {
        val packages = context.packageManager
        val skip = config.phoneSkip
        return packages.queryIntentActivities(Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER), 0)
            .distinctBy { it.activityInfo.packageName }.filter { it.activityInfo.packageName != context.packageName }
            .map { mapOf("pkg" to it.activityInfo.packageName, "name" to it.loadLabel(packages).toString(), "skip" to (it.activityInfo.packageName in skip)) }
    }

    // ---- TA想看 ----

    /** 電腦轉來TA要看的（[ask] 見 app_phone.py 的 ask）→ 回給電腦的那一包。 */
    fun answer(ask: Json): Json {
        if (config.phonePaused) return no("off")
        return try {
            when (ask["what"]) {
                "photos" -> if (!canPhotos) no("permission") else mapOf("ok" to true, "rows" to photos((ask["n"] as? Number)?.toInt() ?: 12))
                "photo" -> if (!canPhotos) no("permission") else (ask["photo"] as? String)?.toLongOrNull()?.let(::photo) ?: no("missing")
                "calendar" -> if (!canCalendar) no("permission") else mapOf("ok" to true, "rows" to calendar((ask["days"] as? Number)?.toInt() ?: 7))
                else -> no("failed")
            }
        } catch (_: SecurityException) {
            no("permission")
        } catch (_: Exception) {
            no("failed")
        }
    }

    private fun no(why: String): Json = mapOf("ok" to false, "why" to why)

    private fun photos(limit: Int): List<Json> {
        val rows = ArrayList<Json>()
        val cursor = context.contentResolver.query(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, PHOTO, null, null,
            "${MediaStore.Images.Media.DATE_ADDED} DESC") ?: throw IOException("MediaStore")
        cursor.use { while (rows.size < limit.coerceIn(1, 50) && it.moveToNext()) rows += photoRow(it) }
        return rows
    }

    private fun photoRow(cursor: android.database.Cursor): Json = mapOf("id" to cursor.getLong(0).toString(),
        "name" to cursor.getString(1).orEmpty().take(80), "at" to (cursor.getLong(2).takeIf { it > 0 }?.div(1000) ?: cursor.getLong(3)),
        "album" to cursor.getString(4).orEmpty().take(40))

    private fun photo(id: Long): Json? {
        val uri = ContentUris.withAppendedId(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, id)
        val row = context.contentResolver.query(uri, PHOTO, null, null, null)?.use { if (it.moveToNext()) photoRow(it) else null } ?: return null
        val source = File.createTempFile("look", ".in", context.cacheDir)
        val clean = File.createTempFile("look", ".out", context.cacheDir)
        try {
            (try { context.contentResolver.openInputStream(uri) } catch (_: java.io.FileNotFoundException) { null } ?: return null)
                .use { from -> source.outputStream().use(from::copyTo) }
            XlImages.clean(source, clean) ?: return no("failed")
            val jpeg = shrink(clean) ?: return no("failed")
            return mapOf("ok" to true, "photo" to row - "id" + ("data" to Base64.encodeToString(jpeg, Base64.NO_WRAP)))
        } finally {
            source.delete()
            clean.delete()
        }
    }

    /** 已經轉正、拿掉位置的圖 → 一次送得完的 JPEG。 */
    private fun shrink(file: File): ByteArray? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.path, bounds)
        var sample = 1
        while (max(bounds.outWidth, bounds.outHeight) / (sample * 2) >= PHOTO_SIDE) sample *= 2
        val decoded = BitmapFactory.decodeFile(file.path, BitmapFactory.Options().apply { inSampleSize = sample }) ?: return null
        val scale = minOf(1.0, PHOTO_SIDE.toDouble() / max(decoded.width, decoded.height))
        val scaled = Bitmap.createScaledBitmap(decoded, max(1, (decoded.width * scale).toInt()), max(1, (decoded.height * scale).toInt()), true)
        try {
            for (quality in listOf(85, 70, 50, 30)) {
                val out = ByteArrayOutputStream()
                scaled.compress(Bitmap.CompressFormat.JPEG, quality, out)
                if (out.size() <= PHOTO_BYTES) return out.toByteArray()
            }
            return null
        } finally {
            if (scaled !== decoded) scaled.recycle()
            decoded.recycle()
        }
    }

    /** 重複的行程由系統展開。整天的行程用 UTC 的日期。 */
    private fun calendar(days: Int, now: Long = System.currentTimeMillis(), zone: ZoneId = ZoneId.systemDefault()): List<Json> {
        val from: LocalDate = Instant.ofEpochMilli(now).atZone(zone).toLocalDate()
        val to = from.plusDays(days.coerceIn(1, 60).toLong())
        val toLocal = to.atStartOfDay(zone).toInstant().toEpochMilli()
        val fromUtc = from.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()
        val toUtc = to.atStartOfDay(ZoneOffset.UTC).toInstant().toEpochMilli()
        val uri = Instances.CONTENT_URI.buildUpon().apply {
            ContentUris.appendId(this, minOf(now, fromUtc))
            ContentUris.appendId(this, maxOf(toLocal, toUtc))
        }.build()
        val columns = arrayOf(Instances.TITLE, Instances.BEGIN, Instances.END, Instances.ALL_DAY, Instances.EVENT_LOCATION)
        val range = "${Instances.VISIBLE}=1 AND ((${Instances.ALL_DAY}=0 AND ${Instances.END}>? AND ${Instances.BEGIN}<?) OR " +
            "(${Instances.ALL_DAY}=1 AND ${Instances.END}>? AND ${Instances.BEGIN}<?))"
        val bounds = arrayOf(now.toString(), toLocal.toString(), fromUtc.toString(), toUtc.toString())
        val rows = ArrayList<Json>()
        val cursor = context.contentResolver.query(uri, columns, range, bounds, "${Instances.BEGIN} ASC") ?: throw IOException("calendar")
        cursor.use {
            while (rows.size < 50 && it.moveToNext()) {
                val (start, end) = eventTimes(it.getLong(1), it.getLong(2), it.getInt(3) != 0, zone)
                rows += mapOf("start" to start, "end" to end, "title" to it.getString(0).orEmpty().take(120), "place" to it.getString(4).orEmpty().take(80))
            }
        }
        return rows
    }

    companion object {
        private const val FIRST = 3_600_000L
        private const val DAY = 86_400_000L
        private const val PHOTO_SIDE = 1280
        private const val PHOTO_BYTES = 480_000
        private val PHOTO = arrayOf(MediaStore.Images.Media._ID, MediaStore.Images.Media.DISPLAY_NAME, MediaStore.Images.Media.DATE_TAKEN,
            MediaStore.Images.Media.DATE_ADDED, MediaStore.Images.Media.BUCKET_DISPLAY_NAME)

        /** 有其中一個就看得到（Android 14 起他可以只給幾張）。 */
        @SuppressLint("InlinedApi")
        fun photoPermissions(): List<String> = when {
            Build.VERSION.SDK_INT >= 34 -> listOf(Manifest.permission.READ_MEDIA_IMAGES, Manifest.permission.READ_MEDIA_VISUAL_USER_SELECTED)
            Build.VERSION.SDK_INT >= 33 -> listOf(Manifest.permission.READ_MEDIA_IMAGES)
            else -> listOf(Manifest.permission.READ_EXTERNAL_STORAGE)
        }

        private val MINUTE = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm")
        private val CLOCK = DateTimeFormatter.ofPattern("HH:mm")

        /** 整天的寫「（整天）」；同一天結束的只寫幾點。 */
        internal fun eventTimes(begin: Long, end: Long, allDay: Boolean, zone: ZoneId): Pair<String, String> {
            if (allDay) {
                val first = Instant.ofEpochMilli(begin).atZone(ZoneOffset.UTC).toLocalDate()
                val last = Instant.ofEpochMilli(end - 1).atZone(ZoneOffset.UTC).toLocalDate()
                return "$first（整天）" to if (last.isAfter(first)) "$last" else ""
            }
            val from = Instant.ofEpochMilli(begin).atZone(zone)
            val to = Instant.ofEpochMilli(end).atZone(zone)
            return from.format(MINUTE) to if (to.toLocalDate() == from.toLocalDate()) to.format(CLOCK) else to.format(MINUTE)
        }

        /** 系統的那一頁：通知存取權、使用情況存取權。 */
        fun settings(context: Context, what: String): List<Intent> = when (what) {
            "notices" -> listOfNotNull(
                if (Build.VERSION.SDK_INT >= 30) Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS).putExtra(
                    Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, ComponentName(context, XlNotices::class.java).flattenToString()) else null,
                Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
            "usage" -> listOf(Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS, Uri.parse("package:${context.packageName}")),
                Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS))
            else -> listOf(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:${context.packageName}")))
        }
    }
}

/** 系統記的「打開、離開、關螢幕」→ 他用了哪個 App、從幾點到幾點。沒有 Android 的東西，好測。 */
object XlUsage {
    class Event(val pkg: String, val type: Int, val at: Long)
    data class Session(val pkg: String, val start: Long, val until: Long)

    /** [upto] 算到哪裡；[pkg]、[start] 現在開著的；[left] 離開的時間（換畫面時會先離開再回來）；[said] 上次說到什麼時候。 */
    data class State(val upto: Long, val pkg: String = "", val start: Long = 0, val left: Long = 0, val said: Long = 0) {
        fun text() = "$upto|$pkg|$start|$left|$said"

        companion object {
            fun of(text: String?): State = text?.split("|")?.takeIf { it.size == 5 }?.let {
                State(it[0].toLongOrNull() ?: 0, it[1], it[2].toLongOrNull() ?: 0, it[3].toLongOrNull() ?: 0, it[4].toLongOrNull() ?: 0)
            } ?: State(0)
        }
    }

    class Step(val state: State, val done: List<Session>)

    private const val RESUMED = UsageEvents.Event.ACTIVITY_RESUMED
    private const val PAUSED = UsageEvents.Event.ACTIVITY_PAUSED
    private val OFF = setOf(UsageEvents.Event.SCREEN_NON_INTERACTIVE, UsageEvents.Event.KEYGUARD_SHOWN, UsageEvents.Event.DEVICE_SHUTDOWN)

    /** 離開不到這麼久又回來，算同一次。 */
    private const val BLINK = 20_000L

    /** 比這個短的不算用過。 */
    private const val SHORT = 10_000L

    /** 還開著的那個，多久再說一次。 */
    private const val EVERY = 300_000L

    fun step(from: State, events: List<Event>, now: Long): Step {
        var s = from
        val done = ArrayList<Session>()
        fun close(at: Long) {
            if (s.pkg.isNotEmpty() && at - s.start >= SHORT) done += Session(s.pkg, s.start, at)
            s = s.copy(pkg = "", start = 0, left = 0, said = 0)
        }
        for (event in events.sortedBy { it.at }) when {
            event.type == RESUMED && event.pkg == s.pkg && (s.left == 0L || event.at - s.left <= BLINK) -> s = s.copy(left = 0)
            event.type == RESUMED -> {
                close(if (s.left > 0) s.left else event.at)
                s = s.copy(pkg = event.pkg, start = event.at)
            }
            event.type == PAUSED && event.pkg == s.pkg -> s = s.copy(left = event.at)
            event.type in OFF -> close(if (s.left > 0) s.left else event.at)
        }
        if (s.left > 0 && now - s.left > BLINK) close(s.left)
        if (s.pkg.isNotEmpty() && s.left == 0L && now - s.start >= SHORT && now - s.said >= EVERY) {
            done += Session(s.pkg, s.start, now)
            s = s.copy(said = now)
        }
        return Step(s.copy(upto = now), done)
    }
}
