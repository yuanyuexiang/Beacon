package com.beacon.executor

import org.junit.Assert.*
import org.junit.Test

class TaskScreenTest {
  @Test fun manualOrLockedNeverRequestsScreenTime() {
    val screen = TaskScreen { fail("must not acquire"); null }
    screen.start(false, true)
    screen.start(true, false)
    screen.stop()
  }

  @Test fun automaticTaskIsBoundedAndCanBeStoppedTwice() {
    val events = mutableListOf<String>()
    val screen = TaskScreen { timeout ->
      events.add("start $timeout")
      val release: () -> Unit = { events.add("stop") }
      release
    }
    repeat(2) {
      screen.start(true, true)
      screen.start(true, true)
      screen.stop()
      screen.stop()
    }
    assertEquals(listOf("start 120000", "stop", "start 120000", "stop"), events)
  }

  @Test fun unavailablePowerControlDoesNotBlockCleanupOrTheNextTask() {
    var attempts = 0
    val screen = TaskScreen {
      when (++attempts) {
        1 -> null
        2 -> throw SecurityException()
        else -> { { throw IllegalStateException() } }
      }
    }
    repeat(4) { screen.start(true, true); screen.stop() }
    assertEquals(4, attempts)
  }
}
