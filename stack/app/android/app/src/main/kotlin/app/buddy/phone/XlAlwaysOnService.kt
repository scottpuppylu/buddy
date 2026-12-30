// SPDX-FileCopyrightText: 2026 CikeSeven
// SPDX-License-Identifier: MIT
// 服務本體搬自 DSH Go（AGPL-3.0）：https://github.com/ccch1mneyyy/dsh-Go
// app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/companion/CompanionAlwaysOnService.kt，commit b3922cc8。
// 被系統關掉後的重啟改自 ntfy-android（Apache-2.0，Copyright Philipp C. Heckel）：
// https://github.com/binwiederhier/ntfy-android SubscriberService.kt、SubscriberServiceManager.kt，
// commit 63fc4c2114e15bb8b069cda166ff2d267a556e09。授權見 stack/third_party/NOTICES.md。
// 改動：拿掉模型引擎、通知列回覆和畫面監看；服務只負責讓 XlLink 一直連著。
package app.buddy.phone

import android.app.AlarmManager
import android.app.ForegroundServiceStartNotAllowedException
import android.app.Notification
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import androidx.core.content.ContextCompat
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import app.buddy.phone.pet.XlFloat
import java.io.IOException
import java.util.concurrent.TimeUnit

/** App 關掉後還留著的前景服務：「一直連著」，或TA浮在別的 App 上。都沒開就不在。 */
class XlAlwaysOnService : Service(), XlLink.Listener {
    private var wakeLock: PowerManager.WakeLock? = null
    private var shown: Pair<XlStatus, String>? = null
    private lateinit var link: XlLink

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        link = XlLink.get(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // startForegroundService 之後幾秒內一定要 startForeground，連馬上要停的情況也是，
        // 不然整個 App 會被系統關掉，而且每次打開都再來一次。所以先做這件，再看要不要留。
        val grant = intent?.takeIf { it.action == SHOOT }
        if (!startForegroundSafely(projecting = grant != null)) {
            if (grant != null) XlFloat.get(this).captured(null)
            stopSelf()
            return START_NOT_STICKY
        }
        if (grant != null) shoot(grant)
        val linked = link.config.alwaysOn && XlNotification.available(this)
        if (!link.paired || !linked && !link.config.floating) {
            if (grant == null) stopSelf()
            return START_NOT_STICKY
        }
        // 只有TA浮著時不擋手機睡覺。
        if (!linked) {
            wakeLock?.release()
            wakeLock = null
        } else if (wakeLock == null) {
            wakeLock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "$packageName:link").also {
                    it.setReferenceCounted(false)
                    it.acquire()
                }
        }
        running = true
        link.listeners.add(this)
        link.hold(HOLD, linked)
        XlFloat.refresh(this)
        return START_STICKY
    }

    /** 拍一張：系統要求服務先掛上「正在投影」才給拍，拍完就拿掉。 */
    @Suppress("DEPRECATION")
    private fun shoot(intent: Intent) {
        val grant = intent.getParcelableExtra<Intent>(GRANT) ?: return XlFloat.get(this).captured(null)
        XlShot.take(this, intent.getIntExtra(CODE, 0), grant) { picture ->
            if (link.config.stays && link.paired) startForegroundSafely() else stopSelf()
            XlFloat.get(this).captured(picture)
        }
    }

    private fun startForegroundSafely(projecting: Boolean = false): Boolean = try {
        try {
            startAsForeground(XlNotification.resident(this, link.status, link.config.her, floating = !link.config.alwaysOn), projecting)
        } catch (error: Exception) {
            if (notAllowed(error)) throw error
            // 圖或樣式被系統退件時，換最簡單的那一張。
            startAsForeground(XlNotification.fallback(this), projecting)
        }
        true
    } catch (error: Exception) {
        // 背景不准啟動（沒有電池白名單）時留著開關，下次打開 App 再起；其他原因就關掉，免得一直重來。
        if (!notAllowed(error)) {
            link.config.alwaysOn = false
            link.config.floating = false
        }
        false
    }

    private fun startAsForeground(notification: Notification, projecting: Boolean) {
        val projection = if (projecting && Build.VERSION.SDK_INT >= 29) ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION else 0
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(XlNotification.RESIDENT_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE or projection)
        } else if (projection != 0) {
            startForeground(XlNotification.RESIDENT_ID, notification, projection)
        } else {
            startForeground(XlNotification.RESIDENT_ID, notification)
        }
    }

    override fun messagesChanged() = Unit

    override fun stateChanged() {
        val now = link.status to link.config.her
        if (now == shown || !running) return
        shown = now
        XlNotification.showResident(this, now.first, now.second, floating = !link.config.alwaysOn)
    }

    override fun onDestroy() {
        val wasRunning = running
        running = false
        link.listeners.remove(this)
        link.hold(HOLD, false)
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        stopForeground(STOP_FOREGROUND_REMOVE)
        if (wasRunning && link.config.stays && link.paired) sendBroadcast(Intent(this, XlRestartReceiver::class.java))
        super.onDestroy()
    }

    /** 從最近使用的 App 滑掉之後，有些手機會連服務一起關；一秒後看一下，不在就重開。 */
    override fun onTaskRemoved(rootIntent: Intent?) {
        val restart = PendingIntent.getBroadcast(this, 1, Intent(this, XlRestartReceiver::class.java),
            PendingIntent.FLAG_ONE_SHOT or PendingIntent.FLAG_IMMUTABLE)
        getSystemService(AlarmManager::class.java)
            .set(AlarmManager.ELAPSED_REALTIME, SystemClock.elapsedRealtime() + 1000, restart)
    }

    companion object {
        private const val HOLD = "service"
        private const val SHOOT = "app.buddy.phone.SHOOT"
        private const val CODE = "code"
        private const val GRANT = "grant"

        @Volatile var running = false
            private set

        fun start(context: Context) =
            ContextCompat.startForegroundService(context, Intent(context, XlAlwaysOnService::class.java))

        /** 他剛同意截這一次。 */
        fun shoot(context: Context, code: Int, grant: Intent) = ContextCompat.startForegroundService(context,
            Intent(context, XlAlwaysOnService::class.java).setAction(SHOOT).putExtra(CODE, code).putExtra(GRANT, grant))

        fun stop(context: Context) {
            context.stopService(Intent(context, XlAlwaysOnService::class.java))
        }

        private fun notAllowed(error: Exception) =
            Build.VERSION.SDK_INT >= 31 && error is ForegroundServiceStartNotAllowedException
    }
}

/** 開機、App 更新、服務被關掉。只交代一件工作：收到廣播時的行程優先權低，直接在這裡啟動服務容易被系統關掉。 */
class XlRestartReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) XlNotification.updated(context)
        XlWorker.now(context)
    }
}

/** 服務該在而不在時重開；開不了就自己連一次，把待送的送掉、有新訊息就通知。 */
class XlWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result {
        val link = XlLink.get(applicationContext)
        if (!link.paired) return Result.success()
        if (link.config.stays && !XlAlwaysOnService.running) {
            try {
                XlAlwaysOnService.start(applicationContext)
                return Result.success()
            } catch (_: Exception) {
                // 背景不准啟動前景服務時走下面。
            }
        }
        return try {
            link.once()
            Result.success()
        } catch (_: IOException) {
            if (runAttemptCount < 5) Result.retry() else Result.failure()
        }
    }

    companion object {
        private const val ONCE = "link-once"
        private const val SEND = "link-send"
        private const val PERIODIC = "link-periodic"
        private val online = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()

        fun now(context: Context) {
            WorkManager.getInstance(context).enqueueUniqueWork(ONCE, ExistingWorkPolicy.KEEP,
                OneTimeWorkRequestBuilder<XlWorker>().build())
        }

        /** 離開 App 時還有沒送出去的：有網路就送，不用等他再打開。 */
        fun whenOnline(context: Context) {
            WorkManager.getInstance(context).enqueueUniqueWork(SEND, ExistingWorkPolicy.REPLACE,
                OneTimeWorkRequestBuilder<XlWorker>().setConstraints(online).build())
        }

        fun watch(context: Context, on: Boolean) {
            val work = WorkManager.getInstance(context)
            if (on) {
                work.enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.KEEP,
                    PeriodicWorkRequestBuilder<XlWorker>(15, TimeUnit.MINUTES).setConstraints(online).build())
            } else {
                work.cancelUniqueWork(PERIODIC)
            }
        }
    }
}
