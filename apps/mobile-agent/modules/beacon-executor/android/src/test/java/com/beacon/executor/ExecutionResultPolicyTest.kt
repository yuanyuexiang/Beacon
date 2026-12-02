package com.beacon.executor
import org.junit.Assert.*
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

class ExecutionResultPolicyTest {
  @Test fun unregisteredDialogIsAResultAndNotAChatTextGuess() {
    assertEquals("not_registered", ExecutionResultPolicy.whatsappDialog("电话号码+44 131 496 0632没有 WhatsApp 账户。", true))
    assertEquals("not_registered", ExecutionResultPolicy.whatsappDialog("This phone number isn't on WhatsApp", true))
    assertNull(ExecutionResultPolicy.whatsappDialog("This phone number isn't on WhatsApp", false))
    assertEquals("network_error", ExecutionResultPolicy.whatsappDialog("无法连接，请稍后重试。", false))
  }
  @Test fun pendingServerNullDoesNotBecomeALiteralReason() {
    for (value in listOf(null, "", "null")) assertEquals("target_unverified", ExecutionResultPolicy.resultReason(value, "failed", "未能核对目标电话号码"))
    assertEquals("not_registered", ExecutionResultPolicy.resultReason("not_registered", "unavailable", "没有账户"))
  }
  @Test fun uncertainClickNeverBecomesAnUnregisteredOrRetryableResult() {
    assertEquals("send_unconfirmed", ExecutionResultPolicy.reason("unknown", "网络失败"))
    assertEquals("network_error", ExecutionResultPolicy.reason("failed", "网络失败"))
    assertEquals("account_action_required", ExecutionResultPolicy.reason("needs_action", "请登录"))
    assertEquals("messaging_unavailable", ExecutionResultPolicy.reason("unavailable", "无私信入口"))
  }
  @Test fun sendStepTimingOutAfterItStartedIsUnknownNeverFailed() {
    val started = CountDownLatch(1)
    val release = CountDownLatch(1)
    val clicks = AtomicInteger()
    // A slow main thread has begun the send step and clicks only after the caller gave up waiting.
    val call = UiCall { started.countDown(); release.await(); clicks.incrementAndGet() }
    val main = Thread(call).apply { start() }
    assertTrue(started.await(5, TimeUnit.SECONDS))
    val timeout = try { call.await(50, TimeUnit.MILLISECONDS); null } catch (e: UiTimeout) { e }
    assertNotNull(timeout)
    assertTrue(timeout!!.mayHaveRun)
    release.countDown(); main.join(5000)
    assertEquals(1, clicks.get())
    assertEquals("unknown", ExecutionResultPolicy.interrupted(false, ExecutionResultPolicy.sendStepError(timeout)))
    assertTrue(ExecutionResultPolicy.sendStepError(timeout) is SendUncertain)
  }
  @Test fun sendStepCancelledBeforeItStartedIsProvablyUnsentAndNeverRunsLater() {
    val clicks = AtomicInteger()
    // Posted, but the busy main thread has not reached it before the caller's deadline.
    val call = UiCall { clicks.incrementAndGet() }
    val timeout = try { call.await(20, TimeUnit.MILLISECONDS); null } catch (e: UiTimeout) { e }
    assertNotNull(timeout)
    assertFalse(timeout!!.mayHaveRun)
    call.run() // The main thread drains its queue afterwards: the cancelled step must stay inert.
    assertEquals(0, clicks.get())
    assertEquals("failed", ExecutionResultPolicy.interrupted(false, ExecutionResultPolicy.sendStepError(timeout)))
    // A click persisted before dispatch stays unknown whatever is thrown later.
    assertEquals("unknown", ExecutionResultPolicy.interrupted(true, timeout))
  }
  @Test fun finishedStepsReturnOrKeepTheirPreSendOutcome() {
    val ok = UiCall { 7 }
    ok.run()
    assertEquals(7, ok.await(1, TimeUnit.SECONDS))
    val missing = UiCall<Unit> { throw NeedsPhoneAction("未找到发送按钮") }
    missing.run()
    val failure = try { missing.await(1, TimeUnit.SECONDS); null } catch (e: NeedsPhoneAction) { e }
    assertNotNull(failure)
    assertEquals("needs_action", ExecutionResultPolicy.interrupted(false, ExecutionResultPolicy.sendStepError(failure!!)))
    assertEquals("unavailable", ExecutionResultPolicy.interrupted(false, ExecutionFailure("not_registered", "unavailable", "没有账户")))
    assertEquals("unavailable", ExecutionResultPolicy.interrupted(false, ContactUnavailable("无私信入口")))
    assertEquals("failed", ExecutionResultPolicy.interrupted(false, IllegalStateException("目标改变或已暂停")))
    assertEquals("unknown", ExecutionResultPolicy.interrupted(true, IllegalStateException("发送点击未完成")))
  }
}
