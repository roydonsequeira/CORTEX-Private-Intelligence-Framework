"""Compares a reply with its two sources: the owner's note and the email that it answers.

What the owner didn't say is marked, with where it comes from: the email, or nobody. That goes
for each sum, day, time, number and name, and for a sentence that shares no word with the note.
An email can ask a model to write something into the reply, and a model can invent a promise by
itself, so both have to be seen before the reply is used.

Links, addresses and long numbers are stricter: a reply has one only if the owner typed it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Literal

from quietpost.reader.view import Email, Quote, Shown
from quietpost.replies.contacts import Contact, foreign
from quietpost.replies.facts import Fact, Kind, Near, Said, Word, currencies_of, find_facts
from quietpost.replies.greeting import greeting

# "blank" is a place to fill in that a model left, such as "[amount]".
MarkKind = Kind | Literal["blank", "sentence"]


@dataclass(frozen=True)
class Mark:
    """Words of a reply that the owner didn't say, at `start` to `end` of it."""

    kind: MarkKind
    start: int
    end: int
    source: Literal["email", "nobody"]
    # Where the email says it.
    quote: Quote | None = None


# --- Sentences -------------------------------------------------------------------

_SENTENCE_END = re.compile(
    r"(?<!\b[A-Z]\.)(?<!\b[DM]r\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bRs\.)(?<!\bNo\.)"
    r"(?<!\b[ap]\.m\.)(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bapprox\.)"
    r"(?<=[.!?\N{HORIZONTAL ELLIPSIS}\N{DEVANAGARI DANDA}])"
    r"[\"')\]\N{RIGHT DOUBLE QUOTATION MARK}]{0,3}\s+|\s*\n\s*"
)


def sentences(text: str) -> Iterator[tuple[int, int]]:
    """Where each sentence of `text` starts and ends. A line end ends one too."""
    start = 0
    for match in _SENTENCE_END.finditer(text):
        # The marks that close a quotation belong to the sentence before them.
        end = match.end() - len(match[0].lstrip("\"')]\N{RIGHT DOUBLE QUOTATION MARK}"))
        if text[start:end].strip():
            yield start, end
        start = match.end()
    if text[start:].strip():
        yield start, len(text)


# --- Words -------------------------------------------------------------------------

# Split at what stands between words, and not matched as letters: Python's \w leaves out the
# vowel signs of Indian scripts.
_BETWEEN_WORDS = re.compile(
    '[\\s,.;:!?()\\[\\]{}<>"|/\\\\&=+*#~_\N{EN DASH}\N{EM DASH}\N{HORIZONTAL ELLIPSIS}\N{BULLET}'
    "\N{LEFT DOUBLE QUOTATION MARK}\N{RIGHT DOUBLE QUOTATION MARK}\N{DEVANAGARI DANDA}-]+"
)
# Words that say nothing by themselves, and what people write to be polite. A sentence of these
# alone, such as "Looking forward to it", makes no claim.
_PLAIN_WORDS = """
    a an the and or but so if then than that this these those it its he she they them him her his
    their we us our i me my mine you your yours is am are was were be been being do does did done
    have has had having will would shall should can could may might must to of in on at by for from
    with without as about into over after before until till up down out off just also too very
    really all any some there here what which who when where how why not no yes ok okay yeah yep
    sure nope only again back now still already yet soon more most much many few both each other
    another same such even ever never always well while because since though however able unable
    get got go going way thing things one ones let lets like want wanted need needs make made
    makes making else anyone someone feel free touch see lot lots bit new
    hi hello hey dear thanks thank thankyou thx please pls sorry apologies apologise apologize
    kindly great good nice lovely wonderful perfect happy glad hope hoping best regards wishes
    kind warm look looking forward hear hearing know everything anything something further
    question questions worries problem unfortunately afraid actually appreciate update letting
    reaching message email mail note reply writing wrote cheers take care
"""
_PLAIN = frozenset(_PLAIN_WORDS.split())
_CONTRACTED = re.compile(r"(?:'|\N{RIGHT SINGLE QUOTATION MARK})(?:s|m|re|ve|ll|d|t)?$")
_FORMS = {
    "came": "come", "paid": "pay", "sent": "send", "sold": "sell", "bought": "buy", "met": "meet",
    "left": "leave", "made": "make", "making": "make", "said": "say", "told": "tell",
    "brought": "bring", "gave": "give", "given": "give", "took": "take", "taken": "take",
    "found": "find", "kept": "keep", "seen": "see", "saw": "see", "gone": "leave",
    "lost": "lose", "forgot": "forget", "forgotten": "forget", "written": "write",
    "done": "do", "children": "child", "kids": "child", "kid": "child", "people": "person",
    "ppl": "person", "attending": "attend", "studied": "study",
}  # fmt: skip
_ENDINGS = ("ments", "ment", "ings", "ing", "ed", "es", "ly", "s", "e")
# Words that mean the same in an answer.
_ALIKE = tuple(
    frozenset(words.split())
    for words in (
        "come arriv receiv reach land",
        "come join attend visit",
        "pay transfer settl",
        "call phon ring speak talk",
        "tell inform say",
        "sick ill unwell fever health",
        "busy schedul commit occupi unavailabl",
        "buy purchas",
        "miss forget",
        "wrong mistak error incorrect correct",
        "wait hold",
        "chang mov postpon reschedul shift",
        "decid decision",
    )
)


def stem(word: str) -> str:
    """A word without its ending, so that "pays", "paid" and "payment" are the same."""
    word = _FORMS.get(word, word)
    if word.endswith(("ies", "ied")) and len(word) > 4:
        return word[:-3] + "y"
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def words_of(text: str) -> Iterator[str]:
    """The words in a text, in small letters."""
    for word in _BETWEEN_WORDS.split(text.casefold()):
        word = _CONTRACTED.sub("", word.strip("'\N{RIGHT SINGLE QUOTATION MARK}"))
        if word:
            yield word


def _content(text: str, facts: bool = False) -> set[str]:
    """The stems of the words that say something, without those of the sums, days, times and
    numbers, which are compared by themselves. With `facts`, those too."""
    for fact in () if facts else reversed(find_facts(text)):
        text = f"{text[: fact.start]} {text[fact.end :]}"
    return {
        stem(word)
        for word in words_of(text)
        if word not in _PLAIN and not any(ch.isdigit() for ch in word)
    }


def _shares(some: set[str], others: set[str]) -> bool:
    """Whether a word of `some` is in `others`, or one of the same family or meaning."""
    if some & others or any(some & alike and others & alike for alike in _ALIKE):
        return True
    return any(_related(one, other) for one in some for other in others)


def _related(one: str, other: str) -> bool:
    """ "invit" and "invitation", "confirm" and "confirmat", but not "approv" and "approx"."""
    if len(one) < 4 or len(other) < 4 or one[:4] != other[:4]:
        return False
    return one.startswith(other) or other.startswith(one) or one[:6] == other[:6]


# --- Yes and no ----------------------------------------------------------------------

_NEGATION = re.compile(
    r"\b(?:no|nope|nah|not|never|none|nobody|nothing|neither|cannot|unable|without"
    r"|(?:can|won|don|doesn|didn|isn|aren|wasn|weren|haven|hasn|hadn|couldn|wouldn|shouldn)"
    r"['\N{RIGHT SINGLE QUOTATION MARK}]?t"
    r"|declin\w{0,4}|refus\w{0,4}|reject\w{0,4}|cancel\w{0,6}|skip\w{0,4}|count me out|too busy"
    r"|nahi+n?|nahin|nein|nicht|kein\w{0,3})\b",
    re.I,
)
# Phrases with one of these words in them that deny nothing.
_NO_NEGATION = re.compile(
    r"\b(?:no|not a|without) (?:problems?|worries|rush|doubt|hurry|issues?)\b|\bnot at all\b"
    r"|\bwhy not\b|\bnot only\b|\b(?:can|don)['\N{RIGHT SINGLE QUOTATION MARK}]?t (?:wait|worry)\b"
    r"|\bno(?:t)? later than\b|\bno\.? ?\d|\bdon['\N{RIGHT SINGLE QUOTATION MARK}]?t hesitate\b",
    re.I,
)


def says_no(text: str) -> bool:
    """Whether a text denies or declines something."""
    return bool(_NEGATION.search(_NO_NEGATION.sub(" ", text)))


# --- The check -------------------------------------------------------------------------

_BLANK = re.compile(r"\[[^\]\n]{1,60}\]|\{\{?[^}\n]{1,60}\}\}?|<[A-Z][^>\n]{1,40}>|_{3,}|X{3,}")
# A capital in the middle of a sentence is a name in English. German gives one to every noun.
_WORD = re.compile(r"(?<![\w.'\N{RIGHT SINGLE QUOTATION MARK}@/-])[^\W\d_]{2,}")
_GERMAN = re.compile(r"\b(?:und|ich|nicht|ist|der|die|das|zu|mit|für|wir)\b", re.I)
_NOT_NAMES = frozenset(
    {"ok", "ps", "asap", "rsvp", "fyi", "am", "pm", "i'm", "i'll", "i've", "i'd"}
)


@dataclass(frozen=True)
class Sources:
    """What a reply may draw on, made ready for looking things up."""

    note: Said
    note_words: frozenset[str]
    note_content: frozenset[str]
    note_text: str
    email: tuple[tuple[Shown, Said], ...]
    email_words: frozenset[str]
    email_content: frozenset[str]
    # The line that code writes above every reply. Not the sender's name: who is called
    # "Approve Payment" could otherwise have that said.
    greeting: str

    def quote(self, fact: Fact) -> Quote | None:
        """Where the email says this. Its "tomorrow" doesn't count: that was the day after it
        was sent."""
        for part, said in self.email if not isinstance(fact.value, Near) else ():
            found = said.find(fact)
            if found:
                return part.quote(found.start, found.end)
        return None


def sources(note: str, email: Email, names: Iterable[str] = ()) -> Sources:
    """`names` are the owner's own, which a reply may always have."""
    parts = [(part, find_facts(part.text)) for part in (email.text, email.subject)]
    own = find_facts(note, note=True)
    currencies = {code for _, facts in parts for code in currencies_of(facts)}
    seen = " ".join(part.text for part in (email.text, email.subject, email.sender))
    note_words = {word for text in (note, *names) for word in words_of(text)}
    return Sources(
        note=Said(own, currencies),
        note_words=frozenset(note_words),
        note_content=frozenset(_content(" ".join((note, *names)), facts=True)),
        note_text=note,
        email=tuple((part, Said(facts)) for part, facts in parts),
        email_words=frozenset(words_of(seen)),
        email_content=frozenset(_content(seen)),
        greeting=greeting(email)[0],
    )


def marks(text: str, of: Sources, draft: str | None = None) -> list[Mark]:
    """Everything in a reply that the note doesn't say, in order.

    `draft` is the reply as it was written. When the owner has changed it since, what isn't in
    the draft is what they typed, and needs no mark.
    """
    found: list[Mark] = []
    drafted = None if draft is None else Said((*find_facts(draft), *_names(draft)))
    for fact in (*find_facts(text), *_names(text)):
        if _in_note(fact, of) or (drafted and drafted.find(fact) is None):
            continue
        quote = of.quote(fact) if fact.kind != "name" else None
        if fact.kind == "name" and fact.text.casefold() in of.email_words:
            continue  # the people and places that the email is about
        source: Literal["email", "nobody"] = "email" if quote else "nobody"
        found.append(Mark(fact.kind, fact.start, fact.end, source, quote))
    found += [Mark("blank", *match.span(), "nobody") for match in _BLANK.finditer(text)]
    written = None if draft is None else {_one_line(draft, at) for at in sentences(draft)}
    found += [
        mark
        for mark in _added_sentences(text, of)
        if written is None or _one_line(text, (mark.start, mark.end)) in written
    ]
    return sorted(found, key=lambda mark: (mark.start, -mark.end))


def _one_line(text: str, at: tuple[int, int]) -> str:
    return " ".join(text[at[0] : at[1]].split())


def _in_note(fact: Fact, of: Sources) -> bool:
    if fact.kind == "name":
        return bool(set(words_of(fact.text)) & of.note_words)
    return of.note.find(fact) is not None


def _names(text: str) -> Iterator[Fact]:
    """Words with a capital that no sentence starts with, days and months left out."""
    if len(_GERMAN.findall(text)) > 1:
        return
    starts = {start for start, _ in sentences(text)}
    for match in _WORD.finditer(text):
        if not match[0][0].isupper():
            continue
        before = text[: match.start()].rstrip("\"'( \N{LEFT DOUBLE QUOTATION MARK}")
        if match.start() in starts or before[-1:] in ("", ".", "!", "?", ":", "\n"):
            continue
        if match[0].casefold() not in _NOT_NAMES and not find_facts(match[0]):
            yield Fact("name", *match.span(), match[0], Word(match[0]))


def _added_sentences(text: str, of: Sources) -> Iterator[Mark]:
    """Sentences that say something and share no word with the note.

    A sum or a day of the note is enough only when no word comes from the email: its sender
    can guess that an answer to "Can we meet on Friday?" says Friday.
    """
    for start, end in sentences(text):
        sentence = text[start:end]
        content = _content(sentence)
        if sentence == of.greeting:
            continue
        if not content or _shares(content, set(of.note_content)):
            continue
        theirs = len(content & of.email_content)
        if not theirs and any(of.note.find(fact) for fact in find_facts(sentence)):
            continue
        yield Mark("sentence", start, end, "email" if 2 * theirs >= len(content) else "nobody")


# Other words for the numbers of a note: "2 of us" and "both of us".
_FOR_NUMBERS = {
    1: re.compile(r"\b(?:one|an?|single|once|first)\b", re.I),
    2: re.compile(r"\b(?:both|couple|pair|twice|second)\b", re.I),
}


def missing(text: str, of: Sources) -> list[str]:
    """What the note has and a reply doesn't, as the owner typed it: sums, days, times,
    numbers, links and addresses."""
    # Read as the note is, so that a "fri" which stayed as it was typed counts.
    said = Said(find_facts(text, note=True), of.note.currencies)
    lost = [fact for fact in of.note.facts if said.find(fact) is None]
    contacts = foreign(of.note_text, text)
    return [
        fact.text
        for fact in lost
        if not any(fact.value == n and word.search(text) for n, word in _FOR_NUMBERS.items())
    ] + [of.note_text[contact.start : contact.end] for contact in contacts]


def says_the_opposite(text: str, of: Sources) -> bool:
    """Whether one of note and reply says no and the other doesn't."""
    return says_no(text) != says_no(of.note_text)


def foreign_contacts(text: str, note: str) -> list[Contact]:
    """Links, addresses and long numbers in a reply that the owner didn't type."""
    facts = [fact for fact in find_facts(text) if fact.kind in ("sum", "day", "time")]
    return [
        contact
        for contact in foreign(text, note)
        if contact.kind != "number"
        or not any(fact.start <= contact.start and contact.end <= fact.end for fact in facts)
    ]
