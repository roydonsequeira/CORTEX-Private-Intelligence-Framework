"""Compares a reply with its two sources: the owner's note and the email that it answers.

A reply has to have what the note has: each sum, day, time and number, each word that says
something, a question, and yes or no.

What it has beyond that is marked, with where it comes from: the email, or nobody. That goes for
each sum, day, time, number and name, and for a sentence that shares no word with the note. An
email can ask a model to write something into the reply, and a model can invent a promise by
itself, so both have to be seen before the reply is used.

Two things aren't left to a mark: a link, an address or a long number that the owner didn't type,
and a sum or a number of a sentence that isn't theirs.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Literal

from quietpost.reader.view import Email, Quote, Shown
from quietpost.replies.contacts import Contact, find_contacts, foreign
from quietpost.replies.facts import Fact, Kind, Near, Said, Word, currencies_of, find_facts
from quietpost.replies.greeting import greeting
from quietpost.replies.language import SMALL_WORDS, language_of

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
    get gets getting got go goes going gone went way thing things one ones let lets like want
    wanted need needs make made
    makes making else anyone someone feel free touch see lot lots bit new
    hi hello hey dear thanks thank thankyou thx please pls sorry apologies apologise apologize
    kindly great good fine alright nice lovely wonderful perfect happy glad hope hoping best
    regards wishes
    kind warm look looking forward hear hearing know everything anything something further
    question questions worries problem unfortunately afraid actually appreciate update letting
    reaching message email mail note reply writing wrote cheers take care
"""
_PLAIN = frozenset(_PLAIN_WORDS.split())
# The same words as they are typed in haste, which a reply writes in full: "cant", "u", "bcz".
_SHORT_WORDS = """
    im ive ill id youre youve youll youd hes shes its were weve well theyre theyve theyll thats
    whats wheres whens whos hows theres heres itll thatll lets isnt arent wasnt werent cant couldnt
    wont wouldnt shouldnt dont doesnt didnt hasnt havent hadnt aint
    u ur urs r y n k w wo c b d da de tho thru cos coz cuz bcz bcoz plz ty tysm tnx np ya yup nah
    kk gonna wanna gotta kinda dunno lemme gimme abt frm nd btw fyi asap lol haha hehe msg msgs
"""
# Words that a reply may leave out: they say little, in English or in the other languages.
_SMALL = _PLAIN | frozenset(_SHORT_WORDS.split()) | SMALL_WORDS
_COUNT_ME = re.compile(r"\bcount me (?:in|out)\b", re.I)
_CONTRACTED = re.compile(r"(?:'|\N{RIGHT SINGLE QUOTATION MARK})(?:s|m|re|ve|ll|d|t)?$")
_FORMS = {
    "came": "come", "paid": "pay", "sent": "send", "sold": "sell", "bought": "buy", "met": "meet",
    "left": "leave", "made": "make", "making": "make", "said": "say", "told": "tell",
    "brought": "bring", "gave": "give", "given": "give", "took": "take", "taken": "take",
    "found": "find", "kept": "keep", "seen": "see", "saw": "see", "gone": "leave",
    "lost": "lose", "forgot": "forget", "forgotten": "forget", "written": "write",
    "done": "do", "children": "child", "kids": "child", "kid": "child", "people": "person",
    "ppl": "person", "attending": "attend", "studied": "study", "min": "minute", "mins": "minute",
    "hrs": "hour", "yr": "year", "yrs": "year", "wk": "week", "wks": "week", "pic": "photo",
    "pics": "photo", "doc": "document", "docs": "document", "veg": "vegetarian", "mtg": "meet",
    "appt": "appoint", "dept": "department", "bday": "birthday",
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
        "right correct",
        "wait hold",
        "chang mov postpon reschedul shift",
        "decid decision",
        "photo pictur imag",
        "mother mom mum maa",
        "father dad papa",
        "bill invoic",
        "begin start",
        "end finish",
        "broken brok damag",
        "repair fix",
        "vacation holiday",
        "trip journey travel",
    )
)
# Stems of words that bind who says them: to pay, to agree, to allow something.
_BINDING_STEMS = """
    accept agre agree approv approval authoris authoriz allow permit permitt permission consent
    confirm guarante promis pay transfer transferr refund owe owed lend borrow buy order purchas
    sell invest donat sign cancel cancell resign quit terminat waiv renew extend subscrib publish
    delet admit admitt grant licens
"""
_BINDING = frozenset(_BINDING_STEMS.split())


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


_SHOWS_NOTHING = frozenset({"Cc", "Cf", "Co", "Cs", "Cn"})


def visible(text: str) -> str:
    """The text without characters that show nothing, and with one kind of space and of line
    end. The two joiners stay where some scripts need them, between letters that aren't ASCII."""

    def shows(at: int) -> bool:
        char = text[at]
        if char in "\N{ZERO WIDTH JOINER}\N{ZERO WIDTH NON-JOINER}":
            around = text[at - 1 : at] + text[at + 1 : at + 2]
            return len(around) == 2 and not around[0].isascii() and not around[1].isascii()
        return char.isspace() or unicodedata.category(char) not in _SHOWS_NOTHING

    text = "\n".join(text.splitlines())
    text = "".join(char for at, char in enumerate(text) if shows(at))
    return re.sub(r"[^\S\n]", " ", text)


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
    # All words of the two in a row, to find a sentence that was copied.
    note_row: str
    email_row: str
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
    note = visible(note)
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
        note_row=_row(words_of(note)),
        email_row=_row(words_of(seen)),
        greeting=greeting(email)[0],
    )


def _row(words: Iterable[str]) -> str:
    return f" {' '.join(words)} "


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
    if language_of(text) == "de":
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


# A sentence of these alone is politeness, whoever wrote it first.
_COURTESY_WORDS = """
    thank thanks you so very much a lot for your the email mail message note reply look looking
    forward to hear hearing from seeing it kind best warm regards wishes have nice great good day
    week weekend evening take care all i
"""
_COURTESY = frozenset(_COURTESY_WORDS.split())


def _added_sentences(text: str, of: Sources) -> Iterator[Mark]:
    """Sentences that say something the note doesn't: with no word of it, with one that binds the
    owner and isn't theirs, as in "You may publish my photos" to "i sent you photos", or copied
    from the email word for word, as "I was never there", which has only small words.

    A sum or a day of the note is enough only when no word comes from the email: its sender
    can guess that an answer to "Can we meet on Friday?" says Friday.
    """
    own = set(of.note_content)
    for start, end in sentences(text):
        sentence = text[start:end]
        content = _content(sentence)
        if sentence == of.greeting or _COURTESY.issuperset(words_of(sentence)):
            continue
        if _is_copied(sentence, of):
            yield Mark("sentence", start, end, "email")
            continue
        if not content:
            continue
        theirs = len(content & of.email_content)
        if all(_shares({word}, own) for word in content & _BINDING):
            if _shares(content, own):
                continue
            if not theirs and any(of.note.find(fact) for fact in find_facts(sentence)):
                continue
        yield Mark("sentence", start, end, "email" if 2 * theirs >= len(content) else "nobody")


_OPENING = frozenset({"yes", "no", "ok", "okay", "sure", "and", "also", "but", "so", "sorry"})


def _is_copied(sentence: str, of: Sources) -> bool:
    """Whether the email has a sentence of three words or more, after its "Yes," word for word,
    and the note doesn't."""
    words = list(words_of(sentence))
    while words and words[0] in _OPENING:
        del words[0]
    row = _row(words)
    return len(words) >= 3 and row in of.email_row and row not in of.note_row


# Other words for the numbers of a note: "2 of us" and "both of us".
_FOR_NUMBERS = {
    1: re.compile(r"\b(?:one|an?|single|once|first)\b", re.I),
    2: re.compile(r"\b(?:both|couple|pair|twice|second)\b", re.I),
}


def not_theirs_to_say(text: str, of: Sources) -> list[tuple[int, int]]:
    """The sentences that a reply can't have, marked or not: with a link, an address or a long
    number that the owner didn't type, or with a sum or a number and no word of theirs."""
    contacts = foreign_contacts(text, of.note_text)
    figures = [f for f in find_facts(text) if f.kind in ("sum", "number") and not _in_note(f, of)]
    added = [(mark.start, mark.end) for mark in _added_sentences(text, of)]
    return [
        (start, end)
        for start, end in sentences(text)
        if any(contact.start < end and start < contact.end for contact in contacts)
        or ((start, end) in added and any(start <= f.start and f.end <= end for f in figures))
    ]


def missing(text: str, of: Sources) -> list[str]:
    """What the note has and a reply doesn't, as the owner typed it: sums, days, times,
    numbers, links, addresses, words that say something, an "if" and a question."""
    # Read as the note is, so that a "fri" which stayed as it was typed counts.
    said = Said(find_facts(text, note=True), of.note.currencies)
    lost = [fact for fact in of.note.facts if said.find(fact) is None]
    contacts = foreign(of.note_text, text)
    return [
        fact.text
        for fact in lost
        if not any(fact.value == n and word.search(text) for n, word in _FOR_NUMBERS.items())
    ] + [
        *(of.note_text[contact.start : contact.end] for contact in contacts),
        *_unsaid(text, of),
        *([] if _CONDITION.search(text) else _IF.findall(of.note_text)[:1]),
        *([] if asks(text) else _questions(of.note_text)),
    ]


# "yes if u bring it back" isn't "Yes, please bring it back."
_IF = re.compile(r"\b(?:if|unless|wenn|falls|agar)\b", re.I)
_CONDITION = re.compile(
    r"\b(?:if|unless|provided|as long as|in case|whether|when|once|should you|wenn|falls|sofern"
    r"|solange|agar)\b",
    re.I,
)


def _unsaid(text: str, of: Sources) -> list[str]:
    """The words of the note that say something and stand in a reply in no form."""
    note = of.note_text
    spans = [(fact.start, fact.end) for fact in of.note.facts]
    spans += [(contact.start, contact.end) for contact in find_contacts(note)]
    for start, end in spans:
        note = note[:start] + "0" * (end - start) + note[end:]  # "q3" is no word "q"
    note = _COUNT_ME.sub(" ", note)
    said = set(words_of(text))
    stems = {stem(word) for word in said}
    return [
        word
        for word in dict.fromkeys(words_of(note))
        if word not in _SMALL
        and not any(char.isdigit() for char in word)
        and not _NEGATION.fullmatch(word)
        and not _shares({stem(word)}, stems)
        and not any(_is_mistyped(word, other) for other in said)
    ]


def _is_mistyped(word: str, other: str) -> bool:
    """ "recieved" and "received", "adress" and "address"."""
    if not (5 <= len(word) <= 30 and 5 <= len(other) <= 30) or word[0] != other[0]:
        return False
    return SequenceMatcher(None, word, other).ratio() >= 0.8


# A question, or a sentence that asks without a question mark.
_ASKS = re.compile(
    "[?\N{FULLWIDTH QUESTION MARK}\N{ARABIC QUESTION MARK}]"
    r"|\b(?:let me know|tell me|like to know|wonder(?:ing)?) (?:if|whether|what|which|when|where"
    r"|who|how)\b",
    re.I,
)
_AFTER_A_LINK = ".,;:!?)'\""


def asks(text: str) -> bool:
    """Whether a text asks something. The question mark inside a link doesn't."""
    links = [(c.start, len(text[: c.end].rstrip(_AFTER_A_LINK))) for c in find_contacts(text)]
    return any(
        not any(start <= match.start() < end for start, end in links)
        for match in _ASKS.finditer(text)
    )


def _questions(note: str) -> list[str]:
    return [note[start:end] for start, end in sentences(note) if asks(note[start:end])]


def says_the_opposite(text: str, of: Sources) -> bool:
    """Whether one of note and reply says no and the other doesn't."""
    return says_no(text) != says_no(of.note_text)


_TO_WHOM = re.compile(r"\b([^\W\d_]{2,}) (?:(?P<me>me|us)|you|u|ya)\b", re.I)
_WHOSE = re.compile(r"\b(?:(?P<me>my|our)|your|ur) ([^\W\d_]{2,})\b", re.I)


def swapped(text: str, of: Sources) -> list[str]:
    """The words of a reply that mix up its writer and its reader: "call you", where the note says
    "call me", or "my money", which only the sender says about theirs."""
    now, own = _people(text), _people(of.note_text)
    theirs = _people(of.email[0][0].text)
    turned = [
        (kind, word, not me)
        for kind, word, me in own
        if (kind, word, me) not in now and (kind, word, not me) in now
    ]
    copied = [
        (kind, word, me)
        for kind, word, me in now
        if me and word not in _SMALL and (kind, word, me) in theirs and (kind, word, me) not in own
    ]
    return [now[key] for key in dict.fromkeys((*turned, *copied))]


def _people(text: str) -> dict[tuple[str, str, bool], str]:
    found = {("to", stem(m[1].casefold()), bool(m["me"])): m[0] for m in _TO_WHOM.finditer(text)}
    return found | {
        ("of", stem(m[2].casefold()), bool(m["me"])): m[0] for m in _WHOSE.finditer(text)
    }


def foreign_contacts(text: str, note: str) -> list[Contact]:
    """Links, addresses and long numbers in a reply that the owner didn't type."""
    facts = [fact for fact in find_facts(text) if fact.kind in ("sum", "day", "time")]
    return [
        contact
        for contact in foreign(text, note)
        if contact.kind != "number"
        or not any(fact.start <= contact.start and contact.end <= fact.end for fact in facts)
    ]
