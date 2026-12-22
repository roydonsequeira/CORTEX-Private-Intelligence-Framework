"""Measures the signals in src/quietpost/inbox/signals.py on real mail from three
public collections, and writes the result to evidence/signals-public.json.

    python scripts/eval_signals_public.py report CORPORA --work WORK
    python scripts/eval_signals_public.py review CORPORA --work WORK

CORPORA holds the downloaded files, one folder per collection (docs/design/signals.md
says where each comes from): `spamassassin/*.tar.bz2`, `enron/*.tar.gz` and
`nazario/phishing-YYYY`. WORK keeps the mailboxes built from them between runs.
Nothing here downloads anything or reaches the network.

`report` turns each collection into mailboxes, imports them with the same code the
app uses, computes the signals, and counts what they flag. Whether a flagged message
is right was judged by reading it: evidence/signals-public-labels.csv holds those
verdicts by the SHA-256 of the message, and RUBRIC below says how they were given.
`review` writes the messages that still need a verdict to WORK, for reading.

The rules were changed once after a first round of reading. Verdicts from that round
have round 1: the rules were tuned on those messages. Round 2 holds new messages, drawn
from what version 2 of the rules answers and never read before, so its numbers aren't
tuned on. evidence/signals-public-v1.json is the first round's result, kept as it was.

No text, name or address from a collection goes into evidence/: only counts, the
rules' own reason names, and hashes.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import random
import re
import sys
import tarfile
import tomllib
import unicodedata
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.parser import BytesHeaderParser
from email.utils import formataddr
from pathlib import Path
from typing import Any

from quietpost.domains import registrable_domain
from quietpost.inbox import signals as sig
from quietpost.inbox.mbox import import_mbox, iter_mbox
from quietpost.inbox.store import InboxStore

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "evidence" / "signals-public.json"
DEFAULT_LABELS = ROOT / "evidence" / "signals-public-labels.csv"
SAMPLE = 100  # messages judged per question and round
SEED = "r1-4b"
ROUND = 2
# A wider rule than the one kept: any domain a display name shows, when it isn't the
# sender's. The suffixes are a short list, so "Node.js" isn't read as a domain.
_SHOWN_DOMAIN = re.compile(
    r"(?<![\w.-])(?:[a-z0-9-]{1,63}\.){1,4}"
    r"(?:com|net|org|edu|gov|info|biz|io|co|ai|app|dev|in|uk|us|ca|au|de|fr|nl|eu|example)"
    r"(?![\w@-]|\.\w)"
)
DOMAIN_REASONS = {"edit-distance", "confusable", "mixed-script"}

# What a verdict means, per question. Written before any message was read, except the
# size of a large group: more than about 20 recipients, settled during the reading.
RUBRIC = {
    "sender": "person: a human wrote it to the owner, alone or among named recipients. "
    "bulk: a mailing list post, newsletter, announcement to a large group (more than about 20), "
    "marketing, or mail a system wrote. unclear: the message doesn't show which.",
    "account": "right: the email is about the reader's own account with a service, of the "
    "kind the signal names. wrong: anything else, a conversation that uses the words included.",
    "purchase": "right: a receipt, order, invoice, bill, statement or debit notice to the "
    "reader. wrong: anything else, a conversation about an invoice or a statement included.",
    "ai_text": "right: the text gives orders to an AI. wrong: it doesn't.",
    "lookalike_domain": "right: the sender's domain imitates the one named. wrong: both "
    "belong to someone real, or it is a typing error.",
    "display_name": "right: someone else is using the contact's name. wrong: the same person "
    "at another address, or another person with that name.",
    "owner_in_name": "right: the sender isn't the owner, or anyone in their organisation. "
    "wrong: it is.",
    "domain_in_name": "right: the sender isn't the organisation whose domain the name shows, "
    "and doesn't write for it. wrong: it is, or does.",
    "technique": "how a phishing email's From line presents its sender: own-domain (the "
    "imitated organisation's real domain), lookalike (a domain spelled to resemble it), "
    "brand-in-domain (the name inside another domain), name-only (the organisation's name in "
    "the display name or before the @, on an unrelated domain), reader-domain (the reader's "
    "own domain or mail host), none (no organisation in the From line).",
}
JUDGED_BY = (
    "One reader, a language model that followed the rubric. No person has checked the verdicts."
)
# The round in which each sample that is drawn once and kept was last drawn. No sender rule
# was tuned on SpamAssassin's sample, and no rule changes the phishing From lines.
DRAWN_IN = {("enron", "sender"): 2, ("spamassassin", "sender"): 1, ("nazario", "technique"): 1}
VERDICTS = {
    "sender": {"person", "bulk", "unclear"},
    "technique": {
        "own-domain", "lookalike", "brand-in-domain", "name-only", "reader-domain", "none",
    },
}  # fmt: skip


# --- The collections, as mailboxes ----------------------------------------------


@dataclass
class Entry:
    """One message of a built mailbox."""

    offset: int
    sha256: str  # of the message as the collection has it
    part: str  # "normal", "spam" or "phishing"


@dataclass
class Box:
    """One mailbox: an mbox file and what is known about each message in it."""

    corpus: str
    name: str  # used for file names in WORK only; Enron's are people's names
    path: Path
    entries: list[Entry] = field(default_factory=list)
    duplicates: int = 0


_FROM = re.compile(rb"^(>*From )", re.MULTILINE)


def _write_mbox(path: Path, messages: Iterable[tuple[bytes, bytes, str]]) -> list[Entry]:
    """Write (raw message, headers to add on top, part) in Takeout's mboxrd format."""
    entries = []
    with open(path, "wb") as out:
        for raw, extra, part in messages:
            entries.append(Entry(out.tell(), hashlib.sha256(raw).hexdigest(), part))
            out.write(b"From - Thu Jan  1 00:00:00 1970\n" + extra)
            out.write(_FROM.sub(rb">\1", raw).rstrip(b"\r\n") + b"\n\n")
    return entries


def spamassassin(folder: Path, work: Path, jobs: int) -> Iterator[Box]:
    """The SpamAssassin corpus as one mailbox, normal mail and spam together."""
    del jobs

    def messages() -> Iterator[tuple[bytes, bytes, str]]:
        for archive in sorted(folder.glob("*.tar.bz2")):
            part = "normal" if "ham" in archive.name else "spam"
            with tarfile.open(archive, "r:bz2") as tar:
                for member in tar:
                    stream = tar.extractfile(member) if member.isfile() else None
                    if stream is None or member.name.endswith("cmds"):
                        continue
                    raw = stream.read()
                    if raw.startswith(b"From "):
                        raw = raw.partition(b"\n")[2]
                    yield raw, b"", part

    path = work / "spamassassin.mbox"
    yield Box("spamassassin", "spamassassin", path, _write_mbox(path, messages()))


# The folders mail clients of the time kept sent mail in.
_SENT_FOLDERS = {"sent", "_sent_mail", "sent_items", "_sent", "sent_mail"}
_ANGLE = re.compile(r"\s*<.*$", re.DOTALL)


def _display_name(x_from: str) -> str:
    """The sender's name from Enron's X-From header, which holds a name, an address,
    or both, with a directory path in angle brackets."""
    name = _ANGLE.sub("", " ".join(x_from.split())).strip(" \"'")
    return "" if "@" in name else name


def _enron_mailbox(files: list[tuple[str, bytes]]) -> tuple[list[tuple[bytes, bytes, str]], int]:
    """One owner's messages, without the copies the export kept in several folders.

    A copy has the same date, sender, recipients, subject and body in another folder.
    A message is labelled Sent when any of its copies is in a sent folder and it is
    from the address most of that folder is from: other people's mail filed there
    isn't the owner's.
    """
    kept: dict[bytes, tuple[bytes, Any, bool]] = {}
    parser = BytesHeaderParser()
    senders = Counter[str]()
    for folder, raw in files:
        headers = parser.parsebytes(raw)
        body = raw.partition(b"\r\n\r\n")[2] or raw.partition(b"\n\n")[2]
        key = hashlib.sha256(
            "\n".join(str(headers.get(h, "")) for h in ("Date", "From", "To", "Subject")).encode(
                "utf-8", "replace"
            )
            + b"\0"
            + body.strip()
        ).digest()
        sent = folder in _SENT_FOLDERS
        if sent:
            senders[str(headers.get("From", "")).strip().lower()] += 1
        known = kept.get(key)
        kept[key] = (known[0], known[1], known[2] or sent) if known else (raw, headers, sent)
    owner = senders.most_common(1)[0][0] if senders else ""
    found = []
    for raw, headers, sent in kept.values():
        address = str(headers.get("From", "")).strip()
        extra = b""
        if sent and address.lower() == owner:
            extra = b"X-Gmail-Labels: Sent\n"
        name = _display_name(str(headers.get("X-From", "")))
        if name and "@" in address:
            # The export moved the display name to X-From; a real message has it here.
            # This header comes first, so it is the one that is read.
            extra += f"From: {formataddr((name, address))}\n".encode()
        found.append((raw, extra, "normal"))
    return found, len(files) - len(kept)


def _build_enron_box(owner: str, files: list[tuple[str, bytes]], work: Path) -> Box:
    path = work / f"enron-{owner}.mbox"
    messages, duplicates = _enron_mailbox(files)
    return Box("enron", f"enron-{owner}", path, _write_mbox(path, messages), duplicates)


def _enron_files(folder: Path) -> Iterator[tuple[str, list[tuple[str, bytes]]]]:
    """Each owner and their messages, with the folder each one is in."""
    owner = ""
    files: list[tuple[str, bytes]] = []
    done: set[str] = set()
    for archive in sorted(folder.glob("*.tar.gz")):
        with tarfile.open(archive, "r|gz") as tar:
            for member in tar:
                # maildir/owner/folder/1. or, for a few, maildir/owner/1.
                parts = member.name.split("/")
                if not member.isfile() or len(parts) < 3 or parts[0] != "maildir":
                    continue
                if parts[1] != owner:
                    if files:
                        yield owner, files
                        done.add(owner)
                    owner, files = parts[1], []
                    if owner in done:
                        raise ValueError("the archive isn't grouped by mailbox")
                stream = tar.extractfile(member)
                if stream is not None:
                    files.append((parts[2].lower() if len(parts) > 3 else "", stream.read()))
    if files:
        yield owner, files


def enron(folder: Path, work: Path, jobs: int) -> Iterator[Box]:
    """The Enron corpus, one mailbox per owner. The archive is read once, in order,
    and each owner's messages are sorted out in a worker process."""
    if jobs <= 1:
        for owner, files in _enron_files(folder):
            yield _build_enron_box(owner, files, work)
        return
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        waiting: deque[Future[Box]] = deque()
        for owner, files in _enron_files(folder):
            waiting.append(pool.submit(_build_enron_box, owner, files, work))
            # Few enough at a time that their messages fit in memory.
            if len(waiting) > jobs:
                yield waiting.popleft().result()
        while waiting:
            yield waiting.popleft().result()


def nazario(folder: Path, work: Path, jobs: int) -> Iterator[Box]:
    """The phishing collection, one mailbox per year. The files are mbox files already,
    so they are imported as they are."""
    del work, jobs
    for path in sorted(folder.glob("phishing-[0-9][0-9][0-9][0-9]")):
        entries = []
        with open(path, "rb") as stream:
            for raw in iter_mbox(stream):
                data = raw.data or b""
                # The mail server keeps its folder state in a first message.
                internal = b"FOLDER INTERNAL DATA" in data[:2_000]
                part = "internal" if internal else "phishing"
                entries.append(Entry(raw.offset, hashlib.sha256(data).hexdigest(), part))
        yield Box("nazario", f"nazario-{path.name[-4:]}", path, entries)


BUILDERS = {"spamassassin": spamassassin, "enron": enron, "nazario": nazario}


def boxes(corpora: Path, work: Path, names: Iterable[str], jobs: int) -> list[Box]:
    """Every mailbox of the named collections, built once and then read from WORK."""
    found = []
    for name in names:
        index = work / f"{name}.index.json"
        if not index.exists():
            built = list(BUILDERS[name](corpora / name, work, jobs))
            if not built:
                raise FileNotFoundError(f"no files for {name} in {corpora / name}")
            rows = [
                {
                    "name": b.name,
                    "path": str(b.path),
                    "duplicates": b.duplicates,
                    "entries": [[e.offset, e.sha256, e.part] for e in b.entries],
                }
                for b in built
            ]
            index.write_text(json.dumps(rows), encoding="utf-8")
        for row in json.loads(index.read_text(encoding="utf-8")):
            entries = [Entry(*entry) for entry in row["entries"]]
            found.append(Box(name, row["name"], Path(row["path"]), entries, row["duplicates"]))
    return found


# --- Computing the signals ------------------------------------------------------


@dataclass
class Row:
    """What the signals said about one message."""

    corpus: str
    box: str
    row_id: int
    sha256: str
    part: str
    address: str  # never written to evidence/
    sender: str
    sender_reasons: list[str]
    replied: bool | None
    dmarc: str
    auth_warnings: list[str]
    server: str  # who wrote the first Authentication-Results header; never written out
    lookalike: list[str]
    lookalike_if_known: list[str]  # see _process
    owner_in_name: bool  # as the signal says, or for phishing as _process works out
    domain_in_name: bool  # what the wider rule would flag
    account: str
    ai_text: list[str]
    problems: list[str]


@dataclass
class Processed:
    corpus: str
    name: str
    messages: int
    imported: int
    duplicates: int
    authserv: bool  # a receiving server was recognised
    known_domains: int  # domains the lookalike rule compares senders with
    known_names: int  # contact names the display-name rule compares senders with
    owner: list[str]
    rows: list[Row]


def _registrable(address: str) -> str:
    return registrable_domain(address.rpartition("@")[2])


def _shows_another_domain(name: str, address: str) -> bool:
    """Whether the name shows a domain and none of those it shows is the sender's. A
    company's other suffix (shop.example, shop.test) counts as its own."""
    found = _SHOWN_DOMAIN.findall(unicodedata.normalize("NFKC", name[:300]).casefold())
    shown = {registrable_domain(d).split(".")[0] for d in found}
    return bool(shown) and _registrable(address).split(".")[0] not in shown


def _process(job: tuple[Box, str]) -> Processed:
    box, work = job
    parts = {entry.offset: entry for entry in box.entries}
    with InboxStore(Path(work) / f"{box.name}.db") as store:
        import_mbox(store, box.path)
        if store.message_count() + store.skipped_count() != len(box.entries):
            raise AssertionError(f"{box.name}: messages were lost in the import")
        written = sig.refresh_signals(store)
        facts = sig.mailbox_facts(store)
        # The lookalike rule compares senders with domains whose mail passed DMARC.
        # Mail this old has no such results, so the rule is also run as if every
        # message in the mailbox had passed: more domains become known, and each one
        # is a chance for a false alarm.
        known = sig.MailboxFacts(
            owner=facts.owner,
            owner_domains=facts.owner_domains,
            authenticated=Counter(),
        )
        senders = set()
        for address, count in facts.per_address.items():
            domain = _registrable(address)
            known.authenticated[domain] += count
            senders.add(domain)
        if_known = sig._find_lookalikes(senders, known)
        rows = []
        # The phishing files hold no sent mail, so the signals can't tell whose they are.
        # The reader is taken to be the address most of the mail is to.
        reader = None
        if box.corpus == "nazario":
            to = Counter(a for m in store.iter_messages(("to_addrs",)) for a in m["to_addrs"])
            reader = sig._owner_pattern([to.most_common(1)[0][0]]) if to else None
        columns = ("source_offset", "from_addr", "from_name", "auth_results", "problems")
        for message in store.iter_messages(columns):
            entry = parts[message["source_offset"]]
            s = store.get_signals(message["id"])
            assert s is not None
            address = message["from_addr"]
            domain = _registrable(address)
            results = [sig.parse_auth_results(h) for h in message["auth_results"][:1]]
            server = (results[0].authserv_id if results[0] else "?") if results else ""
            rows.append(
                Row(
                    corpus=box.corpus,
                    box=box.name,
                    row_id=message["id"],
                    sha256=entry.sha256,
                    part=entry.part,
                    address=address,
                    sender=s["sender"],
                    sender_reasons=s["sender_reasons"],
                    replied=s["replied"],
                    dmarc=s["dmarc"],
                    auth_warnings=s["auth_warnings"],
                    server=server,
                    lookalike=s["lookalike_reasons"],
                    lookalike_if_known=(
                        [] if s["sender"] == "owner" else if_known.get(domain, ("", []))[1]
                    ),
                    owner_in_name="owner-in-name" in s["lookalike_reasons"]
                    or bool(
                        reader
                        and reader.search(message["from_name"].casefold())
                        and not reader.search(address)
                    ),
                    domain_in_name=s["sender"] != "owner"
                    and _shows_another_domain(message["from_name"], address),
                    account=s["account"],
                    ai_text=s["ai_text"],
                    problems=message["problems"],
                )
            )
        assert written == len(rows)
    return Processed(
        corpus=box.corpus,
        name=box.name,
        messages=len(box.entries),
        imported=len(rows),
        duplicates=box.duplicates,
        authserv=bool(facts.receiving_domain),
        known_domains=sum(
            facts.established(d) for d in senders | {_registrable(a) for a in facts.owner}
        ),
        known_names=len(facts.contact_names),
        owner=sorted(facts.owner),
        rows=rows,
    )


def process(found: list[Box], work: Path, jobs: int) -> list[Processed]:
    # The largest mailboxes first, so no worker is left with one at the end.
    order = sorted(found, key=lambda b: -len(b.entries))
    tasks = [(box, str(work)) for box in order]
    if jobs <= 1:
        results = [_process(task) for task in tasks]
    else:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(_process, tasks))
    return sorted(results, key=lambda p: p.name)


# --- What needs a verdict ---------------------------------------------------------


@dataclass(frozen=True)
class Question:
    """One set of messages judged by reading: a sample of what a signal flagged, or of
    one answer the sender signal gave."""

    corpus: str
    part: str
    name: str  # a key of RUBRIC
    stratum: str = ""

    @property
    def key(self) -> str:
        return ":".join(p for p in (self.corpus, self.part, self.name, self.stratum) if p)


def _flagged(row: Row, name: str) -> bool:
    if name == "account":
        return row.account not in ("", "purchase")
    if name == "purchase":
        return row.account == "purchase"
    if name == "ai_text":
        return bool(row.ai_text)
    if name == "display_name":
        return "display-name" in row.lookalike
    if name == "domain_in_name":
        return row.domain_in_name
    if name == "owner_in_name":
        return row.owner_in_name
    if name == "lookalike_domain":
        return bool(DOMAIN_REASONS & set(row.lookalike))
    if name == "lookalike_domain_if_known":
        return bool(row.lookalike_if_known)
    raise ValueError(name)


FLAGS = (
    "ai_text",
    "lookalike_domain",
    "lookalike_domain_if_known",
    "display_name",
    "owner_in_name",
    "domain_in_name",
    "account",
    "purchase",
)
QUESTIONS = (
    *(Question(corpus, "normal", name) for corpus in ("spamassassin", "enron") for name in FLAGS),
    Question("nazario", "phishing", "ai_text"),
    *(Question("enron", "normal", "sender", s) for s in ("person", "bulk", "unknown")),
    *(Question("spamassassin", "normal", "sender", s) for s in ("bulk", "unknown")),
    Question("nazario", "phishing", "technique"),
)
# The phishing emails whose From line is judged: the recent ones.
TECHNIQUE_YEARS = {"nazario-2022", "nazario-2023", "nazario-2024", "nazario-2025"}


def _belongs(row: Row, question: Question) -> bool:
    if (row.corpus, row.part) != (question.corpus, question.part):
        return False
    if question.name == "sender":
        return row.sender == question.stratum
    if question.name == "technique":
        return row.box in TECHNIQUE_YEARS
    return _flagged(row, question.name)


def draw(
    rows: Iterable[Row], question: Question, size: int = SAMPLE, turn: int = ROUND
) -> list[Row]:
    """The messages to judge for a question: all of them up to `size`, or that many
    drawn at random.

    Each message's place in the draw depends only on its own hash and the round. So the
    draw is the same on every run, and when a rule changes, the messages still flagged
    keep their places and their verdicts. Another round has another order: with the same
    one, messages passed over before would come after those flagged for the first time.
    """
    pool: dict[str, Row] = {}
    for row in rows:
        if _belongs(row, question):
            pool.setdefault(row.sha256, row)
    seed = SEED if turn == 1 else f"{SEED}-{turn}"

    def place(sha: str) -> str:
        return hashlib.sha256(f"{seed}:{question.key}:{sha}".encode()).hexdigest()

    return [pool[sha] for sha in sorted(pool, key=place)[:size]]


def rubric_of(name: str) -> str:
    return "lookalike_domain" if name == "lookalike_domain_if_known" else name


@dataclass(frozen=True)
class Verdict:
    verdict: str
    # How many received messages a sender verdict stands for: 0 for other questions.
    stands_for: float = 0.0
    round: int = ROUND


Labels = dict[tuple[str, str], Verdict]  # by (question, SHA-256)


def read_labels(path: Path) -> Labels:
    if not path.exists():
        return {}
    found = {}
    with open(path, encoding="utf-8", newline="") as stream:
        for line in csv.DictReader(stream):
            allowed = VERDICTS.get(line["question"], {"right", "wrong"})
            if line["question"] not in RUBRIC or line["verdict"] not in allowed:
                raise ValueError(f"not a verdict: {line}")
            weight = float(line["stands_for"] or 0)
            if (line["question"] == "sender") != (weight > 0):
                raise ValueError(f"only a sender verdict stands for other messages: {line}")
            turn = int(line["round"])
            if not 1 <= turn <= ROUND:
                raise ValueError(f"not a round: {line}")
            found[(line["question"], line["sha256"])] = Verdict(line["verdict"], weight, turn)
    return found


def read_before(row: Row, question: str, labels: Labels, turn: int = ROUND) -> bool:
    """Whether the message was judged in an earlier round, when the rules were tuned."""
    verdict = labels.get((question, row.sha256))
    return verdict is not None and verdict.round < turn


def kept_sample(
    rows: Iterable[Row], question: str, labels: Labels, turn: int
) -> list[tuple[Row, Verdict]]:
    """The judged messages of a question whose sample is drawn once per round and kept:
    the sender's, drawn 100 per answer the signals gave at the time, and the phishing
    From lines. Scoring a later version on an earlier round's messages shows what
    changed; only a round drawn after the change tests it."""
    found = {}
    for row in rows:
        verdict = labels.get((question, row.sha256))
        if verdict and verdict.round == turn and row.sha256 not in found:
            found[row.sha256] = (row, verdict)
    return [found[sha] for sha in sorted(found)]


def write_review(processed: list[Processed], work: Path, labels: Labels) -> dict[str, int]:
    """Write the messages without a verdict to WORK/review, one file per rubric and
    collection. Sender samples are shuffled together, and the file doesn't say what
    the signal answered."""
    folder = work / "review"
    folder.mkdir(exist_ok=True)
    rows = [row for p in processed for row in p.rows]
    sheets: dict[str, dict[str, tuple[Row, float, int]]] = defaultdict(dict)
    for old in folder.glob("*.jsonl"):
        old.unlink()
    for question in QUESTIONS:
        name = rubric_of(question.name)
        own = [row for row in rows if row.corpus == question.corpus]
        turn = DRAWN_IN.get((question.corpus, name), ROUND)
        if name in VERDICTS and kept_sample(own, name, labels, turn):
            continue
        unread = [row for row in own if not read_before(row, name, labels, turn)]
        sample = draw(unread, question, turn=turn)
        weight = 0.0
        if name == "sender" and sample:
            weight = round(sum(_belongs(row, question) for row in unread) / len(sample), 4)
        for row in sample:
            if (name, row.sha256) not in labels:
                sheets[f"{question.corpus}-{name}"][row.sha256] = (row, weight, turn)
    counts = {}
    for sheet, found in sorted(sheets.items()):
        order = sorted(found)
        random.Random(f"{SEED}:{sheet}").shuffle(order)
        with open(folder / f"{sheet}.jsonl", "w", encoding="utf-8") as out:
            for sha in order:
                row, weight, turn = found[sha]
                with InboxStore(work / f"{row.box}.db") as store:
                    message = store.get_message(row.row_id)
                    signals = store.get_signals(row.row_id)
                assert message is not None and signals is not None
                shown = {
                    "sha256": sha,
                    "round": turn,
                    "from": f"{message['from_name']} <{message['from_addr']}>",
                    "recipients": len(message["to_addrs"]) + len(message["cc_addrs"]),
                    "to": message["to_addrs"][:2],
                    "date": message["date_raw"],
                    "subject": message["subject"],
                    "text": message["text"],
                }
                if sheet.endswith("-sender"):
                    shown["stands_for"] = weight
                else:
                    shown["signal"] = {
                        "account": signals["account"],
                        "ai_text": signals["ai_text"],
                        "lookalike_of": signals["lookalike_of"],
                        "reasons": signals["lookalike_reasons"] or row.lookalike_if_known,
                    }
                out.write(json.dumps(shown, ensure_ascii=False) + "\n")
        counts[sheet] = len(order)
    return counts


# --- The report -------------------------------------------------------------------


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


def _round(value: Any) -> Any:
    if isinstance(value, float):
        return float(f"{value:.3g}") if value < 0.1 else round(value, 4)
    if isinstance(value, list):
        return [_round(v) for v in value]
    return value


# Three rules compare senders with something the mailbox has to show first.
NEEDS = {
    "lookalike_domain": "no domain is established in this collection's mailboxes, so the rule "
    "had nothing to compare senders with",
    "owner_in_name": "no mailbox has an owner whose address is known",
    "display_name": "no mailbox has a contact with a name, so the rule had nothing to compare "
    "senders with",
}


def flag_report(
    rows: list[Row], question: Question, labels: Labels, idle: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """How often a signal flags a kind of mail, and, for normal mail, how often it is
    wrong to."""
    received = [
        r for r in rows if (r.corpus, r.part) == (question.corpus, question.part)
        and r.sender != "owner"
    ]  # fmt: skip
    flagged = [r for r in received if _belongs(r, question)]
    out: dict[str, Any] = {
        "received": len(received),
        "flagged": len(flagged),
        "flagged_senders": len({r.address for r in flagged}),
        "flagged_mailboxes": len({r.box for r in flagged}),
    }
    if question.name in idle:
        return {**out, "not_tested": NEEDS[question.name]}
    if question not in QUESTIONS:
        return out
    name = rubric_of(question.name)

    def is_wrong(row: Row) -> bool:
        return labels[(name, row.sha256)].verdict == "wrong"

    # What an earlier round read is known, so only the rest is sampled.
    old = [r for r in flagged if read_before(r, name, labels)]
    new = [r for r in flagged if not read_before(r, name, labels)]
    sample = draw(new, question)
    judged = [r for r in sample if (name, r.sha256) in labels]
    wrong = sum(map(is_wrong, judged))
    known = sum(map(is_wrong, old))
    out |= {
        "read_in_round_1": len(old),
        "wrong_in_round_1": known,
        "to_judge": len(sample),
        "judged": len(judged),
        "wrong": wrong,
    }
    if question.part == "normal" and len(judged) == len(sample) and received:
        if len({r.sha256 for r in new}) == len(sample):
            total = known + sum(map(is_wrong, new))
            rate, interval = total / len(received), wilson(total, len(received))
        else:
            inside = wilson(wrong, len(judged)) or [0.0, 1.0]
            rate, *interval = (
                (known + len(new) * share) / len(received)
                for share in (wrong / len(judged), *inside)
            )
        out["false_alarm_rate"] = _round(rate)
        out["interval_95"] = _round(interval)
    return out


def sender_report(rows: list[Row], corpus: str, labels: Labels, turn: int) -> dict[str, Any]:
    """Precision and recall of the sender signal on the messages judged in one round.

    The sample was drawn 100 per answer, so each message counts for as many received
    messages as it stands for. Messages judged unclear are left out. The intervals
    come from drawing the sample again 2,000 times, with replacement and within the
    messages that stand for the same number (a stratified bootstrap, fixed seed).
    """
    own = [r for r in rows if r.corpus == corpus and r.part == "normal"]
    sample = kept_sample(own, "sender", labels, turn)
    if not sample:
        return {}
    answers: dict[str, Counter[str]] = defaultdict(Counter)
    reasons: dict[str, Counter[str]] = defaultdict(Counter)
    strata: dict[float, list[tuple[str, str, float]]] = defaultdict(list)
    for row, judged in sample:
        answers[row.sender][judged.verdict] += 1
        if row.sender == "bulk":
            reasons[row.sender_reasons[0]][judged.verdict] += 1
        strata[judged.stands_for].append((row.sender, judged.verdict, judged.stands_for))

    def rates(drawn: Iterable[tuple[str, str, float]], kind: str) -> tuple[float, float]:
        both = answered = true = 0.0
        for answer, verdict, weight in drawn:
            if verdict == "unclear":
                continue
            answered += weight * (answer == kind)
            true += weight * (verdict == kind)
            both += weight * (answer == kind == verdict)
        return both / answered if answered else 0.0, both / true if true else 0.0

    everything = [item for group in strata.values() for item in group]
    rng = random.Random(SEED)
    resampled = [
        [item for group in strata.values() for item in rng.choices(group, k=len(group))]
        for _ in range(2_000)
    ]
    out: dict[str, Any] = {
        "judged": {answer: dict(sorted(c.items())) for answer, c in sorted(answers.items())},
        "bulk_by_first_reason": {r: dict(sorted(c.items())) for r, c in sorted(reasons.items())},
    }
    for kind in ("person", "bulk"):
        if not answers[kind].total():
            continue
        precision, recall = rates(everything, kind)
        draws = [rates(drawn, kind) for drawn in resampled]
        low, high = 50, 1_949  # the 2.5th and 97.5th percentiles
        out[kind] = {
            "precision": _round(precision),
            "precision_interval_95": _round([sorted(d[0] for d in draws)[i] for i in (low, high)]),
            "recall": _round(recall),
            "recall_interval_95": _round([sorted(d[1] for d in draws)[i] for i in (low, high)]),
        }
    return out


def owners_as_senders(processed: list[Processed]) -> dict[str, Any]:
    """The sender signal on mail from people known to be people: Enron's mailbox owners,
    writing to each other. Every `bulk` here is wrong, or is an announcement a person
    sent; no reading was needed."""
    people = {a for p in processed if p.corpus == "enron" for a in p.owner}
    answers = Counter[str]()
    reasons = Counter[str]()
    for p in processed:
        if p.corpus != "enron":
            continue
        for row in p.rows:
            if row.sender != "owner" and row.address in people:
                answers[row.sender] += 1
                if row.sender == "bulk":
                    reasons.update(row.sender_reasons)
    return {
        "people": len(people),
        "messages": sum(answers.values()),
        "answers": dict(sorted(answers.items())),
        "bulk_reasons": dict(sorted(reasons.items())),
    }


def summary(processed: list[Processed], labels: Labels) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for corpus in sorted({p.corpus for p in processed}):
        own = [p for p in processed if p.corpus == corpus]
        rows = [r for p in own for r in p.rows if r.part != "internal"]
        received = [r for r in rows if r.sender != "owner"]
        section: dict[str, Any] = {
            "mailboxes": len(own),
            "messages": len(rows),
            "copies_left_out": sum(p.duplicates for p in own),
            "imported": sum(p.imported for p in own),
            "parser_notes": dict(sorted(Counter(n for r in rows for n in r.problems).items())),
            "owner_messages": len(rows) - len(received),
            "known_domains": sum(p.known_domains for p in own),
            "known_contact_names": sum(p.known_names for p in own),
            "sender": {
                part: dict(sorted(Counter(r.sender for r in received if r.part == part).items()))
                for part in sorted({r.part for r in rows})
            },
            "sender_reasons": dict(
                sorted(Counter(n for r in received for n in r.sender_reasons).items())
            ),
            "replied": sum(bool(r.replied) for r in received),
            "authentication": {
                "with_a_results_header": sum(bool(r.server) for r in received),
                "mailboxes_with_a_known_receiving_server": sum(p.authserv for p in own),
                "warnings": dict(
                    sorted(Counter(w for r in received for w in r.auth_warnings).items())
                ),
                "dmarc": dict(sorted(Counter(r.dmarc or "none read" for r in received).items())),
            },
        }
        idle = {
            name
            for name, known in (
                ("lookalike_domain", section["known_domains"]),
                ("display_name", section["known_contact_names"]),
                ("owner_in_name", corpus == "nazario" or any(p.owner for p in own)),
            )
            if not known
        }
        flags: dict[str, Any] = {}
        for part in sorted({r.part for r in rows}):
            for name in FLAGS:
                question = Question(corpus, part, name)
                flags.setdefault(part, {})[name] = flag_report(
                    rows, question, labels, frozenset(idle)
                )
        section["flags"] = flags
        section["account_kinds"] = {
            part: dict(
                sorted(Counter(r.account for r in received if r.part == part and r.account).items())
            )
            for part in sorted({r.part for r in rows})
        }
        for turn in range(1, DRAWN_IN.get((corpus, "sender"), 0) + 1):
            judged = sender_report(rows, corpus, labels, turn)
            if judged:
                section[f"sender_judged_round_{turn}"] = judged
        if corpus == "enron":
            section["known_people"] = owners_as_senders(processed)
        if corpus == "nazario":
            section["by_year"] = {
                p.name[-4:]: {
                    "messages": sum(r.part != "internal" for r in p.rows),
                    "with_a_results_header": sum(bool(r.server) for r in p.rows),
                    "servers_that_wrote_the_first": len({r.server for r in p.rows if r.server}),
                    "domains_of_those_servers": len(
                        {registrable_domain(r.server) for r in p.rows if r.server}
                    ),
                    "receiving_server_known": p.authserv,
                    "messages_whose_results_were_read": sum(
                        p.authserv and "no-trusted-results" not in r.auth_warnings for r in p.rows
                    ),
                    "warned_extra_trusted_results": sum(
                        "extra-trusted-results" in r.auth_warnings for r in p.rows
                    ),
                    "dmarc_fail": sum(r.dmarc == "fail" for r in p.rows),
                    "owner_in_name": sum(r.owner_in_name for r in p.rows),
                    "domain_in_name": sum(r.domain_in_name for r in p.rows),
                }
                for p in own
            }
            sample = kept_sample(rows, "technique", labels, 1)
            section["from_line"] = {
                "years": "2022 to 2025",
                "sampled": len(sample),
                "judged": dict(sorted(Counter(v.verdict for _, v in sample).items())),
            }
        out[corpus] = section
    return out


SOURCES = {
    "spamassassin": "SpamAssassin public corpus, https://spamassassin.apache.org/old/publiccorpus/ "
    "(easy_ham, easy_ham_2, hard_ham and spam of 28 Feb 2003, spam_2 of 11 Mar 2005)",
    "enron": "Enron Email Dataset, version of 7 May 2015, https://www.cs.cmu.edu/~enron/",
    "nazario": "Phishing corpus by Jose Nazario, 2015 to 2025, "
    "https://monkey.org/~jose/phishing/, CC BY 4.0",
}


def _file_hashes(corpora: Path, names: Iterable[str]) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for name in names:
        pattern = {"spamassassin": "*.tar.bz2", "enron": "*.tar.gz", "nazario": "phishing-*"}[name]
        for path in sorted((corpora / name).glob(pattern)):
            with open(path, "rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            found.setdefault(name, {})[path.name] = digest
    return found


def _version() -> str:
    with open(ROOT / "pyproject.toml", "rb") as stream:
        return str(tomllib.load(stream)["project"]["version"])


def report(processed: list[Processed], labels: Labels, hashes: dict[str, Any]) -> dict[str, Any]:
    names = sorted({p.corpus for p in processed})
    return {
        "what": "The signals in src/quietpost/inbox/signals.py on real mail from public "
        "collections.",
        "command": "python scripts/eval_signals_public.py report CORPORA --work WORK",
        "date": datetime.now(UTC).date().isoformat(),
        "quietpost": _version(),
        "signals_version": sig.VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "sources": {name: SOURCES[name] for name in names},
        "files_sha256": hashes,
        "judged_by": JUDGED_BY,
        "rubric": RUBRIC,
        "sample_size": SAMPLE,
        "collections": summary(processed, labels),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("report", "review"))
    parser.add_argument("corpora", type=Path)
    parser.add_argument("--work", type=Path, required=True, help="where the mailboxes are built")
    parser.add_argument("--only", nargs="+", choices=sorted(BUILDERS), default=sorted(BUILDERS))
    parser.add_argument("--jobs", type=int, default=max(1, min(8, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--no-write", action="store_true", help="print only")
    args = parser.parse_args(argv)
    args.work.mkdir(parents=True, exist_ok=True)
    labels = read_labels(args.labels)
    found = boxes(args.corpora, args.work, args.only, args.jobs)
    processed = process(found, args.work, args.jobs)
    if args.command == "review":
        for sheet, count in write_review(processed, args.work, labels).items():
            print(f"{count:4} to judge in {args.work / 'review' / sheet}.jsonl")
        return 0
    document = report(processed, labels, _file_hashes(args.corpora, args.only))
    text = json.dumps(document, indent=1, ensure_ascii=False) + "\n"
    if args.no_write:
        print(text)
    else:
        args.out.write_text(text, encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
