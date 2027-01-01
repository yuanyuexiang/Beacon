package com.beacon.executor

/** Only the recipient and the approved plain text go to Gmail. The user chooses From and sends. */
internal class GmailDraft(
  protocol: Int, engine: String, action: String, senderMode: String,
  val to: String, val subject: String, val body: String
) {
  init {
    require(protocol == 6 && engine == "gmail-compose-v3" && action == "send_email" && senderMode == "manual_confirm") {
      "这封邮件的确认方式已过期，请回网页重新预览并确认"
    }
    require(to.length <= 254 && address.matches(to) && ".." !in to && !to.startsWith('.') && ".@" !in to) {
      "请在网页核对唯一收件邮箱"
    }
    require(subject.isNotBlank() && subject.codePointCount(0, subject.length) <= 200 &&
      subject.none { it in "\r\n\u0000" } && body.isNotBlank() && '\u0000' !in body) {
      "请在网页核对邮件主题和正文"
    }
  }

  companion object {
    private val address = Regex("[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+")
    const val OPENED = "gmail_draft_opened"
    const val HANDOFF = "gmail_handoff"
    const val INSTRUCTIONS = "已请求 Gmail 打开写信页。请在手机核对发件账号、收件人、主题和正文，手动点发送，再到网页核对结果。助手已暂停接单。"

    // Only a definite rejection of /start is safe. A lost response may hide a committed start.
    fun needsReview(phase: String, error: Throwable? = null) = when (phase) {
      "preflight" -> error !is DeviceHttpError || error.code != 409
      HANDOFF, "click_attempted" -> true
      else -> false
    }
  }
}
