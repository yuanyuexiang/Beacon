package com.beacon.executor

import com.beacon.executor.ThunderbirdReceipt.Surface
import org.junit.Assert.*
import org.junit.Test

class ThunderbirdReceiptTest {
  private fun clicked() = ThunderbirdReceipt(100, 7).apply { clickAccepted() }
  private val deadline = 100 + ThunderbirdReceipt.TIMEOUT_MS

  @Test fun onlyReturnToTheOriginOrAssistantAfterTheExactWindowIsGone() {
    val window = MailWindow(7, 3, "original")
    fun check(id: Int?, app: String?, composing: Boolean = false, present: Boolean = false, active: Boolean = true) =
      window.surface(id, app, "beacon", composing, present, active)
    assertEquals(Surface.COMPOSE, check(7, "thunderbird", true, true))
    assertEquals(Surface.TRANSITION, check(7, "thunderbird"))
    assertEquals(Surface.TRANSITION, check(null, null))
    assertEquals(Surface.TRANSITION, check(3, "original", active = false))
    assertEquals(Surface.TRANSITION, check(3, "original", present = true))
    assertEquals(Surface.TRANSITION, check(6, "original"))
    assertEquals(Surface.INTERRUPTED, check(3, "original", composing = true))
    assertEquals(Surface.INTERRUPTED, check(9, "system.crash.dialog"))
    assertEquals(Surface.INTERRUPTED, check(9, "other"))
    assertEquals(Surface.RETURNED, check(3, "original"))
    assertEquals(Surface.RETURNED, check(10, "beacon"))
  }

  @Test fun requiresOurOwnSuccessfulClick() {
    val receipt = ThunderbirdReceipt(100, 7)
    assertEquals(MailOutcome.INTERRUPTED, receipt.result(400, Surface.RETURNED))
    assertEquals(MailOutcome.INTERRUPTED, receipt.result(1500, Surface.RETURNED))
  }

  @Test fun normalCloseNeedsNoToastAndIsNotDeliveryConfirmation() {
    val receipt = clicked()
    assertNull(receipt.result(200, Surface.COMPOSE))
    assertNull(receipt.result(350, Surface.TRANSITION))
    assertNull(receipt.result(500, Surface.RETURNED))
    assertNull(receipt.result(900, Surface.RETURNED))
    assertEquals(MailOutcome.SUBMITTED, receipt.result(1100, Surface.RETURNED))
    assertEquals("submitted", MailOutcome.SUBMITTED.status)
    assertEquals("thunderbird_submitted", MailOutcome.SUBMITTED.code)
  }

  @Test fun transientLossOfWindowIsNotConfirmation() {
    val receipt = clicked()
    assertNull(receipt.result(400, Surface.RETURNED))
    assertNull(receipt.result(700, Surface.TRANSITION))
    assertNull(receipt.result(1200, Surface.RETURNED))
    assertEquals(MailOutcome.OPEN, receipt.result(deadline, Surface.COMPOSE))
    assertEquals(MailOutcome.INTERRUPTED, clicked().result(deadline, Surface.TRANSITION))
    assertEquals(MailOutcome.INTERRUPTED, clicked().result(deadline, Surface.RETURNED))
    assertEquals("unknown", MailOutcome.OPEN.status)
  }

  @Test fun explicitFailureOverridesADismissalAndOtherSignals() {
    for (message in listOf("发送失败", "无法发送邮件：请检查网络", "Message not sent", "Failed to send message: timeout")) {
      val receipt = clicked()
      assertNull(receipt.result(300, Surface.RETURNED))
      receipt.observe(450, message)
      assertEquals(MailOutcome.FAILED, receipt.result(1000, Surface.RETURNED))
      assertEquals(MailOutcome.FAILED, receipt.result(1200, Surface.COMPOSE))
    }
    assertEquals("failed", MailOutcome.FAILED.status)
  }

  @Test fun activeUndoAndUserCancellationPreventConfirmation() {
    for (message in listOf("已撤销", "已保存草稿", "undoing", "Sending cancelled")) {
      val receipt = clicked()
      receipt.observe(200, message)
      assertEquals(MailOutcome.INTERRUPTED, receipt.result(250, Surface.RETURNED))
    }
    val receipt = clicked()
    assertNull(receipt.result(350, Surface.RETURNED, true))
    assertEquals(MailOutcome.INTERRUPTED, receipt.result(deadline, Surface.RETURNED, true))
    val back = clicked()
    back.otherAction(600)
    assertEquals(MailOutcome.INTERRUPTED, back.result(650, Surface.RETURNED))
    assertEquals(MailOutcome.INTERRUPTED, clicked().result(230, Surface.INTERRUPTED))
  }

  @Test fun staleSignalsAndQueuedNotificationsDoNotMisreportASend() {
    for (message in listOf("已加入发件箱", "Queued", "Message sent", "邮件已发送。")) {
      val receipt = clicked()
      receipt.observe(99, "发送失败")
      receipt.otherAction(99)
      receipt.observe(150, message)
      assertNull(receipt.result(400, Surface.RETURNED))
      assertEquals(MailOutcome.SUBMITTED, receipt.result(1200, Surface.RETURNED))
      assertEquals(MailOutcome.OPEN, receipt.result(deadline, Surface.COMPOSE))
    }
  }

  @Test fun appOrServiceInterruptionCannotResumeAStaleObservation() {
    val receipt = clicked()
    assertNull(receipt.result(500, Surface.RETURNED))
    assertEquals(MailOutcome.INTERRUPTED, receipt.result(deadline + 1000, Surface.RETURNED))
    assertEquals("unknown", MailOutcome.INTERRUPTED.status)
  }

  @Test fun resultUploadRetainsThePreciseCodeForEveryOutcome() {
    for (outcome in MailOutcome.values()) {
      assertEquals(outcome.code, ExecutionResultPolicy.resultReason(outcome.code, outcome.status, outcome.detail))
    }
    assertTrue(PhoneMail.needsReview("click_attempted"))
    assertFalse(AutomaticPolicy.canContinue("submitted", false))
    assertTrue(AutomaticPolicy.canContinue("submitted", true))
  }
}
