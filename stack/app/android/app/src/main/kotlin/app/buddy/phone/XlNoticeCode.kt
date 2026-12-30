// 照電腦的 stack/bridge/app_phone.py:mask 一條一條搬過來，兩邊用同一份例子 stack/app/test/notice_vectors.json。改一邊，另一邊要一起改。
package app.buddy.phone

/**
 * 一次性驗證碼不離開手機。
 *
 * 先要有「驗證碼」這種字，才遮離它最近的那一串；訂單編號、金額、電話、日期時間不遮。整則通知照樣送。
 */
object XlNoticeCode {
    const val MASKED = "［驗證碼已遮］"

    class Clean(val title: String, val text: String, val count: Int)

    private val WORD = Regex("驗證碼|验证码|校驗碼|校验码|動態碼|动态码|動態密碼|安全碼|安全码|認證碼|认证码|登入碼|登錄碼|登录码|確認碼|确认码|一次性密碼|一次性密码" +
        "|簡訊密碼|短信密码|交易密碼|臨時密碼|(?<![A-Za-z])(?:OTP|passcode" +
        "|(?:verification|security|login|log-in|sign[ -]?in|authentication|confirmation|access|2fa) +code" +
        "|one[ -]time +(?:pass)?(?:code|password)|your +(?:[A-Za-z0-9.]+ +){0,2}code|code +is)(?![A-Za-z])", RegexOption.IGNORE_CASE)
    private val CODE = Regex("(?<![A-Za-z0-9_.,:/+\\$\\-])(?:[A-Z]{1,3}-)?(?:[0-9]{3}[ -][0-9]{3}|[0-9]{4,8}" +
        "|(?=[A-Z]*[0-9])(?=[0-9]*[A-Z])[A-Z0-9]{5,8})(?![A-Za-z0-9_]|[.,:/\\-][0-9])")
    private val NOT_BEFORE = Regex("(?:編號|编号|單號|单号|訂單|订单|末[四五]碼|末[四五]码|卡號|帳號|電話|手機|專線|客服|分機|金額|NT[\\$]?|US[\\$]?|TWD|USD|[\\$＄¥]|共|order|no[.]|#|call)" +
        " *(?:number|no[.]?|為|是)? *[:：#＃]? *(?:[A-Z]{0,3}-)?$", RegexOption.IGNORE_CASE)
    private val NOT_AFTER = Regex("^ *(?:元|塊|円|年|月|日|點|分|秒|小時|天|次|位|人|件|個|%|％|min|sec|hour|day)", RegexOption.IGNORE_CASE)
    private val LONG = Regex("[0-9][0-9 -]*[0-9]")
    private val DATE = Regex("20[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])")
    private val CLOCK = Regex("(?:[01][0-9]|2[0-3])[0-5][0-9]")
    private const val AFTER_MAX = 40
    private const val BEFORE_MAX = 30
    private const val CLOCK_MAX = 8

    private fun near(code: String, gap: Int, most: Int) = gap in 0..(if (CLOCK.matches(code)) CLOCK_MAX else most)

    fun mask(title: String, text: String): Clean {
        val whole = "$title\n$text"
        val long = LONG.findAll(whole).filter { m -> m.value.count { it in '0'..'9' } > 8 }.map { it.range }.toList()
        val codes = CODE.findAll(whole).filter { m ->
            val end = m.range.last + 1
            long.none { m.range.first in it || m.range.last in it } && !DATE.matches(m.value) &&
                !NOT_BEFORE.containsMatchIn(whole.substring(maxOf(0, m.range.first - 16), m.range.first)) &&
                !NOT_AFTER.containsMatchIn(whole.substring(end, minOf(whole.length, end + 6)))
        }.toList()
        val found = WORD.findAll(whole).mapNotNull { word ->
            codes.firstOrNull { near(it.value, it.range.first - word.range.last - 1, AFTER_MAX) }
                ?: codes.lastOrNull { near(it.value, word.range.first - it.range.last - 1, BEFORE_MAX) }
        }.map { it.value }.toSet().sortedByDescending { it.length }
        var clean = title to text
        var count = 0
        for (code in found) {
            count += clean.first.windowed(code.length).count { it == code } + clean.second.windowed(code.length).count { it == code }
            clean = clean.first.replace(code, MASKED) to clean.second.replace(code, MASKED)
        }
        return Clean(clean.first, clean.second, count)
    }
}
