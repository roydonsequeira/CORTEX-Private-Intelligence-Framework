"""Registrable domains from the Public Suffix List that ships with Quietpost."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

import quietpost
from quietpost.domains import (
    LIST_FILE,
    is_mail_provider,
    parse_rules,
    registrable_domain,
    suffix_rules,
)


@pytest.mark.parametrize(
    ("domain", "registrable"),
    [
        ("example.co.uk", "example.co.uk"),
        ("mail.Example.co.uk.", "example.co.uk"),
        ("a.b.example.com", "example.com"),
        ("example.co.in", "example.co.in"),
        ("portal.example.gov.in", "example.gov.in"),
        # Two sites on one host are two organisations.
        ("one.github.io", "one.github.io"),
        # "*.ck" makes every name under ck a suffix, and "!www.ck" takes one out.
        ("a.shop.other.ck", "shop.other.ck"),
        ("a.www.ck", "www.ck"),
        ("a.b.c.kobe.jp", "b.c.kobe.jp"),
        ("x.city.kobe.jp", "city.kobe.jp"),
        # No rule covers .example, so its suffix is one label.
        ("mail.bank.example", "bank.example"),
        # The same name, as people write it and as DNS holds it.
        ("www.食狮.公司.cn", "食狮.公司.cn"),
        ("www.xn--85x722f.xn--55qx5d.cn", "xn--85x722f.xn--55qx5d.cn"),
        # Nothing to register: the name comes back whole.
        ("co.uk", "co.uk"),
        ("localhost", "localhost"),
        ("[192.0.2.1]", "[192.0.2.1]"),
        ("192.0.2.1", "192.0.2.1"),
        ("", ""),
    ],
)
def test_registrable_domain(domain: str, registrable: str) -> None:
    assert registrable_domain(domain) == registrable


def test_the_longest_rule_wins_and_an_exception_beats_it() -> None:
    rules = parse_rules("// VERSION: 1\ncom\nhost.com trailing words are ignored\n*.uk\n!own.uk\n")
    assert rules.exact == {"com", "host.com"}
    assert rules.wildcard == {"uk"}
    assert rules.exception == {"own.uk"}
    assert rules.version == "1"


def test_the_list_is_the_published_one() -> None:
    text = (Path(quietpost.__file__).parent / "data" / LIST_FILE).read_bytes()
    # Unchanged, line ends included, with the licence it is under.
    assert b"Mozilla Public" in text[:200]
    assert b"\r\n" not in text
    rules = suffix_rules()
    assert len(rules.exact) > 9_000
    assert rules.version


def test_a_hostile_name_is_quick() -> None:
    started = time.perf_counter()
    assert registrable_domain("a." * 200_000 + "com") == "a.com"
    assert registrable_domain("x" * 1_000_000) == "x" * 1_000_000
    assert time.perf_counter() - started < 2


def test_mail_providers() -> None:
    assert is_mail_provider("yahoo.co.in")
    assert not is_mail_provider("shop.example")
