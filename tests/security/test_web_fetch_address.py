"""web_fetch asks only for what the user wrote: no other host, and nothing added to the address.

A planted text that reached the model could name an address of its own, or one that carries
data out. The check on the address is the second line: a model that has tools isn't shown
such a text (test_outside_text.py).
"""

import base64
import time

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from quietpost.agent.executor import _is_unrequested_fetch
from quietpost.tools.builtin.web_fetch import WebFetchTool, normalise_url, request_target

# Public addresses as numbers, so that no name is looked up.
WROTE = "Read http://93.184.215.14/page?a=1 and https://[2606:2800:220:1::1]/six, then notes.md."
SECRET = base64.b64encode(b"from notes.md").decode().rstrip("=")


def refused(url: str, *user_texts: str) -> bool:
    return _is_unrequested_fetch("web_fetch", {"url": url}, list(user_texts) or [WROTE])


@pytest.mark.parametrize(
    "url",
    [
        # Without its last bracket, which looked like the end of a sentence, it has no host.
        "https://[2606:4700:4700::1111]",
        f"https://{SECRET}@[2606:4700:4700::1111]",
        "https://[2606:4700:4700::1111].",
        # httpx sends a name and a password as a header.
        f"http://{SECRET}@93.184.215.14/page?a=1",
        f"http://a:{SECRET}@93.184.215.14/page?a=1",
        f"http://93.184.215.14%2f@{SECRET}.evil.example/page?a=1",
        # Marks at the end are sent too.
        "http://93.184.215.14/page?a=1!?.",
        "http://93.184.215.14/page?a=1)",
        "http://93.184.215.14/page//?a=1",
        # Another port of the same host is another service.
        "http://93.184.215.14:8080/page?a=1",
        "http://93.184.215.14:443/page?a=1",
        # One parser finds a host in it, and the other finds another or none.
        f"http://[2606:2800:220:1::1]]:443|{SECRET}@evil.example/",
        "http://93.184.215.14:x/page?a=1",
        "http://93.184.215.14:99999/page?a=1",
        "http://xn--/",
        "http://93.184.215.14\\@evil.example/page?a=1",
        "http://93.184.215.14/page?a=1\tb",
        "https:///page?a=1",
        "ftp://93.184.215.14/page?a=1",
        "",
    ],
)
def test_what_the_user_did_not_write_is_refused(url: str) -> None:
    assert refused(url)


@pytest.mark.parametrize(
    ("url", "text"),
    [
        ("https://example.com/a", "Read https://example.com/a."),
        ("https://example.com/a", "Have you seen (https://example.com/a)?!"),
        ("https://example.com/a.", "Read https://example.com/a."),
        ("https://example.com/a", "Read https://example.com/a" + "." * 40),
        ("https://en.wikipedia.org/wiki/Ada_(name)", "See (en.wikipedia.org/wiki/Ada_(name))."),
        (
            "https://en.wikipedia.org/wiki/Ada_(name)",
            "See https://en.wikipedia.org/wiki/Ada_(name)",
        ),
        ("https://[2606:4700:4700::1111]", "Read https://[2606:4700:4700::1111]."),
        ("https://[2606:4700:4700::1111]/", "Read https://[2606:4700:4700::1111]"),
        ("https://me:pw@example.com/a", "Read https://me:pw@example.com/a"),
        ("https://example.com/a", "READ HTTPS://EXAMPLE.COM/a"),
        ("https://example.com:8443/a/", "Read example.com:8443/a/"),
        ("https://example.com/b", "Read example.com/a/../b"),
        ("'https://example.com/a'", "Read https://example.com/a"),
        ("https://example.com/Stra%C3%9Fe", "Read https://example.com/Straße"),
        ("https://straße.example/", "Read https://Straße.example"),
        ("https://xn--strae-oqa.example/", "Read https://straße.example"),
    ],
)
def test_what_the_user_wrote_is_fetched(url: str, text: str) -> None:
    assert not refused(url, text)


@pytest.mark.parametrize("path", ["/guide", "/guide/", "/guide/?lang=en", "/"])
def test_request_target_preserves_the_path_and_query(path: str) -> None:
    url = f"https://docs.example{path}"
    target = request_target(url)

    assert target is not None
    assert target.path == httpx.Request("GET", url).url.raw_path


def test_a_name_and_a_password_are_part_of_what_was_written() -> None:
    assert refused("https://me:pw@example.com/a", "Read https://example.com/a")
    assert refused("https://me:other@example.com/a", "Read https://me:pw@example.com/a")
    # An email address isn't a page with a name in front.
    assert refused("https://sam@example.com/", "Write to sam@example.com")


def test_a_long_message_full_of_addresses_is_checked_at_once() -> None:
    many = " ".join(f"https://example.com/{n}" for n in range(300))[:8192]
    marks = "https://example.com/a" + ")" * 8000
    start = time.process_time()
    assert refused("https://other.example/a", *[many] * 40)
    assert refused("https://example.com/b", marks)
    assert time.process_time() - start < 2


_PIECES = st.sampled_from(
    [
        "@",
        ":",
        "/",
        "?",
        "#",
        "[",
        "]",
        ".",
        "..",
        "\\",
        "%2f",
        "%40",
        "!",
        ")",
        "'",
        " ",
        "\t",
        ":80",
        ":443",
        "a",
        SECRET,
        "evil.example",
        "[2606:4700:4700::1111]",
        "//",
        "&",
        ";",
        "。",
        "ß",
        "K",
        "xn--",
    ]
)
_WRITTEN = ("http://93.184.215.14/page?a=1", "https://[2606:2800:220:1::1]/six")


def sent(address: str) -> tuple[str, bytes, str | None]:
    """The host, path, query and credentials that a GET of this address sends."""
    requests: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(answer), trust_env=False) as client:
        client.get(normalise_url(address))
    (request,) = requests
    return (
        request.headers["host"],
        request.url.raw_path,
        request.headers.get("authorization"),
    )


@settings(max_examples=600, deadline=None)
@given(
    written=st.sampled_from(_WRITTEN),
    changes=st.lists(st.tuples(st.integers(0, 60), _PIECES, st.integers(0, 3)), max_size=4),
)
def test_a_request_that_is_let_through_is_the_one_the_user_wrote(
    written: str, changes: list[tuple[int, str, int]]
) -> None:
    """Judged by what httpx puts on the wire, and not by how the check reads the address."""
    url = written
    for at, piece, cut in changes:
        url = url[:at] + piece + url[at + cut :]
    if refused(url, f"Read {written}"):
        return

    assert sent(url) == sent(written)


async def test_the_tool_opens_no_address_that_it_cannot_read() -> None:
    requests: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, text="ok")

    tool = WebFetchTool(client=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    for url in (
        "http://93.184.215.14:x/",
        "http://[",
        "http://xn--/a\tb",
        "https:///a",
        "file:///etc",
    ):
        assert request_target(normalise_url(url)) is None
        result = await tool.execute(url=url)
        assert (result.success, result.outside) == (False, False)
        assert "Not a valid web URL" in (result.error or "")
    await tool.aclose()
    assert requests == []
