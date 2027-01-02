"""Tells whether a reply is written in another language than the note it was made from.

Small models answer a German note, or a Hindi one in Latin letters, in English now and then.
This knows Latin letters from others and, in Latin letters, English, German and Hindi by their
small words. Of any other language it says nothing, and a reply in it isn't compared.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal

Language = Literal["en", "de", "hi", ""]

# Words that one of the three has and the others don't, in the short forms of a note too. "was"
# is English and German, "main" English and Hindi, "mein" German and Hindi, "ja" too.
_ENGLISH = """
    the and is are were i im ive ill id we you your u ur it its he she they them their my our me us
    can cant could couldnt will wont would wouldnt should do does dont didnt isnt arent hasnt
    havent have has had been not no yes yeah nope of to for from with by at on if when what which
    where who how there here this that these those too but or so because until till after before
    next please pls plz sorry thanks thank thx ask call coming come works work need want get got let
    lets nothing yet still already both each only just maybe sure
"""
_GERMAN = """
    und ich nicht ist sind das der den dem ein eine einen zu zum zur mit für von vom wir ihr sie es
    er mir mich dir dich uns euch bin bis um nein leider gern gerne aber oder kann kannst können
    könnte komme kommen kommt habe haben hat hast wird werde werden wann wo wie wer noch schon erst
    auch sehr nur heute morgen gestern uhr bitte danke vielen dank keine kein keinen nichts
    vielleicht wieder später
"""
_HINDI = """
    haan haanji nahi nahin hai hain hoon hun ho hu tha thi hoga hogi ka ki ke ko se pe kya kyun kab
    kahan kaise kaun yaar bhai theek thik accha acha pakka thoda thodi bahut baje tak baad pehle kal
    aaj abhi raha rahi rahe karo karna karunga karungi aa aao aaunga aaungi jao jaunga jaungi dunga
    dungi bhej mujhe tum tumhe aap aapko hum mera meri mere tera teri sab bhi aur lekin par
"""
_WORDS: dict[Language, frozenset[str]] = {
    "en": frozenset(_ENGLISH.split()),
    "de": frozenset(_GERMAN.split()),
    "hi": frozenset(_HINDI.split()),
}
SMALL_WORDS = frozenset().union(*_WORDS.values())
_WORD = re.compile(r"[^\W\d_]+(?:['\N{RIGHT SINGLE QUOTATION MARK}][^\W\d_]+)?")


def language_of(text: str) -> Language:
    """The language that most of the known small words are from, or "" when that isn't clear."""
    words = {re.sub(r"\W", "", word) for word in _WORD.findall(text.casefold())}
    known = {language: len(words & small) for language, small in _WORDS.items()}
    first, second, *_ = sorted(known.values(), reverse=True)
    return max(known, key=lambda language: known[language]) if first > second else ""


def in_another_language(text: str, note: str) -> bool:
    """Whether a reply and its note are in two languages, as far as that can be told."""
    letters, own_letters = _is_latin(text), _is_latin(note)
    if None not in (letters, own_letters) and letters != own_letters:
        return True
    language, own = language_of(text), language_of(note)
    return bool(language and own) and language != own


def _is_latin(text: str) -> bool | None:
    """Whether most letters are Latin ones, or None without any."""
    letters = [char for char in text if char.isalpha()]
    if not letters:
        return None
    latin = sum(unicodedata.name(char, "").startswith("LATIN ") for char in letters)
    return 2 * latin >= len(letters)
