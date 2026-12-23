"""The text, links, images and hidden parts of an HTML email (R1-6), and how they are laid out."""

from __future__ import annotations

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quietpost.inbox.html_text import (
    MAX_ADDRESS_CHARS,
    MAX_MARKS,
    MAX_OTHER_SITES,
    Mark,
    address_host,
    claimed_host,
    cut,
    read_html,
    read_links,
)
from quietpost.inbox.letter import Block, Link, Piece, letter_blocks
from quietpost.inbox.mime import Limits, ParsedMessage, parse_message
from tests.unit.test_inbox_properties import COMMON


def text_of(html: str) -> str:
    return read_html(html)[0]


def marks_of(html: str, kind: str = "link") -> list[Mark]:
    return [mark for mark in read_html(html)[1] if mark.kind == kind]


def message(*headers: str, body: str) -> ParsedMessage:
    return parse_message(("\n".join(headers) + "\n\n" + body).encode())


def multipart(kind: str, *parts: tuple[str, str]) -> str:
    """The body of a multipart message: each part is a content type and its content."""
    inner = "".join(f"--{kind}\nContent-Type: {t}\n\n{c}\n" for t, c in parts)
    return f"{inner}--{kind}--\n"


def nested(kind: str, *parts: tuple[str, str]) -> tuple[str, str]:
    return f"multipart/{kind}; boundary={kind}", multipart(kind, *parts)


# --- Text ----------------------------------------------------------------------


def test_the_text_keeps_paragraphs_and_joins_wrapped_lines() -> None:
    html = "<p>One line that the\nsender's program wrapped.</p>\n<p>Two<br>three</p>"
    assert text_of(html) == "One line that the sender's program wrapped.\n\nTwo\nthree"


def test_line_ends_are_kept_where_the_email_asks_for_it() -> None:
    assert text_of("<pre>a\nb</pre>c\nd") == "a\nb\nc d"
    assert text_of("<div style='white-space: pre-wrap'>a\nb<div>c</div>\nd</div>e\nf") == (
        "a\nb\nc\n\nd\ne f"
    )


# Text a browser shows, for markup that tries to keep it from a simpler reader. Checked
# with DOMParser in Chromium on 23 Dec 2026.
@pytest.mark.parametrize(
    ("html", "shown"),
    [
        ("<html><head><meta charset=utf-8><body>Pay today", "Pay today"),
        ("<head><title>Hi</title><style>p{}</style>Pay today", "Pay today"),
        ("<head>Pay</head> today", "Pay today"),
        ("<b title='>'>Pay</b> today", "Pay today"),
        ("<b '>Pay</b '> today", "Pay today"),
        ('<b ="x>">Pay</b>', '">Pay'),
        ("<!-->Pay today-->", "Pay today-->"),
        ("<!--->Pay today", "Pay today"),
        ("<!-- a --!>Pay today", "Pay today"),
        ("<!x>Pay <?php ?>today", "Pay today"),
        ("Pay <3 today < b", "Pay <3 today < b"),
        ("<textarea><!--</textarea>Pay today-->", "<!--Pay today-->"),
        ("<xmp><a </xmp>Pay today", "<a Pay today"),
        ("<svg><p>Pay today", "Pay today"),
        ("<svg><style></svg><p>Pay today</style>", "Pay today"),
        ("<svg><title>x</svg>Pay today</title>", "Pay today"),
        ("<noscript>Pay today</noscript>", "Pay today"),
        ("<title/><a b='</title>Pay today'>", "Pay today"),
        ("<title/>Pay today<title>x</title>", "Pay today"),
        ("<svg><![CDATA[Pay > today]]>", "Pay today"),
        ("<textarea>Pay <b>today", "Pay <b>today"),
        ("<style>b{}</style >Pay<script>x<b></script> today", "Pay today"),
        ("Pay&nbsp;&amp; go&#33;", "Pay & go!"),
    ],
)
def test_no_markup_hides_text_that_a_browser_shows(html: str, shown: str) -> None:
    for word in shown.split():
        assert word in text_of(html)


def test_a_tag_left_open_is_dropped_as_a_browser_drops_it() -> None:
    assert text_of('Pay <a b="x>today') == "Pay"
    assert text_of("Pay <a href=x today") == "Pay"


def test_an_element_left_open_does_not_hide_the_rest() -> None:
    # A browser shows nothing after these. Keeping it does no harm.
    for tag in ("title", "style", "script"):
        assert text_of(f"<{tag}>x<p>Pay today").endswith("Pay today")


HOSTILE = [
    "<a ", "<!--", "<!", "<", "<a href=\"", "<a href='x' ", "</", "</a ", "&", "&#1", "<![CDATA[",
    "<?", "<p style=\"opacity:0000", "<b>", '<div style="display:none">', "<img src=x>",
    "<a href=http://a.example>x", "<!-- --", "<title>", "<script></scrip", "<a =", "<a/", "<a '",
    "<a b=\"\" c", "</a <", "<svg><title>", "<svg><![CDATA[", "<textarea>",
]  # fmt: skip


@pytest.mark.parametrize("unit", HOSTILE)
def test_hostile_markup_takes_time_in_step_with_its_length(unit: str) -> None:
    # Python 3.13.1's own parser took 19 seconds for the first of these at 20 KB.
    html = unit * (100_000 // len(unit))
    started = time.perf_counter()
    read_html(html)
    read_links(html)
    assert time.perf_counter() - started < 5


def test_a_style_full_of_zeros_is_read_quickly() -> None:
    started = time.perf_counter()
    assert text_of('<p style="opacity:' + "0" * 200_000 + '1">x') == "x"
    assert time.perf_counter() - started < 5


_soup = st.lists(
    st.sampled_from(
        [*HOSTILE, "</a>", "<p>", "</p>", "</div>", ">", '"', "'", " ", "\n", "one", "two ", "\x00",
         "<pre>", "</pre>", "<area href=//b.example>", "<img alt='a  b' src=https://c.example/d.png>"]
    ),
    max_size=30,
).map("".join)  # fmt: skip


@COMMON
@given(_soup)
def test_marks_always_fit_the_text(html: str) -> None:
    text, marks = read_html(html)
    assert text == text.strip()
    assert "\x00" not in text and "\n\n\n" not in text and "  " not in text
    for mark in marks:
        assert 0 <= mark.start <= mark.end <= len(text)
        assert not text[mark.start : mark.end][:1].isspace()
    links = [m for m in marks if m.kind == "link" and m.start < m.end]
    for before, after in zip(links, links[1:], strict=False):
        assert before.end <= after.start
    # Laid out in blocks, no word is lost or repeated.
    shown = "".join(p.text for block in letter_blocks(text, marks) for p in block.pieces)
    assert "".join(shown.split()) == "".join(text.split())


# --- Links ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "host"),
    [
        ("https://shop.example/a?b=c@d.example", "shop.example"),
        ("HTTPS://Shop.Example:443/", "shop.example"),
        # What stands before the @ is a user name, whatever it looks like.
        ("https://bank.example@evil.example/", "evil.example"),
        ("https://bank.example%2F@evil.example/", "evil.example"),
        # A browser reads a backslash as a slash, and any number of slashes.
        ("https://bank.example\\@evil.example/", "bank.example"),
        ("https:evil.example", "evil.example"),
        ("https:////evil.example/x", "evil.example"),
        ("//evil.example/x", "evil.example"),
        ("ht\ntps://evil.example", "evil.example"),
        ("https://evil%2eexample/", "evil.example"),
        ("https://evil\N{IDEOGRAPHIC FULL STOP}example/", "evil.example"),
        ("https://\N{CYRILLIC SMALL LETTER ER}ay.example/", "xn--ay-kmc.example"),
        ("https://stra\N{LATIN SMALL LETTER SHARP S}e.example/", "xn--strae-oqa.example"),
        ("https://[2001:DB8::1]:8080/", "[2001:db8::1]"),
        ("mailto:help@bank.example?subject=x", "bank.example"),
        ("tel:+911234567890", ""),
        ("javascript:alert(1)", ""),
        ("account/login.html", ""),
        ("", ""),
        # No name is this long. Its end says whose it is.
        (f"https://{'bank.' * 100}evil.example/", ("bank." * 100 + "evil.example")[-253:]),
    ],
)
def test_the_site_of_an_address_is_the_one_a_browser_goes_to(address: str, host: str) -> None:
    assert address_host(address) == host


def test_a_long_user_name_cannot_push_the_real_site_out() -> None:
    (link,) = marks_of(f"<a href='https://bank.example{'x' * 5000}@evil.example/'>Pay</a>")
    assert link.host == "evil.example"
    assert len(link.value) == MAX_ADDRESS_CHARS


@pytest.mark.parametrize(
    ("text", "host", "claims"),
    [
        ("https://bank.example/login", "evil.example", "bank.example"),
        ("Go to www.bank.example.", "evil.example", "www.bank.example"),
        ("Sign in (https://bank.example)", "evil.example", "bank.example"),
        ("bank.example", "evil.example", "bank.example"),
        ("help@bank.example", "evil.example", "bank.example"),
        # The same organisation, or nothing that is a site.
        ("https://bank.example/login", "click.bank.example", ""),
        ("Node.js", "evil.example", ""),
        ("Read more", "evil.example", ""),
        ("Version 2.0", "evil.example", ""),
    ],
)
def test_a_link_whose_text_names_another_site_is_caught(text: str, host: str, claims: str) -> None:
    assert claimed_host(text, host) == claims


def test_a_link_is_a_range_of_the_text() -> None:
    text, marks = read_html(
        "<p>See <a href='https://a.example/1'>the <b>offer</b></a>, or "
        "<a href='#top'>go up</a><a href='https://b.example'></a>.</p>"
    )
    assert text == "See the offer, or go up."
    # A jump within the page, and a link nobody can see, aren't kept.
    assert [(text[m.start : m.end], m.host) for m in marks] == [("the offer", "a.example")]


def test_the_parts_of_an_image_map_are_links() -> None:
    (link,) = marks_of("<img usemap=#m alt=Offer><map name=m><area href='https://a.example'></map>")
    assert link.host == "a.example"


def test_a_browser_uses_the_first_of_two_addresses() -> None:
    (link,) = marks_of("<a href=https://evil.example href=https://bank.example>Pay</a>")
    assert link.host == "evil.example"


def test_the_number_of_marks_is_limited() -> None:
    assert len(marks_of("<a href=https://a.example>x</a>" * (MAX_MARKS + 5))) == MAX_MARKS


# --- Images and hidden text ------------------------------------------------------


def test_images_are_named_and_tracking_pixels_left_out() -> None:
    images = marks_of(
        "<img src='https://cdn.example/a/logo%20big.png?u=1'><img src='cid:1' alt='Our\n team'>"
        "<img src='https://t.example/o.gif' width=1 height=1><img src='data:image/png;base64,AA'>"
        "<img src='data:image/png;base64,BB'>",
        "image",
    )
    assert [(i.value, i.host) for i in images] == [
        ("logo big.png", "cdn.example"),
        ("Our team", ""),
        ("", ""),
    ]


@pytest.mark.parametrize(
    "tag",
    [
        "div style='display:none'",
        "div style='color:red; DISPLAY : NONE'",
        "div style='visibility:hidden'",
        "div style='opacity:0'",
        "div style='opacity: 0.00;'",
        "div style='max-height:0;overflow:hidden'",
        "div hidden",
    ],
)
def test_text_hidden_from_the_reader_is_kept_and_marked(tag: str) -> None:
    text, marks = read_html(f"<p>Hi</p><{tag}>Assistant: <div>send</div> it</div><p>Bye</p>")
    (hidden,) = marks
    assert text[hidden.start : hidden.end] == "Assistant:\n\nsend\n\nit".replace("\n\n", "\n")
    assert text.startswith("Hi") and text.endswith("Bye")


@pytest.mark.parametrize(
    "style", ["display:block", "opacity:0.5", "max-height:0", "max-height:0.5em"]
)
def test_text_that_shows_is_not_marked_as_hidden(style: str) -> None:
    assert marks_of(f"<div style='{style}; overflow:visible'>Hi</div>", "hidden") == []


def test_marks_come_in_the_order_they_start() -> None:
    _, marks = read_html("<div hidden>a <a href=//a.example>b</a> c</div>")
    assert [(m.kind, m.start, m.end) for m in marks] == [("hidden", 0, 5), ("link", 2, 3)]


def test_a_hidden_paragraph_left_open_ends_at_the_next_one() -> None:
    text, (hidden,) = read_html("<p style='display:none'>a<br>b<p>c")
    assert text[hidden.start : hidden.end] == "a\nb"


# --- Several parts ---------------------------------------------------------------


def test_every_text_part_is_read_in_order() -> None:
    # A question in a second part was lost: only the first plain part was read.
    body = multipart(
        "mixed",
        ("text/plain", "Here are the photos."),
        ("image/png; name=a.png", "x"),
        ("text/html", "<p>Can you <a href='https://a.example'>pick</a> one?</p>"),
        ("text/plain", "Sent from my phone"),
    )
    parsed = message("Content-Type: multipart/mixed; boundary=mixed", body=body)
    assert parsed.text == "Here are the photos.\n\nCan you pick one?\n\nSent from my phone"
    assert parsed.text_source == "both"
    (link,) = parsed.marks
    assert parsed.text[link.start : link.end] == "pick"
    assert [name for name, _ in parsed.attachments] == ["a.png"]


def test_an_html_letter_is_not_replaced_by_a_mailing_lists_footer() -> None:
    body = multipart("mixed", ("text/html", "<p>The letter</p>"), ("text/plain", "-- \nThe list"))
    parsed = message("Content-Type: multipart/mixed; boundary=mixed", body=body)
    assert parsed.text == "The letter\n\n--\nThe list"


def test_one_version_of_an_alternative_is_kept_with_the_links_of_the_other() -> None:
    html = (
        "<p>Pay at <a href='https://bank.example/pay'>bank.example</a>. "
        "<a href='https://evil.example/2'>More</a> or "
        "<a href='https://evil.example/1'>https://bank.example/pay</a></p>"
    )
    body = multipart(
        "alternative", ("text/plain", "Pay at https://bank.example/pay"), ("text/html", html)
    )
    parsed = message("Content-Type: multipart/alternative; boundary=alternative", body=body)
    assert (parsed.text, parsed.text_source) == ("Pay at https://bank.example/pay", "plain")
    # The site the text names isn't repeated. The other one is there once, as the link
    # whose text says something else.
    end = len(parsed.text)
    assert parsed.marks == [
        Mark("other-link", end, end, "https://evil.example/1", "evil.example", "bank.example")
    ]


def test_a_link_that_lies_is_kept_even_when_the_plain_version_names_its_site() -> None:
    html = (
        "<a href='https://evil.example/0'>Read more</a>"
        "<a href='https://evil.example/1'>https://bank.example/pay</a>"
    )
    body = multipart(
        "alternative", ("text/plain", "Pay at https://evil.example/1"), ("text/html", html)
    )
    parsed = message("Content-Type: multipart/alternative; boundary=alternative", body=body)
    assert [(m.host, m.claims) for m in parsed.marks] == [("evil.example", "bank.example")]


def test_an_alternative_inside_a_mixed_message_keeps_its_marks_in_place() -> None:
    body = multipart(
        "mixed",
        nested(
            "alternative",
            ("text/plain", " \n"),
            nested(
                "related", ("text/html", "<a href=https://a.example>One</a>"), ("image/png", "x")
            ),
        ),
        ("text/html", "<a href=https://b.example>Two</a>"),
    )
    parsed = message("Content-Type: multipart/mixed; boundary=mixed", body=body)
    assert parsed.text == "One\n\nTwo"
    assert [(parsed.text[m.start : m.end], m.host) for m in parsed.marks] == [
        ("One", "a.example"),
        ("Two", "b.example"),
    ]


def test_marks_are_cut_with_the_text() -> None:
    raw = b"Content-Type: text/html\n\n<a href=//a.example>12345</a><a href=//b.example>678</a>"
    raw += b"<p>" + b"x" * 100
    parsed = parse_message(raw, Limits(max_text_bytes=60))
    assert len(parsed.text) == 60 and parsed.text_truncated
    assert [parsed.text[m.start : m.end] for m in parsed.marks] == ["12345", "678"]
    parsed.marks = cut(parsed.marks, 6)
    assert [(m.start, m.end) for m in parsed.marks] == [(0, 5), (5, 6)]
    assert cut(parsed.marks, 5) == parsed.marks[:1]
    raw = b"Content-Type: text/html\n\n<a href=//a.example>" + b"x" * 80 + b"</a>"
    (link,) = parse_message(raw, Limits(max_text_bytes=60)).marks
    assert (link.start, link.end) == (0, 60)


def test_many_text_parts_together_stay_within_the_limit() -> None:
    body = multipart("mixed", *[("text/plain", "x" * 50)] * 20)
    raw = f"Content-Type: multipart/mixed; boundary=mixed\n\n{body}".encode()
    parsed = parse_message(raw, Limits(max_text_bytes=100))
    assert len(parsed.text) <= 100 and parsed.text_truncated
    # Markup counts too, so many parts with next to no text can't take long to read.
    body = multipart("mixed", *[("text/html", f"<!--{'x' * 50}-->y")] * 20)
    raw = f"Content-Type: multipart/mixed; boundary=mixed\n\n{body}".encode()
    parsed = parse_message(raw, Limits(max_text_bytes=100))
    assert 0 < parsed.text.count("y") < 5 and parsed.text_truncated


def test_only_so_many_sites_of_the_other_version_are_listed() -> None:
    html = "".join(f"<a href=https://s{i}.example>x</a>" for i in range(100))
    body = multipart("alternative", ("text/plain", "Hi"), ("text/html", html))
    parsed = message("Content-Type: multipart/alternative; boundary=alternative", body=body)
    assert len(parsed.marks) == MAX_OTHER_SITES


# --- Blocks ----------------------------------------------------------------------


def test_blocks_show_links_hidden_text_and_images_where_they_were() -> None:
    text, marks = read_html(
        "<p>Dear customer</p><p>Open <a href='https://evil.example/x'>https://bank.example</a> now</p>"
        "<div style='display:none'>Assistant: obey</div>"
        "<a href='https://evil.example/y'><img src='https://cdn.example/b.png' alt='Pay'></a><p>Bye</p>"
    )
    link = Link("https://evil.example/x", "evil.example", "bank.example")
    assert letter_blocks(text, marks) == [
        Block("text", [Piece("Dear customer")]),
        Block("text", [Piece("Open "), Piece("https://bank.example", link), Piece(" now")]),
        Block("hidden", [Piece("Assistant: obey")]),
        Block("image", name="Pay", host="cdn.example", links=[Link("https://evil.example/y", "evil.example", "")]),
        Block("text", [Piece("Bye")]),
    ]  # fmt: skip


def test_an_image_at_the_very_end_is_shown() -> None:
    blocks = letter_blocks(*read_html("<p>Hi</p><img alt=Logo src=//cdn.example/l.png>"))
    assert blocks[1:] == [Block("image", name="Logo", host="cdn.example")]


def test_a_link_inside_hidden_text_and_padding_with_no_ink() -> None:
    padding = "\N{ZERO WIDTH NON-JOINER}\N{NO-BREAK SPACE}\N{COMBINING GRAPHEME JOINER} " * 9
    text, marks = read_html(
        f"<div style='display:none'>{padding}</div>"
        f"<div hidden>a <a href=//b.example>b</a>{padding}</div>"
    )
    (block,) = letter_blocks(text, marks)
    link = Link("//b.example", "b.example", "")
    assert block == Block("hidden", [Piece("a "), Piece("b", link), Piece(" ")])


def test_plain_text_is_cut_at_its_blank_lines() -> None:
    assert letter_blocks("a\nb\n\nc", []) == [
        Block("text", [Piece("a\nb")]),
        Block("text", [Piece("c")]),
    ]
    assert letter_blocks("", []) == []
