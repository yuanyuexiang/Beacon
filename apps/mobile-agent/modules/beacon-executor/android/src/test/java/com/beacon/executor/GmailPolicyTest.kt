package com.beacon.executor

import org.junit.Assert.*
import org.junit.Test

class GmailPolicyTest {
  private val mail = GmailMessage("one@example.org", "desk+menu@shop.co.uk", "Hello & 菜单", " A\r\nB")
  private val ok = GmailFields(mail.sender, listOf(mail.to), emptyList(), emptyList(), mail.subject, " A\nB", false)
  private val blank = ok.copy(to = emptyList(), subject = "", body = "")
  private val current = GmailSenderPolicy(5, "gmail-compose-v2", "send_email", "current_app", "Gmail 当前登录账号", null)

  @Test fun editorStopsPollingOnFirstSuccessfulFocus() {
    for (readyAt in listOf(1, 2, 8)) {
      var lookups = 0
      var focuses = 0
      awaitGmailEditor {
        lookups++
        if (lookups < readyAt) false else {
          focuses++
          true
        }
      }
      assertEquals(readyAt, lookups)
      assertEquals(1, focuses)
    }
  }

  @Test fun missingEditorTimesOutBeforeComposing() {
    var attempts = 0
    val failure = assertThrows(IllegalStateException::class.java) {
      awaitGmailEditor { attempts++; false }
    }
    assertEquals(8, attempts)
    assertTrue(failure.message.orEmpty().contains("尚未就绪"))
  }

  @Test fun editorWaitPropagatesWindowOrFocusErrorsImmediately() {
    val failure = IllegalStateException("Gmail 写信窗口已改变")
    var attempts = 0
    val actual = assertThrows(IllegalStateException::class.java) {
      awaitGmailEditor {
        attempts++
        if (attempts == 2) throw failure
        false
      }
    }
    assertSame(failure, actual)
    assertEquals(2, attempts)
  }

  @Test fun senderChangeWhileWaitingDoesNotResumeOnLaterPoll() {
    val pinned = GmailSenderPolicy(5, "gmail-compose-v2", "send_email", "current_app", mail.sender, "rev1")
    var attempts = 0
    assertThrows(IllegalStateException::class.java) {
      awaitGmailEditor {
        attempts++
        if (attempts == 1) return@awaitGmailEditor false
        pinned.verify(blank.copy(sender = "other@example.org")) { throw AssertionError("wrong sender") }
        true
      }
    }
    assertEquals(2, attempts)
  }

  @Test fun firstUseChecksTheActualAddressAndRequiresAnExactResponse() {
    val calls = mutableListOf<String>()
    current.verify(blank) { from -> calls.add(from); from.uppercase() }
    assertEquals(listOf(mail.sender), calls)
    for (reply in listOf("", "Gmail 当前登录账号", "another@example.org", "name <one@example.org>")) {
      assertThrows(IllegalStateException::class.java) { current.verify(blank) { reply } }
    }
    assertThrows(java.io.IOException::class.java) { current.verify(blank) { throw java.io.IOException() } }
  }

  @Test fun noRegistrationOnUnknownAccountOrNonemptyDraft() {
    val hint = blank.copy(body = "Compose email")
    current.verify(hint) { it }
    current.verify(blank.copy(body = "写邮件")) { it }
    for (draft in listOf(ok, blank.copy(sender = ""), blank.copy(sender = "someone"),
      blank.copy(body = "Signature"), hint.copy(to = ok.to), hint.copy(attachment = true),
      hint.copy(subject = "Re: order"), hint.copy(bcc = null), blank.copy(cc = ok.to))) {
      assertThrows(IllegalStateException::class.java) {
        current.verify(draft) { throw AssertionError("unexpected sender verification") }
      }
    }
  }

  @Test fun bothProtocolGenerationsProtectAnApprovedSender() {
    val pinned = GmailSenderPolicy(5, "gmail-compose-v2", "send_email", "current_app", mail.sender, "rev1")
    val old = GmailSenderPolicy(4, "gmail-compose-v1", "send_email", "", mail.sender, "rev0")
    old.verify(blank) { throw AssertionError("old jobs use the locked preview address") }
    assertThrows(IllegalStateException::class.java) { pinned.verify(blank) { "other@example.org" } }
    for (policy in listOf(old, pinned)) {
      assertThrows(IllegalStateException::class.java) {
        policy.verify(blank.copy(sender = "other@example.org")) { throw AssertionError("wrong sender") }
      }
    }
  }

  @Test fun cannotInterpretInvalidOrLegacySnapshotsAsFirstUse() {
    fun rejected(version: Int = 5, engine: String = "gmail-compose-v2", mode: String = "current_app",
                 sender: String = "Gmail 当前登录账号", revision: String? = null, action: String = "send_email") {
      assertThrows(IllegalArgumentException::class.java) {
        GmailSenderPolicy(version, engine, action, mode, sender, revision)
      }
    }
    rejected(version = 4)
    rejected(version = 4, engine = "gmail-compose-v1", mode = "", sender = mail.sender)
    rejected(version = 6)
    rejected(engine = "gmail-compose-v1")
    rejected(mode = "")
    rejected(action = "direct_message")
    rejected(sender = mail.sender)
    rejected(revision = "rev")
    rejected(revision = "")
  }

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
