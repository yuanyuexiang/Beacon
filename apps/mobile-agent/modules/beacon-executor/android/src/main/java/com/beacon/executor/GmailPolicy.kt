package com.beacon.executor

// Only a missing editor returns false. A changed window, sender or failed focus
// must stop the attempt immediately. Never repeat a write or the send action.
internal fun awaitGmailEditor(tryFocus: () -> Boolean) {
  repeat(8) {
    if (tryFocus()) return
  }
  error("Gmail 正文尚未就绪，请稍后重新确认")
}

/** Protocol 4 always pins the preview address. Protocol 5 additionally verifies the
 * current From with the server before any customer information enters Gmail. */
internal class GmailSenderPolicy(
  private val protocol: Int, engine: String, action: String, senderMode: String,
  private val sender: String, bindingRevision: String?
) {
  private val pinned = !bindingRevision.isNullOrBlank()

  init {
    val valid = when (protocol) {
      4 -> engine == "gmail-compose-v1" && senderMode.isEmpty() && pinned
      5 -> engine == "gmail-compose-v2" && senderMode == "current_app"
      else -> false
    }
    require(valid && action == "send_email") { "手机邮件协议不匹配，请更新手机助手并重新预览" }
    require(if (pinned) GmailMessage.address(sender) else bindingRevision == null && sender == "Gmail 当前登录账号") {
      "邮件任务缺少有效的发件账号信息，请在网页重新预览"
    }
  }

  fun verify(draft: GmailFields, confirm: (String) -> String) {
    check(draft.emptyForEntry) { "请核对已有草稿、附件或自动签名，不会覆盖原邮件" }
    val from = draft.sender
    check(GmailMessage.address(from)) { "请在 Gmail 登录本人的工作邮箱" }
    check(!pinned || sender.equals(from, true)) {
      "Gmail 发件人与预览不一致，请切回原账号。若要换号，请在 Gmail 渠道清除上次识别并重新确认邮件"
    }
    if (protocol == 5) {
      val approved = confirm(from)
      check(GmailMessage.address(approved) && approved.equals(from, true)) {
        "平台未确认当前 Gmail 发件地址，请核对本人的工作邮箱"
      }
    }
  }
}

/** Only bare single addresses and the complete text of one approved email. */
internal data class GmailMessage(val sender: String, val to: String, val subject: String, val body: String) {
  init {
    require(address(sender) && address(to) && subject.isNotBlank() && subject.length <= 200 &&
      subject.none { it in "\r\n\u0000" } && body.isNotBlank() && '\u0000' !in body) { "邮件地址或内容无效" }
  }

  fun matches(actual: GmailFields): Boolean =
    sender.equals(actual.sender, true) && actual.to.singleOrNull()?.equals(to, true) == true &&
      actual.noExtras && subject == actual.subject &&
      body.replace("\r\n", "\n") == actual.body.replace("\r\n", "\n")

  companion object {
    private val pattern = Regex("[a-zA-Z0-9_+.-]{1,64}@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+")
    // PeopleKit may repeat the address in the description. It is still one chip.
    fun chip(text: String, description: String): String? {
      val parts = description.split(',').map { it.trim() }.filter { it.isNotEmpty() }
      val actual = parts.lastOrNull() ?: text
      if (!address(actual) || (address(text) && !text.equals(actual, true))) return null
      if (parts.dropLast(1).any { '@' in it && !it.equals(actual, true) }) return null
      return actual
    }

    fun address(value: String) = value.length <= 254 && pattern.matches(value) &&
      ".." !in value && !value.startsWith('.') && ".@" !in value
  }
}

internal data class GmailFields(
  val sender: String, val to: List<String>, val cc: List<String>?, val bcc: List<String>?,
  val subject: String, val body: String, val attachment: Boolean
) {
  // Null means hidden or unreadable. It must never be interpreted as an empty recipient list.
  val noExtras get() = cc?.isEmpty() == true && bcc?.isEmpty() == true && !attachment
  val blank get() = noExtras && to.isEmpty() && subject.isEmpty() && body.isEmpty()
  // After a focused blank-body check, the unfocused Gmail WebView can expose its hint as text.
  val emptyForEntry get() = blank || (body == "写邮件" || body == "Compose email") && copy(body = "").blank
}
