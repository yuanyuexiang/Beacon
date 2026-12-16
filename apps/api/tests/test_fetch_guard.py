"""抓取的连接期公网校验（DNS 重绑定）与总时限；全部使用假 DNS／假网络流，不访问网络。"""

import types

import httpcore
import httpx
import pytest

from app.integrations import fetcher

PUBLIC = "93.184.216.34"
RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 15\r\n\r\n<html>ok</html>"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeStream(httpcore.NetworkStream):
    def __init__(self, backend: "FakeBackend", peer: tuple[str, int]) -> None:
        self.backend = backend
        self.peer = peer
        self.chunks = list(backend.chunks)

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        self.backend.read_timeouts.append(timeout)
        if self.backend.read_hook:
            self.backend.read_hook(timeout)
        return self.chunks.pop(0) if self.chunks else b""

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.backend.written.append(buffer)

    def close(self) -> None:
        pass

    def start_tls(self, ssl_context, server_hostname=None, timeout=None) -> httpcore.NetworkStream:
        self.backend.sni.append(server_hostname)
        return self

    def get_extra_info(self, info: str):
        return self.peer if info == "server_addr" else None


class FakeBackend(httpcore.NetworkBackend):
    def __init__(self, chunks=(RESPONSE,), peer: str | None = None, read_hook=None) -> None:
        self.chunks = list(chunks)
        self.peer = peer
        self.read_hook = read_hook
        self.connected: list[tuple[str, int, float | None]] = []
        self.sni: list[str | None] = []
        self.written: list[bytes] = []
        self.read_timeouts: list[float | None] = []

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connected.append((host, port, timeout))
        return FakeStream(self, (self.peer or host, port))

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise AssertionError("不应使用 unix socket")

    def sleep(self, seconds: float) -> None:
        pass


def dns(monkeypatch, answers: dict[str, tuple[list[str], list[str]]]) -> list[tuple[str, object]]:
    """answers: host ->（请求前检查时的地址，建立连接时的地址）。建立连接的解析会带端口。"""
    calls: list[tuple[str, object]] = []

    def getaddrinfo(host, port, *args, **kwargs):
        calls.append((host, port))
        checked, connected = answers[host]
        return [(2, 1, 6, "", (address, port or 0)) for address in (checked if port is None else connected)]

    monkeypatch.setattr(fetcher.socket, "getaddrinfo", getaddrinfo)
    return calls


def install(monkeypatch, backend: FakeBackend) -> None:
    # 隔离 macOS 系统代理，确保测试走受控的直连路径。代理分支另有独立测试。
    monkeypatch.setattr(fetcher.urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(httpcore, "SyncBackend", lambda: backend)


def get(url: str, **kwargs):
    return fetcher.fetch(url, max_bytes=100_000, timeout=15, user_agent="t", **kwargs)


def test_connection_is_pinned_to_the_checked_public_ip(monkeypatch):
    calls = dns(monkeypatch, {"menu.example.com": ([PUBLIC], [PUBLIC])})
    backend = FakeBackend()
    install(monkeypatch, backend)
    result = get("https://menu.example.com/menu")
    assert result.status == 200 and result.body == b"<html>ok</html>"
    # 连接的是校验过的 IP，而不是交给底层再次解析的域名；SNI 与 Host 仍为原域名。
    assert [c[:2] for c in backend.connected] == [(PUBLIC, 443)]
    assert backend.sni == ["menu.example.com"]
    assert b"Host: menu.example.com" in b"".join(backend.written)
    assert ("menu.example.com", 443) in calls  # 建立连接时重新解析并校验


def test_dns_rebinding_between_check_and_connect_is_blocked(monkeypatch):
    dns(monkeypatch, {"rebind.example.com": ([PUBLIC], ["127.0.0.1"])})
    backend = FakeBackend()
    install(monkeypatch, backend)
    with pytest.raises(fetcher.FetchBlocked, match="公网"):
        get("http://rebind.example.com/menu.pdf")
    assert backend.connected == []  # 请求从未发往内网地址


def test_every_redirect_hop_is_checked_at_connect_time(monkeypatch):
    dns(monkeypatch, {"menu.example.com": ([PUBLIC], [PUBLIC]), "next.example.com": ([PUBLIC], ["10.0.0.8"])})
    redirect = b"HTTP/1.1 302 Found\r\nLocation: http://next.example.com/secret\r\nContent-Length: 0\r\n\r\n"
    backend = FakeBackend(chunks=[redirect])
    install(monkeypatch, backend)
    with pytest.raises(fetcher.FetchBlocked, match="公网"):
        get("http://menu.example.com/menu")
    assert [c[0] for c in backend.connected] == [PUBLIC]


def test_mixed_answers_and_unexpected_peer_are_blocked(monkeypatch):
    dns(monkeypatch, {"menu.example.com": ([PUBLIC], [PUBLIC, "169.254.169.254"])})
    backend = FakeBackend()
    install(monkeypatch, backend)
    with pytest.raises(fetcher.FetchBlocked, match="公网"):
        get("http://menu.example.com/")
    assert backend.connected == []

    dns(monkeypatch, {"menu.example.com": ([PUBLIC], [PUBLIC])})
    backend = FakeBackend(peer="192.168.1.10")
    install(monkeypatch, backend)
    with pytest.raises(fetcher.FetchBlocked, match="公网"):
        get("http://menu.example.com/")


def test_ip_check_disabled_keeps_hostname_and_literal_blocks(monkeypatch):
    # 本机解析器映射到代理地址（fake-ip）时可关闭 IP 检查：不解析、不阻断，交给底层按域名连接。
    def getaddrinfo(*args, **kwargs):
        raise AssertionError("关闭 IP 检查后不应解析域名")

    monkeypatch.setattr(fetcher.socket, "getaddrinfo", getaddrinfo)
    backend = FakeBackend()
    install(monkeypatch, backend)
    assert get("http://menu.example.com/", resolve_check=False).status == 200
    assert [c[:2] for c in backend.connected] == [("menu.example.com", 80)]
    with pytest.raises(fetcher.FetchBlocked):
        get("http://127.0.0.1/", resolve_check=False)


def test_pinned_transport_replaces_the_pool_backend():
    transport = fetcher.pinned_transport()
    assert isinstance(transport._pool._network_backend, fetcher.GuardedBackend)


def test_slow_drip_body_hits_total_deadline(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(fetcher, "time", types.SimpleNamespace(monotonic=clock))
    served = []

    class Drip(httpx.SyncByteStream):
        def __iter__(self):
            while True:
                clock.now += 14  # 每块都低于 15 秒的单次读取超时
                served.append(1)
                yield b"x"

    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=Drip()))
    with pytest.raises(fetcher.FetchDeadlineExceeded, match="总时限 60 秒"):
        get("http://menu.example.com/", transport=transport, resolve_check=False)
    assert len(served) <= 5  # 60 秒内最多 4 块，第 5 块到达时中止
    with pytest.raises(fetcher.FetchDeadlineExceeded, match="总时限 20 秒"):
        get("http://menu.example.com/", transport=transport, resolve_check=False, total_timeout=20)


def test_slow_drip_headers_are_bounded_at_socket_level(monkeypatch):
    dns(monkeypatch, {"menu.example.com": ([PUBLIC], [PUBLIC])})
    clock = Clock()
    monkeypatch.setattr(fetcher, "time", types.SimpleNamespace(monotonic=clock))

    def advance(timeout):
        clock.now += 14

    head = b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 2\r\n\r\nok"
    backend = FakeBackend(chunks=[bytes([b]) for b in head], read_hook=advance)
    install(monkeypatch, backend)
    with pytest.raises(fetcher.FetchDeadlineExceeded):
        get("http://menu.example.com/")
    # 每次读取的超时不超过剩余总时限；60 秒内只允许少量读取，不会把响应头逐字节读完。
    assert len(backend.read_timeouts) <= 5
    assert backend.read_timeouts[-1] is not None and backend.read_timeouts[-1] <= 60 - 14 * 4


def test_read_timeout_after_deadline_is_reported_as_deadline(monkeypatch):
    dns(monkeypatch, {"menu.example.com": ([PUBLIC], [PUBLIC])})
    clock = Clock()
    monkeypatch.setattr(fetcher, "time", types.SimpleNamespace(monotonic=clock))

    def expire(timeout):
        clock.now += 61
        raise httpcore.ReadTimeout("timed out")

    install(monkeypatch, FakeBackend(read_hook=expire))
    with pytest.raises(fetcher.FetchDeadlineExceeded):
        get("http://menu.example.com/")

    def slow(timeout):
        clock.now += 5
        raise httpcore.ReadTimeout("timed out")

    install(monkeypatch, FakeBackend(read_hook=slow))
    with pytest.raises(httpx.ReadTimeout):  # 未到总时限的普通超时保持原语义（可重试）
        get("http://menu.example.com/")


def test_environment_proxy_keeps_httpx_proxy_path(monkeypatch):
    from app.integrations import fetcher

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    assert fetcher.env_proxy("https://restaurant.example/menu")
    monkeypatch.setenv("NO_PROXY", "restaurant.example")
    assert not fetcher.env_proxy("https://restaurant.example/menu")
    monkeypatch.delenv("HTTPS_PROXY")
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    assert not fetcher.env_proxy("https://restaurant.example/menu")
