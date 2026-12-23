"""Measures the audit's list of people waiting on real mail, the Enron collection, and
writes the result to evidence/audit-public.json.

    python scripts/eval_audit_public.py report CORPORA --work WORK
    python scripts/eval_audit_public.py review CORPORA --work WORK

CORPORA and WORK are the folders scripts/eval_signals_public.py uses; the mailboxes it
built in WORK are read again. Nothing here downloads anything or reaches the network.

The collection's owners are split in two by a hash of their name. The rules were written
on the mail of one half. Finds from the other half were read in three rounds: rounds 1
and 2 led to changes in the rules, and round 3 holds finds nobody had read, drawn after
the last change. evidence/audit-public-labels.csv has the verdicts by the SHA-256 of the
message, and RUBRIC below says how they were given. `review` writes the finds that would
come next in the draw, without a verdict, to WORK for reading.

No text, name or address from the collection goes into evidence/: only counts and hashes.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import sys
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quietpost.audit import waiting as w
from quietpost.audit.footprint import organisations
from quietpost.audit.risky import risky_senders
from quietpost.audit.threads import conversations
from quietpost.inbox import signals as sig
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.store import InboxStore
from scripts.eval_audit import _version
from scripts.eval_signals_public import Box, _round, boxes, wilson

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "evidence" / "audit-public.json"
DEFAULT_LABELS = ROOT / "evidence" / "audit-public-labels.csv"
SEED = "r1-5"
# The round that tests the rules as they are, per question. The finds from new senders and
# the messages left out were read before the last changes, so nothing tests those.
TEST_ROUND = {"waiting": 3, "organisation": 1}
RUBRIC = {
    "waiting": "right: in this message the sender asks the owner, alone or with a few others, "
    "for an answer or for something to be done. wrong: it asks for nothing (a courtesy, a joke, "
    "a rhetorical question, a notice to many people), or it asks someone else. Whether the "
    "owner answered outside the mailbox can't be seen.",
    "waiting_new": "the same, for a sender the owner never wrote to.",
    "left_out": "the last message of a conversation, to the owner from someone they write to, "
    "that isn't on the list. right: it should be, by the same rule. wrong: it shouldn't.",
    "organisation": "right: an organisation, and not one of its people writing for themselves, "
    "sent this to the owner or runs the list it came through. wrong: anything else.",
}
JUDGED_BY = (
    "One reader, a language model that followed the rubric. No person has checked the verdicts."
)


@dataclass(frozen=True)
class Item:
    """One message that answers a question about the list."""

    question: str
    box: str  # an owner's name: used in WORK only
    row_id: int
    sha256: str
    place: str  # in the draw


def half(name: str) -> str:
    digest = hashlib.sha256(f"{SEED}:{name}".encode()).hexdigest()
    return "development" if int(digest, 16) % 2 == 0 else "test"


def _place(kind: str, *parts: object) -> str:
    return hashlib.sha256(":".join([SEED, kind, *map(str, parts)]).encode()).hexdigest()


def left_out(store: InboxStore, found: Iterable[w.Waiting], now: datetime) -> list[int]:
    """The last messages of conversations that come from someone the owner writes to, are
    to the owner, and aren't on the list."""
    rows, owner = w._rows(store, now)
    by_id = {row.mail.id: row for row in rows}
    listed = {f.message_id for f in found}
    newest = max((r.mail.when for r in rows if r.mail.when), default=None)
    kept = []
    for conversation in conversations(row.mail for row in rows):
        last = w._last_word([by_id[m.id] for m in conversation])
        when = last.mail.when if last else None
        if last is None or newest is None or when is None or when < newest - w.MAX_AGE:
            continue
        if last.known and owner & set(last.to) and last.mail.id not in listed:
            kept.append(last.mail.id)
    return kept


# A mailbox's name, its messages, what the audit found, and how many senders look risky and
# how many are known names on new addresses.
Processed = tuple[str, int, list[Item], tuple[int, int]]


def _process(job: tuple[Box, str]) -> Processed:
    box, work = job
    hashes = {entry.offset: entry.sha256 for entry in box.entries}
    now = datetime.now(UTC)
    items = []
    with InboxStore(Path(work) / f"{box.name}.db") as store:
        import_mbox(store, box.path)
        if any(s["version"] != sig.VERSION for s in store.iter_signals()) or not list(
            store.db.execute("SELECT 1 FROM signals LIMIT 1")
        ):
            sig.refresh_signals(store)
        offsets = {r["id"]: r["source_offset"] for r in store.iter_messages(("source_offset",))}

        def add(question: str, row_id: int, place: str) -> None:
            sha = hashes[offsets[row_id]]
            items.append(Item(question, box.name, row_id, sha, place))

        found = w.people_waiting(store, now)
        for f in found:
            question = "waiting" if f.known else "waiting_new"
            add(question, f.message_id, _place("wait", box.name, offsets[f.message_id]))
        for row_id in left_out(store, found, now):
            add("left_out", row_id, _place("miss", box.name, offsets[row_id]))
        for o in organisations(store, now):
            add("organisation", o.message_id, _place("org", box.name, o.domain))
        risky = risky_senders(store, now)
        new_addresses = sum(r.only_new_address for r in risky)
        return box.name, store.message_count(), items, (len(risky) - new_addresses, new_addresses)


def process(found: list[Box], work: Path, jobs: int) -> list[Processed]:
    tasks = [(box, str(work)) for box in sorted(found, key=lambda b: -len(b.entries))]
    if jobs <= 1:
        return [_process(task) for task in tasks]
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(_process, tasks))


Labels = dict[tuple[str, str], tuple[str, int]]  # (question, SHA-256): (verdict, round)


def read_labels(path: Path) -> Labels:
    found: Labels = {}
    if not path.exists():
        return found
    with open(path, encoding="utf-8", newline="") as stream:
        for line in csv.DictReader(stream):
            if line["question"] not in RUBRIC or line["verdict"] not in ("right", "wrong"):
                raise ValueError(f"not a verdict: {line}")
            found[(line["question"], line["sha256"])] = (line["verdict"], int(line["round"]))
    return found


def judged(items: list[Item], labels: Labels, question: str) -> dict[str, Any]:
    """The verdicts on a question's messages, and how many of those the rules find now."""
    now = {item.sha256 for item in items if item.question == question}
    rounds = {}
    for turn in sorted({r for (q, _), (_, r) in labels.items() if q == question}):
        verdicts = {
            sha: verdict for (q, sha), (verdict, r) in labels.items() if q == question and r == turn
        }
        kept = {sha: v for sha, v in verdicts.items() if sha in now}
        right = sum(v == "right" for v in kept.values())
        rounds[str(turn)] = {
            "read": len(verdicts),
            "right_when_read": sum(v == "right" for v in verdicts.values()),
            "found_by_these_rules": len(kept),
            "right": right,
            "share_right": _round(right / len(kept)) if kept else None,
            "interval_95": _round(wilson(right, len(kept))),
            "tests_these_rules": turn == TEST_ROUND.get(question),
        }
    return rounds


def _spread(counts: list[int]) -> dict[str, int]:
    return {"total": sum(counts), "in_mailboxes": sum(map(bool, counts)), "most": max(counts)}


def report(processed: list[Processed], labels: Labels) -> dict[str, Any]:
    halves: dict[str, Any] = {}
    for name in ("development", "test"):
        chosen = [p for p in processed if half(p[0]) == name]
        counts = Counter(item.question for p in chosen for item in p[2])
        halves[name] = {
            "mailboxes": len(chosen),
            "messages": sum(p[1] for p in chosen),
            "found": dict(sorted(counts.items())),
        }
    items = [item for p in processed if half(p[0]) == "test" for item in p[2]]
    questions = {q: judged(items, labels, q) for q in RUBRIC}
    found = halves["test"]["found"]
    precision = questions["waiting"].get("3", {})
    missed = questions["left_out"].get("2", {})
    recall = None
    if precision.get("right") and missed:
        on = found["waiting"]
        off = found["left_out"]
        misses, read = missed["right_when_read"], missed["read"]

        def share(right: float, miss: float) -> float:
            return float(right * on / (right * on + miss * off))

        low_p, high_p = precision["interval_95"]
        low_m, high_m = wilson(misses, read) or [0.0, 1.0]
        recall = {
            "estimate": _round(share(precision["share_right"], misses / read)),
            "range": _round([share(low_p, high_m), share(high_p, low_m)]),
            "how": "right finds against right finds plus the asks among the messages left out, "
            "each scaled from its sample; the range takes both intervals at their worst. One of "
            "the asks left out led to a fix and is on the list now, so this errs low",
        }
    return {
        "what": "The audit's list of people waiting, and its organisations, on the mailboxes of "
        "the Enron collection.",
        "command": "python scripts/eval_audit_public.py report CORPORA --work WORK",
        "date": datetime.now(UTC).date().isoformat(),
        "quietpost": _version(),
        "waiting_version": w.VERSION,
        "signals_version": sig.VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "rubric": RUBRIC,
        "judged_by": JUDGED_BY,
        "limits": "Office mail from 1999 to 2002, without threads, list headers or sender "
        "checks. The waiting rules join replies by subject here, which Gmail's export "
        "doesn't need.",
        "halves": halves,
        "read": questions,
        "waiting_recall": recall,
        "risky": {
            "what": "How many senders the audit calls risky, and how many are a known name on a "
            "new address, over all the mailboxes. Nobody has read these",
            "mailboxes": len(processed),
            "senders": _spread([p[3][0] for p in processed]),
            "new_addresses": _spread([p[3][1] for p in processed]),
        },
    }


def write_review(
    processed: list[Processed], work: Path, labels: Labels, size: int
) -> dict[str, int]:
    """Write the next `size` unread messages of each question to WORK/review-audit."""
    folder = work / "review-audit"
    folder.mkdir(exist_ok=True)
    counts = {}
    for question in RUBRIC:
        items = sorted(
            (i for p in processed if half(p[0]) == "test" for i in p[2] if i.question == question),
            key=lambda i: i.place,
        )
        unread = [i for i in items if (question, i.sha256) not in labels][:size]
        with open(folder / f"{question}.jsonl", "w", encoding="utf-8") as out:
            for item in unread:
                with InboxStore(work / f"{item.box}.db") as store:
                    message = store.get_message(item.row_id)
                assert message is not None
                shown = {k: message[k] for k in ("from_name", "from_addr", "subject", "text")}
                shown |= {"to": message["to_addrs"][:5], "sha256": item.sha256}
                out.write(json.dumps(shown, ensure_ascii=False) + "\n")
        counts[question] = len(unread)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=("report", "review"))
    parser.add_argument("corpora", type=Path)
    parser.add_argument("--work", type=Path, required=True, help="where the mailboxes are built")
    parser.add_argument("--jobs", type=int, default=max(1, min(8, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--labels", type=Path, default=DEFAULT_LABELS)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--size", type=int, default=100, help="messages per question to review")
    parser.add_argument("--no-write", action="store_true", help="print only")
    args = parser.parse_args(argv)
    args.work.mkdir(parents=True, exist_ok=True)
    processed = process(boxes(args.corpora, args.work, ["enron"], args.jobs), args.work, args.jobs)
    labels = read_labels(args.labels)
    if args.command == "review":
        print(write_review(processed, args.work, labels, args.size))
        return 0
    document = report(processed, labels)
    print(json.dumps({k: document[k] for k in ("halves", "read", "waiting_recall", "risky")}, indent=1))
    if not args.no_write:
        args.out.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
