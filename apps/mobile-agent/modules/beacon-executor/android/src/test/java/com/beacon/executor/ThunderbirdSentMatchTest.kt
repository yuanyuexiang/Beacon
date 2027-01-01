package com.beacon.executor

import java.time.Instant
import java.time.ZoneId
import org.junit.Assert.*
import org.junit.Test

class ThunderbirdSentMatchTest {
  private val sender = "office@example.com"
  private val to = "desk+print@shop.co.uk"
  private val draft = ThunderbirdDraft(8, "thunderbird-app-v1", "send_email", "current_app", to,
    "Beacon Thunderbird 发送测试", "你好\r\nSecond line + & #")
  private val clicked = Instant.parse("2027-01-01T13:23:59.945Z").toEpochMilli()
  private val match = ThunderbirdSentMatch(draft, sender, clicked, ZoneId.of("Asia/Shanghai"))

  private fun details(
    date: String = "2027年1月1日 21:23:59", folder: String = "已发邮件",
    titles: List<String> = listOf("发件人", "收件人"), addresses: List<String> = listOf(sender, to),
    now: Long = clicked + 20_000
  ) = match.details(folder, titles, addresses, date, now)

  @Test fun subjectAndMinuteAreOnlyForChoosingTheRow() {
    assertTrue(match.candidate(draft.subject, "21:23"))
    assertTrue(match.candidate(draft.subject, "21:24"))
    assertTrue(match.candidate(draft.subject, "9:24 PM"))
    assertFalse(match.candidate("Re: " + draft.subject, "21:23"))
    assertFalse(match.candidate(draft.subject, "21:22"))
    assertFalse(match.candidate(draft.subject, "昨天"))
    assertFalse(details(date = "21:23"))
    assertTrue(match.candidate(draft.subject, "21:23", "收件人： $to – 你好"))
    assertFalse(match.candidate(draft.subject, "21:23", "To: different@example.net – 你好"))
    assertFalse(match.candidate(draft.subject, "21:23", "收件人： $to, other@example.com – 你好"))
  }

  @Test fun onlyFullBodyAndExactSubject() {
    assertTrue(match.content(draft.subject, "你好\nSecond line + & #"))
    assertFalse(match.content(draft.subject, "你好"))
    assertFalse(match.content(draft.subject, draft.body + "\n签名"))
    assertFalse(match.content(draft.subject + " ", draft.body))
    assertFalse(match.content(draft.subject, ""))
  }

  @Test fun requiresTheCorrectAccountAndAUniqueExplicitRecipient() {
    assertTrue(match.account("OFFICE@example.com"))
    assertFalse(match.account("other@example.com"))
    assertTrue(details())
    assertFalse(details(addresses = listOf(to, sender)))
    assertFalse(details(addresses = listOf(sender, to, to)))
    assertFalse(details(addresses = listOf(sender, "desk@shop.co.uk")))
    assertFalse(details(titles = listOf("发件人", "抄送")))
    assertFalse(details(folder = "发件箱"))
    assertFalse(details(folder = "Inbox"))
    assertFalse(details(folder = ""))
  }

  @Test fun supportsLocalizedSecondResolutionAndMinuteRollover() {
    assertTrue(details(date = "2027年1月1日 21:24:01"))
    assertTrue(details(date = "January 1, 2027, 9:24:01 PM", folder = "Sent", titles = listOf("From", "To")))
    assertTrue(details(date = "1 January 2027, 21:24:01", folder = "Sent Mail", titles = listOf("From", "To")))
    assertFalse(details(date = "2027年1月1日 21:23:58"))
    assertFalse(details(date = "2027年1月1日 21:24:12"))
    assertFalse(details(date = "2027年1月1日 21:24:10", now = clicked + 8_000))
    assertFalse(details(date = "2026年12月31日 21:23:59"))
    assertFalse(details(date = "2027年1月1日 13:23:59"))
    assertFalse(details(now = clicked - 1))
  }

  @Test fun onlyInspectAfterTheSendWindowClosesWithoutUndoOrFailure() {
    val receipt = ThunderbirdReceipt(100, clicked)
    assertFalse(receipt.mayInspect(8099, true, false))
    assertFalse(receipt.mayInspect(8100, false, false))
    assertFalse(receipt.mayInspect(8100, true, true))
    assertTrue(receipt.mayInspect(8100, true, false))
    receipt.observe(2000, "已加入发件箱")
    assertFalse(receipt.confirmed(8100, true, false))
    assertTrue(receipt.mayInspect(8100, true, false))
    for (error in listOf("发送失败", "已撤消", "undoing", "Failed to send")) {
      val failed = ThunderbirdReceipt(100, clicked)
      failed.observe(1000, error)
      assertFalse(failed.mayInspect(8100, true, false))
    }
  }
}
