import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import quote, urljoin, urlsplit

from convertanything.config import ConversionError
from convertanything.processes import Context


def destination(url: str) -> tuple[str, int, str, bool]:
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or "\\" in url
            or any(ord(char) < 33 for char in url)
        ):
            raise ValueError
        secure = parts.scheme == "https"
        port = parts.port or (443 if secure else 80)
        if port != (443 if secure else 80):
            raise ValueError
        host = parts.hostname.encode("idna").decode("ascii")
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses:
            raise ValueError
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if (
                not ip.is_global
                or ip.is_multicast
                or ip.is_reserved
                or (
                    isinstance(ip, ipaddress.IPv6Address)
                    and (ip.ipv4_mapped or ip.sixtofour or ip.teredo)
                )
            ):
                raise ValueError
        return host, port, str(addresses[0][4][0]), secure
    except (ValueError, UnicodeError, OSError) as exc:
        raise ConversionError(
            "URL must resolve exclusively to public HTTP/HTTPS addresses."
        ) from exc


class PinnedConnection(http.client.HTTPConnection):
    def __init__(self, host: str, port: int, address: str, secure: bool, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self.address = address
        self.secure = secure

    def connect(self) -> None:
        self.sock = socket.create_connection((self.address, self.port), timeout=self.timeout)
        if self.secure:
            self.sock = ssl.create_default_context().wrap_socket(
                self.sock, server_hostname=self.host
            )


class Fetcher:
    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.started = time.monotonic()
        self.total = 0

    def get(self, url: str, limit: int) -> tuple[bytes, str, str]:
        for _ in range(6):
            self.ctx.check()
            remaining = self.ctx.settings.fetch_seconds - (time.monotonic() - self.started)
            if remaining <= 0:
                raise ConversionError("Webpage acquisition exceeded its total time limit.")
            host, port, address, secure = destination(url)
            connection = PinnedConnection(host, port, address, secure, min(30, remaining))
            parts = urlsplit(url)
            path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                path += "?" + quote(parts.query, safe="=&%/:?@!$'()*+,;~-._")
            request_started = time.monotonic()
            try:
                connection.request(
                    "GET",
                    path,
                    headers={
                        "User-Agent": "ConvertAnything/0.1",
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                    },
                )
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location:
                        raise ConversionError("Webpage returned a redirect without a destination.")
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    raise ConversionError(f"Webpage returned HTTP {response.status}.")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ConversionError("Compressed webpage responses are not supported.")
                content_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
                result = bytearray()
                while True:
                    self.ctx.check()
                    if (
                        time.monotonic() - request_started > 30
                        or time.monotonic() - self.started > self.ctx.settings.fetch_seconds
                    ):
                        raise ConversionError("Webpage acquisition timed out.")
                    chunk = response.read1(65536)
                    if not chunk:
                        break
                    result.extend(chunk)
                    self.total += len(chunk)
                    if len(result) > limit or self.total > self.ctx.settings.max_fetch_bytes:
                        raise ConversionError("Webpage or assets exceed the download limit.")
                return bytes(result), content_type, url
            except (OSError, http.client.HTTPException) as exc:
                raise ConversionError(
                    "Webpage could not be fetched securely within its deadline."
                ) from exc
            finally:
                connection.close()
        raise ConversionError("Webpage exceeded five redirects.")
