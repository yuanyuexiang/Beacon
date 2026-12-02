"""外部 URL 抓取：逐跳阻断本机/内网/链路本地地址，限制重定向次数、大小与超时；按魔数识别类型。
不做任何解析；结果只包含字节与元数据。测试可注入 transport。

公网校验在两处执行：请求前按 URL 解析一次（快速拒绝），实际建立 TCP 连接时再解析一次并只连接
刚校验过的 IP（防 DNS 重绑定：检查与连接之间域名改指内网）。TLS 的 SNI 与证书校验仍使用原域名。
若进程配置了 HTTP(S)_PROXY 等环境代理，连接由代理解析域名，只能保留请求前的校验。"""

import ipaddress
import socket
import ssl
import time
import typing
import urllib.request
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpcore
import httpx

MAX_REDIRECTS = 5
# 单次抓取（含全部重定向与正文读取）的总时限下限；按 timeout 放大，避免慢速滴流长期占用线程。
MIN_TOTAL_SECONDS = 60.0
TOTAL_TIMEOUT_FACTOR = 4


class FetchBlocked(Exception):
    """策略阻断（非网络错误）：内网地址、协议不允许等。"""


class FetchDeadlineExceeded(FetchBlocked):
    """超过单次抓取的总时限（含正文读取）；不作为临时网络故障重试。"""


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str | None
    body: bytes
    kind: str  # pdf / image / html / unknown
    retry_after: str | None = None


def _public_ip(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(str(address).split("%")[0])
    except ValueError:
        return False
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast)


def _literal_private(host: str) -> bool:
    """不查 DNS 的字面量判断：localhost、无点主机名、以及直接写成 IP 的内网/本机地址。"""
    host = host.strip("[]").lower()
    if host in ("localhost",) or host.endswith(".localhost") or host.endswith(".local") or "." not in host:
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return not _public_ip(host)


def _resolve(host: str, port: int | None = None) -> list[str]:
    host = host.strip("[]").lower()
    try:
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise FetchBlocked(f"域名无法解析：{host}") from e
    return list(dict.fromkeys(str(ai[4][0]) for ai in infos))


def _is_public_host(host: str, resolve: bool = True) -> bool:
    if _literal_private(host):
        return False
    if not resolve:
        return True
    return all(_public_ip(a) for a in _resolve(host))


def check_url(url: str, resolve: bool = True) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https"):
        raise FetchBlocked(f"不允许的协议：{u.scheme or '(空)'}")
    if not u.hostname:
        raise FetchBlocked("URL 缺少主机名")
    if u.port and u.port not in (80, 443, 8080, 8443):
        raise FetchBlocked(f"不允许的端口：{u.port}")
    if not _is_public_host(u.hostname, resolve=resolve):
        raise FetchBlocked(f"目标不是公网地址：{u.hostname}")


Remaining = typing.Callable[[], float]


def _bounded(timeout: float | None, remaining: Remaining | None) -> float | None:
    if remaining is None:
        return timeout
    left = remaining()
    return left if timeout is None else min(timeout, left)


class _DeadlineNetworkStream(httpcore.NetworkStream):
    """每次读写/TLS 握手的超时不超过剩余总时限，覆盖响应头和正文的慢速滴流。"""

    def __init__(self, stream: httpcore.NetworkStream, remaining: Remaining) -> None:
        self._stream = stream
        self._remaining = remaining

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._stream.read(max_bytes, _bounded(timeout, self._remaining))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._stream.write(buffer, _bounded(timeout, self._remaining))

    def close(self) -> None:
        self._stream.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        stream = self._stream.start_tls(ssl_context, server_hostname, _bounded(timeout, self._remaining))
        return _DeadlineNetworkStream(stream, self._remaining)

    def get_extra_info(self, info: str) -> typing.Any:
        return self._stream.get_extra_info(info)


class GuardedBackend(httpcore.NetworkBackend):
    """check_ip 时建立连接前重新解析并校验全部地址，只连接校验过的公网 IP，连接后再核对对端地址；
    给定 remaining 时每次连接、握手与读写都受剩余总时限约束。"""

    def __init__(
        self,
        inner: httpcore.NetworkBackend | None = None,
        remaining: Remaining | None = None,
        check_ip: bool = True,
    ) -> None:
        self._inner = inner or httpcore.SyncBackend()
        self._remaining = remaining
        self._check_ip = check_ip

    def _wrap(self, stream: httpcore.NetworkStream) -> httpcore.NetworkStream:
        return _DeadlineNetworkStream(stream, self._remaining) if self._remaining else stream

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        if not self._check_ip:
            return self._wrap(
                self._inner.connect_tcp(
                    host,
                    port,
                    timeout=_bounded(timeout, self._remaining),
                    local_address=local_address,
                    socket_options=socket_options,
                )
            )
        if _literal_private(host):
            raise FetchBlocked(f"目标不是公网地址：{host}")
        addresses = _resolve(host, port)
        if not addresses or not all(_public_ip(a) for a in addresses):
            raise FetchBlocked(f"目标不是公网地址：{host}")
        error: Exception | None = None
        for address in addresses:
            try:
                stream = self._inner.connect_tcp(
                    address,
                    port,
                    timeout=_bounded(timeout, self._remaining),
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                error = e
                continue
            peer = stream.get_extra_info("server_addr")
            if not peer or not _public_ip(str(peer[0])):
                stream.close()
                raise FetchBlocked(f"目标不是公网地址：{host}")
            return self._wrap(stream)
        raise error or httpcore.ConnectError(f"无法连接：{host}")

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.NetworkStream:
        raise FetchBlocked("不允许的连接方式")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


def env_proxy(url: str) -> bool:
    """进程环境配置了代理（用户在 Clash 等工具中自行管理）时沿用 httpx 的环境代理；
    此时由代理解析域名，只保留请求前的地址校验。"""
    parts = urlparse(url)
    proxies = urllib.request.getproxies()
    if not (proxies.get(parts.scheme) or proxies.get("all")):
        return False
    return not urllib.request.proxy_bypass(parts.hostname or "")


def pinned_transport(backend: httpcore.NetworkBackend | None = None) -> httpx.HTTPTransport:
    """httpx 未公开 network_backend 参数：替换连接池后端；结构不符时明确失败，不静默退回直连。"""
    transport = httpx.HTTPTransport()
    pool = transport._pool
    if type(pool) is not httpcore.ConnectionPool or not isinstance(
        getattr(pool, "_network_backend", None), httpcore.NetworkBackend
    ):
        raise RuntimeError("httpx 连接池结构不受支持，无法固定已校验的连接地址")
    pool._network_backend = backend or GuardedBackend()
    return transport


class _DeadlineBody(httpx.SyncByteStream):
    """原始正文逐块检查总时限：注入 transport 或走环境代理时的兜底（这两种情况不经过 GuardedBackend）。"""

    def __init__(self, stream: httpx.SyncByteStream, remaining: Remaining) -> None:
        self._stream = stream
        self._remaining = remaining

    def __iter__(self) -> typing.Iterator[bytes]:
        for chunk in self._stream:
            self._remaining()
            yield chunk

    def close(self) -> None:
        self._stream.close()


def sniff_kind(body: bytes, content_type: str | None) -> str:
    head = body[:16]
    if head.startswith(b"%PDF"):
        return "pdf"
    if (
        head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"RIFF"))
        or head[:4] == b"RIFF"
        and body[8:12] == b"WEBP"
    ):
        return "image"
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct == "application/pdf":
        return "pdf"
    if ct.startswith("image/"):
        return "image"
    low = body[:2048].lower()
    if ct in ("text/html", "application/xhtml+xml") or b"<html" in low or b"<!doctype html" in low:
        return "html"
    return "unknown"


def fetch(
    url: str,
    *,
    max_bytes: int,
    timeout: float,
    user_agent: str,
    transport: httpx.BaseTransport | None = None,
    resolve_check: bool = True,
    total_timeout: float | None = None,
) -> FetchResult:
    """timeout 为单次连接/读写超时；total_timeout 为整个抓取（含重定向、响应头与正文）的总时限，
    默认 max(60 秒, 4×timeout)。超出时抛 FetchDeadlineExceeded，不按临时网络故障重试。"""
    limit = total_timeout if total_timeout is not None else max(MIN_TOTAL_SECONDS, timeout * TOTAL_TIMEOUT_FACTOR)
    deadline = time.monotonic() + limit
    message = f"抓取超过总时限 {limit:g} 秒（含正文读取），已中止"

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise FetchDeadlineExceeded(message)
        return left

    check_url(url, resolve_check)
    if transport is None and not env_proxy(url):
        transport = pinned_transport(GuardedBackend(remaining=remaining, check_ip=resolve_check))
    current = url
    try:
        with httpx.Client(
            follow_redirects=False, timeout=timeout, transport=transport, headers={"User-Agent": user_agent}
        ) as c:
            for _ in range(MAX_REDIRECTS + 1):
                check_url(current, resolve_check)
                with c.stream("GET", current, timeout=min(timeout, remaining())) as r:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        current = urljoin(current, r.headers["location"])
                        continue
                    if isinstance(r.stream, httpx.SyncByteStream):
                        r.stream = _DeadlineBody(r.stream, remaining)
                    buf = bytearray()
                    for chunk in r.iter_bytes():
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise FetchBlocked(f"响应超过大小上限 {max_bytes} 字节")
                    body = bytes(buf)
                    ct = r.headers.get("content-type")
                    return FetchResult(
                        url=url,
                        final_url=current,
                        status=r.status_code,
                        content_type=ct,
                        body=body,
                        kind=sniff_kind(body, ct),
                        retry_after=r.headers.get("retry-after"),
                    )
    except httpx.TimeoutException as e:
        # 单次超时被压缩到剩余总时限时，按总时限报告，避免调用方当作临时故障重试。
        if time.monotonic() >= deadline:
            raise FetchDeadlineExceeded(message) from e
        raise
    raise FetchBlocked(f"重定向超过 {MAX_REDIRECTS} 次")
