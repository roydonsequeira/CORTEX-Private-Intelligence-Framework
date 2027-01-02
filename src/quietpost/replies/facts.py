"""Finds what a text says that can be compared: sums, days, times and numbers.

A reply is written from two texts, the owner's note and the email that it answers, so every sum
and every day in it has to come from one of the two. What is found here gets a value that is
equal for the same thing written in another way: "fri" and "Friday", "500" and "₹500.00",
"2 people" and "two people".

The words are English, with the weekdays and months of German and the weekdays of Hindi in
Latin letters. What isn't known isn't found, so in other languages fewer things are compared.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from quietpost.reader.values import MONTHS, find_amounts, find_dates, number_at

Kind = Literal["sum", "day", "time", "number", "name"]


@dataclass(frozen=True)
class Money:
    amount: Decimal
    currency: str


@dataclass(frozen=True)
class Date:
    """A day with its month, in each order that it can be read in, and the year if it has one."""

    options: frozenset[tuple[int, int]]  # month, day
    year: int | None


@dataclass(frozen=True)
class DayOfMonth:
    """ "the 14th" """

    number: int


@dataclass(frozen=True)
class Weekday:
    number: int


@dataclass(frozen=True)
class Month:
    number: int
    year: int | None


@dataclass(frozen=True)
class Near:
    """A day or a time that is counted from when it was written: "tomorrow", "next week"."""

    word: str


@dataclass(frozen=True)
class Clock:
    """A time, as the minutes of the day it can mean: 8:30 has two."""

    minutes: frozenset[int]


@dataclass(frozen=True)
class PartOfDay:
    word: str


@dataclass(frozen=True)
class Word:
    """A name, or a figure that can be read in more than one way: compared as it is written."""

    text: str


type Value = (
    Money | Decimal | Date | DayOfMonth | Weekday | Month | Near | Clock | PartOfDay | Word
)  # fmt: skip


@dataclass(frozen=True)
class Fact:
    """Something that a text says, at `start` to `end` of it."""

    kind: Kind
    start: int
    end: int
    text: str
    value: Value


# --- Days ----------------------------------------------------------------------

_WEEKDAYS = (
    r"mondays?|montags?|som[vw]aa?r",
    r"tuesdays?|dienstags?|mangal[vw]aa?r",
    r"we(?:dnes|nes|ndes|dens|dns)days?|mittwochs?|budh[vw]aa?r",
    r"thursdays?|donnerstags?|guru[vw]aa?r|brihaspati[vw]aa?r",
    r"fridays?|freitags?|shukra?[vw]aa?r",
    r"saturdays?|samstags?|sonnabends?|shani[vw]aa?r",
    r"sundays?|sonntags?|ravi[vw]aa?r|it[vw]aa?r",
)
_SHORT_WEEKDAYS = ("mon", "tues?", "weds?", "thu(?:rs?)?", "fri", "sat", "sun")


def _weekday_pattern(short: Iterable[str]) -> str:
    return "|".join(
        f"(?P<w{number}>{full}|{brief})"
        for number, (full, brief) in enumerate(zip(_WEEKDAYS, short, strict=True))
    )


# "Sat" is a day and "sat" is what somebody did, except in a note that was typed in haste.
_WEEKDAY = re.compile(
    rf"\b(?:{_weekday_pattern(f'(?-i:{day.capitalize()})' for day in _SHORT_WEEKDAYS)})\b", re.I
)
_WEEKDAY_IN_NOTE = re.compile(rf"\b(?:{_weekday_pattern(_SHORT_WEEKDAYS)})\b", re.I)

_MONTH_NAMES = "|".join(sorted(MONTHS, key=len, reverse=True))
_ANY_MONTH = re.compile(rf"\b(?:{_MONTH_NAMES})\b", re.I)
# A month without a day. "May" and "March" begin sentences too, and short forms are names.
_MONTH_ALONE = re.compile(
    rf"\b(?P<before>(?:in|by|until|till|from|since|before|after|during|mid|early|late|of|to|and)\s"
    rf"{{1,3}})?(?P<month>{_MONTH_NAMES})\b(?:\s{{1,3}}(?P<year>(?:19|20)\d{{2}})\b)?",
    re.I,
)
_CLEAR_MONTHS = frozenset(name for name in MONTHS if len(name) > 4) - {"march"}
_DAY_AND_MONTH = re.compile(r"(?<![\w.,/:-])(\d{1,2})/(\d{1,2})(?![\w/]|[.,:-]\d)")

_NEAR = re.compile(
    r"\b(?:(?P<in_two_days>day after tomorrow)|(?P<tomorrow>tom+or+ow|tmr(?:w|ow)?|tmw|2morrow)"
    r"|(?P<tonight>tonight|tonite|this evening)|(?P<today>today|2day)|(?P<yesterday>yesterday))\b",
    re.I,
)
_PERIOD = re.compile(
    r"\b(?:(?P<end>end of )(?:the |this )?)?(?:(?P<which>this|next|last|coming|following|past) )?"
    r"(?P<unit>weekend|week|month|year)\b|\bEO(?P<short>[DWM])\b",
    re.I,
)
_WHICH = {"next": "next", "following": "next", "last": "last", "past": "last"}
_SHORT_UNITS = {"d": "day", "w": "week", "m": "month"}

# --- Times ----------------------------------------------------------------------

_CLOCK = re.compile(
    r"(?<![\w.,:/-])(?P<hour>\d{1,2})(?:(?P<mark>[:.])(?P<minute>\d{2})(?!\d))?"
    r"(?:[ \N{NO-BREAK SPACE}\N{NARROW NO-BREAK SPACE}]?"
    r"(?P<half>[ap]\.m\.?(?!\w)|[ap]m\b|o'?clock\b|uhr\b|baje\b))?",
    re.I,
)
_PART_OF_DAY = re.compile(r"(?<!good )\b(?:morning|afternoon|evening|night)\b", re.I)
_NOON = re.compile(r"\b(?:noon|midnight)\b", re.I)

# --- Numbers --------------------------------------------------------------------

_DIGITS = re.compile(r"\d(?:[\d.,'\N{RIGHT SINGLE QUOTATION MARK}]{0,20}\d)?")
_LIST_MARK = re.compile(r"^[ \t]{0,10}\d{1,2}[.)](?=\s)", re.MULTILINE)
_TH = re.compile(r"(?:st|nd|rd|th)\b", re.I)
_CURRENCY_WORDS = {
    "INR": r"rupees?|inr", "USD": r"dollars?|bucks|usd", "EUR": r"euros?|eur",
    "GBP": r"pounds?|quid|gbp",
}  # fmt: skip
_CURRENCY_WORD = re.compile(
    r"[ \N{NO-BREAK SPACE}]?(?:"
    + "|".join(f"(?P<{code}>{words})" for code, words in _CURRENCY_WORDS.items())
    + r")\b",
    re.I,
)
_CODE_BEFORE = re.compile(r"\b(inr|usd|eur|gbp)[ \N{NO-BREAK SPACE}]?$", re.I)

_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19,
}  # fmt: skip
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}  # fmt: skip
_BIG = {"thousand": 1_000, "lakh": 100_000, "million": 1_000_000, "crore": 10_000_000}
_SMALL = rf"(?:(?:{'|'.join(_TENS)})(?:[ -](?:{'|'.join(_UNITS)}))?|(?:{'|'.join(_UNITS)}))"
_HUNDREDS = rf"(?:{_SMALL} hundred(?: (?:and )?{_SMALL})?|{_SMALL})"
_IN_WORDS = re.compile(
    rf"\b{_HUNDREDS}(?: (?:{'|'.join(_BIG)}))?(?:(?<=thousand) (?:and )?{_HUNDREDS})?\b", re.I
)


def _in_words(written: str) -> int:
    total = current = 0
    for word in re.split(r"[ -]", written.lower()):
        if word in _BIG:
            total, current = total + current * _BIG[word], 0
        elif word == "hundred":
            current *= 100
        else:
            current += _UNITS.get(word) or _TENS.get(word) or 0
    return total + current


# --- Finding them ----------------------------------------------------------------


class _Finder:
    """Collects the facts of one text. What is found first keeps its characters."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.found: list[Fact] = []
        self._taken = bytearray(len(text))

    def add(self, kind: Kind, start: int, end: int, value: Value) -> None:
        if start < end and not any(self._taken[start:end]):
            self._taken[start:end] = b"\1" * (end - start)
            self.found.append(Fact(kind, start, end, self.text[start:end], value))

    def is_free(self, start: int, end: int) -> bool:
        return not any(self._taken[start:end])


def find_facts(text: str, note: bool = False) -> list[Fact]:
    """The sums, days, times and numbers in `text`, in order.

    `note` is for what a person typed in haste, where a day or a month needs no capital.
    """
    find = _Finder(text)
    _find_dates(find, note)
    for amount in find_amounts(text):
        value = Word(amount.text) if amount.value is None else Money(amount.value, amount.currency)
        find.add("sum", amount.start, amount.end, value)
    _find_times(find)
    _find_near(find, note)
    _find_numbers(find)
    return sorted(find.found, key=lambda fact: fact.start)


def _find_dates(find: _Finder, note: bool) -> None:
    text = find.text
    if note:
        text = _ANY_MONTH.sub(lambda match: match[0].capitalize(), text)
    for day in find_dates(text, None):
        value = _date(day.text)
        if value:
            # "Jan." can have a full stop, and so can the end of a sentence.
            find.add("day", day.start, day.start + len(day.text.rstrip(".")), value)
    for match in _DAY_AND_MONTH.finditer(text):
        options = _options(int(match[1]), int(match[2]))
        if options:
            find.add("day", *match.span(), Date(options, None))


def _date(written: str) -> Date | None:
    """What a date says, from the text of it. A year is known only when it is written."""
    parts = re.findall(r"\d+|[^\W\d_]+", written)
    numbers = [part for part in parts if part.isdecimal()]
    month = next((MONTHS[part.lower()] for part in parts if part.lower() in MONTHS), None)
    if month:
        year = _year(numbers[1]) if len(numbers) > 1 else None
        return Date(frozenset({(month, int(numbers[0]))}), year)
    if len(numbers) != 3:
        return None
    first, second, third = numbers
    if len(first) == 4:
        return Date(frozenset({(int(second), int(third))}), int(first))
    if "." in written:  # the month never comes first with dots
        return Date(frozenset({(int(second), int(first))}), _year(third))
    options = _options(int(first), int(second))
    return Date(options, _year(third)) if options else None


def _options(first: int, second: int) -> frozenset[tuple[int, int]]:
    pairs = ((first, second), (second, first))
    return frozenset((m, d) for m, d in pairs if 1 <= m <= 12 and 1 <= d <= 31)


def _year(written: str) -> int:
    return int(written) if len(written) == 4 else 2000 + int(written)


def _find_times(find: _Finder) -> None:
    for match in _CLOCK.finditer(find.text):
        hour, minute = int(match["hour"]), int(match["minute"] or 0)
        half = (match["half"] or "").lower().replace(".", "")
        if hour > 24 or minute > 59 or not (half or match["mark"] == ":"):
            continue
        find.add("time", match.start(), match.end(), Clock(_minutes(hour, minute, half)))
    for match in _NOON.finditer(find.text):
        noon = match[0].lower() == "noon"
        find.add("time", *match.span(), Clock(frozenset({720 if noon else 0})))


def _minutes(hour: int, minute: int, half: str = "") -> frozenset[int]:
    if half in ("am", "pm"):
        return frozenset({(hour % 12 + (12 if half == "pm" else 0)) * 60 + minute})
    if 1 <= hour <= 12:
        return frozenset({hour % 12 * 60 + minute, (hour % 12 + 12) * 60 + minute})
    return frozenset({hour % 24 * 60 + minute})


def _find_near(find: _Finder, note: bool) -> None:
    text = find.text
    for match in _NEAR.finditer(text):
        find.add("day", *match.span(), Near(str(match.lastgroup)))
    for match in _PERIOD.finditer(text):
        value = _period(match)
        if value:
            find.add("day", *match.span(), Near(value))
    for match in (_WEEKDAY_IN_NOTE if note else _WEEKDAY).finditer(text):
        number = next(n for n in range(7) if match[f"w{n}"])
        find.add("day", *match.span(), Weekday(number))
    for match in _MONTH_ALONE.finditer(text):
        name = match["month"]
        clear = match["before"] or match["year"] or name.lower() in _CLEAR_MONTHS
        if clear and (note or name[0].isupper()):
            month = Month(MONTHS[name.lower()], int(match["year"]) if match["year"] else None)
            find.add("day", match.start("month"), match.end(), month)
    for match in _PART_OF_DAY.finditer(text):
        find.add("time", *match.span(), PartOfDay(match[0].lower()))


def _period(match: re.Match[str]) -> str:
    """ "next week" and "the end of this month", or "" for a week that is only a length."""
    if match["short"]:
        return f"end of this {_SHORT_UNITS[match['short'].lower()]}"
    unit, which = match["unit"].lower(), (match["which"] or "").lower()
    if not which and not match["end"] and unit != "weekend":
        return ""
    return f"{'end of ' if match['end'] else ''}{_WHICH.get(which, 'this')} {unit}"


def _find_numbers(find: _Finder) -> None:
    text = find.text
    marks = {match.start() for match in _LIST_MARK.finditer(text)}
    for match in _DIGITS.finditer(text):
        start, end = match.span()
        if not find.is_free(start, end) or _starts_line(text, start) in marks:
            continue
        value, end = number_at(text, start, end)
        if value is None:
            find.add("number", start, end, Word(text[start:end]))
            continue
        th = _TH.match(text, end)
        if th and value == int(value) and 1 <= value <= 31:
            find.add("day", start, th.end(), DayOfMonth(int(value)))
            continue
        word = _CURRENCY_WORD.match(text, end)
        code = None if word else _CODE_BEFORE.search(text, max(0, start - 5), start)
        if word:
            find.add("sum", start, word.end(), Money(value, str(word.lastgroup)))
        elif code:
            find.add("sum", code.start(), end, Money(value, code[1].upper()))
        else:
            find.add("number", start, end, value)
    for match in _IN_WORDS.finditer(text):
        # "one" stands for many things that aren't counted.
        if match[0].lower() != "one":
            find.add("number", *match.span(), Decimal(_in_words(match[0])))


def _starts_line(text: str, position: int) -> int:
    """Where the line begins that has only spaces before `position`, or -1."""
    begin = position
    while begin and text[begin - 1] in " \t":
        begin -= 1
    return begin if not begin or text[begin - 1] == "\n" else -1


# --- Comparing them ----------------------------------------------------------------


class Said:
    """What a text says, to look things up in.

    `currencies` are those that are named beside the text: a note that says "500" about an
    email that asks for ₹500 means rupees.
    """

    def __init__(self, facts: Iterable[Fact], currencies: Iterable[str] = ()) -> None:
        self.facts = list(facts)
        self.currencies = frozenset(currencies) | frozenset(currencies_of(self.facts))

    def find(self, fact: Fact) -> Fact | None:
        """Where the text says the same as `fact`, or None. The same kind of fact comes first."""
        same = [said for said in self.facts if self._same(said.value, fact.value)]
        return min(same, key=lambda said: type(said.value) is not type(fact.value), default=None)

    def _same(self, said: Value, now: Value) -> bool:
        match said, now:
            case Money(), Money():
                return said == now
            case Decimal(), Money():
                return said == now.amount and now.currency in self.currencies
            case Money(), Decimal():
                return said.amount == now
            case Date(), Date():
                return bool(said.options & now.options) and _same_year(said.year, now.year)
            case Date(), DayOfMonth():
                return any(day == now.number for _, day in said.options)
            case Date(), Decimal():
                return any(day == now for _, day in said.options)  # "15 jan" and "the 15"
            case Date(), Month():
                months = {month for month, _ in said.options}
                return now.number in months and _same_year(said.year, now.year)
            case Month(), Month():
                return said.number == now.number and _same_year(said.year, now.year)
            case Decimal(), DayOfMonth():
                return said == now.number
            case DayOfMonth(), Decimal():
                return now == said.number
            case Clock(), Clock():
                return bool(said.minutes & now.minutes)
            case Decimal(), Clock():
                return bool(_as_time(said) & now.minutes)
            case Clock(), Decimal():
                return bool(said.minutes & _as_time(now))
            case Word(), Word():
                return "".join(said.text.split()).casefold() == "".join(now.text.split()).casefold()
        return said == now


def currencies_of(facts: Iterable[Fact]) -> Iterator[str]:
    return (fact.value.currency for fact in facts if isinstance(fact.value, Money))


def _same_year(one: int | None, other: int | None) -> bool:
    return one is None or other is None or one == other


def _as_time(number: Decimal) -> frozenset[int]:
    """The times of day that a bare number can mean: "8", or "8.30" with two digits."""
    hour, _, minute = str(number).partition(".")
    if not hour.isdecimal() or int(hour) > 24 or len(minute) not in (0, 2):
        return frozenset()
    return _minutes(int(hour), int(minute or 0)) if int(minute or 0) < 60 else frozenset()
