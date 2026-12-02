"""Guarded downloader and text extraction for published method sources.

The server fetches source pages itself, so every URL (including each redirect hop)
must be https and resolve only to globally routable addresses.
"""

from __future__ import annotations

import io
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from labfactory import library

MAX_REDIRECTS = 3
MAX_BODY_BYTES = 5 * 1024 * 1024
TIMEOUT_SECONDS = 10.0
USER_AGENT = "LabFactory/0.1 (source finder)"
ALLOWED_CONTENT_TYPES = frozenset(
    {"text/html", "application/pdf", "application/xml", "text/xml", "application/json", "text/plain"}
)
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class FetchRefused(Exception):
    """The URL, response or document was refused by the fetch guard."""


class FetchUnavailable(FetchRefused):
    """The source could not be reached in time or was overloaded; trying again later may work."""


def unavailable_status(status: int) -> bool:
    return status == 429 or status >= 500


@dataclass(frozen=True)
class Fetched:
    url: str
    content_type: str
    body: bytes


def new_client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT_SECONDS, follow_redirects=False, headers={"User-Agent": USER_AGENT})


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_public(ip.ipv4_mapped)
        if ip in _NAT64:
            return _is_public(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return ip.is_global and not ip.is_multicast


def _split(url: str) -> tuple[httpx.URL, str]:
    try:
        parsed = httpx.URL(url)
        host = parsed.raw_host.decode("ascii")
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise FetchRefused("Invalid URL.") from exc
    return parsed, host


def _host_header(parsed: httpx.URL, host: str) -> str:
    shown = f"[{host}]" if ":" in host else host
    return f"{shown}:{parsed.port}" if parsed.port else shown


def check_url(url: str, resolve=socket.getaddrinfo) -> list[str]:
    """Refuse non-https URLs and non-public addresses; return the checked addresses."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise FetchRefused("Only https URLs are allowed.")
    if parts.username or parts.password or "@" in parts.netloc:
        raise FetchRefused("URLs with credentials are not allowed.")
    parsed, host = _split(url)
    if not host:
        raise FetchRefused("URL has no host.")
    try:
        port = parsed.port or 443
        infos = resolve(host, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError) as exc:
        raise FetchRefused(f"Could not resolve {host}.") from exc
    addresses = [info[4][0] for info in infos]
    if not addresses:
        raise FetchRefused(f"Could not resolve {host}.")
    checked: list[str] = []
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address.split("%")[0])
        except ValueError as exc:
            raise FetchRefused(f"Unusable address for {host}.") from exc
        if not _is_public(ip):
            raise FetchRefused(f"{host} resolves to a non-public address.")
        checked.append(str(ip))
    return checked


def fetch_url(client: httpx.Client, url: str, *, resolve=socket.getaddrinfo) -> Fetched:
    current = url
    deadline = time.monotonic() + TIMEOUT_SECONDS
    for hop in range(MAX_REDIRECTS + 1):
        if time.monotonic() > deadline:
            raise FetchUnavailable("Fetch timed out.")
        pinned_ip = check_url(current, resolve)[0]
        parsed, host = _split(current)
        # Connect to the address we checked (no second lookup); keep Host and TLS SNI/cert on the real name.
        host_header = _host_header(parsed, host)
        pinned_url = parsed.copy_with(host=pinned_ip)
        client.cookies.clear()
        try:
            with client.stream(
                "GET",
                pinned_url,
                headers={"Host": host_header},
                extensions={"sni_hostname": host},
                follow_redirects=False,
            ) as response:
                client.cookies.clear()
                if response.status_code in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        raise FetchRefused("Redirect without a Location header.")
                    if hop == MAX_REDIRECTS:
                        raise FetchRefused("Too many redirects.")
                    current = urljoin(current, location)
                    continue
                if response.status_code != 200:
                    refused = FetchUnavailable if unavailable_status(response.status_code) else FetchRefused
                    raise refused(f"Source returned HTTP {response.status_code}.")
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if content_type not in ALLOWED_CONTENT_TYPES:
                    raise FetchRefused(f"Content type {content_type or 'unknown'} is not allowed.")
                declared = response.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
                    raise FetchRefused("Source is larger than 5 MB.")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if time.monotonic() > deadline:
                        raise FetchUnavailable("Fetch timed out.")
                    if len(body) > MAX_BODY_BYTES:
                        raise FetchRefused("Source is larger than 5 MB.")
                return Fetched(url=current, content_type=content_type, body=bytes(body))
        except httpx.TransportError as exc:
            raise FetchUnavailable(f"Fetch failed: {exc.__class__.__name__}.") from exc
        except httpx.HTTPError as exc:
            raise FetchRefused(f"Fetch failed: {exc.__class__.__name__}.") from exc
    raise FetchRefused("Too many redirects.")  # pragma: no cover


_DROPPED = {"script", "style", "nav", "header", "footer", "aside"}
_BLOCKS = {
    "p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
    "section", "article", "pre", "blockquote", "dt", "dd", "main", "figcaption", "hr",
}  # fmt: skip


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip: list[str] = []

    def handle_starttag(self, tag, attrs):
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.append(tag)
        elif tag in _DROPPED:
            self._skip.append(tag)
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        if not self._skip and tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.pop()
        elif tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(re.sub(r"\s+", " ", data))


def _html_text(body: bytes) -> str:
    parser = _TextParser()
    parser.feed(body.decode("utf-8", errors="replace"))
    parser.close()
    lines = (line.strip() for line in "".join(parser.parts).split("\n"))
    return "\n".join(line for line in lines if line)


def _pdf_text(body: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(body))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:  # pypdf raises many types on malformed input
        raise FetchRefused("Could not read the PDF.") from exc


_TITLE_MAX = library.MAX_TITLE


class _TitleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: list[str] = []
        self.og_title: str | None = None
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        elif tag == "meta" and self.og_title is None:
            attributes = dict(attrs)
            if (attributes.get("property") or "").lower() == "og:title" and attributes.get("content"):
                self.og_title = attributes["content"]

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title.append(data)


def _clean_title(title: str | None) -> str | None:
    title = " ".join((title or "").split())
    return title[:_TITLE_MAX].rstrip() or None


def extract_title(content_type: str, body: bytes) -> str | None:
    """The document's own title (HTML og:title or <title>, PDF info Title), or None."""
    if content_type == "text/html":
        parser = _TitleParser()
        parser.feed(body.decode("utf-8", errors="replace"))
        parser.close()
        return _clean_title(parser.og_title) or _clean_title("".join(parser.title))
    if content_type == "application/pdf":
        from pypdf import PdfReader

        try:
            title = PdfReader(io.BytesIO(body)).metadata.title
        except Exception:  # malformed or metadata-less PDFs simply have no title
            return None
        return _clean_title(title if isinstance(title, str) else None)
    return None


def _tidy(text: str) -> str:
    text = "\n".join(line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _truncate(text: str, limit: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    if raw[limit : limit + 1] == b"\n":
        cut = limit
    else:
        cut = raw.rfind(b"\n", 0, limit)
        if cut < 0:
            return raw[:limit].decode("utf-8", errors="ignore")
    return raw[:cut].decode("utf-8", errors="ignore")


def extract_text(content_type: str, body: bytes) -> str:
    if content_type == "text/html":
        text = _html_text(body)
    elif content_type == "application/pdf":
        text = _pdf_text(body)
    else:
        text = body.decode("utf-8", errors="replace")
    return _truncate(_tidy(text), library.MAX_TEXT_BYTES)
