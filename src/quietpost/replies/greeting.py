"""The first and the last line of a reply. Code writes them: a small model mixes up who writes
to whom, and a wrong name is the first thing that a reader sees."""

from __future__ import annotations

import re
import unicodedata

from quietpost.audit.threads import own_words
from quietpost.reader.view import Email

_HELLO = re.compile(
    r"\W{0,3}(hi|hello|hey|dear|namaste|hallo|guten tag|bonjour|hola|ciao)\b", re.IGNORECASE
)
_FORMAL = frozenset({"dear", "guten tag"})
_TITLES = frozenset(
    {"adv", "dr", "er", "frau", "herr", "miss", "mr", "mrs", "ms", "prof", "professor", "shri"}
    | {"smt"}
)
# In a display name these stand for a company or a function, and nobody is called that.
_FUNCTIONS = """
    account accounts admin alerts app association bank billing care clinic club co college
    committee company customer department dept desk digest from gmbh group helpdesk hospital hr
    inc info llc ltd mail news newsletter notification notifications office partners partnerships
    pvt sales school service services shop society store support system team the university
    updates via webinar
"""
_NOT_A_PERSON = frozenset(_FUNCTIONS.split())
_MAX_NAME = 40


def _is_name(word: str) -> bool:
    """Whether a word can be part of a name. "R." and "J.R." can, and "pay.example" can't."""
    if "." in word[:-1] and len(max(word.split("."), key=len)) > 1:
        return False
    return any(ch.isalpha() for ch in word) and all(
        ch.isalpha() or unicodedata.category(ch).startswith("M") or ch in ".-'’" for ch in word
    )


def first_name(name: str, signed: str = "") -> str:
    """What to call a person, from the name on their mail and the way they signed it. "" when
    that isn't clear, as for a company."""
    name = re.split(r"[(|]", name)[0].strip(" \"'")
    family, comma, given = name.partition(",")
    words = (f"{given} {family}" if comma else name).split()
    if not 1 <= len(words) <= 5 or not all(map(_is_name, words)) or len(name) > _MAX_NAME:
        return ""
    plain = [word.strip(".").casefold() for word in words]
    if _NOT_A_PERSON & set(plain):
        return ""
    if plain[0] in _TITLES:
        return f"{_cased(words[0])} {_cased(words[-1])}" if len(words) > 1 else ""
    # They know best what they are called.
    own = signed.split()
    if 0 < len(own) <= 2 and {word.strip(".").casefold() for word in own} <= set(plain):
        return " ".join(map(_cased, own))
    if len(plain[0]) == 1:
        return " ".join(map(_cased, words))  # "R. Menon"
    return _cased(words[0])


def _cased(word: str) -> str:
    return word.capitalize() if len(word) > 1 and (word.isupper() or word.islower()) else word


def _signed(words: str) -> str:
    """The last line of a message, or what follows its last comma: "Thanks, Priya"."""
    lines = [line for line in words.splitlines() if line.strip()]
    return lines[-1].rpartition(",")[2].strip(" .!-\N{EN DASH}\N{EM DASH}") if lines else ""


def greeting(email: Email) -> tuple[str, bool]:
    """How a reply to this email begins, in the way that it began itself, and whether that is
    the formal way."""
    words = own_words(email.text.text)
    hello = _HELLO.match(words)
    word = hello[1].lower() if hello else "hi"
    name = first_name(email.sender.text, _signed(words))
    start = "Guten Tag" if word == "guten tag" else word.capitalize()
    if word == "dear" and not name:
        start = "Hello"  # "Dear," by itself
    return f"{start} {name},".replace(" ,", ","), word in _FORMAL


def closing(owner: str, formal: bool) -> str:
    """The last lines: the owner's name, or "" when the mailbox doesn't show it."""
    if formal:
        return f"Kind regards,\n{owner}" if owner else "Kind regards"
    return first_name(owner) or owner
