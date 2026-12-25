"""Finding sums and dates in an email's text and working out their values (R2-1)."""

from __future__ import annotations

import time
import unicodedata
from datetime import date, timedelta
from decimal import Decimal

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from quietpost.reader.values import day_first, find_amounts, find_dates, names_period
from tests.unit.test_inbox_properties import COMMON

SENT = date(2026, 11, 30)
NUKTA = "\N{DEVANAGARI SIGN NUKTA}"
NBSP = "\N{NO-BREAK SPACE}"


def sums(text: str) -> list[tuple[str, str | None, str]]:
    return [
        (a.text, None if a.value is None else str(a.value), a.currency) for a in find_amounts(text)
    ]


def days(text: str, order: bool | None = None) -> list[tuple[str, str | None]]:
    found = find_dates(text, SENT, order)
    return [(d.text, d.value.isoformat() if d.value else None) for d in found]


# --- Sums ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value", "currency"),
    [
        ("₹1,38,514.00", "138514.00", "INR"),
        ("₹12,34,56,789", "123456789", "INR"),
        ("Rs. 3,251.53", "3251.53", "INR"),
        ("Rs 649", "649", "INR"),
        ("INR1,499", "1499", "INR"),
        ("₹ 1,499", "1499", "INR"),
        ("$2.99", "2.99", "USD"),
        ("US$120.00", "120.00", "USD"),
        ("$1,234,567.89", "1234567.89", "USD"),
        ("9,99 €", "9.99", "EUR"),
        ("EUR 35,88", "35.88", "EUR"),
        ("€1.234,56", "1234.56", "EUR"),
        ("€1.234", "1234", "EUR"),
        ("€1,859", "1859", "EUR"),
        (f"1{NBSP}234,56 €", "1234.56", "EUR"),
        ("1 234,56 €", "1234.56", "EUR"),
        ("CHF 1'234.50", "1234.50", "CHF"),
        ("RMB 88", "88", "CNY"),
        ("12.99USD", "12.99", "USD"),
        ("₹१,४९९.००", "1499.00", "INR"),
        ("₹0.00", "0.00", "INR"),
        ("₹2 lakh", "200000", "INR"),
        ("₹2.5 crore", "25000000.0", "INR"),
        ("$1.2M", "1200000.0", "USD"),
        ("$5k", "5000", "USD"),
        ("₹1.5 लाख", "150000.0", "INR"),
        ("₹५ लाख", "500000", "INR"),
        ("₹2 हजार", "2000", "INR"),
        ("₹2 हज़ार", "2000", "INR"),
        ("₹3 करोड़", "30000000", "INR"),
        ("₹4 अरब", "4000000000", "INR"),
        ("-₹499", "-499", "INR"),
    ],
)
def test_a_sum_is_read_as_its_sender_wrote_it(text: str, value: str, currency: str) -> None:
    assert sums(text) == [(text, value, currency)]
    # Two Hindi letters are stored as one character or as two.
    two = unicodedata.normalize("NFD", text)
    one = two.replace(f"ड{NUKTA}", "\N{DEVANAGARI LETTER DDDHA}")
    one = one.replace(f"ज{NUKTA}", "\N{DEVANAGARI LETTER ZA}")
    for same in (one, two):
        assert sums(f"{same} की") == [(same, value, currency)]


@pytest.mark.parametrize(
    "text",
    [
        "$1.234",  # petrol by the gallon, or a European thousand
        "1,859 €",  # petrol by the litre, or an English thousand
        "KWD 1.250",  # dinars have three decimals
        "KWD 1,250",
        "₹0,123",
        "₹1,38",  # a number that lost its end
        "₹1,23,45",
        "USD 1,2345",
        "₹007",
        "$1,234,567.891",
    ],
)
def test_a_sum_that_can_be_read_in_two_ways_has_no_value(text: str) -> None:
    assert [(a.text, a.value) for a in find_amounts(text)] == [(text, None)]


@pytest.mark.parametrize(
    "text",
    [
        "₹5,000 Cr",  # a credit, or fifty thousand million
        "₹5L",
        "₹1 234",
        "$5 100 MB",
        "2 EUR 3",
        "₹1 lakh crore",
        "₹1 लाख करोड़",
        "₹5-10 lakh",
        "$5 to 10 million",
        "€5 Mio.",
        "€5 Millionen",
        "€2 millions",
        "€2 milliards",
        "€5 mil",
        "€5 mila",
        "€5 miljoen",
        "₹5 லட்சம்",
        "₹5 కోట్లు",
        "₹5 ಲಕ್ಷ",
        "₹5 ലക്ഷം",
        "₹5 લાખ",
        "₹5 ਲੱਖ",
        "₹৫ লাখ",
        "₹५ कोटी",
        "Rs 5 لاکھ",
    ],
)
def test_a_sum_whose_surroundings_change_it_has_no_value(text: str) -> None:
    assert [a.value for a in find_amounts(text)] == [None]


def test_the_currency_goes_with_the_right_number() -> None:
    assert sums("2 EUR 19.98") == [("EUR 19.98", "19.98", "EUR")]
    assert sums("19,98 EUR 2") == [("19,98 EUR", "19.98", "EUR")]
    assert sums("25 Dec 2025 ₹649") == [("₹649", "649", "INR")]
    assert sums("In 2025 EUR 5") == [("EUR 5", "5", "EUR")]
    assert sums("3 ₹499") == [("₹499", "499", "INR")]
    assert sums("₹5.00 100 MB") == [("₹5.00", "5.00", "INR")]
    assert sums("₹499-₹999") == [("₹499", "499", "INR"), ("₹999", "999", "INR")]
    assert sums("₹5 - ₹10 lakh") == [("₹5", None, "INR"), ("₹10 lakh", "1000000", "INR")]


def test_a_word_that_only_starts_like_a_number_word_changes_nothing() -> None:
    for text in (
        "₹499 की राशि",
        "$5 miles",
        "$5 minimum",
        "$5 bill",
        "$5 Lakhani",
        "$5 to 10 people",
    ):
        assert [a.value for a in find_amounts(text)] in ([Decimal(499)], [Decimal(5)]), text


def test_a_bare_dollar_is_the_dollar_that_the_email_names() -> None:
    assert sums("$20") == [("$20", "20", "USD")]
    assert sums("$20, in SGD")[0] == ("$20", "20", "SGD")
    assert sums("$20 USD") == [("$20 USD", "20", "USD")]
    # "US$" holds the letters of the Singapore sign, and names another dollar.
    assert sums("$20 and US$5") == [("$20", "20", "USD"), ("US$5", "5", "USD")]
    assert sums("$20, CAD 5 or AUD 6")[0] == ("$20", None, "")
    assert sums("¥300") == [("¥300", "300", "JPY")]
    assert sums("¥300, CNY 5")[0] == ("¥300", "300", "CNY")


@pytest.mark.parametrize(
    "text", ["PHP 8.3 is out", "ALL 3 of them", "TOP 10", "order 58664", "4567936549", "RSVP 5", ""]
)
def test_other_numbers_are_no_sums(text: str) -> None:
    assert find_amounts(text) == []


def western(value: Decimal) -> str:
    return f"{value:,.2f}"


def indian(value: Decimal) -> str:
    whole, cents = f"{value:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    pairs: list[str] = []
    while head:
        pairs.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([*pairs, tail]) + "." + cents


def european(value: Decimal) -> str:
    return western(value).translate(str.maketrans(",.", ".,"))


WAYS = {
    "$": lambda v: "$" + western(v),
    "₹": lambda v: "₹" + indian(v),
    "Rs.": lambda v: "Rs. " + indian(v),
    "INR": lambda v: "INR " + western(v),
    "€": lambda v: european(v) + " €",
    "EUR": lambda v: "EUR " + european(v),
    "plain": lambda v: f"£{v:.2f}",
    "french": lambda v: western(v).replace(",", NBSP).replace(".", ",") + " €",
    "swiss": lambda v: "CHF " + western(v).replace(",", "'"),
}
_money = st.integers(0, 10**11).map(lambda cents: Decimal(cents) / 100)


@COMMON
@given(_money, st.sampled_from(sorted(WAYS)))
def test_every_way_of_writing_a_sum_gives_its_value(value: Decimal, way: str) -> None:
    text = WAYS[way](value)
    [amount] = find_amounts(f"Total: {text}.\nThanks")
    assert (amount.text, amount.value) == (text, value)


_piece = st.sampled_from(
    ["₹", "$", "US$", "€", " €", "Rs.", "INR ", " EUR", "1", "2", "38", "007", "499", "2026", ",", ".",
     "'", " ", NBSP, "-", "/", "\n", " lakh", "k", " Cr", "Dec ", "30", " Nov", "th", "of ", "x"]
)  # fmt: skip
_mixed = st.one_of(st.text(max_size=80), st.lists(_piece, max_size=25).map("".join))


@COMMON
@given(_mixed)
def test_a_value_holds_only_digits_of_its_text(text: str) -> None:
    end = 0
    for amount in find_amounts(text):
        assert amount.start >= end
        assert amount.text == text[amount.start : amount.end]
        end = amount.end
        if amount.value is None:
            continue
        written = "".join(str(int(ch)) for ch in amount.text if ch.isdecimal())
        # A scale such as "lakh" adds zeros at the end, and nothing else.
        digits = str(abs(amount.value)).replace(".", "")
        assert digits.rstrip("0").lstrip("0") == written.rstrip("0").lstrip("0")


# --- Dates ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("22-12-2025", "2025-12-22"),
        ("12/31/2026", "2026-12-31"),
        ("05/05/2026", "2026-05-05"),
        ("30.07.2026", "2026-07-30"),
        ("03.04.26", "2026-04-03"),
        ("2026-11-03", "2026-11-03"),
        ("2026/11/03", "2026-11-03"),
        ("30-Nov-26", "2026-11-30"),
        ("22 Jan 2026", "2026-01-22"),
        ("December 11, 2025", "2025-12-11"),
        ("Nov 30th, 2026", "2026-11-30"),
        ("5th of November", "2026-11-05"),
        ("21. Oktober 2026", "2026-10-21"),
        ("30 NOVEMBER 2026", "2026-11-30"),
        ("May 5, '26", "2026-05-05"),
        ("2 Jan", "2027-01-02"),  # the nearest one to the email
        ("25 Jun", "2026-06-25"),
    ],
)
def test_a_date_is_read_as_its_sender_wrote_it(text: str, value: str) -> None:
    assert days(text) == [(text, value)]


@pytest.mark.parametrize(
    "text",
    ["may 5", "March 2026", "31/02/2026", "30 Feb", "10.0.0.1", "192.168.10.11", "v1.2.26",
     "1/2/2026/5", "13-14-2026", "3 Decembering", "527617"],
)  # fmt: skip
def test_other_numbers_are_no_dates(text: str) -> None:
    assert days(text) == []


def test_a_date_with_two_readings_waits_for_a_hint() -> None:
    assert days("03/04/2026") == [("03/04/2026", None)]
    assert days("03/04/2026", True) == [("03/04/2026", "2026-04-03")]
    assert days("03/04/2026", False) == [("03/04/2026", "2026-03-04")]
    # The email's own dates count before the sender's other emails.
    assert days("21/04/2026 or 03/04/2026", False)[1] == ("03/04/2026", "2026-04-03")
    assert days("29 Feb") == [("29 Feb", None)]


def test_the_order_of_a_senders_dates() -> None:
    assert day_first(["Due 21-12-2026", "Due 03-04-2026"]) is True
    assert day_first(["Due 12/21/2026"]) is False
    assert day_first(["Due 03-04-2026"]) is None
    assert day_first(["Due 21-12-2026", "Due 12-21-2026"]) is None
    assert day_first([]) is None


def test_a_date_without_a_year_needs_the_emails_date() -> None:
    assert [d.value for d in find_dates("25 Dec", None)] == [None]
    # A forged date near the end of what Python can count.
    assert [d.value for d in find_dates("25 Dec", date(9999, 12, 31))] == [date(9999, 12, 25)]
    # The nearest 29 February to October 2025 is more than a year away.
    assert [d.value for d in find_dates("29 Feb", date(2025, 10, 1))] == [None]
    assert [d.value for d in find_dates("2 Jan", date(1, 1, 1))] == [date(1, 1, 2)]


FORMATS = ("%d %b %Y", "%d %B %Y", "%B %d, %Y", "%b %d %Y", "%Y-%m-%d", "%d.%m.%Y", "%d-%b-%Y")
_day = st.dates(date(2000, 1, 1), date(2060, 12, 31))


@COMMON
@given(_day, st.sampled_from(FORMATS))
def test_every_way_of_writing_a_date_gives_its_day(day: date, form: str) -> None:
    text = day.strftime(form)
    assert [(d.text, d.value) for d in find_dates(f"Due on {text}.", None)] == [(text, day)]


@COMMON
@given(_day, st.booleans(), st.sampled_from("/-"))
def test_a_numeric_date_is_right_or_has_no_value(day: date, by_day: bool, mark: str) -> None:
    text = day.strftime(f"%d{mark}%m{mark}%Y" if by_day else f"%m{mark}%d{mark}%Y")
    [plain] = find_dates(text, SENT)
    assert plain.value in (day, None)
    assert (plain.value is None) == (day.day <= 12 and day.day != day.month)
    assert [d.value for d in find_dates(text, SENT, by_day)] == [day]


@COMMON
@given(_day, st.integers(-180, 180))
def test_a_date_without_a_year_is_the_nearest_one(sent: date, away: int) -> None:
    day = sent + timedelta(days=away)
    assume((day.month, day.day) != (2, 29))
    text = f"{day.day} {day:%B}"
    assert [d.value for d in find_dates(text, sent)] == [day]


@COMMON
@given(_mixed, st.none() | st.dates(), st.none() | st.booleans())
def test_dates_never_raise_and_stay_in_the_text(
    text: str, sent: date | None, order: bool | None
) -> None:
    end = 0
    for day in find_dates(text, sent, order):
        assert day.start >= end and day.text == text[day.start : day.end]
        end = day.end


# --- How often, and hostile input ------------------------------------------------


def test_a_period_needs_words_for_it() -> None:
    assert names_period("Rs. 699.00 a month", "monthly")
    assert names_period("Frequency: Monthly", "monthly")
    assert names_period("$5/mo", "monthly")
    assert names_period("Your Pro annual plan", "yearly")
    assert names_period("every 3 months", "quarterly")
    assert names_period("per week", "weekly")
    assert names_period("every six months", "half-yearly")
    assert not names_period("for November 2025", "monthly")
    assert not names_period("Rs. 699.00 a month", "yearly")
    assert not names_period("Rs. 699.00 a month", "daily")


@pytest.mark.parametrize(
    "piece",
    ["$", "1,", "1 ", "₹1,1", "1.1.1.", "1 234 ", "Rs.", "USD ", "1-1-", "30 Nov", "Nov 30", "-",
     f"1{NBSP}234{NBSP}", "$1 $", "1 $ 1", "9", "' ", "5th of ", " EUR 2", "$5 SGD ", "CAD 1 AUD $1 ",
     "₹5-", "₹5 to ", "₹5 लाख ", "€5 mil"],
)  # fmt: skip
def test_hostile_text_takes_time_in_step_with_its_length(piece: str) -> None:
    text = piece * (60_000 // len(piece))
    started = time.perf_counter()
    find_amounts(text)
    find_dates(text, SENT)
    # About 0.1 s here. Work that grew with the square of the length would take minutes.
    assert time.perf_counter() - started < 5
