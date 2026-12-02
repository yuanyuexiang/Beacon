"""进程内失败次数限速：登录与手机配对等未登录入口使用。

API 以单进程运行；重启后计数清零。只统计失败，成功后清除对应键。
"""

import threading
import time
from collections import deque

from fastapi import HTTPException, Request


class Throttle:
    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> deque[float]:
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        return hits

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._recent(key, time.monotonic())) >= self.limit

    def fail(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._recent(key, now).append(now)
            if len(self._hits) > 10000:
                for stale in [k for k, v in self._hits.items() if not v or v[-1] <= now - self.window]:
                    del self._hits[stale]

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()


def client_ip(request: Request) -> str:
    # 生产经 Traefik → Next 代理；Traefik 会覆盖客户端自带的 X-Forwarded-For，首项为真实来源。
    forwarded = request.headers.get("x-forwarded-for", "")
    first = forwarded.split(",", 1)[0].strip()
    return first or (request.client.host if request.client else "unknown")


def check(*pairs: tuple[Throttle, str]) -> None:
    if any(t.blocked(key) for t, key in pairs):
        raise HTTPException(429, "尝试次数过多，请稍后再试")


LOGIN_USER_IP = Throttle(10, 15 * 60)
LOGIN_IP = Throttle(30, 15 * 60)
LOGIN_USER = Throttle(100, 15 * 60)
PAIR_IP = Throttle(20, 5 * 60)
PAIR_GLOBAL = Throttle(200, 5 * 60)
ALL = (LOGIN_USER_IP, LOGIN_IP, LOGIN_USER, PAIR_IP, PAIR_GLOBAL)


def clear_all() -> None:
    for t in ALL:
        t.clear()
