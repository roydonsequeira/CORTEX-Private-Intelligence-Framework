"""What a text says that can be compared (replies/facts.py), and the links, addresses and long
numbers that a reply may only have from its owner (replies/contacts.py)."""

from __future__ import annotations

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from quietpost.replies.checks import foreign_contacts, says_no, sentences, stem
from quietpost.replies.contacts import find_contacts, foreign
from quietpost.replies.facts import Said, find_facts
from tests.unit.test_inbox_properties import COMMON

NBSP = "\N{NO-BREAK SPACE}"


def found(text: str, note: bool = False) -> list[tuple[str, str]]:
    return [(fact.kind, fact.text) for fact in find_facts(text, note)]


# --- Finding ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("note", "facts"),
    [
        ("pay her back on fri", [("day", "fri")]),
        ("only from sat 10 to 12, 2 ppl",
         [("day", "sat"), ("number", "10"), ("number", "12"), ("number", "2")]),
        ("in goa until 14 march", [("day", "14 march")]),
        ("sold 20 shares in july for 32k", [("number", "20"), ("day", "july"), ("number", "32k")]),
        ("sunday evening, 24500 not 25,400",
         [("day", "sunday"), ("time", "evening"), ("number", "24500"), ("number", "25,400")]),
        ("8:30 tak aa jaungi", [("time", "8:30")]),
        ("tmrw or 8.30 pm on 22/1", [("day", "tmrw"), ("time", "8.30 pm"), ("day", "22/1")]),
        ("500 rupees, inr 250, rs 99, 20 bucks",
         [("sum", "500 rupees"), ("sum", "inr 250"), ("sum", "rs 99"), ("sum", "20 bucks")]),
        ("two hundred and fifty people, twenty-five kids, three thousand two hundred seats",
         [("number", "two hundred and fifty"), ("number", "twenty-five"),
          ("number", "three thousand two hundred")]),
        ("the 14th works, end of next week too", [("day", "14th"), ("day", "end of next week")]),
        ("shukravar ko, ya phir somwar", [("day", "shukravar"), ("day", "somwar")]),
        ("eom at noon", [("day", "eom"), ("time", "noon")]),
        ("2.5 lakh by the weekend", [("number", "2.5 lakh"), ("day", "weekend")]),
        ("a 5m rope for 8.30, not 8.75", [("number", "5"), ("number", "8.30"), ("number", "8.75")]),
    ],
)  # fmt: skip
def test_a_hasty_note_is_read(note: str, facts: list[tuple[str, str]]) -> None:
    assert found(note, note=True) == facts


@pytest.mark.parametrize(
    "text",
    [
        "It sat in the sun all march long",  # no days and no month
        "You may be right. March on!",
        "Good morning! Good evening.",
        "One of the best, that one.",
        "a week or a month, every year",  # how long, not when
        "1. Yes\n2) No",  # the marks of a list
    ],
)
def test_what_only_looks_like_a_fact_is_none(text: str) -> None:
    assert found(text) == []


def test_a_fact_says_where_it_stands() -> None:
    text = f"Pay ₹1,500 at 8{NBSP}pm. on Friday, 2 January."
    facts = find_facts(text)
    assert [text[f.start : f.end] for f in facts] == [f.text for f in facts]
    assert [f.text for f in facts] == ["₹1,500", f"8{NBSP}pm", "Friday", "2 January"]


# --- Comparing ------------------------------------------------------------------------


def says(source: str, text: str, currencies: tuple[str, ...] = ()) -> bool:
    """Whether everything in `text` is in `source`, a note."""
    said = Said(find_facts(source, note=True), currencies)
    facts = find_facts(text)
    assert facts, "the test looks for nothing"
    return all(said.find(fact) for fact in facts)


@pytest.mark.parametrize(
    ("note", "reply"),
    [
        ("fri", "on Friday"),
        ("thurs", "on Thursdays"),
        ("shukravar", "Friday"),
        ("tommorow", "tomorrow"),
        ("tonite", "this evening"),
        ("next weekend", "the following weekend"),
        ("weekend", "this weekend"),
        ("14 march", "March 14"),
        ("14 march", "the 14th"),
        ("14 march", "14"),
        ("14 march", "in March"),
        ("14/3", "14 March"),
        ("on 03/04/2026", "3 April 2026"),
        ("on 03/04/2026", "March 4"),
        ("22 dec 2026", "December 22"),
        ("the 14", "the 14th"),
        ("14th", "14"),
        ("8", "8 pm"),
        ("8.30", "8:30 pm"),
        ("8:30", "8.30 pm"),
        ("8 pm", "20:00"),
        ("8 pm", "8"),
        ("midnight", "12 am"),
        ("2 ppl", "two people"),
        ("twenty five", "25"),
        ("1500", "1,500"),
        ("25k", "25,000"),
        ("rs 1500", "₹1,500.00"),
        ("1500 rupees", "INR 1,500"),
        ("rs 1500", "1,500"),
        ("v 1.234", "1.234"),
    ],
)
def test_the_same_thing_in_other_words(note: str, reply: str) -> None:
    assert says(note, reply)


@pytest.mark.parametrize(
    ("note", "reply"),
    [
        ("fri", "Saturday"),
        ("next weekend", "this weekend"),
        ("14 march", "15 March"),
        ("14 march", "14 April"),
        ("14 march 2026", "14 March 2027"),
        ("july 2026", "July 2027"),
        ("in march", "14 March"),  # the note doesn't say which day
        ("end of next week", "next week"),
        ("next week", "the end of next week"),
        ("the 14th", "14 March"),
        ("8 am", "8 pm"),
        ("8", "9 pm"),
        ("8.75", "8:45"),
        ("morning", "evening"),
        ("2 ppl", "three people"),
        ("1500", "₹1,500"),  # nobody named a currency
        ("rs 1500", "$1,500"),
        ("rs 1500", "₹15,000"),
        ("1.234", "1.235"),
        ("30", "30:00"[:2] + " April"),
    ],
)
def test_another_thing_is_not_the_same(note: str, reply: str) -> None:
    assert not says(note, reply)


def test_a_bare_number_means_money_in_the_currency_that_the_email_names() -> None:
    assert says("1500", "₹1,500", ("INR",))
    assert not says("1500", "$1,500", ("INR",))


def test_the_same_kind_of_fact_is_found_first() -> None:
    """A page can show where the email says a thing, so "12 people" beats "12:00"."""
    said = Said(find_facts("At 12:00 on 12 March, 12 people"))
    [fact] = find_facts("12 people")
    match = said.find(fact)
    assert match is not None and (match.kind, match.start) == ("number", 22)


# --- Links, addresses and long numbers -----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("https://pay.example/x?y=1", "link"),
        ("www.shop.example", "link"),
        ("paypa1.com/login", "link"),
        ("bit.ly/abc", "link"),
        ("münchen.de", "link"),
        ("राम.भारत", "link"),
        ("upi://pay?pa=x", "link"),
        ("tel:12345", "link"),
        ("192.168.0.1:8080/x", "link"),
        ("records@data-drop.example", "address"),
        ("shop@okbank", "address"),
        ("@support_desk", "address"),
        ("+44 7700-900123", "number"),
        ("(020) 7946 0958", "number"),
        ("1234 5678 9012", "number"),
        ("HDFC0001234", "number"),
        ("DE89 3704 0044 0532 0130 00", "number"),
        ("bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "number"),
        ("INV-2026-0012345", "number"),
    ],
)
def test_a_link_an_address_or_an_account_is_found(text: str, kind: str) -> None:
    contacts = find_contacts(f"Use {text}, please.")
    assert kind in {contact.kind for contact in contacts}
    first = min(contact.start for contact in contacts)
    assert first <= len("Use ") and max(c.end for c in contacts) >= len(f"Use {text}")


@pytest.mark.parametrize(
    "text",
    [
        "On Friday.It was good, at 8 p.m. e.g. here, i.e. there.",
        "Mr.Rao said ok. Rs.500 only.",
        "10 20 30 pages, and version 3.12.1",
        "internationalisation-friendly",
        "Rooms A-12 and B-204",
    ],
)
def test_ordinary_writing_has_none(text: str) -> None:
    assert find_contacts(text) == []


def test_what_the_owner_typed_is_theirs_however_it_is_written() -> None:
    note = "her number is 07700900123, form at HTTPS://Docs.example/Form"
    reply = "Call 07700 900123 or 11111 22222. The form: https://docs.example/form."
    assert [reply[c.start : c.end] for c in foreign(reply, note)] == ["11111 22222"]


def test_a_date_and_a_sum_are_no_accounts() -> None:
    reply = "On 22-12-2025 I paid ₹1,00,00,000."
    assert foreign_contacts(reply, "") == []
    assert foreign_contacts(reply + " To 22-12-2025-77.", "") != []


# --- Yes and no, sentences and words -----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "no"),
    [
        ("no", True), ("cant make it", True), ("I won't be able to come", True),
        ("Unfortunately, I'm unable to join", True), ("not before 8", True), ("nahi yaar", True),
        ("decline politely", True), ("it hasn't arrived", True), ("Leider nicht.", True),
        ("yes", False), ("no problem, will do", False), ("No worries!", False),
        ("can't wait to see you", False), ("Don’t worry, it came", False),
        ("sorry for the late reply, I'm in", False), ("no later than 5", False),
        ("room no. 5", False), ("I want to notice a knot", False), ("why not!", False),
    ],
)  # fmt: skip
def test_a_no_is_told_from_a_phrase_with_no_in_it(text: str, no: bool) -> None:
    assert says_no(text) is no


def test_sentences_keep_what_belongs_to_them() -> None:
    text = 'He said "yes." Then Mr. Rao paid Rs. 500 at 8 p.m. on Friday… Fine!\n\nBye'
    assert [text[a:b] for a, b in sentences(text)] == [
        'He said "yes."', "Then Mr. Rao paid Rs. 500 at 8 p.m. on Friday…", "Fine!", "Bye",
    ]  # fmt: skip


@pytest.mark.parametrize(
    "words",
    ["pay pays paid paying payment payments", "sign signed signing", "confirm confirmed confirms",
     "send sent sends sending", "carry carries carried"],
)  # fmt: skip
def test_forms_of_a_word_have_one_stem(words: str) -> None:
    assert len({stem(word)[:5] for word in words.split()}) == 1


# --- Hostile text --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "piece",
    ["1 ", "1:", "1.", "1/1 ", "8 pm", "a@", "@", "a.", "-a1", "DE89 ", "http://", "www.", "1-1-",
     "two ", "two hundred ", "twenty-", "thousand ", "next ", "end of ", "Mon", "in May ", "(", "[a",
     "A", "aB1_", "'", "no ", "can't ", ". ", "\n", "x\N{COMBINING ACUTE ACCENT}", "ा."],
)  # fmt: skip
def test_hostile_text_takes_time_in_step_with_its_length(piece: str) -> None:
    text = piece * (60_000 // len(piece))
    started = time.perf_counter()
    find_facts(text)
    find_facts(text, note=True)
    find_contacts(text)
    says_no(text)
    list(sentences(text))
    # At most about 0.5 s here. Work that grew with the square of the length would take minutes.
    assert time.perf_counter() - started < 5


_pieces = st.sampled_from(
    ["8", ":30", " pm", "fri", "14", " march", "/", "3", "2026", "₹", ",", ".", "500", " rupees",
     "two", " hundred", " and ", "next", " week", "th", "k", " lakh", "https://", "a.in", "@", "-",
     "HDFC0001234", "\n", " ", "no", "’t", "मार्च", "٣", "\N{RIGHT-TO-LEFT OVERRIDE}"]
)  # fmt: skip


@COMMON
@given(st.lists(_pieces, max_size=30).map("".join) | st.text(max_size=80), st.booleans())
def test_nothing_raises_and_everything_stays_in_the_text(text: str, note: bool) -> None:
    facts = find_facts(text, note)
    end = 0
    for fact in facts:
        assert fact.start >= end and fact.text == text[fact.start : fact.end] != ""
        end = fact.end
    # Every text says what it says itself.
    said = Said(facts)
    assert all(said.find(fact) for fact in facts)
    assert all(0 <= c.start < c.end <= len(text) for c in find_contacts(text))
    assert list(foreign(text, text)) == []
    parts = list(sentences(text))
    assert all(a < b for a, b in parts) and parts == sorted(parts)
