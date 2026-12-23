"""People waiting on you: messages that ask you for something and got no answer.

A conversation is on the list when the last thing its other side wrote asks the owner a
question or for something to be done, and the owner has written nothing in it since. The
sender has to be a person: someone the owner writes to, or someone who can't be told
from one, who is marked as new.

The rules read words, not meaning, and see only this mailbox: an answer given by phone
still looks like no answer. docs/design/audit.md says how often they are right.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from quietpost.audit.threads import SUBJECT_GAP, Mail, conversations, own_words, subject_key
from quietpost.inbox.store import InboxStore

# Raised whenever a rule changes what the list holds.
VERSION = 1

# How far back from the newest message the list looks.
MAX_AGE = timedelta(days=365)
# A question to more people than this isn't waiting on one of them, and a request to
# more than MAX_ASKED is an instruction to a group.
MAX_RECIPIENTS = 10
MAX_ASKED = 4
# The owner's address is the only recipient of at least this share of the mail that people
# send to one address, and of at least this many messages.
OWN_SHARE = 0.2
OWN_MESSAGES = 3
# A word that no more subjects than this have, or one in five hundred of them, names what
# an email is about.
RARE_WORD = 5
# Email dates are written by the sender. Ones before email or after tomorrow are wrong.
EARLIEST = datetime(1990, 1, 1, tzinfo=UTC)
_MAX_QUOTE = 240
# The end of a longer "sentence" is looked at, so that text without a full stop can't
# make the patterns slow.
_MAX_SENTENCE = 1_000
_MESSAGE_ID = re.compile(r"<[^<>\s]+>")
# Senders that write to everyone, even where the owner has written to them.
_BROADCAST = re.compile(r"(?:[^@]*[-_.])?(?:announcements?|broadcast|newsletters?|news)@")
# Mail programs mark an automatic reply with Auto-Submitted; old ones only in the subject.
_AUTO_REPLY = re.compile(
    r"\bout of (?:the )?office\b|\bauto(?:matic)?[- ]?(?:reply|response)\b|\babwesenheit",
    re.IGNORECASE,
)
# Words of a mailing. Someone the owner never wrote to who uses them is selling something.
_MAILING = re.compile(
    r"\bunsubscribe\b|\bopt[- ]?out\b|\bclick (?:here|below|on the link)\b"
    r"|\b(?:be )?removed? (?:from (?:our|this|the|future)|in the subject)\b|\btoll[- ]free\b",
    re.IGNORECASE,
)
_NOT_IN_INBOX = frozenset({"Spam", "Trash", "Drafts", "Draft"})


# --- Asks ------------------------------------------------------------------------

_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.IGNORECASE)
# A sentence ends at a mark followed by a space, or at the end of its paragraph. A "?"
# inside a word is an apostrophe that an old mail system lost.
_SENTENCE_END = re.compile(
    r"(?<!\b[A-Z]\.)(?<!\b[DM]r\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bpls\.)(?<!\bInc\.)(?<=[.!?])"
    r"[\"')\]\N{RIGHT DOUBLE QUOTATION MARK}]{0,3}\s+"
)
_QUESTION = re.compile(r"[\w\"')\]%\N{RIGHT DOUBLE QUOTATION MARK}]\s?[?!]*\?[?!]*[\"')\]]{0,3}$")
_BULLET = re.compile(r"\s*(?:[-*+?\N{BULLET}]|\(?\w{1,2}[.)])\s")
# A line at least this long was broken by the mail client, not by the writer.
_WRAPPED = 45


def _is_name_line(text: str) -> bool:
    """ "Grace," or "Hi Dan -" on a line of its own: it belongs to what follows."""
    return text[-1:] in tuple(",:;-") and len(text) < _WRAPPED and len(text.split()) <= 5


def _paragraphs(words: str) -> list[str]:
    """The text with lines joined again where a mail client broke them."""
    found: list[str] = []
    joining = False
    for line in words.splitlines():
        text = " ".join(line.split())
        if joining and text and not _BULLET.match(line):
            found[-1] += " " + text
        elif text:
            found.append(text)
        joining = len(line.rstrip()) >= _WRAPPED or _is_name_line(text)
    return found


# Sentences that ask for nothing: greetings, offers of help, legal footers.
_NOT_AN_ASK = re.compile(
    r"\bhow(?:'s| is| are| was| were| have| has|'re)\b.{0,40}\b(?:you|it|things|everything|life"
    r"|going|weekend|day|been|family|holidays?|vacation|trip)\b"
    r"|\bwhat'?s (?:up|new|going on)\b|\b(?:any|other|further) (?:questions?|problems?|concerns?)\b"
    r"|\banything else\b|\bguess what\b|\bremember me\b|\b(?:can|would|could) you believe\b"
    r"|\b(?:who|what) (?:knows|would have thought)\b|\bknow what i mean\b"
    r"|\bif (?:you|there|anyone|anybody)(?: \w+){0,2} (?:have|has|need|want|like|interested|wish|don'?t"
    r"|no longer|is|are)\b.{0,60}\b(?:questions?|problems?|issues?|concerns?|anything|help|assistance"
    r"|information|interested|changes|comments|trouble|unsubscribe|removed)\b"
    r"|\bif i can\b|\bintended recipient\b|\bin error\b|\bunsubscribe\b|\bfeel free\b"
    r"|\bplease (?:do not|don'?t) (?:reply|respond)\b|\bmake (?:a )?note\b|\bfor your reference\b"
    r"|^(?:(?:but|and|so|well|oh|haha?)\W+)?(?:i(?:'m| am)? (?:bet|guess|guessing|hope|suppose|think"
    r"|assume|assuming)|maybe i|see you|talk to you)\b"
    r"|\bthank(?:s| you)(?: \w+)? for your\b|\byour (?:feedback|input|participation) (?:is|plays)\b"
    r"|\bof (?:any )?(?:further )?(?:assistance|help)\b|\bdo you yahoo\b"
    r"|\bto any ?one\b|\bwith (?:your )?questions\b|\byou to (?:know|understand)\b"
    r"|\bhow did you sleep\b|\bhave you (?:had|been having) a (?:good|nice|great)\b"
    # A remark in brackets, such as "(who is he?)".
    r"|^\([^)]*[?.!]?\)?$|\([^()]*\?\)?$",
    re.IGNORECASE,
)
_REQUESTS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "please",
        re.compile(
            r"\b(?:please|pls|plz|kindly)\s+(?:\w+ly\s+)?(?:advise|answer|approve|arrange"
            r"|call|check|comment|complete|confirm|coordinate|email|e-mail|explain|fill|fix"
            r"|follow up|forward|get|give|help|initial|let (?:me|us) know|look|make|pass|pay|prepare"
            r"|print|provide|put|reply|respond|return|review|rsvp|schedule|send|set up|sign|submit"
            r"|take a look|tell|try|update|verify|write)\b",
            re.IGNORECASE,
        ),
    ),
    ("can-you", re.compile(r"\b(?:can|could|would|will) you\b", re.IGNORECASE)),
    (
        "let-me-know",
        re.compile(
            r"\blet (?:me|us) know\b|\bget back to (?:me|us)\b|\brsvp\b"
            r"|\b(?:i|we) (?:need|want|would like|'d like) you to\b"
            r"|\bwondering (?:if|whether) you\b|\bwaiting (?:for|on) your\b"
            r"|\byour (?:thoughts|comments|input|feedback)\b",
            re.IGNORECASE,
        ),
    ),
)
# "Let me know if the time doesn't work" needs no answer when it does. A request with a
# condition counts only when it asks for a yes or no.
_CONDITION = re.compile(r"\b(?:if|unless|should you|in case)\b", re.IGNORECASE)
_YES_OR_NO = re.compile(
    r"\blet (?:me|us) know (?:asap |please )?if (?:this|that|it|these|those|the|you|we|i)\b"
    r"(?!.{0,80}\b(?:not|no|\w{1,20}n't)\b)|\bif you agree\b"
    r"|\bif you (?:would|could) (?:please|kindly)\b|\bwondering (?:if|whether) you\b",
    re.IGNORECASE,
)
_YOU = re.compile(r"\b(?:you|your|yours|u|ur|aap|tum)\b", re.IGNORECASE)
# In a message longer than this, a question is more often part of a text than put to the
# reader, and a request counts only near the start or the end.
_LONG = 1_200
_EDGE = 400


def find_ask(words: str, questions_only: bool = False) -> tuple[str, str] | None:
    """A sentence in a message's own words that asks for something, and the rule that
    found it: "question", or one of _REQUESTS. None when nothing does.

    When there are several, the last one put to "you" is taken, or else the last.
    """
    found = None
    to_you = False
    paragraphs = _paragraphs(_URL.sub(" ", words))
    length = sum(map(len, paragraphs))
    position = 0
    for paragraph in paragraphs:
        for sentence in _SENTENCE_END.split(paragraph):
            position += len(sentence)
            sentence = sentence[-_MAX_SENTENCE:]
            if len(sentence) < 3 or _NOT_AN_ASK.search(sentence):
                continue
            long = length > _LONG
            rule = "question" if _QUESTION.search(sentence) and not long else ""
            if not rule and not questions_only and not (long and _EDGE < position < length - _EDGE):
                if _CONDITION.search(sentence) and not _YES_OR_NO.search(sentence):
                    continue
                rule = next((name for name, p in _REQUESTS if p.search(sentence)), "")
            you = rule != "question" or bool(_YOU.search(sentence))
            if rule and (you or not to_you):
                found, to_you = (sentence[:_MAX_QUOTE], rule), you
    return found


# A message opens with the names it is for: "Dan, Brent -", "Hi Grace,", "Tanya or Debbie:".
_HELLO = re.compile(r"\W*(?:hi|hello|hey|dear|good (?:morning|afternoon|evening)|namaste)\b", re.I)
_NAME_END = re.compile(r"[:;!?\N{EN DASH}\N{EM DASH}]|\.\s|\s-|-\s|--")
_BETWEEN_NAMES = re.compile(r"[\s,/&]+|\b(?:and|or)\b", re.IGNORECASE)
_EVERYONE = frozenset(
    {
        "all", "associates", "colleagues", "everybody", "everyone", "folks", "friends", "gang",
        "group", "guys", "ladies", "gentlemen", "members", "team", "teams", "y'all", "yall",
    }
)  # fmt: skip


def named_first(text: str) -> set[str]:
    """The words a message or a sentence opens with, when they could be the names of
    those it is for.

    Split at separators and not matched as letters: Python's \\w leaves out the vowel
    signs of Indian scripts, so a name such as Ananya in Devanagari isn't one \\w word.
    """
    text = text[:120].casefold()
    hello = _HELLO.match(text)
    text = text[hello.end() :] if hello else text
    end = _NAME_END.search(text)
    head = text[: end.start()] if end else text
    if not hello and "," not in head and (end is None or end.group()[0] in "?."):
        return set()  # a short sentence, such as "Will you come?"
    names: set[str] = set()
    for part in head.split(","):
        words = {w for w in _BETWEEN_NAMES.split(part) if w}
        if len(words) > 3:
            # Words of a sentence: the names, if any, came before this comma.
            return names if "," in head else set()
        names |= words
    return names


# --- Who is waiting ----------------------------------------------------------------


@dataclass(frozen=True)
class Waiting:
    """One conversation in which someone waits for the owner."""

    message_id: int  # the row id of the message that asks
    date: str
    days: int  # between that message and the newest one in the mailbox
    from_name: str
    from_addr: str
    subject: str
    ask: str  # the sender's own sentence: outside text, to be shown as a quote
    rule: str
    known: bool  # the owner has written to this address
    # When the owner next wrote to this person about something else. They may have
    # answered there, or on the phone; nothing here can tell.
    wrote_since: str | None


@dataclass(frozen=True)
class _Row:
    mail: Mail
    from_name: str
    from_addr: str
    to: tuple[str, ...]
    cc: tuple[str, ...]
    owner: bool
    noise: bool  # a machine, an attack or spam: it neither asks nor answers
    replied: bool
    known: bool


_COLUMNS = (
    "message_id",
    "in_reply_to",
    "refs",
    "gm_thread_id",
    "gm_labels",
    "date",
    "from_name",
    "from_addr",
    "to_addrs",
    "cc_addrs",
    "subject",
)


def usable_date(date: str | None, now: datetime) -> datetime | None:
    if not date:
        return None
    when = datetime.fromisoformat(date)
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when if EARLIEST <= when <= now + timedelta(days=1) else None


def _rows(store: InboxStore, now: datetime) -> tuple[list[_Row], set[str]]:
    owner: set[str] = set()
    raw = []
    for row, s in zip(store.iter_messages(_COLUMNS), store.iter_signals(), strict=True):
        if row["id"] != s["message_id"]:
            raise ValueError("the signals are older than the mail: refresh them first")
        if s["sender"] == "owner" and row["from_addr"]:
            owner.add(row["from_addr"])
        raw.append((row, s))
    rows = []
    for row, s in raw:
        to, cc = tuple(row["to_addrs"]), tuple(row["cc_addrs"])
        ids = _MESSAGE_ID.findall(row["message_id"])
        rows.append(
            _Row(
                mail=Mail(
                    id=row["id"],
                    when=usable_date(row["date"], now),
                    message_id=ids[0] if ids else row["message_id"].strip(),
                    links=tuple(_MESSAGE_ID.findall(row["in_reply_to"] + " " + row["refs"])),
                    thread_id=row["gm_thread_id"],
                    subject=row["subject"],
                    people=frozenset({row["from_addr"], *to, *cc} - owner - {""}),
                ),
                from_name=row["from_name"],
                from_addr=row["from_addr"],
                to=to,
                cc=cc,
                owner=s["sender"] == "owner",
                noise=s["sender"] == "bulk"
                or bool(s["lookalike_reasons"] or s["ai_text"])
                or s["dmarc"] == "fail"
                or bool(_BROADCAST.match(row["from_addr"]))
                or bool(_AUTO_REPLY.search(row["subject"][:300]))
                or bool(_NOT_IN_INBOX & set(row["gm_labels"])),
                replied=bool(s["replied"]),
                known=s["sender"] == "person",
            )
        )
    return rows, owner


def _last_word(conversation: list[_Row]) -> _Row | None:
    """The last message, when it is from someone else and the owner hasn't answered it.

    Automatic messages, spam and attacks are passed over. One that landed last would
    otherwise take a question above it off the list, and anyone can send one.
    """
    for row in reversed(conversation):
        if row.owner:
            return None
        if not row.noise:
            return None if row.replied else row
    return None


def _words(name: str) -> set[str]:
    return {w for w in re.split(r"[\s,._+\-\"'()]+", name.casefold()) if len(w) > 1}


def _names(rows: Iterable[_Row]) -> dict[str, set[str]]:
    """The names each address goes by: its own words, and those of its display names."""
    found: dict[str, set[str]] = {}
    for row in rows:
        for address in (row.from_addr, *row.to, *row.cc):
            if address not in found:
                found[address] = _words(address.rpartition("@")[0])
        found[row.from_addr] |= _words(row.from_name)
    return found


def _for_someone_else(words: str, ask: str, others: set[str], own_names: set[str]) -> bool:
    """Whether the message, or the sentence that asks, names another recipient first
    and not the owner."""
    for text in (ask, words):
        named = named_first(text)
        if named & own_names:
            return False
        if named & others:
            return True
    return False


class _Sent:
    """What the owner wrote to each person, to find answers sent as a new email."""

    def __init__(self, rows: list[_Row]) -> None:
        self._to: dict[str, list[tuple[datetime, frozenset[str]]]] = defaultdict(list)
        self._seen: Counter[str] = Counter()
        for row in rows:
            words = _subject_words(row.mail.subject)
            self._seen.update(words)
            if row.owner and row.mail.when:
                for address in (*row.to, *row.cc):
                    self._to[address].append((row.mail.when, words))
        for sent in self._to.values():
            sent.sort(key=lambda item: item[0])
        self._rare = max(RARE_WORD, len(rows) // 500)

    def since(self, address: str, asked: datetime, subject: str) -> tuple[bool, datetime | None]:
        """Whether a later email to the person answers this one, and when the first came.

        It counts as an answer when it comes within SUBJECT_GAP and its subject shares a
        word that few subjects in the mailbox have, such as a company's name.
        """
        wanted = {w for w in _subject_words(subject) if self._seen[w] <= self._rare}
        first = None
        for when, words in self._to.get(address, ()):
            if when <= asked:
                continue
            first = first or when
            if when - asked <= SUBJECT_GAP and words & wanted:
                return True, first
        return False, first


def _subject_words(subject: str) -> frozenset[str]:
    return frozenset(w for w in re.findall(r"\w+", subject_key(subject)) if len(w) >= 4)


def people_waiting(store: InboxStore, now: datetime | None = None) -> list[Waiting]:
    """The conversations that wait on the owner, the newest first.

    The signals have to be up to date (signals.refresh_signals).
    """
    now = now or datetime.now(UTC)
    rows, owner = _rows(store, now)
    by_id = {row.mail.id: row for row in rows}
    names = _names(rows)
    own_names = {n for a in owner for n in names.get(a, ())}
    # The owner's display names, each as its words. An address that goes by one of them is
    # the owner's too, even when no sent mail shows it.
    own_full = {frozenset(_words(r.from_name)) for r in rows if r.owner}
    own_full = {words for words in own_full if len(words) > 1}
    mine = owner | {a for a, words in names.items() if any(full <= words for full in own_full)}
    # So is one that most mail arrives at without the owner ever sending from it.
    alone = Counter(
        r.to[0] for r in rows if not (r.owner or r.noise) and len(r.to) == 1 and not r.cc
    )
    enough = max(OWN_MESSAGES, OWN_SHARE * alone.total())
    mine |= {address for address, count in alone.items() if count >= enough}
    newest = max((r.mail.when for r in rows if r.mail.when), default=None)
    if newest is None:
        return []
    sent = _Sent(rows)
    found = []
    for conversation in conversations(row.mail for row in rows):
        last = _last_word([by_id[m.id] for m in conversation])
        when = last.mail.when if last else None
        if last is None or when is None or when < newest - MAX_AGE:
            continue
        recipients = len(last.to) + len(last.cc)
        if recipients > MAX_RECIPIENTS or not mine & set(last.to):
            continue
        if any(full <= _words(last.from_name) for full in own_full):
            continue
        text = store.text(last.mail.id)
        words = own_words(text)
        if not last.known and (len(words) > _LONG or _MAILING.search(text)):
            continue
        to_a_group = recipients > MAX_ASKED or bool(named_first(words) & _EVERYONE)
        ask = find_ask(words, questions_only=to_a_group)
        if ask is None:
            continue
        others = {n for a in (*last.to, *last.cc) if a not in mine for n in names[a]}
        if _for_someone_else(words, ask[0], others, own_names):
            continue
        answered, wrote = sent.since(last.from_addr, when, last.mail.subject)
        if not answered:
            found.append(
                Waiting(
                    message_id=last.mail.id,
                    date=when.isoformat(),
                    days=(newest - when).days,
                    from_name=last.from_name,
                    from_addr=last.from_addr,
                    subject=last.mail.subject,
                    ask=ask[0],
                    rule=ask[1],
                    known=last.known,
                    wrote_since=wrote.isoformat() if wrote else None,
                )
            )
    return sorted(found, key=lambda w: (w.date, w.message_id), reverse=True)


@dataclass(frozen=True)
class LeftOut:
    """A conversation whose last word is someone else's, and which isn't on the list."""

    message_id: int
    known: bool


def left_out(
    store: InboxStore, listed: Iterable[Waiting], now: datetime | None = None
) -> list[LeftOut]:
    """The last messages of conversations that are to the owner, unanswered, no older than
    the list looks, and not on it: where an ask that the rules missed would be."""
    rows, owner = _rows(store, now or datetime.now(UTC))
    by_id = {row.mail.id: row for row in rows}
    on_the_list = {w.message_id for w in listed}
    newest = max((r.mail.when for r in rows if r.mail.when), default=None)
    found = []
    for conversation in conversations(row.mail for row in rows):
        last = _last_word([by_id[m.id] for m in conversation])
        when = last.mail.when if last else None
        if last is None or newest is None or when is None or when < newest - MAX_AGE:
            continue
        if owner & set(last.to) and last.mail.id not in on_the_list:
            found.append(LeftOut(last.mail.id, last.known))
    return found
