"""Polite fetching of web pages, and reading text, links and emails from them.

Politeness rules (project rules):
- robots.txt is respected, including its Crawl-delay
- a pause between two requests to the same host
- an identifiable User-Agent
- blocked domains (LinkedIn, Google Maps ...) are never fetched, not even
  when a redirect points there
"""

from __future__ import annotations

import re
import time
import warnings
from dataclasses import dataclass
from typing import Self
from urllib.parse import unquote, urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from lxml import etree
from lxml import html as lxml_html

from hakemusagentti.config import HttpSettings

with warnings.catch_warnings():
    # trafilatura loads urllib3's optional SOCKS proxy support, which warns when the
    # PySocks package is missing. We never use it, so the warning would only be noise.
    warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
    import trafilatura

MAX_REDIRECTS = 5
MAX_BYTES = 2_000_000  # larger pages are cut: the interesting part is near the top
MAX_CRAWL_DELAY = 30.0  # seconds; a site asking for a longer pause is skipped
MIN_MAIN_TEXT = 200  # shorter main text: use all visible text instead

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# Addresses written as "rekry(at)yritys.fi" or "rekry [at] yritys [dot] fi" are
# still published by the company itself; reading them is not guessing.
OBFUSCATED_AT_RE = re.compile(r"\s*[(\[{]\s*(?:at|ät|@)\s*[)\]}]\s*", re.IGNORECASE)
OBFUSCATED_DOT_RE = re.compile(r"\s*[(\[{]\s*(?:dot|piste)\s*[)\]}]\s*", re.IGNORECASE)
BUSINESS_ID_RE = re.compile(r"\b\d{7}-\d\b")
FILE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")


class FetchError(Exception):
    """A page could not, or may not, be fetched."""


@dataclass(frozen=True)
class Link:
    url: str
    text: str


@dataclass
class Page:
    url: str  # the final address, after redirects
    text: str  # readable text: the main content, or all visible text
    links: list[Link]
    emails: set[str]  # lower case
    business_ids: set[str]
    html: str


def parse_page(url: str, html: str) -> Page:
    """Read text, links, email addresses and Business IDs from an HTML page."""
    try:
        # lxml refuses text that starts with an XML encoding declaration
        document = lxml_html.document_fromstring(re.sub(r"^\s*<\?xml[^>]*>", "", html))
    except (etree.ParserError, ValueError):
        return Page(url=url, text="", links=[], emails=set(), business_ids=set(), html=html)

    for element in document.xpath("//script | //style | //noscript | //template"):
        element.drop_tree()
    visible_text = " ".join(document.text_content().split())
    main_text = trafilatura.extract(html, url=url, favor_recall=True) or ""
    return Page(
        url=url,
        text=main_text if len(main_text) >= MIN_MAIN_TEXT else visible_text,
        links=_links(document, url),
        emails=_emails(document, visible_text),
        business_ids=set(BUSINESS_ID_RE.findall(visible_text)),
        html=html,
    )


def _links(document: lxml_html.HtmlElement, base_url: str) -> list[Link]:
    links, seen = [], set()
    for anchor in document.xpath("//a[@href]"):
        href = anchor.get("href", "").strip()
        if href.lower().startswith(("mailto:", "tel:", "javascript:")):
            continue
        url, _fragment = urldefrag(urljoin(base_url, href))
        if urlsplit(url).scheme not in ("http", "https") or url in seen:
            continue
        seen.add(url)
        links.append(Link(url=url, text=" ".join(anchor.text_content().split())[:200]))
    return links


def _emails(document: lxml_html.HtmlElement, visible_text: str) -> set[str]:
    found = set()
    for anchor in document.xpath("//a[@href]"):
        href = anchor.get("href", "")
        if href.lower().startswith("mailto:"):
            found.add(unquote(href[7:].split("?")[0]))
        elif "/cdn-cgi/l/email-protection#" in href:  # Cloudflare hides addresses like this
            found.add(_decode_cloudflare(href.split("#", 1)[1]))
    for element in document.xpath("//*[@data-cfemail]"):
        found.add(_decode_cloudflare(element.get("data-cfemail", "")))
    text = OBFUSCATED_DOT_RE.sub(".", OBFUSCATED_AT_RE.sub("@", visible_text))
    found.update(EMAIL_RE.findall(text))
    return {
        email.strip(" .").lower()
        for email in found
        if EMAIL_RE.fullmatch(email.strip(" ."))
        and not email.lower().endswith(FILE_SUFFIXES)  # e.g. "logo@2x.png"
    }


def _decode_cloudflare(encoded: str) -> str:
    """Cloudflare's email protection: hex bytes, XORed with the first byte."""
    try:
        data = bytes.fromhex(encoded)
        return bytes(byte ^ data[0] for byte in data[1:]).decode("utf-8")
    except (ValueError, IndexError):
        return ""


def _decode(content: bytes, charset: str | None) -> str:
    if not charset:
        match = re.search(rb"<meta[^>]+charset=[\"']?([A-Za-z0-9_-]+)", content[:4096], re.I)
        charset = match.group(1).decode("ascii") if match else "utf-8"
    try:
        return content.decode(charset, errors="replace")
    except LookupError:  # an unknown encoding name
        return content.decode("utf-8", errors="replace")


class WebFetcher:
    """Fetches HTML pages politely. One instance remembers robots.txt files and pauses."""

    def __init__(
        self,
        http: httpx.Client,
        user_agent: str,
        delay_seconds: float,
        blocked_domains: list[str],
    ) -> None:
        self.http = http
        self.user_agent = user_agent
        self.delay_seconds = delay_seconds
        self.blocked_domains = [domain.lower() for domain in blocked_domains]
        self.request_count = 0
        self._robots: dict[str, RobotFileParser] = {}  # per origin, e.g. https://x.fi
        self._host_delay: dict[str, float] = {}
        self._last_request_at: dict[str, float] = {}

    @classmethod
    def create(cls, settings: HttpSettings, blocked_domains: list[str]) -> Self:
        http = httpx.Client(
            headers={"User-Agent": settings.user_agent, "Accept": "text/html,*/*;q=0.5"},
            timeout=settings.timeout_seconds,
        )
        return cls(http, settings.user_agent, settings.delay_seconds, blocked_domains)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.http.close()

    def fetch(self, url: str) -> Page:
        """Fetch one HTML page. Raises FetchError if it cannot or may not be fetched."""
        for _ in range(MAX_REDIRECTS + 1):
            host = self._check_allowed(url)
            self._wait(host)
            try:
                # Redirects are followed by hand, so that each new host is checked too.
                with self.http.stream("GET", url, follow_redirects=False) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    if response.status_code >= 400:
                        raise FetchError(f"HTTP {response.status_code} from {url}")
                    content_type = response.headers.get("content-type", "").lower()
                    if "html" not in content_type:
                        raise FetchError(f"not an HTML page ({content_type or 'no type'}): {url}")
                    content = _read_limited(response)
                    charset = response.charset_encoding
            except httpx.HTTPError as error:
                raise FetchError(f"could not fetch {url}: {error}") from error
            finally:
                self._last_request_at[host] = time.monotonic()
                self.request_count += 1
            return parse_page(url, _decode(content, charset))
        raise FetchError(f"too many redirects: {url}")

    def _check_allowed(self, url: str) -> str:
        """Raise FetchError unless the rules allow fetching url. Returns the host."""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("http", "https") or not host:
            raise FetchError(f"not a web address: {url}")
        if any(host == domain or host.endswith(f".{domain}") for domain in self.blocked_domains):
            raise FetchError(f"blocked domain, never fetched: {host}")
        robots = self._robots_for(parts.scheme, parts.netloc, host)
        if not robots.can_fetch(self.user_agent, url):
            raise FetchError(f"robots.txt does not allow fetching {url}")
        if self._host_delay[host] > MAX_CRAWL_DELAY:
            raise FetchError(f"robots.txt asks for a pause of {self._host_delay[host]:.0f} s")
        return host

    def _robots_for(self, scheme: str, netloc: str, host: str) -> RobotFileParser:
        origin = f"{scheme}://{netloc}"
        if origin in self._robots:
            return self._robots[origin]
        robots = RobotFileParser(f"{origin}/robots.txt")
        self._wait(host)
        try:
            response = self.http.get(f"{origin}/robots.txt", follow_redirects=True)
        except httpx.HTTPError:
            robots.disallow_all = True  # unreachable site: fetch nothing
        else:
            # RFC 9309: no robots.txt (4xx) = everything allowed; server error (5xx) = nothing
            if response.status_code >= 500:
                robots.disallow_all = True
            elif response.status_code >= 400:
                robots.allow_all = True
            else:
                robots.parse(response.text.splitlines())
        finally:
            self._last_request_at[host] = time.monotonic()
            self.request_count += 1
        crawl_delay = float(robots.crawl_delay(self.user_agent) or 0)
        self._host_delay[host] = max(self.delay_seconds, crawl_delay)
        self._robots[origin] = robots
        return robots

    def _wait(self, host: str) -> None:
        last = self._last_request_at.get(host)
        if last is None:
            return
        remaining = self._host_delay.get(host, self.delay_seconds) - (time.monotonic() - last)
        if remaining > 0:
            time.sleep(remaining)


def _read_limited(response: httpx.Response) -> bytes:
    chunks, size = [], 0
    for chunk in response.iter_bytes():
        chunks.append(chunk)
        size += len(chunk)
        if size >= MAX_BYTES:
            break
    return b"".join(chunks)[:MAX_BYTES]
