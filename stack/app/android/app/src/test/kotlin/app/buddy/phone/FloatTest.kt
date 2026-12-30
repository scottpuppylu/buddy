package app.buddy.phone

import android.app.Application
import android.content.Context
import com.nimbusds.jose.util.JSONObjectUtils
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import app.buddy.phone.pet.AskPlace
import app.buddy.phone.pet.BubbleAction
import app.buddy.phone.pet.CompanionTuck
import app.buddy.phone.pet.EdgeSnap
import app.buddy.phone.pet.FloatRules
import app.buddy.phone.pet.FloatTouch
import app.buddy.phone.pet.PetMenuItem
import app.buddy.phone.pet.PetWheelGeometry
import app.buddy.phone.pet.SafeArea
import app.buddy.phone.pet.ScreenRect
import app.buddy.phone.pet.Side
import app.buddy.phone.pet.TalkPlace
import app.buddy.phone.pet.TalkLine
import app.buddy.phone.pet.TalkListener
import app.buddy.phone.pet.TalkView
import app.buddy.phone.pet.keyboardEdge
import java.util.Calendar

/** 浮著的TA：什麼時候在、泡泡上放哪幾顆、摸TA記一筆、對話框站哪裡。 */
@RunWith(RobolectricTestRunner::class)
@Config(application = Application::class)
class FloatTest {
    private val context: Context = RuntimeEnvironment.getApplication()

    private fun shown(on: Boolean = true, snoozed: Long = 0, inApp: Boolean = false, locked: Boolean = false, full: Boolean = false, called: Boolean = false) =
        FloatRules.shown(on, snoozed, now = 1_000, inApp, locked, full, called)

    @Test fun `she steps aside in the app, on the lock screen and in a game, and comes when called`() {
        // 一般 App 橫著看、分割畫面、鍵盤打開：狀態列還在，都照樣在。
        assertTrue(shown())
        assertFalse(shown(on = false))
        assertFalse(shown(inApp = true))
        assertFalse(shown(locked = true))
        assertFalse("遊戲或全螢幕影片", shown(full = true))
        assertFalse("今天先藏起來", shown(snoozed = 2_000))
        assertTrue("過了就回來", shown(snoozed = 1_000))
        assertTrue("助理叫TA：沒開、藏著、全螢幕都出來", shown(on = false, snoozed = 2_000, full = true, called = true))
        assertFalse("叫TA也不蓋在鎖定畫面上", shown(locked = true, called = true))
    }

    @Test fun `hidden for today means until five in the morning`() {
        fun at(day: Int, hour: Int) = Calendar.getInstance().apply { clear(); set(2026, Calendar.DECEMBER, day, hour, 0) }.timeInMillis
        assertEquals(at(26, 5), FloatRules.tomorrow(at(25, 14)))
        assertEquals(at(26, 5), FloatRules.tomorrow(at(25, 5)))
        assertEquals("半夜藏的，早上就回來", at(26, 5), FloatRules.tomorrow(at(26, 2)))
    }

    private fun message(vararg actions: Map<String, Any?>, acts: Map<String, Any?> = emptyMap(), token: String? = null, approval: Int = XlMessage.OPEN) =
        XlMessage(key = "a", gen = 1, pos = 1, role = "her", kind = "reply", text = "要嗎", at = 1, token = token, label = token?.let { "照這樣做" },
            approval = approval, extra = JSONObjectUtils.toJSONString(mapOf("actions" to actions.toList(), "acts" to acts)))

    private fun act(id: String, type: String = "choice", vararg more: Pair<String, Any?>) = mapOf("type" to type, "label" to id, "token" to id) + more

    @Test fun `only what needs nothing else can be pressed on the bubble`() {
        val plain = FloatRules.buttons(message(act("好"), act("不要", "say"), act("做", "command")), askUnlock = true, now = 10)
        assertEquals(listOf("好", "不要", "做"), plain.list.map { it.label })
        assertEquals(listOf(true, true, false), plain.list.map { it.once })
        assertFalse(plain.more)
        for (one in listOf(act("填", "input"), act("解鎖", "command", "unlock" to true), act("先問", "command", "confirm" to "真的？"),
            mapOf("type" to "link", "label" to "看", "url" to "https://a.b"))) {
            val got = FloatRules.buttons(message(one), askUnlock = true, now = 10)
            assertTrue(one["label"] as String, got.list.isEmpty() && got.more)
        }
        val gone = FloatRules.buttons(message(act("過期", "choice", "expires_at" to 9), act("按過"), act("讚", "feedback"),
            acts = mapOf("按過" to mapOf("id" to "x", "state" to "done"))), askUnlock = true, now = 10)
        assertTrue(gone.list.isEmpty() && !gone.more)
        val picked = FloatRules.buttons(message(act("拉麵"), act("咖哩"), act("再說", "say"), acts = mapOf("拉麵" to mapOf("state" to "sending"))), true, 10)
        assertEquals("選了一個，其他選項就收掉", listOf("再說"), picked.list.map { it.label })
        assertEquals(3, FloatRules.buttons(message(act("1"), act("2"), act("3"), act("4")), true, 10).list.size)
    }

    @Test fun `do it this way asks for the unlock first when he wants that`() {
        assertTrue(FloatRules.buttons(message(token = "t"), askUnlock = false, now = 10).list.single().approve)
        FloatRules.buttons(message(token = "t"), askUnlock = true, now = 10).let { assertTrue(it.list.isEmpty() && it.more) }
        FloatRules.buttons(message(token = "t", approval = XlMessage.APPROVED), false, 10).let { assertTrue(it.list.isEmpty() && !it.more) }
    }

    @Test fun `petting her over and over is told once, dragging her separately`() {
        val sent = mutableListOf<Json>()
        var due: Runnable? = null
        var n = 0
        val touch = FloatTouch(sent::add, { run, _ -> due = run }, { due = null }, now = { 100L + n }, id = { "id${sent.size}" })
        repeat(3) { touch.add("tap"); n++ }
        assertTrue(sent.isEmpty())
        touch.add("drag")
        assertEquals(mapOf("id" to "id0", "part" to "body", "kind" to "tap", "n" to 3, "at" to 100L), sent.single())
        due!!.run()
        assertEquals("drag", sent.last()["kind"])
        assertEquals(1, sent.last()["n"])
        touch.take()
        assertEquals(2, sent.size)
    }

    @Test fun `thirty quiet seconds and she tucks into the edge, a bubble keeps her out`() {
        val tuck = CompanionTuck(30_000)
        assertFalse(tuck.wanted(bubble = false, blocked = false, lastCallAt = 0, now = 29_000))
        assertTrue(tuck.wanted(false, false, 0, 30_000))
        assertFalse(tuck.wanted(bubble = true, blocked = false, lastCallAt = 0, now = 40_000))
        assertFalse("泡泡剛走，讓他看完", tuck.wanted(false, false, 0, 60_000))
        assertTrue(tuck.wanted(false, false, 0, 70_000))
        tuck.putAway()
        assertTrue("自己收到邊上，馬上收", tuck.wanted(false, false, 70_000, 70_001))
        assertFalse(tuck.wanted(false, blocked = true, lastCallAt = 70_000, now = 70_002))
    }

    @Test fun `the talk stays on a small screen, above the keyboard, clear of her`() {
        val small = SafeArea(720, 1280, 0, 48, 0, 96)
        val pet = ScreenRect(600, 780, 700, 880)
        for (keyboard in listOf(null, 700, 400)) for (side in Side.entries) {
            val at = if (side == Side.RIGHT) pet else ScreenRect(20, 780, 120, 880)
            val place = TalkPlace.of(at, side, small, keyboard, gap = 16, margin = 16, min = 480, max = 720, least = 520)
            assertTrue("$keyboard $side 在畫面裡", place.left >= 16 && place.left + place.width <= 704)
            assertTrue("在鍵盤上面", place.bottom <= (keyboard ?: 1184))
            assertTrue(place.room > 0)
        }
        assertEquals(480, AskPlace.width(pet, Side.RIGHT, small, 16, 16, 480, 720).coerceAtMost(480))
        assertTrue(EdgeSnap.FLING_PX_PER_S > 0)
    }

    @Test fun `the talk comes to rest right above the keyboard and stays there`() {
        val small = SafeArea(720, 1280, 0, 48, 0, 80)
        val shade = (TalkView.SHADE_DP * 2).toInt()
        val over = (TalkView.OVER_DP * 2).toInt()
        assertTrue("視窗要壓到鍵盤一點，才一直量得到它", over < shade)
        // TA站得低、TA站得比鍵盤高；從沒開鍵盤的位置、從飄得太高的位置開始。
        for (feet in listOf(1100, 500)) for (start in listOf(feet, 300)) {
            var edge = start + shade
            val pet = ScreenRect(600, feet - 100, 700, feet)
            for (round in 0..60) {
                val top = keyboardEdge(edge, (edge - 800).coerceAtLeast(0), open = true, step = 24)
                edge = TalkPlace.of(pet, Side.RIGHT, small, top, 16, 16, 480, 720, 260, over).bottom + shade
            }
            assertEquals(minOf(feet, 800 - over) + shade, edge)
        }
        assertEquals("鍵盤收起來", null, keyboardEdge(900, 0, open = false, step = 24))
    }

    @Test fun `what she offers can be pressed in the talk too, once`() {
        val quiet = object : TalkListener {
            override fun onSend(text: String) = Unit
            override fun onDraft(text: String) = Unit
            override fun onDropShot() = Unit
            override fun onClose() = Unit
            override fun onKeyboard(top: Int?) = Unit
            override fun onOpenRoom() = Unit
        }
        val talk = TalkView(context, quiet, Side.RIGHT, motion = false)
        val old = TalkView(context, quiet, Side.RIGHT, motion = false)
        old.setRecent(listOf(TalkLine(false, "昨天的"), TalkLine(true, "拉麵"), TalkLine(false, "好")))
        val exactly = android.view.View.MeasureSpec.makeMeasureSpec(900, android.view.View.MeasureSpec.EXACTLY)
        fun seen(text: String) = ArrayList<android.view.View>().also { old.findViewsWithText(it, text, android.view.View.FIND_VIEWS_WITH_TEXT) }.isNotEmpty()
        assertTrue(seen("昨天的"))
        old.measure(exactly, android.view.View.MeasureSpec.makeMeasureSpec(0, android.view.View.MeasureSpec.UNSPECIFIED))
        assertFalse("收著時，前面那句連影子都不畫", seen("昨天的"))
        assertTrue(seen("拉麵"))
        val words = { ArrayList<android.view.View>().also { talk.findViewsWithText(it, "拉麵", android.view.View.FIND_VIEWS_WITH_TEXT) } }
        var pressed = 0
        talk.herLine("a", "晚餐想吃哪個？")
        assertTrue(words().isEmpty())
        talk.setAnswers(listOf(BubbleAction(BubbleAction.Kind.PLAIN, "拉麵") { pressed++ }, BubbleAction(BubbleAction.Kind.PLAIN, "都不要") {}))
        val one = words().single()
        one.performClick()
        assertEquals(1, pressed)
        assertTrue("手指按得到", (one as android.widget.TextView).minHeight >= context.resources.displayMetrics.density * 44)
        talk.setBusy(true)
        assertFalse("等電腦回的時候不能再按", one.isEnabled)
        talk.setAnswers(emptyList())
        assertTrue(words().isEmpty())
    }

    @Test fun `the page she is called over is read without what he is typing`() {
        val text = android.text.InputType.TYPE_NULL
        assertTrue(XlAssistant.readable(android.view.View.VISIBLE, false, text, "android.widget.TextView"))
        assertTrue("按鈕、圖的說明也看得到", XlAssistant.readable(android.view.View.VISIBLE, false, text, "android.widget.ImageView"))
        assertTrue(XlAssistant.readable(android.view.View.VISIBLE, false, text, null))
        assertFalse("密碼欄", XlAssistant.readable(android.view.View.VISIBLE, false, 0x81, "android.widget.TextView"))
        assertFalse("正在打的字", XlAssistant.readable(android.view.View.VISIBLE, false, text, "android.widget.EditText"))
        assertFalse(XlAssistant.readable(android.view.View.GONE, false, text, null))
        assertFalse("那個 App 說不給", XlAssistant.readable(android.view.View.VISIBLE, true, text, null))
    }

    @Test fun `putting her away is told, however he does it`() {
        assertEquals("收到邊上、今天先藏起來", listOf(PetMenuItem.TUCK, PetMenuItem.SNOOZE), PetMenuItem.entries.filter(FloatRules::putAway))
    }

    @Test fun `with big text the menu is a list no taller than its rows`() {
        val area = SafeArea(1080, 2400, 0, 0, 0, 0)
        val g = PetWheelGeometry.fit(5, Side.RIGHT, 966f, 1299f, area, 2.625f, 1.5f)
        assertTrue(g.list)
        assertEquals("下面不留一塊空白", (5 * 52 + 12) * 2.625f, g.bounds.height.toFloat(), 2f)
        val huge = PetWheelGeometry.fit(5, Side.RIGHT, 966f, 1299f, area, 2.625f, 2.4f)
        assertTrue("字再大，一行也放得下", huge.bounds.height > g.bounds.height)
    }

    @Test fun `the page's text is shared only after he turns it on`() {
        assertFalse(XlAssistant.sharePage(context))
        XlAssistant.setSharePage(context, true)
        assertTrue(XlAssistant.sharePage(context))
        assertFalse("沒選TA當助理", XlAssistant.selected(context))
    }

    @Test fun `the service stays only while something needs it, and pairing again keeps her out`() {
        val config = XlConfig(context, PlainVault())
        assertFalse(config.stays)
        config.floating = true
        assertTrue(config.stays)
        config.floatAt = 5
        config.unpair()
        assertTrue("解除配對後再配對，TA照樣浮著", config.floating)
        config.floating = false
        assertFalse(config.stays)
    }
}
