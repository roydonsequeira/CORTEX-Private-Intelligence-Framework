"""Web fetch tool — offline-tolerant HTML/text retrieval with robots.txt checks."""

import asyncio
import re
import time
from html import unescape
from typing import Any, Literal, NamedTuple
from urllib import robotparser
from urllib.parse import urljoin, urlparse, urlsplit

import html2text
import httpx

from quietpost.network import ssl_context
from quietpost.observability.tracing import get_tracer
from quietpost.tools.base import BaseTool, ToolResult, ToolSchema
from quietpost.trust import guard

# Bytes downloaded per page (a Wikipedia article is ~1 MB of HTML, most of it
# markup), and characters of converted text returned to the model.
_MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024
_MAX_OUTPUT_CHARS = 12_000
# A descriptive agent string with a contact URL; several sites (Wikipedia among
# them) reject generic or bare agent strings with HTTP 403.
_USER_AGENT = (
    "Quietpost/1.0 (local research agent; "
    "+https://github.com/roydonsequeira/CORTEX-Private-Intelligence-Framework)"
)
_ROBOTS_AGENT = "Quietpost"
_MAX_ROBOTS_BYTES = 512 * 1024
_MAX_REDIRECTS = 5
# Media types that are never readable text; they are not downloaded at all.
_BINARY_TYPES = (
    "image/",
    "audio/",
    "video/",
    "font/",
    "application/octet-stream",
    "application/pdf",
    "application/zip",
    "application/gzip",
    "application/x-gzip",
    "application/x-tar",
    "application/x-7z-compressed",
    "application/vnd.rar",
    "application/x-rar-compressed",
    "application/msword",
    "application/vnd.ms-",
    "application/vnd.openxmlformats-",
)
_tracer = get_tracer(__name__)


class WebFetchTool(BaseTool):
    """Fetch and parse web pages as readable text or markdown."""

    schema = ToolSchema(
        name="web_fetch",
        description=(
            "Fetch a web page by full URL and return its readable text as markdown. "
            "Use only when the user gives a URL or asks for live web content."
        ),
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "format": "uri"},
                "format": {"type": "string", "enum": ["text", "markdown"]},
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    )

    def __init__(self, timeout_seconds: float = 20.0, client: Any | None = None) -> None:
        # The guard keeps every connection to public addresses. Without it a prompt, or
        # text injected into a fetched page, could make the agent read services on this
        # computer (Ollama, Quietpost's own API), a router's admin page or a cloud
        # server's metadata at 169.254.169.254.
        self._client = client or guard.async_client(
            guard.WEB_PAGES,
            timeout=timeout_seconds,
            follow_redirects=False,
            verify=ssl_context(),
            headers={"User-Agent": _USER_AGENT},
        )

    async def execute(self, **kwargs: object) -> ToolResult:
        """Fetch a URL and return readable content."""
        start = time.monotonic()
        url = normalise_url(str(kwargs["url"]))
        output_format: Literal["text", "markdown"] = (
            "markdown" if kwargs.get("format", "markdown") == "markdown" else "text"
        )
        if request_target(url) is None:
            return _problem(start, f"Not a valid web URL: {url}")
        parsed = urlparse(url)
        try:
            with _tracer.start_as_current_span("http.client.request") as span:
                span.set_attribute("tool_name", self.schema.name)
                span.set_attribute("url.full", url)
                span.set_attribute("server.address", parsed.netloc)
                span.set_attribute("http.request.method", "GET")
                await asyncio.to_thread(guard.check, guard.WEB_PAGES, url)
                if not await self._allowed_by_robots(url):
                    return _problem(start, "Blocked by the site's robots.txt.")
                response, body = await self._fetch(url)
                span.set_attribute("http.response.status_code", response.status_code)
            if response.status_code >= 400:
                return _problem(start, f"HTTP {response.status_code} fetching {url}.")
            content_type = response.headers.get("content-type", "")
            if _is_binary(content_type):
                media = content_type.split(";")[0].strip()
                return _result(
                    False,
                    "",
                    start,
                    f"{url} is a {media} file, not a web page; web_fetch reads HTML and text only.",
                )
            raw = body.decode(response.encoding or "utf-8", errors="replace")
            if "html" in content_type or raw.lstrip()[:1] == "<":
                # HTML conversion of a large page is CPU-bound: keep it off the event loop.
                convert = _to_markdown if output_format == "markdown" else _strip_html
                output = await asyncio.to_thread(convert, raw)
                title = _page_title(raw)
                if title:
                    # The conversion drops <head>, and some pages carry their name
                    # only there (example.com has no heading since 2025), so "what
                    # is the page title?" had no answer in the text.
                    output = f"Title: {title}\n\n{output}"
            else:
                output = raw
            if len(output) > _MAX_OUTPUT_CHARS:
                output = output[:_MAX_OUTPUT_CHARS] + "\n[content truncated]"
            return _result(True, output or "(the page has no readable text)", start)
        except guard.Refused as refused:
            return _result(False, "", start, f"Refused: {refused}")
        except httpx.TimeoutException:
            return _problem(start, f"Timed out fetching {url}.")
        except httpx.ConnectError as exc:
            why = guard.refusal(exc)
            if why:
                return _result(False, "", start, f"Refused: {why}")
            message = str(exc)
            if "CERTIFICATE_VERIFY_FAILED" in message:
                return _problem(start, f"TLS certificate verification failed for {parsed.netloc}.")
            return _problem(
                start, f"Could not connect to {parsed.netloc} — the network may be offline."
            )
        except httpx.HTTPError as exc:
            return _result(False, "", start, f"Request to {parsed.netloc} failed: {exc}")

    async def _fetch(self, url: str) -> tuple[httpx.Response, bytes]:
        """GET url and follow its redirects. guard.Refused for one to a private host."""
        response, body = await self._get(url, _MAX_DOWNLOAD_BYTES)
        for _ in range(_MAX_REDIRECTS):
            location = response.headers.get("location")
            if not response.is_redirect or not location:
                return response, body
            url = urljoin(url, location)
            try:
                await asyncio.to_thread(guard.check, guard.WEB_PAGES, url)
            except guard.Refused as refused:
                raise guard.Refused(f"a redirect target isn't a public website. {refused}") from None
            response, body = await self._get(url, _MAX_DOWNLOAD_BYTES)
        return response, body

    async def _get(self, url: str, limit: int) -> tuple[httpx.Response, bytes]:
        """GET url and read at most ``limit`` bytes of its body.

        The rest is never downloaded: a link to a multi-gigabyte file must not
        fill memory before the size cap applies (a plain GET reads the whole
        body first). Redirects and binary media are not read at all.
        """
        async with self._client.stream(
            "GET", url, headers={"User-Agent": _USER_AGENT}
        ) as response:
            if response.is_redirect or _is_binary(response.headers.get("content-type", "")):
                return response, b""
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) >= limit:
                    break
            return response, bytes(body[:limit])

    async def _allowed_by_robots(self, url: str) -> bool:
        """Return whether url is allowed for Quietpost according to robots.txt."""
        parsed = urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        parser = robotparser.RobotFileParser()
        try:
            response, body = await self._get(robots_url, _MAX_ROBOTS_BYTES)
            if response.status_code >= 400:
                return True
            parser.parse(body.decode("utf-8", errors="replace").splitlines())
            return parser.can_fetch(_ROBOTS_AGENT, url)
        except httpx.HTTPError as error:
            if guard.refusal(error):
                raise
            return True

    async def aclose(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()


def _is_binary(content_type: str) -> bool:
    """True for media types that are never readable text (images, archives, PDFs...)."""
    media = content_type.split(";")[0].strip().lower()
    return media.startswith(_BINARY_TYPES)


def normalise_url(url: str) -> str:
    """Trim quotes/whitespace and add https:// to scheme-less URLs ("example.com")."""
    cleaned = url.strip().strip("\"'<>")
    if cleaned and "://" not in cleaned:
        cleaned = "https://" + cleaned.lstrip("/")
    return cleaned


class RequestTarget(NamedTuple):
    """What a GET sends, and to whom."""

    scheme: str
    # "name:password", which is sent along as a header.
    userinfo: bytes
    host: bytes
    port: int | None
    # The path and the query. One slash at the end of the path makes no difference.
    path: bytes


def request_target(url: str) -> RequestTarget | None:
    """What a GET of this URL sends, or None if it isn't a web address.

    It is read by httpx, which makes the request: another parser can find another host in it,
    or none. The fragment isn't in it, because it is never sent.
    """
    try:
        parts = httpx.URL(url)
        # The guard and the robots.txt check read it with this one.
        _ = urlsplit(url).port
    except (httpx.InvalidURL, ValueError):
        return None
    if parts.scheme not in ("http", "https") or not parts.raw_host:
        return None
    path, mark, query = parts.raw_path.partition(b"?")
    # httpx leaves the usual port out by itself, but not for "HTTPS://example.com:443".
    usual = {"http": 80, "https": 443}[parts.scheme]
    return RequestTarget(
        parts.scheme,
        parts.userinfo,
        parts.raw_host,
        None if parts.port == usual else parts.port,
        path.removesuffix(b"/") + mark + query,
    )


_TITLE = re.compile(r"<title\b[^>]*>(.*?)</title\s*>", re.IGNORECASE | re.DOTALL)
_MAX_TITLE_CHARS = 200


def _page_title(html: str) -> str:
    """The page's <title>, unescaped and on one line ("" when there is none)."""
    match = _TITLE.search(html)
    if match is None:
        return ""
    title = " ".join(unescape(re.sub(r"<[^>]+>", "", match.group(1))).split())
    return title[:_MAX_TITLE_CHARS]


def _to_markdown(html: str) -> str:
    """Convert HTML to markdown, ignoring script/style/nav content."""
    converter = html2text.HTML2Text()
    converter.ignore_links = False
    converter.ignore_images = True
    converter.body_width = 0
    return converter.handle(_strip_unwanted(html)).strip()


def _strip_html(html: str) -> str:
    """Convert HTML to plain-ish text via html2text without markdown links."""
    converter = html2text.HTML2Text()
    converter.ignore_links = True
    converter.ignore_images = True
    converter.body_width = 0
    return converter.handle(_strip_unwanted(html)).strip()


def _strip_unwanted(html: str) -> str:
    """Remove common noisy HTML blocks before conversion."""
    import re

    patterns = [
        r"<script\b[^<]*(?:(?!</script>)<[^<]*)*</script>",
        r"<style\b[^<]*(?:(?!</style>)<[^<]*)*</style>",
        r"<nav\b[^<]*(?:(?!</nav>)<[^<]*)*</nav>",
        r"<header\b[^<]*(?:(?!</header>)<[^<]*)*</header>",
        r"<footer\b[^<]*(?:(?!</footer>)<[^<]*)*</footer>",
    ]
    cleaned = html
    for pattern in patterns:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)
    return cleaned


def _result(
    success: bool, output: str, start: float, error: str | None = None, outside: bool = True
) -> ToolResult:
    """Build a ToolResult for web_fetch.

    It counts as text from outside, errors included: they can name the address that a page
    redirected to, or quote what the server sent.
    """
    return ToolResult(
        tool_name="web_fetch",
        success=success,
        output=output,
        error=error,
        execution_time_ms=(time.monotonic() - start) * 1000,
        outside=outside,
    )


def _problem(start: float, message: str) -> ToolResult:
    """A failure that is told in Quietpost's own words and the address that was asked for."""
    return _result(False, "", start, message, outside=False)
