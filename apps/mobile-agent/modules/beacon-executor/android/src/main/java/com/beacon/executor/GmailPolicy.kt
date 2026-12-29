package com.beacon.executor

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
}
