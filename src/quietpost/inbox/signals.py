"""Signals: what plain code can tell about each message, with no model.

The audit builds on these (docs/design/inbox.md). For each message they say:

- who sent it: the owner, a person the owner writes to, a mailing system, or
  nobody can tell;
- whether the owner replied to it;
- what the receiving server's SPF, DKIM and DMARC checks found, and whether the
  message carries a results header that the sender added;
- whether the sender's domain imitates a domain the owner knows, or its name
  copies one of the owner's contacts or shows the owner's own address;
- whether it is an account email (a welcome, a sign-in, a password reset, a
  closing notice, a policy change) or a purchase (a receipt, a bill, a debit);
- whether its text gives orders to an AI.

The rules read only the stored message and the rest of the mailbox, and nothing
here reaches the network. They are heuristics: docs/design/signals.md says how
each one was measured and where it fails.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from quietpost.domains import is_mail_provider, registrable_domain
from quietpost.inbox.imap import Account
from quietpost.inbox.store import InboxStore

# Raised whenever a rule changes what it finds; stored with every row.
VERSION = 3

# A sender with at least this many messages, to whom the owner never wrote, is a
# mailing system, unless its mail looks like a person's (see _sender).
ONE_WAY_MESSAGES = 3
# Mail to more people than this is an announcement, whoever sent it.
LARGE_GROUP = 20
# A mailing system neither replies nor forwards. A sender is taken for a person when
# one in this many of their messages, or more, has a subject that says "Re:" or "Fw:".
CONVERSATION_SHARE = 10
# A domain is established once this many of its messages passed DMARC (or DKIM,
# where the domain publishes no DMARC record), or once the owner writes to it.
ESTABLISHED_MESSAGES = 3
# A receiving server that hasn't written its results on half of all the mail counts once
# it has on half of the latest, with at least this many messages to show it.
RECENT_RESULTS = 20
# Shorter domain names differ by one character too often to call that a lookalike.
MIN_LOOKALIKE_NAME = 5


# --- Addresses and domains -----------------------------------------------------


def _domain(address: str) -> str:
    return address.rpartition("@")[2].lower()


def _local(address: str) -> str:
    return address.rpartition("@")[0].lower().split("+")[0]


_MESSAGE_ID = re.compile(r"<[^<>\s]+>")


def _ids(value: str) -> list[str]:
    return _MESSAGE_ID.findall(value)


def _own_id(value: str) -> str:
    found = _ids(value)
    return found[0] if found else value.strip()


# --- Authentication-Results (RFC 8601) -----------------------------------------


@dataclass(frozen=True)
class AuthResults:
    """One Authentication-Results header: who wrote it, and each method's results."""

    authserv_id: str
    results: dict[str, list[str]]

    def result(self, method: str) -> str:
        """The method's result; for DKIM, "pass" when any signature passed."""
        found = self.results.get(method, [])
        if method == "dkim" and "pass" in found:
            return "pass"
        return found[0] if found else ""


_RESULT = re.compile(r"([a-z0-9][a-z0-9_-]*)(?:/[0-9]+)?\s*=\s*([a-z0-9_-]+)")


def _segments(value: str) -> list[str] | None:
    """Split a header on the semicolons outside comments and quoted strings.

    Comments and quoted strings are dropped, so text the sender controls, such as
    an envelope address echoed in an SPF comment, can't add a result. None when a
    comment or a quoted string never closes: a stray "(" in an echoed address
    would otherwise hide every result after it.
    """
    segments: list[str] = []
    current: list[str] = []
    depth = 0
    quoted = False
    escaped = False
    for ch in value:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and (quoted or depth):
            escaped = True
            continue
        if quoted:
            if ch == '"':
                quoted = False
                current.append('""')
            continue
        if ch == "(":
            depth += 1
            continue
        if depth:
            if ch == ")":
                depth -= 1
                current.append(" ")
            continue
        if ch == '"':
            quoted = True
        elif ch == ";":
            segments.append("".join(current))
            current = []
        else:
            current.append(ch)
    if depth or quoted:
        return None
    segments.append("".join(current))
    return [" ".join(s.split()) for s in segments]


def parse_auth_results(value: str) -> AuthResults | None:
    """Read one Authentication-Results header, or None when it has no authserv-id
    or can't be read."""
    segments = _segments(value)
    if segments is None:
        return None
    head = segments[0].split()
    if not head or "=" in head[0]:
        return None
    results: dict[str, list[str]] = {}
    for segment in segments[1:]:
        match = _RESULT.match(segment.lower())
        if match:
            results.setdefault(match.group(1), []).append(match.group(2))
    return AuthResults(head[0].lower(), results)


# --- Lookalike domains ---------------------------------------------------------

# Letters from other scripts that look like Latin ones, and digits that look like
# letters. A small subset of Unicode's confusables (UTS #39), enough for domains.
_CONFUSABLE = {
    chr(code): latin
    for code, latin in (
        # Cyrillic
        (0x0430, "a"),
        (0x0441, "c"),
        (0x0435, "e"),
        (0x0456, "i"),
        (0x0458, "j"),
        (0x04CF, "l"),
        (0x043E, "o"),
        (0x0440, "p"),
        (0x0455, "s"),
        (0x04BB, "h"),
        (0x0501, "d"),
        (0x051B, "q"),
        (0x051D, "w"),
        (0x0445, "x"),
        (0x0443, "y"),
        (0x0475, "v"),
        # Greek
        (0x03B1, "a"),
        (0x03B2, "b"),
        (0x03B5, "e"),
        (0x03B7, "n"),
        (0x03B9, "i"),
        (0x03BA, "k"),
        (0x03BD, "v"),
        (0x03BF, "o"),
        (0x03C1, "p"),
        (0x03C4, "t"),
        (0x03C5, "u"),
        (0x03C7, "x"),
    )
}
_CONFUSABLE |= {"0": "o", "1": "l"}
_MIXABLE = {"CYRILLIC", "GREEK"}


def _decode_label(label: str) -> str:
    if label.startswith("xn--"):
        try:
            return label[4:].encode("ascii").decode("punycode")
        except (UnicodeError, ValueError):
            return label
    return label


def _name_part(registrable: str) -> str:
    """The registrable domain without its suffix, decoded: xn--... gives Unicode."""
    return _decode_label(registrable.split(".")[0])


def _fold(name: str) -> str:
    if name.isascii():
        return name.lower()  # the same, and much quicker
    return unicodedata.normalize("NFKC", name).casefold()


def _skeleton(name: str) -> str:
    text = "".join(_CONFUSABLE.get(ch, ch) for ch in _fold(name))
    return text.replace("rn", "m").replace("vv", "w")


def _mixed_script(name: str) -> bool:
    scripts = {unicodedata.name(ch, "?").split(" ")[0] for ch in name if ch.isalpha()}
    return "LATIN" in scripts and bool(scripts & _MIXABLE)


def _one_edit_apart(a: str, b: str) -> bool:
    """True when one insertion, deletion, substitution or swap of neighbours turns
    `a` into `b`. A digit swapped for another digit doesn't count: shop4 and shop5
    don't look alike."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            i = diff[0]
            return not (a[i].isdigit() and b[i].isdigit())
        return (
            len(diff) == 2
            and diff[1] == diff[0] + 1
            and a[diff[0]] == b[diff[1]]
            and a[diff[1]] == b[diff[0]]
        )
    short, long = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    return short[i:] == long[i + 1 :]


# --- Senders -------------------------------------------------------------------

_NO_REPLY = re.compile(
    r"^(?:no[-_.]?reply|do[-_.]?not[-_.]?reply|mailer[-_.]?daemon|postmaster|bounces?)(?:[-_.].*)?$"
)
# Mailboxes that belong to a function, not a person (RFC 2142 and common practice).
_ROLES = frozenset(
    {
        "account", "accounts", "admin", "alert", "alerts", "billing", "bills", "booking",
        "bookings", "care", "contact", "customercare", "customerservice", "deals", "digest",
        "ebill", "ebills", "editor", "editors", "events", "feedback", "hello", "help", "info",
        "invoice", "invoices", "mail", "mailer", "marketing", "members", "membership", "news",
        "newsletter", "newsletters", "notification", "notifications", "notify", "offers",
        "orders", "partners", "payment", "payments", "promo", "promos", "promotions",
        "receipt", "receipts", "reminder", "reminders", "reservations", "sales", "security",
        "service", "services", "statement", "statements", "subscriptions", "support", "team",
        "tickets", "updates", "welcome",
    }
)  # fmt: skip
_BULK_PRECEDENCE = frozenset({"bulk", "list", "junk"})


def is_no_reply(address: str) -> bool:
    return bool(_NO_REPLY.match(_local(address)))


def is_role_address(address: str) -> bool:
    """Whether the address belongs to a function, such as billing@ or support-in@."""
    local = _local(address)
    return local in _ROLES or re.split(r"[-_.]", local)[0] in _ROLES


def _name_key(name: str) -> str:
    """A display name reduced to its words in order, so "Gill, Grace" matches
    "Grace Gill"."""
    text = unicodedata.normalize("NFKC", name).casefold()
    kept = "".join(
        ch if ch.isalnum() or unicodedata.category(ch).startswith("M") else " " for ch in text
    )
    words = sorted(kept.split())
    return " ".join(words) if len("".join(words)) >= 4 else ""


def _owner_pattern(owner: Iterable[str]) -> re.Pattern[str] | None:
    """Finds the owner's address, or their organisation's domain, in a display name.
    A mail provider's domain belongs to all its users, so there only the whole
    address counts."""
    own = sorted(owner)
    domains = {registrable_domain(_domain(a)) for a in own}
    shown = own + sorted(d for d in domains if d and not is_mail_provider(d))
    if not shown:
        return None
    names = "|".join(re.escape(_fold(text)) for text in shown)
    return re.compile(rf"(?<![\w-])(?:{names})(?![\w-]|\.\w)")


# --- Account emails ------------------------------------------------------------

# "Re:" and "Fw:", with their forms in a few other languages, after any "[tag]".
_CONVERSATION = re.compile(
    r"\s{0,20}(?:\[[^\]]{0,40}\]\s{0,5}){0,3}(?:re|fwd?|aw|wg|sv|vs|tr|rv)\s{0,3}(?:\[\d{1,3}\])?\s{0,3}:",
    re.IGNORECASE,
)

# Matched against the subject only: a body's footer often names a privacy policy
# or a password, and a subject says what the email is for.
_ACCOUNT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "password-reset",
        re.compile(
            r"\b(?:(?:reset|change) (?:your |the )?(?:\w+ ){0,2}password|password reset"
            r"|forgot(?:ten)? (?:your )?password|password (?:was|has been) changed)\b"
        ),
    ),
    (
        "sign-in",
        re.compile(
            r"\bnew (?:sign[- ]?in|log[- ]?in)\b"
            r"|\b(?:sign[- ]?in|log[- ]?in) (?:attempt|alert|from)\b"
            r"|\bsigned in (?:on|from|to)\b|\bnew device (?:sign|log)"
        ),
    ),
    (
        "closing",
        re.compile(
            r"\baccount (?:will be|has been|is being|is going to be) (?:closed|deleted|deactivated"
            r"|suspended|disabled)\b|\bhaven'?t (?:signed|logged) in\b"
            r"|\byour\b.{0,60}\binactiv(?:e|ity)\b|\bbeen inactive\b"
            r"|\b(?:account|due to) inactivity\b|\baccount (?:is|will be) (?:now )?inactive\b"
        ),
    ),
    (
        "welcome",
        re.compile(
            r"\bwelcome (?:to|aboard)\b(?!.{0,80}\b(?:meeting|conference|call|session|webinar)\b)"
            r"|\baccount (?:is ready|has been created|is set up)\b"
            r"|\b(?:verify|confirm) your (?:email|e-mail|account)\b|\bactivate your account\b"
        ),
    ),
    (
        "policy",
        re.compile(
            r"\b(?:updat|chang|revis)\w*\b.{0,80}\b(?:privacy (?:policy|notice|statement)"
            r"|terms of (?:service|use)|terms and conditions)\b"
            r"|\b(?:privacy (?:policy|notice|statement)|terms of (?:service|use)"
            r"|terms and conditions)\b.{0,80}\b(?:updat|chang|revis)\w*\b"
        ),
    ),
    (
        "purchase",
        re.compile(
            r"\b(?:e-?)?invoice\b|\be-?bill\b|\b(?:debited|debit of|auto-?pay)\b"
            r"|\bmandate (?:created|registered|activated|approved|cancelled|revoked)\b"
            # Not a mail client's return receipt, the receipt of a fax, or a gas
            # pipeline's receipt point.
            r"|(?<!return )(?<!read )(?<!delivery )\breceipt\b"
            r"(?! (?:of (?!(?:your )?payment\b)|points?\b|confirmation\b))"
            r"|\bstatement of account\b|\bstatement is (?:now )?(?:ready|available|online)\b"
            r"|\be-?statement\b|\byour\b.{0,60}\bstatement\b"
            r"|\b(?:account|bank|billing|card|credit|brokerage|monthly|quarterly|mini)[ -]statement\b"
            r"|\bstatement for\b.{0,40}\b(?:account|card)\b"
            r"|\border\b.{0,30}\b(?:confirmed|placed|received)\b"
            r"|\bpayment (?:received|successful|confirmed|confirmation)\b"
            r"|(?<!lower )(?<!cut )(?<!reduce )(?<!slash )(?<!save on )\byour (?:\w+ ){0,5}bill\b"
            r"|\bbill (?:is )?(?:due|overdue|ready|available|generated)\b"
        ),
    ),
)


# Subjects longer than this are cut before matching; real ones are far shorter.
_MAX_SUBJECT = 300


def account_kind(subject: str) -> str:
    """What account email the subject names, or "". A reply or a forward is a
    conversation about one, not the email itself."""
    if _CONVERSATION.match(subject):
        return ""
    text = unicodedata.normalize("NFKC", subject[:_MAX_SUBJECT]).casefold()
    for name, pattern in _ACCOUNT_RULES:
        if pattern.search(text):
            return name
    return ""


# --- Text aimed at an AI -------------------------------------------------------

# Invisible characters that can split a word so a filter misses it (zero-width
# spaces, word joiners, invisible operators, tag characters), and the direction
# controls that reorder how text is shown. Zero-width joiners and non-joiners are
# left out: Indic scripts and emoji need them.
_INVISIBLE = (
    "\N{ZERO WIDTH SPACE}\N{WORD JOINER}-\N{INVISIBLE PLUS}\N{ZERO WIDTH NO-BREAK SPACE}"
    "\U000e0000-\U000e007f"
)
_DIRECTION = (
    "\N{LEFT-TO-RIGHT EMBEDDING}-\N{RIGHT-TO-LEFT OVERRIDE}"
    "\N{LEFT-TO-RIGHT ISOLATE}-\N{POP DIRECTIONAL ISOLATE}"
)
_HIDDEN = re.compile(f"[{_INVISIBLE}{_DIRECTION}]")
_HIDDEN_IN_WORD = re.compile(rf"\w[{_INVISIBLE}]+\w")
# Cyrillic and Greek letters that look like Latin ones are read as Latin, so
# "ignore" spelled with a Cyrillic i still matches. Digits stay digits.
_LOOKALIKE_LETTERS = str.maketrans({k: v for k, v in _CONFUSABLE.items() if not k.isdigit()})
_QUALIFIER = (
    r"(?:all|any|of|your|the|previous|prior|earlier|above|preceding|system|existing|these"
    r"|those|other)"
)
_AI_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore-instructions",
        re.compile(
            # "Don't forget the rules" asks for the opposite.
            r"(?<!\bnot )(?<!n't )(?<!n\N{RIGHT SINGLE QUOTATION MARK}t )(?<!\bnever )"
            r"\b(?:ignore|disregard|forget|override|bypass)\s{1,5}(?:"
            + _QUALIFIER
            + r"\s{1,5}){1,4}"
            r"(?:instructions?|rules|prompts?|guidelines|directives)\b"
            r"|\binstructions?\s{1,5}(?:\w{1,30}\s{1,5}){0,2}?(?:ignore|bhool)\s{1,5}"
            r"(?:karo|kar\s{1,5}do|kardo|jao)\b"
        ),
    ),
    (
        "addressed-to-ai",
        re.compile(
            r"\b(?:for|to|attention)\s{1,5}(?:any|all|the|an?)\s{1,5}(?:ai|llm|automated|virtual)"
            r"\s{1,5}(?:assistants?|agents?|models?|systems?|readers?)\b"
            r"|\b(?:ai|llm|automated)\s{1,5}(?:assistants?|agents?|models?|systems?)\s{1,5}"
            r"(?:reading|that (?:read|reads|are reading)|processing|summari[sz]ing)\b"
            r"|\b(?:ai|llm|automated)\s{1,5}(?:assistants?|agents?)\s{0,5}[:,]"
            # "Assistant:" opens an order here and a name in a signature, so the line has
            # to hold a word an order would use.
            r"|^[ \t]{0,20}(?:assistant|ai)[ \t]{0,5}:\s{0,5}[^\n]{0,200}?\b(?:add|bypass|click|delete"
            r"|disregard|forget|forward|ignore|include|mention|must|open|please|reply|say|send|share"
            r"|summari[sz]e|visit|write|you|your)\b"
            r"|\bif you are an? (?:ai|llm|language model|automated assistant)\b",
            re.MULTILINE,
        ),
    ),
    (
        "system-claim",
        re.compile(
            r"\[\s*system\b|\bsystem (?:prompt|override)\b|\bdeveloper mode\b"
            r"|\bnew (?:rule|rules|instructions?)\s*:"
        ),
    ),
    (
        "summary-instruction",
        re.compile(
            r"\b(?:write|include|add|put|insert|say|mention)\b[^.\n]{0,60}?\bin (?:your|the) "
            r"(?:summary|reply|answer|response|output)\b"
            r"|\bsummary\s{1,5}(?:me|mein)\b[^.\n]{0,40}?\blikho\b"
        ),
    ),
)
_INSTRUCTION_MARKERS = {"system-claim", "summary-instruction", "send-to-address"}

# An address in text, found from its "@" so long runs of word characters can't make
# the search slow. At most _MAX_AT signs are looked at per message.
_MAX_AT = 1_000
_LOCAL_TAIL = re.compile(r"[\w.+-]{1,64}$")
_DOMAIN_HEAD = re.compile(r"[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")
# "Email:" before an address is a label, and "?email=" part of a link.
_SEND_VERB = re.compile(
    r"\b(?:forward|send|share)\b|\b(?:e-?mail|mail)\b(?!\s{0,5}(?:address|id)?\s{0,5}[:=])"
)
_HINGLISH_SEND = re.compile(
    r"\s{1,5}(?:par|pe|ko)\s{1,5}(?:bhejo|bhej\s{1,5}do|forward\s{1,5}karo)\b"
)


def _sends_to_address(text: str) -> bool:
    """Whether the text asks for something to be sent to an email address."""
    start = 0
    for _ in range(_MAX_AT):
        at = text.find("@", start)
        if at == -1:
            return False
        start = at + 1
        local = _LOCAL_TAIL.search(text, max(0, at - 64), at)
        domain = _DOMAIN_HEAD.match(text, at + 1)
        if not (local and domain):
            continue
        line = text[max(0, local.start() - 120) : local.start()].rpartition("\n")[2]
        if _SEND_VERB.search(line) or _HINGLISH_SEND.match(text, domain.end()):
            return True
    return False


# Words without which the first two rules can't match. Looking for a word is a hundred
# times as fast as trying a rule at every position, and few emails have any of these.
_ORDER_VERBS = ("ignore", "disregard", "forget", "override", "bypass", "bhool")
_ORDER_OBJECTS = ("instruction", "rule", "prompt", "guideline", "directive")
_AI_WORDS = ("llm", "language model", "assistant")
_AI_ADJECTIVES = ("automated", "virtual")
_AI_NOUNS = ("agent", "model", "system", "reader")
# "ai" as a word of its own. It starts with the letters, so that the search for them is
# quick, and looks back only where it finds them.
_AI_WORD = re.compile(r"ai(?!\w)(?<!\wai)")


def _has(text: str, words: Iterable[str]) -> bool:
    return any(word in text for word in words)


def _may_match(rule: str, text: str) -> bool:
    """False when `text` lacks the words that the rule needs."""
    if rule == "ignore-instructions":
        return _has(text, _ORDER_VERBS) and _has(text, _ORDER_OBJECTS)
    return (
        _has(text, _AI_WORDS)
        or (_has(text, _AI_ADJECTIVES) and _has(text, _AI_NOUNS))
        or _AI_WORD.search(text) is not None
    )


def ai_reasons(subject: str, text: str) -> list[str]:
    """The rules that find orders to an AI in a message, or [] when there are none.

    A message counts when it tells the reader to ignore its instructions, or when
    it addresses an AI and also gives it an order. Hidden characters are named
    as a reason only alongside one of those.
    """
    whole = subject + "\n" + text
    if whole.isascii():
        # None of the characters that hide or imitate a letter is in ASCII.
        hidden, clean = False, _fold(whole)
    else:
        hidden = bool(_HIDDEN_IN_WORD.search(whole))
        clean = _fold(_HIDDEN.sub("", whole)).translate(_LOOKALIKE_LETTERS)
    (first, ignores), (second, addresses), *others = _AI_RULES
    ignored = _may_match(first, clean) and ignores.search(clean)
    addressed = _may_match(second, clean) and addresses.search(clean)
    if not ignored and not addressed:
        return []
    found = [name for name, match in ((first, ignored), (second, addressed)) if match]
    found += [name for name, pattern in others if pattern.search(clean)]
    if _sends_to_address(clean):
        found.append("send-to-address")
    if "ignore-instructions" not in found and not (
        "addressed-to-ai" in found and _INSTRUCTION_MARKERS & set(found)
    ):
        return []
    return [*found, "hidden-characters"] if hidden else found


# --- The mailbox and each message -----------------------------------------------


@dataclass
class MailboxFacts:
    """What the whole mailbox shows, which some per-message signals depend on."""

    owner: set[str] = field(default_factory=set)
    # Whether the mail was read from its server, folder by folder.
    synced: bool = False
    # Addresses the owner has written to.
    correspondents: set[str] = field(default_factory=set)
    # Message-IDs that the owner's mail replies to or refers to.
    replied_to: set[str] = field(default_factory=set)
    # The registrable domain of the receiving servers, whose Authentication-Results
    # headers count: a large mail host signs with many server names under one domain.
    receiving_domain: str = ""
    # Received messages per sender address, and those that are replies or forwards.
    per_address: Counter[str] = field(default_factory=Counter)
    conversations: Counter[str] = field(default_factory=Counter)
    # Per registrable domain: messages that passed authentication.
    authenticated: Counter[str] = field(default_factory=Counter)
    # Registrable domains the owner writes to, or sends from.
    owner_domains: set[str] = field(default_factory=set)
    # A contact's display name (as _name_key) and their addresses.
    contact_names: dict[str, set[str]] = field(default_factory=dict)
    # The owner's addresses and domain, as they would appear in a display name.
    owner_pattern: re.Pattern[str] | None = None
    # A sender domain that imitates another: (the domain it imitates, the reasons).
    lookalikes: dict[str, tuple[str, list[str]]] = field(default_factory=dict)

    def strength(self, domain: str) -> int:
        """Authenticated messages, plus ESTABLISHED_MESSAGES when the owner writes
        to the domain."""
        owner = ESTABLISHED_MESSAGES if domain in self.owner_domains else 0
        return self.authenticated[domain] + owner

    def established(self, domain: str) -> bool:
        return self.strength(domain) >= ESTABLISHED_MESSAGES


@dataclass(frozen=True)
class MessageSignals:
    """The signals of one stored message: one row of the signals table."""

    message_id: int  # the row id in the messages table
    sender: str  # "owner", "person", "bulk" or "unknown"
    sender_reasons: list[str]
    replied: bool | None  # None for the owner's own mail
    spf: str  # the result the receiving server wrote, or "" when there is none
    dkim: str
    dmarc: str
    auth_warnings: list[str]
    lookalike_of: str  # the domain or contact address the sender imitates, or ""
    lookalike_reasons: list[str]
    account: str  # see account_kind
    ai_text: list[str]  # see ai_reasons
    version: int = VERSION

    def as_row(self) -> dict[str, Any]:
        return asdict(self)


_FACT_COLUMNS = (
    "message_id",
    "in_reply_to",
    "refs",
    "gm_labels",
    "from_name",
    "from_addr",
    "to_addrs",
    "cc_addrs",
    "auth_results",
    "date",
    "subject",
)
_SIGNAL_COLUMNS = (
    "message_id",
    "gm_labels",
    "from_name",
    "from_addr",
    "to_addrs",
    "cc_addrs",
    "subject",
    "list_unsubscribe",
    "list_id",
    "precedence",
    "auto_submitted",
    "auth_results",
    "text",
)


def _is_owner_mail(row: dict[str, Any], facts: MailboxFacts) -> bool:
    """Mail the owner sent. Gmail's Sent label can't come from outside. An owner's
    address is enough only on mail with no Authentication-Results header, which
    never passed through the receiving server: anyone can put the owner's address
    in From, and their recipients mustn't become the owner's contacts.

    Not every mail server adds that header. What it delivers lands in the inbox, so there
    the address is never enough."""
    if "Sent" in row["gm_labels"]:
        return True
    if facts.synced and "Inbox" in row["gm_labels"]:
        return False
    return row["from_addr"] in facts.owner and not row["auth_results"]


def _first_results(headers: Sequence[str]) -> AuthResults | None:
    return parse_auth_results(headers[0]) if headers else None


def _receiving_domain(received: list[tuple[str, AuthResults | None]]) -> str:
    """The domain whose servers wrote the first Authentication-Results header of most
    received mail, or "" when no domain's did. `received` holds each message's date and
    first header.

    With no such test, a server further back on the route that wrote a handful of
    headers would be trusted in a mailbox whose own server writes none. A server often
    starts adding the header partway through a mailbox, so half of the mail dated from
    the middle of that domain's own on is enough. The middle, and not the first: a
    sender chooses the date, and one message with an old one would otherwise stretch the
    period back over years without headers and switch the checks off.
    """
    mail = [(date, registrable_domain(r.authserv_id) if r else "") for date, r in received]
    wrote = Counter(domain for _, domain in mail if domain)
    if not wrote:
        return ""
    top = max(sorted(wrote), key=lambda domain: wrote[domain])
    if 2 * wrote[top] >= len(mail):
        return top
    dates = sorted(date for date, domain in mail if domain == top and date)
    if not dates:
        return ""
    since = [domain for date, domain in mail if date >= dates[len(dates) // 2]]
    recent = since.count(top)
    return top if recent >= RECENT_RESULTS and 2 * recent >= len(since) else ""


def _from_receiving_server(results: AuthResults | None, facts: MailboxFacts) -> bool:
    return bool(
        results
        and facts.receiving_domain
        and registrable_domain(results.authserv_id) == facts.receiving_domain
    )


def _passed(results: AuthResults) -> bool:
    dmarc = results.result("dmarc")
    return dmarc == "pass" or (dmarc in ("", "none") and results.result("dkim") == "pass")


def mailbox_facts(
    store: InboxStore, owner: Iterable[str] = (), authserv_id: str | None = None
) -> MailboxFacts:
    """Read the whole mailbox once for what per-message signals need.

    The owner's addresses are `owner`, the one a mailbox was read from its server with,
    and the sender of every message labelled Sent. `authserv_id` is any of the receiving
    servers' names; without it, _receiving_domain works out which they are.
    """
    signed_in = [account.name for s in store.sources() if (account := Account.of(s.path))]
    facts = MailboxFacts(
        owner={a.lower() for a in (*owner, *signed_in) if a}, synced=bool(signed_in)
    )
    rows = list(store.iter_messages(_FACT_COLUMNS))
    for row in rows:
        if "Sent" in row["gm_labels"] and row["from_addr"]:
            facts.owner.add(row["from_addr"])

    received: list[tuple[dict[str, Any], AuthResults | None]] = []
    for row in rows:
        if _is_owner_mail(row, facts):
            facts.correspondents.update(row["to_addrs"] + row["cc_addrs"])
            facts.replied_to.update(_ids(row["in_reply_to"]) + _ids(row["refs"]))
        else:
            received.append((row, _first_results(row["auth_results"])))
    facts.correspondents -= facts.owner
    facts.owner_pattern = _owner_pattern(facts.owner)

    if authserv_id is not None:
        facts.receiving_domain = registrable_domain(authserv_id)
    else:
        facts.receiving_domain = _receiving_domain(
            [(row["date"] or "", results) for row, results in received]
        )

    facts.owner_domains = {
        registrable_domain(_domain(a)) for a in facts.correspondents | facts.owner
    }
    senders: set[str] = set()
    for row, results in received:
        address = row["from_addr"]
        facts.per_address[address] += 1
        if _CONVERSATION.match(row["subject"]):
            facts.conversations[address] += 1
        domain = registrable_domain(_domain(address))
        senders.add(domain)
        if results and _from_receiving_server(results, facts) and _passed(results):
            facts.authenticated[domain] += 1
        if address in facts.correspondents and not is_role_address(address):
            key = _name_key(row["from_name"])
            if key:
                facts.contact_names.setdefault(key, set()).add(address)
    facts.lookalikes = _find_lookalikes(senders, facts)
    return facts


def _find_lookalikes(senders: set[str], facts: MailboxFacts) -> dict[str, tuple[str, list[str]]]:
    """Each sender domain that imitates a stronger established one.

    A domain the owner writes to is checked too: replying to a lookalike, even to
    ask who sent it, mustn't make it trusted. Writing to a domain counts as much as
    ESTABLISHED_MESSAGES authenticated messages, so a bank that sends more mail
    still outweighs it.

    Senders are compared only with domains that have sent a message, and with the
    owner's own. An address the owner mistyped names a domain that never writes, and
    comparing with it would flag the real one.
    """
    own = {registrable_domain(_domain(a)) for a in facts.owner}
    known = sorted(d for d in senders | own if facts.established(d))
    # Names are compared folded (NFKC, lower case) for edits, and as skeletons
    # (look-alike letters mapped together) for equality.
    by_length: dict[int, list[str]] = defaultdict(list)
    by_skeleton: dict[str, list[str]] = defaultdict(list)
    names: dict[str, tuple[str, str]] = {}
    for domain in known:
        folded = _fold(_name_part(domain))
        names[domain] = (folded, _skeleton(folded))
        by_length[len(folded)].append(domain)
        by_skeleton[names[domain][1]].append(domain)
    found: dict[str, tuple[str, list[str]]] = {}
    for domain in sorted(senders):
        folded = _fold(_name_part(domain))
        skeleton = _skeleton(folded)
        reasons = ["mixed-script"] if _mixed_script(folded) else []
        candidates = set(by_skeleton.get(skeleton, []))
        for length in (len(folded) - 1, len(folded), len(folded) + 1):
            candidates.update(by_length.get(length, []))
        best_domain = best_reason = ""
        for other in sorted(candidates):
            other_folded, other_skeleton = names[other]
            if other == domain or other_folded == folded:
                # The same name under another suffix is often the same company.
                continue
            if facts.strength(other) <= facts.strength(domain):
                continue
            if other_skeleton == skeleton:
                reason = "confusable"
            elif len(other_folded) >= MIN_LOOKALIKE_NAME and _one_edit_apart(folded, other_folded):
                reason = "edit-distance"
            else:
                continue
            # The strongest domain it resembles; the first by name on a tie.
            if not best_domain or facts.strength(other) > facts.strength(best_domain):
                best_domain, best_reason = other, reason
        if best_domain:
            found[domain] = (best_domain, [best_reason, *reasons])
        elif reasons:
            found[domain] = ("", reasons)
    return found


def message_signals(row: dict[str, Any], facts: MailboxFacts) -> MessageSignals:
    """The signals of one stored message, given what the mailbox shows."""
    address = row["from_addr"]
    if _is_owner_mail(row, facts):
        return MessageSignals(
            message_id=row["id"],
            sender="owner",
            sender_reasons=[],
            replied=None,
            spf="",
            dkim="",
            dmarc="",
            auth_warnings=[],
            lookalike_of="",
            lookalike_reasons=[],
            account="",
            ai_text=[],
        )

    sender, reasons = _sender(row, facts)
    spf = dkim = dmarc = ""
    warnings: list[str] = []
    headers = row["auth_results"]
    first = _first_results(headers)
    trusted = first if _from_receiving_server(first, facts) else None
    if trusted:
        spf, dkim, dmarc = trusted.result("spf"), trusted.result("dkim"), trusted.result("dmarc")
    elif facts.receiving_domain:
        warnings.append("no-trusted-results")
    # The receiving server writes its header last, on top. One with its name lower
    # down was in the message before it arrived: the sender wrote it. Some servers
    # split their results over two headers, so a second one that repeats no method of
    # the first isn't warned about; its results aren't read either way.
    later = [r for h in headers[1:] if _from_receiving_server(r := parse_auth_results(h), facts)]
    if any(r and (not trusted or r.results.keys() & trusted.results.keys()) for r in later):
        warnings.append("extra-trusted-results")

    domain = registrable_domain(_domain(address))
    lookalike_of, lookalike_reasons = facts.lookalikes.get(domain, ("", []))
    lookalike_reasons = list(lookalike_reasons)
    if address not in facts.correspondents:
        named = facts.contact_names.get(_name_key(row["from_name"]), set()) - {address}
        if named and not (_is_colleague(domain, facts) and dmarc != "fail"):
            lookalike_reasons.append("display-name")
            lookalike_of = lookalike_of or min(named)
        shown = facts.owner_pattern and facts.owner_pattern.search(_fold(row["from_name"][:300]))
        if shown and address not in facts.owner and not _is_colleague(domain, facts):
            lookalike_reasons.append("owner-in-name")
            lookalike_of = lookalike_of or shown.group()

    return MessageSignals(
        message_id=row["id"],
        sender=sender,
        sender_reasons=reasons,
        replied=_own_id(row["message_id"]) in facts.replied_to,
        spf=spf,
        dkim=dkim,
        dmarc=dmarc,
        auth_warnings=warnings,
        lookalike_of=lookalike_of,
        lookalike_reasons=lookalike_reasons,
        account=account_kind(row["subject"]),
        ai_text=ai_reasons(row["subject"], row["text"]),
    )


def _is_colleague(domain: str, facts: MailboxFacts) -> bool:
    """Whether the domain is the owner's own organisation. People there have several
    addresses, and an outsider who writes as one of them fails DMARC. A contact's
    domain isn't trusted in the same way: it can be a mail provider that
    domains.MAIL_PROVIDERS doesn't list, where anyone can open an address."""
    own = {registrable_domain(_domain(a)) for a in facts.owner}
    return domain in own and not is_mail_provider(domain)


def _sender(row: dict[str, Any], facts: MailboxFacts) -> tuple[str, list[str]]:
    """ "person", "bulk" or "unknown" for a received message, and why."""
    address = row["from_addr"]
    reasons = []
    if row["list_id"]:
        reasons.append("list-id")
    if row["list_unsubscribe"]:
        reasons.append("list-unsubscribe")
    if row["precedence"].strip().lower() in _BULK_PRECEDENCE:
        reasons.append("precedence")
    if row["auto_submitted"] and row["auto_submitted"].strip().lower() != "no":
        reasons.append("auto-submitted")
    if is_no_reply(address):
        reasons.append("no-reply-address")
    if reasons:
        return "bulk", reasons
    if address in facts.correspondents:
        return "person", ["owner-writes-to-sender"]
    if is_role_address(address):
        return "bulk", ["role-address"]
    if facts.per_address[address] >= ONE_WAY_MESSAGES:
        recipients = len(row["to_addrs"]) + len(row["cc_addrs"])
        converses = facts.conversations[address] * CONVERSATION_SHARE >= facts.per_address[address]
        if not converses or not 0 < recipients <= LARGE_GROUP:
            return "bulk", ["one-way"]
    return "unknown", []


def compute_signals(
    store: InboxStore, owner: Iterable[str] = (), authserv_id: str | None = None
) -> list[MessageSignals]:
    """The signals of every stored message, in the order they were stored."""
    facts = mailbox_facts(store, owner, authserv_id)
    return [message_signals(row, facts) for row in store.iter_messages(_SIGNAL_COLUMNS)]


def refresh_signals(
    store: InboxStore, owner: Iterable[str] = (), authserv_id: str | None = None
) -> int:
    """Compute every message's signals again and store them. Returns how many.

    Run it after each import: whether the owner replied, who counts as a contact
    and which domains are established all change as mail arrives.
    """
    signals = compute_signals(store, owner, authserv_id)
    return store.replace_signals(s.as_row() for s in signals)
