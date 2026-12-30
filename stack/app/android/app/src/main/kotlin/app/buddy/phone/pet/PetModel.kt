// Copied from DSH Go: https://github.com/ccch1mneyyy/dsh-go/blob/da15c4d81/app/android/app/src/main/kotlin/io/github/ccch1mneyyy/dsh_app/pet/OverlayPolicy.kt
// (PetTaps), pet/AskBar.kt (AskPlace.width), pet/CompanionFloatPolicy.kt (CompanionTuck) and phone/a11y/OverlayLook.kt (OverlayMotion).
// Commit da15c4d81. Licence: AGPL-3.0 (see stack/third_party/NOTICES.md). Changes: the bubble, its buttons and the menu are this app's own.
package app.buddy.phone.pet

import android.animation.ValueAnimator
import android.view.animation.PathInterpolator
import kotlin.math.hypot

/** 長按轉盤上的幾顆。 */
enum class PetMenuItem { ASK, SCREENSHOT, ROOM, TUCK, SNOOZE }

/** 泡泡裡TA說的一句。[key] 是那一則訊息；摸TA時TA回的那句沒有。[lasts] 是放多久（毫秒）。 */
class PetBubble(val id: String, val line: String, val key: String? = null, val actions: List<BubbleAction> = emptyList(), val lasts: Long)

/** 泡泡下面的一顆。[OPEN] 是去聊天看，其他的直接按。 */
class BubbleAction(val kind: Kind, val label: String, val run: () -> Unit) {
    enum class Kind { MAIN, PLAIN, DANGER, OPEN }
}

/** 對話框裡的一句。[mine] 是他說的。 */
data class TalkLine(val mine: Boolean, val text: String)

/** 對話框要它的主人做的事。 */
internal interface TalkListener {
    fun onSend(text: String)
    fun onDraft(text: String)
    fun onDropShot()
    fun onClose()

    /** The keyboard's upper edge on the screen, px; null while it is down. */
    fun onKeyboard(top: Int?)
    fun onOpenRoom()
}

object AskPlace {
    /** What is left beside the pet's picture [pet] on [side], within [min]…[max] and the screen. */
    fun width(pet: ScreenRect, side: Side, area: SafeArea, gap: Int, margin: Int, min: Int, max: Int): Int {
        val room = if (side == Side.RIGHT) pet.left - gap - (area.left + margin) else area.screenW - area.right - margin - (pet.right + gap)
        val full = area.screenW - area.left - area.right - 2 * margin
        return room.coerceIn(min, max).coerceAtMost(full)
    }
}

/** Tells the second tap of a quick pair from a lone one. */
internal class PetTaps(private val timeoutMs: Long, private val slop: Float) {
    private var waiting = false
    private var at = 0L
    private var x = 0f
    private var y = 0f

    /**
     * Whether the tap pressed at [downMs] and released at [upMs] on ([tapX], [tapY]) is the second
     * of a pair. As the platform's double tap: the wait runs from one release to the next press.
     */
    fun second(downMs: Long, upMs: Long, tapX: Float, tapY: Float): Boolean {
        val paired = waiting && downMs - at in 0..timeoutMs && hypot(tapX - x, tapY - y) <= slop
        waiting = !paired
        at = upMs; x = tapX; y = tapY
        return paired
    }

    /** A drag, a long press or a cancelled touch came in between: the next tap starts over. */
    fun clear() { waiting = false }
}

/**
 * When the floating pet sits half past the edge, peeking round it: nothing going on for long enough
 * (no touch, no bubble), or put away by hand (a fling, 「收到邊上」). Pure, for the JVM tests.
 */
internal class CompanionTuck(private val idleMs: Long) {
    /** Half past the edge now, or sliding there. */
    var tucked = false
    private var byHand = false
    private var heldAt = 0L

    /** [bubble]: one is up; [blocked]: a drag, the talk or the menu; [lastCallAt]: the last touch or call for attention. */
    fun wanted(bubble: Boolean, blocked: Boolean, lastCallAt: Long, now: Long): Boolean {
        // Counted from her last bubble too, not just the last touch: a reply gets read before she goes.
        if (bubble || blocked) heldAt = now
        val idle = now - maxOf(lastCallAt, heldAt) >= idleMs
        val want = !bubble && !blocked && (byHand || idle)
        if (!want) byHand = false
        return want
    }

    fun putAway() { byHand = true }

    /** A touch, a drag, the menu or the talk: putting her away by hand is over. */
    fun letGo() { byHand = false }

    fun reset() {
        tucked = false
        byHand = false
        heldAt = 0L
    }
}

internal object OverlayMotion {
    /** The app's emphasized curve (AppMotion.emphasized, M3 0.2 / 0 / 0 / 1). */
    val emphasized = PathInterpolator(0.2f, 0f, 0f, 1f)

    /** iOS-style long tail for things that travel (AppMotion.glide). */
    val glide = PathInterpolator(0.32f, 0.72f, 0f, 1f)

    /** 系統設定的「移除動畫」把動畫倍率設成 0。 */
    fun on(): Boolean = ValueAnimator.areAnimatorsEnabled()
}
