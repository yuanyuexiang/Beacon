package com.beacon.executor

import org.junit.Assert.*
import org.junit.Test

class GmailPolicyTest {
  private fun draft(
    protocol: Int = 6, engine: String = "gmail-compose-v3", action: String = "send_email",
    mode: String = "manual_confirm", to: String = "one+desk@shop.co.uk",
    subject: String = "Beacon 预填 + & ? # %", body: String = "你好\nLine + & ? # % = https://example.invalid/?a=1&b=2"
  ) = GmailDraft(protocol, engine, action, mode, to, subject, body)

  @Test fun onlyAConfirmedManualHandoffIsValid() {
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 4) }
    assertThrows(IllegalArgumentException::class.java) { draft(protocol = 5) }
    assertThrows(IllegalArgumentException::class.java) { draft(engine = "gmail-compose-v2") }
    assertThrows(IllegalArgumentException::class.java) { draft(mode = "current_app") }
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
    assertTrue(GmailDraft.needsReview(GmailDraft.HANDOFF, DeviceHttpError(409)))
  }

  @Test fun recoveryCannotReplayTheHandoffOrMarkAsSent() {
    for (phase in listOf("preflight", "click_attempted", GmailDraft.HANDOFF)) {
      assertTrue(GmailDraft.needsReview(phase))
    }
    assertFalse(GmailDraft.needsReview("claimed"))
    assertFalse(GmailDraft.needsReview("preparing"))
    assertEquals("gmail_draft_opened", ExecutionResultPolicy.resultReason(GmailDraft.OPENED, "unknown", GmailDraft.INSTRUCTIONS))
    assertEquals("send_unconfirmed", ExecutionResultPolicy.resultReason(null, "unknown", "交接中断"))
  }
}
