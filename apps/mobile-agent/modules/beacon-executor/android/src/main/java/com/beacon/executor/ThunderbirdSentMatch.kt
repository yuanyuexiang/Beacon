package com.beacon.executor

import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

/** In-memory evidence for this click only. No mailbox text is persisted or returned to the server. */
internal class ThunderbirdSentMatch(
  private val draft: ThunderbirdDraft,
  private val sender: String,
  private val clickedAt: Long,
  zone: ZoneId = ZoneId.systemDefault()
) {
  companion object {
    const val CODE = "thunderbird_sent_folder_confirmed"
    val folders = setOf("已发邮件", "已发送", "已发送邮件", "寄件備份", "Sent", "Sent Mail", "Sent Items")
    private val labels = setOf(listOf("发件人", "收件人"), listOf("寄件者", "收件者"), listOf("From", "To"))
    private val timePatterns = listOf("H:mm", "HH:mm", "h:mm a", "hh:mm a")
    private val datePatterns = listOf("yyyy年M月d日 H:mm:ss", "yyyy年M月d日 HH:mm:ss",
      "MMM d, yyyy h:mm:ss a", "d MMM yyyy HH:mm:ss", "MMM d, yyyy, h:mm:ss a", "d MMM yyyy, HH:mm:ss",
      "MMM d, yyyy HH:mm:ss", "d MMM yyyy h:mm:ss a", "MMMM d, yyyy h:mm:ss a", "d MMMM yyyy HH:mm:ss",
      "MMMM d, yyyy, h:mm:ss a", "d MMMM yyyy, HH:mm:ss", "MMMM d, yyyy 'at' h:mm:ss a", "d MMMM yyyy 'at' HH:mm:ss")
    private fun spaces(s: String) = s.replace('\u202f', ' ').replace('\u00a0', ' ')
    private fun lines(s: String) = s.replace("\r\n", "\n")
    private const val MAX_SEND_DELAY_SECONDS = 12
  }

  // Generate the allowed values rather than loosely parsing a localized or relative timestamp.
  private val seconds = (0..MAX_SEND_DELAY_SECONDS).map { Instant.ofEpochMilli(clickedAt).plusSeconds(it.toLong()).atZone(zone) }
  private val minutes = timePatterns.flatMap { pattern ->
    val fmt = DateTimeFormatter.ofPattern(pattern, Locale.US)
    seconds.map { fmt.format(it) }
  }.toSet()
  private val times = datePatterns.map { DateTimeFormatter.ofPattern(it, Locale.US) }

  fun account(value: String) = value.equals(sender, ignoreCase = true)

  fun candidate(subject: String, date: String, preview: String = ""): Boolean {
    if (subject != draft.subject || spaces(date) !in minutes) return false
    // A displayed recipient can rule out a different customer with the same subject.
    // Names and snippets are never proof of an address. Require the details sheet later.
    val recipient = spaces(preview).substringBefore(" – ", "").trim()
      .removePrefix("收件人：").removePrefix("To:").trim()
    return '@' !in recipient || ThunderbirdDraft.singleRecipient(recipient)?.equals(draft.to, true) == true
  }

  fun content(subject: String, body: String) =
    subject == draft.subject && lines(body) == lines(draft.body) && body.isNotBlank()

  fun details(folder: String, titles: List<String>, addresses: List<String>, timestamp: String, now: Long): Boolean {
    if (folder !in folders || titles !in labels || addresses.size != 2 || !account(addresses.first()) ||
        !addresses.last().equals(draft.to, ignoreCase = true) || now < clickedAt) return false
    return seconds.any { second ->
      second.toEpochSecond() <= now / 1000 && times.any { it.format(second) == spaces(timestamp) }
    }
  }
}
