"""Finds the sums and dates in an email's text and works out their values.

Plain code, so a value can only be one that the text holds. A sum or date that can be
read in more than one way is found but gets no value: a missing amount can be noticed,
and a wrong one is believed.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

# --- Sums ---------------------------------------------------------------------

_SYMBOLS = {
    "US$": "USD", "A$": "AUD", "AU$": "AUD", "C$": "CAD", "CA$": "CAD", "S$": "SGD",
    "SG$": "SGD", "HK$": "HKD", "NZ$": "NZD", "R$": "BRL", "MX$": "MXN",
    "€": "EUR", "£": "GBP", "₹": "INR", "₨": "INR", "₩": "KRW", "₽": "RUB", "₺": "TRY",
    "₫": "VND", "₱": "PHP", "฿": "THB", "₴": "UAH", "₦": "NGN", "₪": "ILS", "zł": "PLN",
}  # fmt: skip
# ISO 4217 codes, in capitals only. Left out because they are also words or names that
# numbers follow: ALL, TOP, TRY and PHP ("PHP 8.3").
_CODES = (
    "AED|AUD|BDT|BGN|BHD|BRL|CAD|CHF|CNY|CZK|DKK|EGP|EUR|GBP|HKD|HUF|IDR|ILS|INR|JOD|JPY|"
    "KES|KRW|KWD|LKR|MXN|MYR|NGN|NOK|NPR|NZD|OMR|PKR|PLN|QAR|RMB|RON|RUB|SAR|SEK|SGD|THB|"
    "TND|TWD|UAH|USD|VND|ZAR"
)
_DOLLARS = frozenset({"USD", "AUD", "CAD", "SGD", "HKD", "NZD", "TWD"})
_THREE_DECIMALS = frozenset({"BHD", "JOD", "KWD", "OMR", "TND"})
# Where a dot groups thousands, so that "1.234 €" is more than a thousand. Elsewhere it is
# the decimal point, and three digits after it are no sum of money.
_DOT_GROUPS = frozenset(
    {
        "EUR", "BGN", "BRL", "CZK", "DKK", "HUF", "IDR", "NOK", "PLN", "RON", "RUB", "SEK", "TRY",
        "UAH", "VND",
    }
)  # fmt: skip
# Signs that stand before their number, so in "25 Dec 2025 ₹649" the year is no sum.
_STANDS_BEFORE = re.compile(r".*[$£₹₨¥]|rs\.?", re.I)
_YEAR_LIKE = re.compile(r"(?:19|20)\d{2}")

_CURRENCY = (
    "(?:"
    + "|".join(re.escape(s) for s in sorted(_SYMBOLS, key=len, reverse=True))
    + r"|[$¥]|(?<![A-Za-z])(?:"
    + _CODES
    + r"|R[sS]\.?|rs\.?)(?![A-Za-z]))"
)
_GAP = "[ \\t\N{NO-BREAK SPACE}\N{NARROW NO-BREAK SPACE}\N{THIN SPACE}]{0,3}"
# Spaces that keep a number together, as in French.
_HARD_SPACE = "[\N{NO-BREAK SPACE}\N{NARROW NO-BREAK SPACE}\N{THIN SPACE}]"
# At most 20 digits and separators, so that a long run of them can't be tried again and again.
_NUMBER = (
    rf"(?:\d{{1,3}}(?:{_HARD_SPACE}\d{{3}}){{1,4}}(?:[.,]\d{{1,3}})?"
    r"|\d{1,3}(?: \d{3}){1,4}[.,]\d{2}"
    r"|\d(?:[\d.,'\N{RIGHT SINGLE QUOTATION MARK}]{0,20}\d)?)"
)
_SIGN = r"(?:(?<![\w.,)])[-\N{MINUS SIGN}])?"
_BEFORE = re.compile(rf"{_SIGN}(?P<currency>{_CURRENCY}){_GAP}(?P<number>{_NUMBER})")
_AFTER = re.compile(rf"(?<![\w.,/-]){_SIGN}(?P<number>{_NUMBER}){_GAP}(?P<currency>{_CURRENCY})")
_CODE_BEHIND = re.compile(rf"{_GAP}({_CODES})(?![A-Za-z])(?!{_GAP}\d)")

_SCALES = {
    "thousand": 1_000, "k": 1_000,
    "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
    "million": 1_000_000, "mn": 1_000_000, "m": 1_000_000,
    "crore": 10_000_000, "crores": 10_000_000,
    "billion": 1_000_000_000, "bn": 1_000_000_000,
    # Hindi. A letter with a dot below is stored as one character or as two.
    "हजार": 1_000, "ह\N{DEVANAGARI LETTER ZA}ार": 1_000, "हज\N{DEVANAGARI SIGN NUKTA}ार": 1_000,
    "लाख": 100_000, "करो\N{DEVANAGARI LETTER DDDHA}": 10_000_000,
    "करोड\N{DEVANAGARI SIGN NUKTA}": 10_000_000, "अरब": 1_000_000_000,
}  # fmt: skip
_SCALE = re.compile(
    rf"[ \N{{NO-BREAK SPACE}}]?({'|'.join(word for word in _SCALES if len(word) > 1)})(?!\w)"
    r"|([km])\b",
    re.I,
)
# The words of other languages, most of them from CLDR. A sum with one gets no value: the
# words change with the grammar, and "mil" is a thousand in one language and slang for a
# million in another.
_OTHER_SCALE = re.compile(
    "[ \N{NO-BREAK SPACE}]?(?:"
    r"(?:tausend|tsd|mio|mrd|millionen|milliarden?|mille|millions|milliards?|md|mil|mill[oó]n|"
    r"millones|mila|milion[ei]|miliard[oi]|mln|mld|milh(?:ão|ões)|mi|bilh(?:ão|ões)|bi|duizend|"
    r"miljoen|miljard|hundred|thousands|billions|trillions?)(?!\w)"
    "|कोटी|अब्ज|હજાર|લાખ|કરોડ|અબજ|ਹਜ|ਲੱਖ|ਕਰੋ|ਅਰਬ|হাজার|লাখ|লক্ষ|কোটি|ஆயிர|லட்ச|கோடி|மில்லிய|பில்லிய|"
    "వేయి|వేల|లక్ష|కోటి|కోట్ల|మిలియ|బిలియ|ಸಾವಿರ|ಲಕ್ಷ|ಕೋಟಿ|ಮಿಲಿಯ|ಬಿಲಿಯ|ആയിര|ലക്ഷ|കോടി|ദശലക്ഷ|"
    "ہزار|لاکھ|کروڑ|ارب)",
    re.I,
)
# In "₹5-10 lakh" the word belongs to both numbers.
_RANGE = re.compile(rf"{_GAP}(?:[-\N{{EN DASH}}]|to\b){_GAP}(?:{_CURRENCY}{_GAP})?{_NUMBER}")
# "Cr" is ten million in one Indian email and "credit" in another. The other letters after
# a number stand for more than one thing too.
_UNCLEAR = re.compile(r"[ \N{NO-BREAK SPACE}]?cr\b|[a-z]\b", re.I)
_MORE_DIGITS = re.compile(r" \d{3}(?!\d)")
_GROUPS_OF_THREE = re.compile(r"\d{1,3}(?:\D\d{3})+")
# 1,38,514 and 12,34,56,789
_INDIAN_GROUPS = re.compile(r"\d{1,2}(?:,\d{2})+,\d{3}")


@dataclass(frozen=True)
class Amount:
    """A sum of money at `start` to `end` of the text it was found in."""

    start: int
    end: int
    text: str
    # None when the text can be read in more than one way.
    value: Decimal | None
    currency: str


def _plain_number(text: str, currency: str, before_currency: bool = False) -> Decimal | None:
    """The value of a number as a person writes it, or None when it isn't clear."""
    digits = "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in text)
    marks = [ch for ch in digits if not ch.isdigit()]
    if not marks:
        whole, cents = digits, ""
    else:
        last = marks[-1]
        head, _, tail = digits.rpartition(last)
        if last in ".," and marks.count(last) == 1 and (len(tail) < 3 or len(marks) > 1):
            whole, cents = head, tail
        elif len(marks) == 1 and (
            currency in _THREE_DECIMALS  # KWD 1.250 is one and a quarter, or a thousand
            or (last == "." and currency not in _DOT_GROUPS)
            # "1,859 €" is a price for petrol, and "€1,859" one for a sofa.
            or (last == "," and before_currency and currency in _DOT_GROUPS)
        ):
            return None
        else:
            whole, cents = digits, ""
        if currency == "INR" and last == "," and cents:
            return None  # India writes no decimal comma, so ₹1,38 lost its end
    places = 3 if currency in _THREE_DECIMALS else 2
    if len(cents) > places:
        return None
    if any(not ch.isdigit() for ch in whole):
        if len({ch for ch in whole if not ch.isdigit()}) > 1:
            return None
        if not (_GROUPS_OF_THREE.fullmatch(whole) or _INDIAN_GROUPS.fullmatch(whole)):
            return None
        whole = "".join(ch for ch in whole if ch.isdigit())
    if len(whole) > 1 and whole.startswith("0"):
        return None
    return Decimal(f"{whole}.{cents}" if cents else whole)


def _currency_code(written: str) -> str:
    """The code of a currency as it is written, or "" for the bare "$" and "¥"."""
    if written in _SYMBOLS:
        return _SYMBOLS[written]
    if written.lower().startswith("rs"):
        return "INR"
    if written == "RMB":
        return "CNY"
    return "" if written in "$¥" else written


def _bare_signs(text: str) -> dict[str, str]:
    """What a bare "$" and "¥" mean in this text, or "" when that isn't clear.

    The one dollar that the text names, such as SGD, and US dollars when it names none.
    """
    named = {_currency_code(m[0]) for m in re.finditer(_CURRENCY, text)}
    dollars = sorted(named & _DOLLARS) or ["USD"]
    return {"$": dollars[0] if len(dollars) == 1 else "", "¥": "CNY" if "CNY" in named else "JPY"}


def _has_cents(number: str) -> bool:
    return bool(re.search(r"[.,]\d{2}$", number))


def find_amounts(text: str) -> list[Amount]:
    """Every sum with a currency in `text`, in order."""
    before = list(_BEFORE.finditer(text))
    after = list(_AFTER.finditer(text))
    # In "2 EUR 19.98" the currency belongs to one of the two numbers. It is the one with
    # cents, and without that hint neither gets a value.
    by_currency = {m.start("currency"): m for m in before}
    unclear: set[int] = set()
    chosen: list[re.Match[str]] = []
    dropped: set[int] = set()
    for match in after:
        rival = by_currency.get(match.start("currency"))
        if rival is None:
            chosen.append(match)
        elif _STANDS_BEFORE.fullmatch(match["currency"]) or _YEAR_LIKE.fullmatch(match["number"]):
            continue
        elif _has_cents(match["number"]) and not _has_cents(rival["number"]):
            chosen.append(match)
            dropped.add(rival.start("currency"))
        elif _has_cents(match["number"]) == _has_cents(rival["number"]):
            unclear.add(rival.start("currency"))
    chosen += [m for m in before if m.start("currency") not in dropped]

    signs = _bare_signs(text) if chosen else {}
    amounts: list[Amount] = []
    for match in sorted(chosen, key=lambda m: m.start()):
        if amounts and match.start() < amounts[-1].end:
            continue
        amounts.append(_amount(text, match, signs, match.start("currency") in unclear))
    return amounts


def _amount(text: str, match: re.Match[str], signs: dict[str, str], unclear: bool) -> Amount:
    start, end = match.span()
    written = match["currency"]
    code = _currency_code(written) or signs[written]
    value: Decimal | None = None
    if match.end("number") == end:
        behind = _CODE_BEHIND.match(text, end)
        scale = _SCALE.match(text, end)
        upper = _RANGE.match(text, end)
        if behind and (behind[1] == code or (written == "$" and behind[1] in _DOLLARS)):
            code, end = behind[1], behind.end()
        elif scale:
            factor = _SCALES[(scale[1] or scale[2]).lower()]
            # "₹1 lakh crore" is a million times a million.
            unclear = unclear or _names_scale(text, scale.end())
            number = _scaled(match["number"], factor, code)
            return Amount(
                start, scale.end(), text[start : scale.end()], None if unclear else number, code
            )
        elif (
            _UNCLEAR.match(text, end)
            or _OTHER_SCALE.match(text, end)
            or (upper and _names_scale(text, upper.end()))
            or (not _has_cents(match["number"]) and _MORE_DIGITS.match(text, end))
        ):
            unclear = True
    if not unclear and code:
        value = _plain_number(match["number"], code, match.end("number") < match.end("currency"))
        if value is not None and text[start] in "-\N{MINUS SIGN}":
            value = -value
    return Amount(start, end, text[start:end], value, code)


def _names_scale(text: str, at: int) -> bool:
    return bool(_SCALE.match(text, at) or _OTHER_SCALE.match(text, at))


def _scaled(number: str, factor: int, currency: str) -> Decimal | None:
    value = _plain_number(number, currency)
    return None if value is None else value * factor


def number_at(text: str, start: int, end: int) -> tuple[Decimal | None, int]:
    """The value of a number that has no currency, with the word for its size behind it as in
    "25k" and "2 lakh", and where it ends. None when it can be read in more than one way."""
    scale = _SCALE.match(text, end)
    # "5m" is as often five metres or five minutes.
    if scale and scale[0].lower() != "m":
        factor = _SCALES[(scale[1] or scale[2]).lower()]
        return _scaled(text[start:end], factor, ""), scale.end()
    return _plain_number(text[start:end], ""), end


# --- Dates --------------------------------------------------------------------

_MONTH_NAMES = {
    1: "january jan januar", 2: "february feb februar", 3: "march mar märz",
    4: "april apr", 5: "may mai", 6: "june jun juni", 7: "july jul juli",
    8: "august aug", 9: "september sept sep", 10: "october oct oktober okt",
    11: "november nov", 12: "december dec dezember dez",
}  # fmt: skip
MONTHS = {name: number for number, names in _MONTH_NAMES.items() for name in names.split()}
# With a capital: "may 5" is seldom a date, and "May 5" nearly always.
_MONTH = (
    "(?P<month>"
    + "|".join(
        form
        for name in sorted(MONTHS, key=len, reverse=True)
        for form in (name.capitalize(), name.upper())
    )
    + ")(?![^\\W\\d_])"
)
_NOT_IN_NUMBER = r"(?<![\w.,/:-])"
_NUMBER_ENDS = r"(?![\w]|[./:-]\d)"
_YEAR = r"(?P<year>(?:19|20)\d{2}|'\d{2})"
_DATES = (
    re.compile(rf"{_NOT_IN_NUMBER}(?P<year>(?:19|20)\d{{2}})(?P<mark>[-/.])(?P<month>\d{{1,2}})"
               rf"(?P=mark)(?P<day>\d{{1,2}}){_NUMBER_ENDS}"),
    re.compile(rf"{_NOT_IN_NUMBER}(?P<first>\d{{1,2}})(?P<mark>[-/.])(?P<second>\d{{1,2}})"
               rf"(?P=mark)(?P<year>(?:19|20)\d{{2}}|\d{{2}}){_NUMBER_ENDS}"),
    re.compile(rf"{_NOT_IN_NUMBER}(?P<day>\d{{1,2}})-{_MONTH}-(?P<year>(?:19|20)\d{{2}}|\d{{2}})"
               rf"{_NUMBER_ENDS}"),
    re.compile(rf"{_NOT_IN_NUMBER}(?P<day>\d{{1,2}})(?:st|nd|rd|th|\.)?[ \N{{NO-BREAK SPACE}}]?"
               rf"(?:of )?{_MONTH}\.?(?:,?[ \N{{NO-BREAK SPACE}}]?{_YEAR}{_NUMBER_ENDS})?"),
    re.compile(rf"(?<!\w){_MONTH}\.?[ \N{{NO-BREAK SPACE}}](?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
               rf"(?!\d|[.,:]\d)(?:,?[ \N{{NO-BREAK SPACE}}]{_YEAR}{_NUMBER_ENDS})?"),
)  # fmt: skip
_HALF_A_YEAR = 183


@dataclass(frozen=True)
class Day:
    """A date at `start` to `end` of the text it was found in."""

    start: int
    end: int
    text: str
    # None when it can be read in more than one way, as 03/04/2026 can.
    value: date | None


def _date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _full_year(written: str) -> int:
    digits = int(written.lstrip("'"))
    return digits if digits > 99 else 2000 + digits


def _nearest(month: int, day: int, sent: date) -> date | None:
    """The day with this month that is nearest to when the email was sent."""
    days = [_date(year, month, day) for year in (sent.year - 1, sent.year, sent.year + 1)]
    near = [d for d in days if d is not None and abs((d - sent).days) <= _HALF_A_YEAR]
    return min(near, key=lambda d: abs((d - sent).days), default=None)


def _numeric_dates(text: str) -> Iterator[re.Match[str]]:
    return _DATES[1].finditer(text)


def day_first(texts: Iterable[str]) -> bool | None:
    """Whether `texts` write the day before the month in dates such as 21/12/2026.

    Told from the dates that can only be read one way. None when there is no such date, or
    when the texts don't agree. The emails of one sender make good `texts`.
    """
    seen: set[bool] = set()
    for text in texts:
        for match in _numeric_dates(text):
            first, second = int(match["first"]), int(match["second"])
            if 12 < first <= 31 and 1 <= second <= 12:
                seen.add(True)
            elif 12 < second <= 31 and 1 <= first <= 12:
                seen.add(False)
    return seen.pop() if len(seen) == 1 else None


def find_dates(text: str, sent: date | None, order: bool | None = None) -> list[Day]:
    """Every date with a day and a month in `text`, in order.

    `sent` is when the email was sent. A date without a year is the one nearest to it.
    `order` is what `day_first` says about the sender's other emails; this email's own dates
    come first.
    """
    own = day_first([text])
    order = own if own is not None else order
    found: list[Day] = []
    for pattern in _DATES:
        for match in pattern.finditer(text):
            read = _read_date(match, sent, order)
            if read is not None:
                start, end = match.span()
                found.append(Day(start, end, text[start:end], read[0]))
    found.sort(key=lambda d: (d.start, -d.end))
    kept: list[Day] = []
    for day in found:
        if not kept or day.start >= kept[-1].end:
            kept.append(day)
    return kept


def _read_date(
    match: re.Match[str], sent: date | None, order: bool | None
) -> tuple[date | None] | None:
    """The date a match stands for: (None,) when it is unclear, None when it is no date."""
    parts = match.groupdict()
    if "first" in parts:
        year = _full_year(parts["year"])
        first, second = int(parts["first"]), int(parts["second"])
        by_day, by_month = _date(year, second, first), _date(year, first, second)
        if parts["mark"] == ".":
            return (by_day,) if by_day else None  # the month never comes first with dots
        if by_day is None or by_month is None or by_day == by_month:
            only = by_day or by_month
            return (only,) if only else None
        return (None,) if order is None else (by_day if order else by_month,)
    month = MONTHS.get(parts["month"].lower()) or int(parts["month"])
    day = int(parts["day"])
    if parts["year"]:
        value = _date(_full_year(parts["year"]), month, day)
        return (value,) if value else None
    if _date(2024, month, day) is None:  # a leap year, so 29 February counts
        return None
    return (None if sent is None else _nearest(month, day, sent),)


# --- How often ----------------------------------------------------------------

Period = Literal["weekly", "monthly", "quarterly", "half-yearly", "yearly"]
_PERIOD_WORDS: dict[Period, re.Pattern[str]] = {
    "weekly": re.compile(r"\b(?:weekly|(?:a|per|every|each) week)\b|/ ?w(?:ee)?k\b", re.I),
    "monthly": re.compile(
        r"\b(?:monthly|(?:a|per|every|each) month|monatlich|pro Monat)\b|/ ?mo(?:nth)?\b|\bp\.m\.", re.I
    ),
    "quarterly": re.compile(
        r"\b(?:quarterly|(?:a|per|every|each) quarter|(?:every )?(?:3|three) months)\b", re.I
    ),
    "half-yearly": re.compile(
        r"\b(?:half[- ]yearly|semi[- ]annual(?:ly)?|(?:every )?(?:6|six) months)\b", re.I
    ),
    "yearly": re.compile(
        r"\b(?:yearly|annual(?:ly)?|(?:a|per|every|each) year|(?:12|twelve) months|jährlich|"
        r"pro Jahr)\b|/ ?y(?:ea)?r\b|\bp\.a\.",
        re.I,
    ),
}  # fmt: skip


def names_period(text: str, period: str) -> bool:
    """Whether `text` has words for `period`."""
    words = next((w for name, w in _PERIOD_WORDS.items() if name == period), None)
    return bool(words and words.search(text))
