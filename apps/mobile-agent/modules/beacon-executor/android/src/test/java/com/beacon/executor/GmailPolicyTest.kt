package com.beacon.executor

import org.junit.Assert.*
import org.junit.Test

class GmailPolicyTest {
  private fun draft(
    protocol: Int = 7, engine: String = "gmail-app-v4", action: String = "send_email",
    mode: String = "current_app", to: String = "one+desk@shop.co.uk",
    subject: String = "Beacon 预填 + & ? # %", body: String = "你好\nLine + & ? # % = https://example.invalid/?a=1&b=2"
  ) = GmailDraft(protocol, engine, action, mode, to, subject, body)

  @Test fun onlyAnExplicitAppSendIsValid() {
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 4) }
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 5) }
    assertThrows(IllegalArgumentException::class.java) { draft(engine = "gmail-compose-v2") }
    assertThrows(IllegalArgumentException::class.java) { draft(mode = "manual_confirm") }
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 6, engine = "gmail-compose-v3", mode = "manual_confirm") }
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 6) }
    assertThrows(IllegalArgumentException::class.java) { draft(action = "direct_message") }
  }

  @Test fun retainsOneAddressAndCompletePlainText() {
    val mail = draft()
    assertEquals("one+desk@shop.co.uk", mail.to)
    assertEquals("Beacon 预填 + & ? # %", mail.subject)
    assertEquals("你好\nLine + & ? # % = https://example.invalid/?a=1&b=2", mail.body)
    assertEquals("📩".repeat(200), draft(subject = "📩".repeat(200)).subject)
  }

  @Test fun noListsOrHeaderInjection() {
    for (invalid in listOf("a@b.com?bcc=aa@c.com", "a@b.com,cc@d.com", "name <a@b.com>",
      "x@b.com\n", "a..a@b.com", "a@b.com;z@b.com", ".x@b.com", "a.@b.com", "a@b.com%0a", "a".repeat(65)+"@b.com")) {
      assertThrows(IllegalArgumentException::class.java) { draft(to = invalid) }
    }
    for (invalid in listOf("Hi\r\nTo: other@example.org", "Hi\u0000", " ", "A".repeat(201))) {
      assertThrows(IllegalArgumentException::class.java) { draft(subject = invalid) }
    }
    for (invalid in listOf("", "  ", "Hi\u0000")) {
      assertThrows(IllegalArgumentException::class.java) { draft(body = invalid) }
    }
  }

  @Test fun rejectedStartIsDistinctFromAnInterruptedHandoff() {
    assertFalse(GmailDraft.needsReview("preflight", DeviceHttpError(409)))
    assertTrue(GmailDraft.needsReview("preflight", DeviceHttpError(500)))
    assertTrue(GmailDraft.needsReview("preflight", java.net.SocketTimeoutException()))
    assertTrue(GmailDraft.needsReview("gmail_handoff", DeviceHttpError(409)))
  }

  @Test fun recoveryCannotReplayTheHandoffOrMarkAsSent() {
    for (phase in listOf("preflight", "click_attempted", "gmail_handoff")) {
      assertTrue(GmailDraft.needsReview(phase))
    }
    assertFalse(GmailDraft.needsReview("claimed"))
    assertFalse(GmailDraft.needsReview("preparing"))
    assertEquals("gmail_sent_confirmed", ExecutionResultPolicy.resultReason(GmailDraft.SENT, "sent", "已发送"))
    assertEquals("send_unconfirmed", ExecutionResultPolicy.resultReason(null, "unknown", "交接中断"))
  }

  @Test fun rejectAnyRecipientOrContentChangesAndUnreadableFields() {
    val mail = draft()
    val fields = GmailFields(listOf(mail.to), emptyList(), emptyList(), mail.subject, mail.body, false)
    assertTrue(mail.matches(fields))
    assertTrue(mail.matches(fields.copy(body = mail.body + "\u00a0")))
    assertFalse(mail.matches(fields.copy(body = mail.body + " ")))
    assertFalse(mail.matches(fields.copy(body = mail.body + "\u00a0\u00a0")))
    assertTrue(mail.matches(fields.copy(body = mail.body.replace("\n", "\r\n"))))
    for (bad in listOf(fields.copy(to = listOf("wrong@example.org")), fields.copy(to = listOf(mail.to, mail.to)),
      fields.copy(cc = null), fields.copy(bcc = null), fields.copy(cc = listOf(mail.to)),
      fields.copy(bcc = listOf("other@example.org")), fields.copy(subject = "Other"),
      fields.copy(body = mail.body + " extra"), fields.copy(attachment = true))) {
      assertFalse(mail.matches(bad))
    }
    assertEquals(mail.to, GmailDraft.chip("Cafe", "Cafe，${mail.to}"))
    assertNull(GmailDraft.chip("Cafe", "Cafe"))
    assertNull(GmailDraft.chip("wrong@example.org", mail.to))
    assertNull(GmailDraft.chip("Cafe", "wrong@example.org, ${mail.to}"))
  }

  @Test fun onlyFreshSuccessAfterUndoIntervalCanBeRecorded() {
    val receipt = GmailReceipt(500)
    for (value in listOf("发送中", "已发送邮件", "Sending…", "Sent mail")) {
      receipt.observe(550, value)
    }
    receipt.observe(499, "Message sent")
    receipt.observe(500 + GmailReceipt.WAIT_MS + 1, "Sent")
    assertFalse(receipt.confirmed(9000, true, false))
    receipt.observe(700, "邮件已发送。")
    assertFalse(receipt.confirmed(750, true, false))
    assertFalse(receipt.confirmed(9000, false, false))
    assertFalse(receipt.confirmed(9000, true, true))
    assertTrue(receipt.confirmed(9000, true, false))
    for (bad in listOf("已撤销", "发送失败", "Queued", "Queued for sending", "已加入发送队列", "Undone", "已加入发件箱")) {
      val conflict = GmailReceipt(500)
      conflict.observe(600, "Message sent")
      conflict.observe(850, bad)
      assertFalse(conflict.confirmed(9000, true, false))
    }
    assertTrue(GmailDraft.needsReview("mail_checked", SendUncertain("timeout")))
    assertFalse(GmailDraft.needsReview("mail_checked", UiTimeout(false)))
  }
}
