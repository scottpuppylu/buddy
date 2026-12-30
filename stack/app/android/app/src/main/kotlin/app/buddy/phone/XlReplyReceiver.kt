package app.buddy.phone

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import androidx.core.app.RemoteInput
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/** 在通知上打字回TA：先存進手機再送，和在 App 裡打的一樣，沒網路時等連上再送。 */
class XlReplyReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        val text = RemoteInput.getResultsFromIntent(intent)?.getCharSequence(TEXT)?.toString().orEmpty()
        val done = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                val link = XlLink.get(app)
                XlNotification.replied(app, link.reply(text, intent.getLongExtra(UPTO, 0), intent.getLongExtra(SINCE, 0)))
                // App 和常駐服務都沒開時，這裡沒有連線，交給背景工作送。
                if (!link.connecting) XlWorker.whenOnline(app)
            } finally {
                done.finish()
            }
        }
    }

    companion object {
        const val TEXT = "text"
        const val UPTO = "upto"
        const val SINCE = "since"
    }
}
