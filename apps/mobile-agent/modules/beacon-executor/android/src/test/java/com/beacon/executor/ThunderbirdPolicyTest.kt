package com.beacon.executor

import org.junit.Assert.*
import org.junit.Test

class ThunderbirdPolicyTest {
  private fun draft(
    protocol: Int = 8, engine: String = "thunderbird-app-v1", action: String = "send_email",
    mode: String = "current_app", to: String = "one+desk@shop.co.uk",
    subject: String = "Beacon 预填 + & ? # %", body: String = "你好\nLine + & ? # % = https://example.invalid/?a=1&b=2"
  ) = ThunderbirdDraft(protocol, engine, action, mode, to, subject, body)

  @Test fun onlyAnExplicitAppSendIsValid() {
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 7, engine = "gmail-app-v4") }
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 7) }
    assertThrows(IllegalArgumentException::class.java) { draft(engine = "gmail-app-v4") }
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
    assertFalse(PhoneMail.needsReview("preflight", DeviceHttpError(409)))
    assertTrue(PhoneMail.needsReview("preflight", DeviceHttpError(500)))
    assertTrue(PhoneMail.needsReview("preflight", java.net.SocketTimeoutException()))
    assertTrue(PhoneMail.needsReview("gmail_handoff", DeviceHttpError(409)))
  }

  @Test fun recoveryCannotReplayTheHandoffOrMarkAsSent() {
    for (phase in listOf("preflight", "click_attempted", "gmail_handoff")) {
      assertTrue(PhoneMail.needsReview(phase))
    }
    assertFalse(PhoneMail.needsReview("claimed"))
    assertFalse(PhoneMail.needsReview("preparing"))
    assertEquals("thunderbird_sent_confirmed", ExecutionResultPolicy.resultReason(ThunderbirdDraft.SENT, "sent", "已发送"))
    assertEquals("send_unconfirmed", ExecutionResultPolicy.resultReason(null, "unknown", "交接中断"))
  }

  @Test fun rejectAnyRecipientOrContentChangesAndUnreadableFields() {
    val mail = draft()
    val fields = ThunderbirdFields("sender@example.org", mail.to + ", ", "", "", mail.subject, mail.body, false)
    assertTrue(mail.matches(fields))
    assertTrue(mail.matches(fields.copy(to = "Cafe <" + mail.to + ">, ")))
    assertTrue(mail.matches(fields.copy(body = mail.body.replace("\n", "\r\n"))))
    for (bad in listOf(fields.copy(identity = ""), fields.copy(identity = "a@b.com,b@c.com"),
      fields.copy(to = "wrong@example.org"), fields.copy(to = mail.to + ", " + mail.to),
      fields.copy(cc = null), fields.copy(bcc = null), fields.copy(cc = mail.to),
      fields.copy(bcc = "other@example.org"), fields.copy(subject = "Other"),
      fields.copy(body = mail.body + " "), fields.copy(body = mail.body + "\u00a0"),
      fields.copy(body = mail.body + " extra"), fields.copy(extras = true))) assertFalse(mail.matches(bad))
  }

  @Test fun rejectsPartialTokensAndAmbiguousLists() {
    val to = draft().to
    for (bad in listOf("", "+1", "Cafe", "Cafe +2 <$to>", "$to, +1", "$to, bad", "$to, $to",
      "extra@example.org <$to>", "$to; b@test.co.uk", "a <$to> <b@test.co.uk>", "Name <$to> foo", "$to\n")) {
      assertNull(ThunderbirdDraft.singleRecipient(bad))
    }
    assertEquals(to, ThunderbirdDraft.singleRecipient(to))
    assertEquals(to, ThunderbirdDraft.singleRecipient("$to, "))
    assertEquals(to, ThunderbirdDraft.singleRecipient("张三 <$to>, "))
  }

  @Test fun bothMailClientsAreExcludedFromSocialCapture() {
    assertTrue(PhoneMail.isMail("thunderbird"))
    assertTrue(PhoneMail.isMail("gmail"))
    assertFalse(PhoneMail.isMail("whatsapp"))
    assertFalse(PhoneMail.isMail("instagram"))
  }

  @Test fun onlyFreshSuccessAfterUndoIntervalCanBeRecorded() {
    val receipt = ThunderbirdReceipt(500)
    for (value in listOf("发送中", "已发送邮件", "Sending…", "Sent mail", "Sent", "已发送")) {
      receipt.observe(550, value)
    }
    receipt.observe(499, "Message sent")
    receipt.observe(500 + ThunderbirdReceipt.WAIT_MS + 1, "Sent")
    assertFalse(receipt.confirmed(9000, true, false))
    receipt.observe(700, "邮件已发送。")
    assertFalse(receipt.confirmed(750, true, false))
    assertFalse(receipt.confirmed(9000, false, false))
    assertFalse(receipt.confirmed(9000, true, true))
    assertTrue(receipt.confirmed(9000, true, false))
    for (bad in listOf("已撤销", "发送失败", "Queued", "Queued for sending", "已加入发送队列", "Undone", "已加入发件箱")) {
      val conflict = ThunderbirdReceipt(500)
      conflict.observe(600, "Message sent")
      conflict.observe(850, bad)
      assertFalse(conflict.confirmed(9000, true, false))
    }
    assertTrue(PhoneMail.needsReview("mail_checked", SendUncertain("timeout")))
    assertFalse(PhoneMail.needsReview("mail_checked", UiTimeout(false)))
  }
}
