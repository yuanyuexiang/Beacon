package com.beacon.executor

import org.junit.Assert.*
import org.junit.Test

class GmailPolicyTest {
  private val mail = GmailMessage("one@example.org", "desk+menu@shop.co.uk", "Hello & 菜单", " A\r\nB")
  private val ok = GmailFields(mail.sender, listOf(mail.to), emptyList(), emptyList(), mail.subject, " A\nB", false)

  @Test fun exactEnvelope() {
    assertTrue(mail.matches(ok))
    assertTrue(mail.matches(ok.copy(sender = "ONE@example.org")))
    listOf(ok.copy(sender = "other@example.org"), ok.copy(to = emptyList()), ok.copy(to = ok.to + mail.to),
      ok.copy(to = listOf("other@shop.co.uk")), ok.copy(cc = null), ok.copy(bcc = null),
      ok.copy(cc = ok.to), ok.copy(bcc = ok.to), ok.copy(subject = "Hello"), ok.copy(body = "A\nB"),
      ok.copy(body = ok.body + "\nSignature"), ok.copy(attachment = true)
    ).forEach { assertFalse(mail.matches(it)) }
  }

  @Test fun peopleKitShowsOneVerifiedChip() {
    assertEquals(mail.to, GmailMessage.chip(mail.to, "${mail.to}, ${mail.to}"))
    assertEquals(mail.to, GmailMessage.chip("Desk", "Desk, ${mail.to}"))
    assertNull(GmailMessage.chip("Desk", "Desk"))
    assertNull(GmailMessage.chip(mail.to, "wrong@shop.co.uk"))
    assertNull(GmailMessage.chip("Desk", "wrong@shop.co.uk, ${mail.to}"))
  }

  @Test fun noDraftOverwrite() {
    val blank = ok.copy(to = emptyList(), subject = "", body = "")
    assertTrue(blank.blank)
    assertFalse(blank.copy(cc = null).blank)
    assertFalse(blank.copy(body = " ").blank)
    assertFalse(blank.copy(to = ok.to).blank)
    assertFalse(blank.copy(attachment = true).blank)
  }

  @Test fun noListsOrHeaderInjection() {
    listOf("a@b.com?bcc=aa@c.com", "a@b.com,cc@d.com", "name <a@b.com>", "x@b.com\n", "a..a@b.com")
      .forEach { assertFalse(GmailMessage.address(it)) }
    assertThrows(IllegalArgumentException::class.java) { mail.copy(subject = "Hi\r\nTo: other@example.org") }
  }
}
