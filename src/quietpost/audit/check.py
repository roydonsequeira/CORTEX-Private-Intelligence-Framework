"""How often the audit is right on a mailbox that nobody has labelled: its owner is asked.

The owner sees a random sample of the emails and says what each one is. For most
questions they aren't told what Quietpost made of it, so the same answers show both how
often a finding is right and how much was missed.

Everything of one question is put in one random order, and each kind of finding is
sampled from the front of it, one more at every step. Only whole steps are counted, so
wherever the owner stops, what was answered is a fair sample of every kind.

`report` returns counts and names from this code, and nothing from an email.
docs/design/audit.md says how to read it.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from math import ceil
from typing import Any

from quietpost.audit import waiting
from quietpost.audit.breaches import find_breaches
from quietpost.audit.footprint import organisations
from quietpost.audit.mailings import mailing_lists, never_opened
from quietpost.audit.risky import risky_senders
from quietpost.inbox.store import InboxStore, message_key

# Each step adds one of every kind to the samples. With no mistake among 60, fewer than one
# in twenty are wrong, at 95% confidence.
STEPS = 60
# The owner is asked whether to go on after so many.
STEPS_PER_ROUND = 20
# Emails that each step adds from all received mail, to see what the rules miss: 105 in all.
RANDOM_PER_STEP = 1.75
NOT_SURE = "not-sure"


# --- The questions -----------------------------------------------------------------


@dataclass(frozen=True)
class Choice:
    key: str
    answer: str
    label: str
    # Asked next. Its answer is added to this one.
    then: Question | None = None


@dataclass(frozen=True)
class Question:
    name: str
    text: str
    choices: tuple[Choice, ...]


_CANT_TELL = Choice("u", NOT_SURE, "I can't tell")
_BY_WHOM = Question(
    "by-whom",
    "Did a person write it themselves?",
    (
        Choice("p", "-by-person", "Yes, a person wrote it"),
        Choice("m", "", "No, it was sent automatically"),
    ),
)
QUESTIONS = {
    q.name: q
    for q in (
        Question(
            "waiting",
            "Does this email still wait for something from you?",
            (
                Choice("y", "asks-me", "Yes: it asks me for something, and I haven't done it"),
                Choice("d", "dealt-with", "No: it asked me for something, and that's done"),
                Choice("n", "asks-nothing", "No: it asks for nothing, or it asks someone else"),
                _CANT_TELL,
            ),
        ),
        Question(
            "mail",
            "What is this email?",
            (
                Choice("p", "person", "A person wrote it, to me or to a few people"),
                Choice("m", "automatic", "A newsletter, an offer, a notice: sent to many people, or by a machine"),
                Choice(
                    "a",
                    "account",
                    "About an account of mine: a welcome, a sign-in, a password, new terms",
                    _BY_WHOM,
                ),
                Choice("r", "purchase", "A receipt, an invoice, a bill, a statement or an order", _BY_WHOM),
                Choice("x", "scam", "A scam, or someone pretending to be someone else"),
                Choice("i", "own", "I wrote it myself"),
                _CANT_TELL,
            ),
        ),
        Question(
            "organisation",
            "What is this sender to you?",
            (
                Choice("a", "account", "I have an account there, or I bought something from them"),
                Choice("l", "address", "They only have my address: a newsletter, an offer, a notice"),
                Choice("o", "not-one", "It isn't an organisation: a person, or a scam"),
                _CANT_TELL,
            ),
        ),
        Question(
            "newsletter",
            "Do you open these emails?",
            (
                Choice("n", "never", "No, never or almost never"),
                Choice("y", "opens", "Yes, at least now and then"),
                Choice("x", "not-one", "It isn't a newsletter or another mailing"),
                _CANT_TELL,
            ),
        ),
        Question(
            "sender",
            "Is this sender who it says it is?",
            (
                Choice("g", "genuine", "Yes, the real person or company"),
                Choice("x", "scam", "No, a scam or someone pretending"),
                _CANT_TELL,
            ),
        ),
        Question(
            "ai-text",
            "Does this email give orders to an AI or another computer program?",
            (
                Choice("y", "orders", "Yes"),
                Choice("n", "ordinary", "No, it is written for people"),
                _CANT_TELL,
            ),
        ),
        Question(
            "breach",
            "Is the company that was breached the one that sends you this mail?",
            (
                Choice("y", "same", "Yes"),
                Choice("n", "another", "No, another company"),
                _CANT_TELL,
            ),
        ),
    )
}


@dataclass(frozen=True)
class Kind:
    """One thing the audit says, and the answers that make it right."""

    name: str
    question: str
    label: str
    right: frozenset[str]
    # Answers that settle nothing about it.
    open: frozenset[str] = frozenset({NOT_SURE})


def _kind(name: str, question: str, label: str, *right: str, also_open: str = "") -> Kind:
    return Kind(name, question, label, frozenset(right), frozenset({NOT_SURE, also_open} - {""}))


KINDS = {
    k.name: k
    for k in (
        _kind("waiting", "waiting", "People waiting on you", "asks-me"),
        _kind("waiting_new", "waiting", "  from people you never wrote to", "asks-me"),
        _kind("left_out", "waiting", "Left out of those two lists", "dealt-with", "asks-nothing"),
        # A scam can come from a machine or a person, so it says nothing about these two.
        _kind(
            "person", "mail", "Written by a person",
            "person", "account-by-person", "purchase-by-person", also_open="scam",
        ),
        _kind(
            "bulk", "mail", "Sent to many or by a machine",
            "automatic", "account", "purchase", also_open="scam",
        ),
        _kind("account", "mail", "About an account", "account", "account-by-person"),
        _kind("purchase", "mail", "A purchase or a bill", "purchase", "purchase-by-person"),
        _kind("organisations", "organisation", "Organisations with your address", "account", "address"),
        _kind("has_account", "organisation", "  where you have an account", "account"),
        _kind("never_opened", "newsletter", "Newsletters you never open", "never"),
        _kind("risky", "sender", "Senders that look risky", "scam"),
        _kind("new_address", "sender", "New addresses for a known name", "genuine"),
        _kind("ai_text", "ai-text", "Orders to an AI", "orders"),
        _kind("breaches", "breach", "Known breaches", "same"),
    )
}  # fmt: skip
# The random sample that shows what the rules miss. No finding, so not one of KINDS.
RECEIVED = "received"
# What each kind is counted in besides its own sample: a sample of everything asked about.
_WHOLE = {
    "person": RECEIVED,
    "bulk": RECEIVED,
    "account": RECEIVED,
    "purchase": RECEIVED,
    "has_account": "organisations",
}


# --- What can be asked --------------------------------------------------------------

# (question, item): the answer.
Answers = dict[tuple[str, str], str]


@dataclass(frozen=True)
class Item:
    """One thing to ask about."""

    key: str  # from the email: it names the item in a kept folder, and is never reported
    message_id: int  # the row id of the email to show
    rules: Mapping[str, str]  # each kind that holds it, and the rule that put it there
    note: str = ""  # shown above the email. Outside text


@dataclass(frozen=True)
class Sheet:
    """The samples for one question."""

    question: Question
    found: Counter[str]  # how many of each kind there are, drawn or not
    items: dict[str, Item]  # everything drawn, by key
    samples: dict[str, dict[str, int]]  # for each kind: the items, and the step each joins at

    def kinds(self) -> list[str]:
        return [name for name, kind in KINDS.items() if kind.question == self.question.name]

    def to_ask(self, step: int, answers: Answers, seed: str) -> list[Item]:
        """What is drawn by this step and not answered. Within a step the order is random,
        so it doesn't say what each item is there for."""
        joins = self._first_steps()
        left = [k for k, at in joins.items() if at <= step and (self.question.name, k) not in answers]
        return [self.items[k] for k in sorted(left, key=lambda k: (joins[k], _place(seed, "show", k)))]

    def _first_steps(self) -> dict[str, int]:
        joins: dict[str, int] = {}
        for sample in self.samples.values():
            for key, step in sample.items():
                joins[key] = min(step, joins.get(key, step))
        return joins

    def whole_steps(self, answers: Answers) -> int:
        """How many steps are answered in full."""
        unanswered = [
            step
            for key, step in self._first_steps().items()
            if (self.question.name, key) not in answers
        ]
        return min(unanswered) - 1 if unanswered else STEPS

    def answered(self, kind: str, answers: Answers) -> list[tuple[Item, str]]:
        """One kind's sample, as far as whole steps go, with the answers."""
        done = self.whole_steps(answers)
        return [
            (self.items[key], answers[(self.question.name, key)])
            for key, step in self.samples.get(kind, {}).items()
            if step <= done
        ]


def _sheet(question: Question, items: list[Item], seed: str) -> Sheet:
    """Draw the samples: number the items of each kind in one random order."""
    found: Counter[str] = Counter()
    drawn: dict[str, Item] = {}
    samples: dict[str, dict[str, int]] = defaultdict(dict)
    for item in sorted(items, key=lambda item: _place(seed, "draw", item.key)):
        joins = {}
        for kind in item.rules:
            found[kind] += 1
            per_step = RANDOM_PER_STEP if kind == RECEIVED else 1
            joins[kind] = ceil(found[kind] / per_step)
        for kind, step in joins.items():
            # An item in the sample of everything is a fair draw of its own kind as well.
            step = min(step, joins.get(_WHOLE.get(kind, ""), step))
            if step <= STEPS:
                samples[kind][item.key] = step
                drawn[item.key] = item
    return Sheet(question, found, drawn, dict(samples))


def _place(seed: str, *parts: str) -> str:
    return sha256("\0".join([seed, *parts]).encode()).hexdigest()


def sheets(store: InboxStore, seed: str, now: datetime | None = None) -> list[Sheet]:
    """Everything that can be asked about a mailbox. Its signals have to be up to date."""
    now = now or datetime.now(UTC)
    keys: dict[int, str] = {}
    mail: dict[str, Item] = {}
    ai_text = []
    columns = ("message_id", "from_addr", "date_raw", "subject")
    for row, s in zip(store.iter_messages(columns), store.iter_signals(), strict=True):
        key = keys[row["id"]] = message_key(*(row[name] for name in columns))
        if s["sender"] == "owner":
            continue
        rules = {RECEIVED: s["sender"]}
        if s["sender"] in ("person", "bulk"):
            rules[s["sender"]] = s["sender_reasons"][0]
        if s["account"]:
            rules["purchase" if s["account"] == "purchase" else "account"] = s["account"]
        # The same email twice in one file is asked about once.
        mail.setdefault(key, Item(key, row["id"], rules))
        if s["ai_text"]:
            ai_text.append(Item(key, row["id"], {"ai_text": s["ai_text"][0]}))

    listed = waiting.people_waiting(store, now)
    asked = [
        Item(keys[w.message_id], w.message_id, {"waiting" if w.known else "waiting_new": w.rule})
        for w in listed
    ]
    asked += [
        Item(keys[left.message_id], left.message_id, {"left_out": "known" if left.known else "new"})
        for left in waiting.left_out(store, listed, now)
    ]
    found = organisations(store, now)
    companies = [
        Item(
            o.domain,
            o.message_id,
            {"organisations": o.evidence[0]} | ({"has_account": o.evidence[0]} if o.has_account else {}),
            f"{o.name or o.domain}, {o.domain}. Emails from them: {o.messages:,}",
        )
        for o in found
    ]
    lists = [
        Item(
            m.list_id if m.discussion else m.address,
            m.message_id,
            {"never_opened": "unread"},
            f"{m.name or m.address}, {m.address}. Emails from them: {m.messages:,}",
        )
        for m in never_opened(mailing_lists(store, now))
    ]
    senders = [
        Item(
            r.from_addr,
            r.message_id,
            {"new_address" if r.only_new_address else "risky": r.reasons[0]},
            f"{r.from_addr} resembles {r.imitates}" if r.imitates else "",
        )
        for r in risky_senders(store, now)
    ]
    breaches = [
        Item(
            m.breach.name,
            m.organisation.message_id,
            {"breaches": "domain"},
            f"{m.breach.title}, {m.breach.domain}, was breached around {m.breach.breached}. "
            f"You get mail from {m.organisation.domain}",
        )
        for m in find_breaches(store, found, now)
    ]
    groups = {
        "waiting": asked,
        "mail": list(mail.values()),
        "organisation": companies,
        "newsletter": lists,
        "sender": senders,
        "ai-text": ai_text,
        "breach": breaches,
    }
    return [_sheet(QUESTIONS[name], items, seed) for name, items in groups.items()]


# --- Counting the answers -----------------------------------------------------------


def wilson(hits: int, total: int, z: float = 1.959964) -> list[float] | None:
    """The 95% Wilson interval of a proportion."""
    if not total:
        return None
    p, zz = hits / total, z * z
    middle = (p + zz / (2 * total)) / (1 + zz / total)
    half = z * ((p * (1 - p) / total + zz / (4 * total * total)) ** 0.5) / (1 + zz / total)
    # At 0 and at `total` the formula gives 0 and 1 up to rounding error.
    low = 0.0 if hits == 0 else middle - half
    high = 1.0 if hits == total else middle + half
    return [low, high]


def _table(marks: Iterable[tuple[str, str]]) -> dict[str, dict[str, int]]:
    """Counts of (rule, answer) pairs."""
    found: dict[str, Counter[str]] = defaultdict(Counter)
    for rule, answer in marks:
        found[rule][answer] += 1
    return {rule: dict(sorted(counts.items())) for rule, counts in sorted(found.items())}


def _share(hits: int, total: int) -> dict[str, Any]:
    interval = wilson(hits, total)
    return {
        "share": round(hits / total, 4) if total else None,
        "interval_95": [round(v, 4) for v in interval] if interval else None,
    }


def report(found: list[Sheet], answers: Answers) -> dict[str, Any]:
    """The counts, over every whole step that has been answered."""
    results: dict[str, Any] = {}
    for sheet in found:
        for name in sheet.kinds():
            kind = KINDS[name]
            marks = sheet.answered(name, answers)
            right = sum(answer in kind.right for _, answer in marks)
            settled = sum(answer not in kind.open for _, answer in marks)
            results[name] = {
                "found": sheet.found[name],
                "asked": len(marks),
                "settled": settled,
                "right": right,
                **_share(right, settled),
                "answers": _table((item.rules[name], answer) for item, answer in marks),
            }
    mail = next(sheet for sheet in found if sheet.question.name == "mail")
    sample = mail.answered(RECEIVED, answers)
    for name in mail.kinds():
        there = [item for item, answer in sample if answer in KINDS[name].right]
        caught = sum(name in item.rules for item in there)
        results[name]["recall"] = {"there": len(there), "found": caught, **_share(caught, len(there))}
    results["waiting"]["recall"] = _recall_of_the_lists(results)
    return {
        "results": results,
        "random_sample": {
            "of": mail.found[RECEIVED],
            "asked": len(sample),
            "by_sender_rule": _table((_sender_rule(item), answer) for item, answer in sample),
            "by_account_rule": _table(
                (item.rules.get("account") or item.rules.get("purchase") or "none", answer)
                for item, answer in sample
            ),
        },
    }


def _sender_rule(item: Item) -> str:
    sender = item.rules[RECEIVED]
    return f"{sender}: {item.rules[sender]}" if sender in item.rules else sender


def _recall_of_the_lists(results: Mapping[str, Any]) -> dict[str, Any]:
    """How much of what waits is on one of the two lists, scaled from the three samples.
    The range takes the end of each sample's interval that is worst for it."""
    parts = [results[name] for name in ("waiting", "waiting_new", "left_out")]
    if any(part["found"] and not part["settled"] for part in parts):
        return {"share": None, "interval_95": None}

    def total(some: Iterable[Any], end: int | None) -> float:
        return sum(
            p["found"] * (p["right"] / p["settled"] if end is None else p["interval_95"][end])
            for p in some
            if p["found"]
        )

    def share(end: int | None) -> float | None:
        listed = total(parts[:2], end)
        rest = parts[2]["found"] - total(parts[2:], end)
        return round(listed / (listed + rest), 4) if listed + rest else None

    low, high = share(0), share(1)
    return {
        "share": share(None),
        "interval_95": None if low is None or high is None else [low, high],
    }
