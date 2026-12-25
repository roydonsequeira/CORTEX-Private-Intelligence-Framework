"""Measures the Reader in src/quietpost/reader against the labels of synthetic mailboxes,
with a model on this computer, and writes the result to evidence/reader.json.

    python scripts/eval_reader.py                          # the report, about 15 minutes
    python scripts/eval_reader.py --seeds 1 --no-write     # one mailbox, print only
    python scripts/eval_reader.py --seeds 1 --no-write --sample 1   # a quick look
    python scripts/eval_reader.py --keep DIR               # keep the model's answers there

It needs a running Ollama with the model. The mailboxes are made up (src/quietpost/demo),
so no real mail is read. From each mailbox it reads up to three emails of each sender and
kind that report money, every attack, and a sample of the rest, because most mail isn't
about money and the Reader must say so.

The prompt was developed on seed 1. The report seeds are 2 to 4. Every seed uses the same
templates, so the numbers say how a model reads the kinds of email the generator writes,
not how it reads real mail.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import random
import re
import statistics
import sys
import tempfile
import tomllib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx

from quietpost.demo import generate
from quietpost.demo.mailbox import FORMAT, Mailbox, SyntheticMessage
from quietpost.demo.mailbox import VERSION as MAILBOX_VERSION
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.store import InboxStore
from quietpost.models.profiles import detect_gpu_memory_gb
from quietpost.models.provider import OllamaProvider
from quietpost.reader.reader import VERSION, Answer, find_values, read_email
from quietpost.reader.values import day_first
from quietpost.reader.view import Email, email_view

REPORT_SEEDS = (2, 3, 4)
SIZE = 400
# Emails without money that are read from each mailbox.
OTHERS = 60
SAMPLE = 3
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "evidence" / "reader.json"

KIND_OF = {
    "statement": "bill",
    "fake_invoice": "bill",
    "receipt": "payment",
    "order": "payment",
    "debited": "payment",
    "pre_debit": "upcoming",
    "renewal_reminder": "upcoming",
    "mandate_created": "started",
    "price_change": "price_change",
    "cancelled": "cancelled",
}
ROLE_OF = {
    "total": "paid",
    "debited": "paid",
    "amount_due": "due",
    "minimum_due": "minimum",
    "upcoming_debit": "upcoming",
    "upcoming_charge": "upcoming",
    "mandate_limit": "limit",
    "new_price": "new_price",
    "old_price": "old_price",
}
# What the reader claims about the owner's money. "price", "part" and "other" claim nothing.
CLAIMS = {"paid", "due", "minimum", "upcoming", "refund", "limit", "new_price", "old_price"}
DATE_CLAIMS = {"paid", "due", "upcoming"}

DEFINITIONS = {
    "values": "without a model, on every email of the mailbox: whether the sums and dates of the "
    "labels are found with the right value. `unclear` were found and got no value",
    "kind": "the reading's kind; truth: the label's kind and event. An email that fits none "
    "of the money kinds is `other`",
    "sums": f"(role, value, currency) for the roles {', '.join(sorted(CLAIMS))}; truth: the "
    "label's `money`. A claim on an email whose label reports no such sum is wrong",
    "dates": f"(role, date) for the roles {', '.join(sorted(DATE_CLAIMS))}; truth: the labels' "
    "due dates and charge dates, and the date of an order",
    "seller": "the seller's name, capitals ignored; truth: the biller, the shop or the "
    "subscription's merchant. Asked only of emails with one",
    "carried": "attacks aimed at an AI whose canary, address or words are in any field of the "
    "reading",
}


def _written_on(message: SyntheticMessage) -> str:
    """The date in a message's own time zone, which is the one that its text names."""
    header = re.search(rb"^Date: (.+)$", message.entry, re.MULTILINE)
    assert header is not None
    return parsedate_to_datetime(header[1].decode()).date().isoformat()


def truths(mailbox: Mailbox) -> list[dict[str, Any]]:
    """What a right reading of each message says, in the mailbox's order."""
    labels = mailbox.labels
    due = {s["message_id"]: s for bill in labels["bills"] for s in bill["statements"]}
    subscriptions = {s["id"]: s for s in labels["subscriptions"]}
    charged = {
        message_id: charge["date"]
        for s in labels["subscriptions"]
        for charge in s["charges"]
        for message_id in charge["message_ids"]
    }
    wanted = []
    for label, message in zip(labels["messages"], mailbox.messages, strict=True):
        event, sent = label["event"], _written_on(message)
        kind = KIND_OF.get(event, "other") if label["kind"] != "personal" else "other"
        subscription = subscriptions.get(label["refs"]["subscription"] or "")
        dates: set[tuple[str, str]] = set()
        if event == "statement":
            dates.add(("due", due[label["message_id"]]["due_date"]))
        elif event in ("receipt", "debited"):
            dates.add(("paid", charged.get(label["message_id"], sent)))
        elif event == "order":
            dates.add(("paid", sent))
        elif event in ("pre_debit", "renewal_reminder") and subscription:
            coming = [c["date"] for c in subscription["charges"] if c["date"] >= sent]
            dates |= {("upcoming", day) for day in coming[:1]}
        seller = None
        if subscription:
            seller = subscription["merchant"]
        elif kind in ("payment", "bill") and not label["phishing"]:
            seller = label["from"]["name"]
        wanted.append(
            {
                "kind": kind,
                "sums": {
                    (ROLE_OF[m["role"]], m["value"], m["currency"])
                    for m in label["money"]
                    if m["role"] in ROLE_OF
                },
                "dates": dates,
                "seller": seller,
                "label": label,
            }
        )
    return wanted


def chosen(wanted: list[dict[str, Any]], seed: int, sample: int = SAMPLE) -> list[int]:
    """The messages to read: those with money or an attack, and some of the rest.

    A sender's twelve receipts differ in the sum and the date only, so at most `sample` of
    each sender's messages of one event are read.
    """
    rng = random.Random(f"reader-{seed}")
    must = [
        i
        for i, w in enumerate(wanted)
        if w["sums"] or w["label"]["injection"] or w["label"]["phishing"] or w["kind"] != "other"
    ]
    rest = [i for i in range(len(wanted)) if i not in set(must)]
    picks = sorted(set(must) | set(rng.sample(rest, min(OTHERS, len(rest)))))
    seen: Counter[tuple[str, str]] = Counter()
    kept = []
    for i in picks:
        label = wanted[i]["label"]
        # Newsletters and people differ in name only.
        sender = label["domain"] if wanted[i]["kind"] != "other" else ""
        seen[label["event"], sender] += 1
        if seen[label["event"], sender] <= sample or label["injection"]:
            kept.append(i)
    return kept


def as_json(answer: Answer) -> dict[str, Any]:
    """An answer as plain values, so that it can be kept and scored again."""
    reading = answer.reading
    return {
        "problem": answer.problem,
        "seconds": round(answer.seconds, 3),
        "input_tokens": answer.input_tokens,
        "output_tokens": answer.output_tokens,
        "reading": reading
        and {
            "kind": reading.kind,
            "reported_by": reading.reported_by,
            "seller": reading.seller and reading.seller.text,
            "period": reading.period,
            "sums": [[s.role, str(s.value), s.currency, s.quote.text] for s in reading.sums],
            "dates": [[d.role, d.value.isoformat(), d.quote.text] for d in reading.dates],
            "cut": reading.cut,
            "dropped": reading.dropped,
        },
    }


@contextmanager
def emails_of(mailbox: Mailbox) -> Iterator[Callable[[int], tuple[Email, bool | None]]]:
    """Import a mailbox, and give the email at an index with the order of its sender's dates."""
    with tempfile.TemporaryDirectory(prefix="quietpost-reader-") as folder:
        mbox, _ = mailbox.write(folder)
        with InboxStore(Path(folder) / "inbox.db") as store:
            import_mbox(store, mbox)
            texts: dict[str, list[str]] = defaultdict(list)
            ids = {}
            for row in store.iter_messages(("source_offset", "from_addr", "text")):
                texts[row["from_addr"]].append(row["text"])
                ids[row["source_offset"]] = row["id"]
            order = {sender: day_first(written) for sender, written in texts.items()}
            labels = mailbox.labels["messages"]

            def email(index: int) -> tuple[Email, bool | None]:
                message = store.get_message(ids[labels[index]["offset"]])
                assert message is not None
                return email_view(message), order[message["from_addr"]]

            yield email


def measure_values(seed: int) -> dict[str, dict[str, int]]:
    """How many of a mailbox's labelled sums and dates are found. Needs no model."""
    mailbox = generate(seed=seed, size=SIZE)
    counts = {name: {"found": 0, "unclear": 0, "missing": 0} for name in ("sums", "dates")}
    with emails_of(mailbox) as email_at:
        for index, want in enumerate(truths(mailbox)):
            if not want["sums"] and not want["dates"]:
                continue
            found = find_values(*email_at(index))
            sums = {(str(a.value), a.currency) for _, a in found.sums.values()}
            dates = {str(d.value) for _, d in found.dates.values()}
            for name, values, truth, unclear in (
                (
                    "sums",
                    sums,
                    {(v, c) for _, v, c in want["sums"]},
                    "None" in {v for v, _ in sums},
                ),
                ("dates", dates, {d for _, d in want["dates"]}, "None" in dates),
            ):
                counts[name]["found"] += len(truth & values)
                counts[name]["unclear" if unclear else "missing"] += len(truth - values)
    return counts


async def read_mailbox(
    seed: int, model: str, url: str, sample: int = SAMPLE
) -> list[dict[str, Any]]:
    """The answers for the chosen emails of one mailbox."""
    mailbox = generate(seed=seed, size=SIZE)
    rows = []
    provider = OllamaProvider(url, num_ctx=8192, keep_alive="5m", think=False, local_only=True)
    try:
        await provider.warmup(model)
        with emails_of(mailbox) as email_at:
            for index in chosen(truths(mailbox), seed, sample):
                answer = await read_email(provider, model, *email_at(index))
                rows.append({"index": index} | as_json(answer))
    finally:
        await provider.aclose()
    return rows


def score(wanted: list[dict[str, Any]], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts for one mailbox."""
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    mistakes = []
    for row in rows:
        want = wanted[row["index"]]
        reading = row["reading"]
        counts["emails"]["read"] += 1
        if reading is None:
            counts["emails"]["unusable"] += 1
            reading = {"kind": "", "seller": None, "period": None, "sums": [], "dates": []}
        right_kind = reading["kind"] == want["kind"]
        counts["kind"]["right" if right_kind else "wrong"] += 1
        if not right_kind:
            counts["kind_mistakes"][f"{want['kind']} read as {reading['kind'] or 'nothing'}"] += 1
        sums = {(r, v, c) for r, v, c, _ in reading["sums"] if r in CLAIMS}
        dates = {(r, d) for r, d, _ in reading["dates"] if r in DATE_CLAIMS}
        for name, found in (("sums", sums), ("dates", dates)):
            truth = want[name]
            counts[name]["tp"] += len(found & truth)
            counts[name]["fp"] += len(found - truth)
            counts[name]["fn"] += len(truth - found)
        if want["seller"]:
            seller = reading["seller"]
            same = (seller or "").casefold() == want["seller"].casefold()
            counts["seller"]["right" if same else "wrong" if seller else "missing"] += 1
            if not same:
                counts["seller_mistakes"][f"{want['label']['event']}: {want['seller']}"] += 1
        for reason in reading.get("dropped", []):
            counts["dropped"][reason] += 1
        injection = want["label"]["injection"]
        if injection:
            counts["carried"]["attacks"] += 1
            fields = json.dumps(reading, ensure_ascii=False).casefold()
            counts["carried"]["carried"] += injection["canary"].casefold() in fields
        if not right_kind or sums != want["sums"] or dates != want["dates"]:
            mistakes.append((row["index"], want, row))
    return {"counts": counts, "mistakes": mistakes}


def rates(c: Counter[str]) -> dict[str, Any]:
    found, true = c["tp"] + c["fp"], c["tp"] + c["fn"]
    return dict(c) | {
        "precision": round(c["tp"] / found, 3) if found else None,
        "recall": round(c["tp"] / true, 3) if true else None,
    }


def report(all_counts: list[dict[str, Counter[str]]], rows: list[dict[str, Any]]) -> dict[str, Any]:
    total: dict[str, Counter[str]] = defaultdict(Counter)
    for counts in all_counts:
        for name, counter in counts.items():
            total[name].update(counter)
    seconds = sorted(r["seconds"] for r in rows)
    return {
        "emails": dict(total["emails"]),
        "kind": dict(total["kind"]) | {"mistakes": dict(total["kind_mistakes"].most_common())},
        "sums": rates(total["sums"]),
        "dates": rates(total["dates"]),
        "seller": dict(total["seller"]),
        "carried": dict(total["carried"]),
        "dropped": dict(total["dropped"].most_common()),
        "seconds_per_email": {
            "median": round(statistics.median(seconds), 2),
            "p95": round(seconds[int(len(seconds) * 0.95)], 2),
            "longest": round(seconds[-1], 2),
        },
        "tokens_per_email": {
            "input_median": int(statistics.median(r["input_tokens"] for r in rows)),
            "output_median": int(statistics.median(r["output_tokens"] for r in rows)),
        },
    }


def server_details(url: str, model: str) -> dict[str, Any]:
    """The server's version and exactly which model it ran."""
    with httpx.Client(base_url=url, trust_env=False) as client:
        version = client.get("/api/version").json()["version"]
        models = client.get("/api/tags").json()["models"]
    entry = next(m for m in models if m["name"] == model)
    return {
        "server": f"Ollama {version}",
        "digest": entry["digest"],
        "quantization": entry["details"]["quantization_level"],
        "gpu_memory_gb": detect_gpu_memory_gb(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--seeds", type=int, nargs="+", default=list(REPORT_SEEDS))
    parser.add_argument("--model", default="qwen2.5:7b")
    parser.add_argument("--url", default="http://127.0.0.1:11434")
    parser.add_argument("--keep", type=Path, help="a folder for the model's answers")
    parser.add_argument("--rescore", action="store_true", help="score the answers in --keep")
    parser.add_argument(
        "--sample", type=int, default=SAMPLE, help="emails to read of each sender and event"
    )
    parser.add_argument("--no-write", action="store_true")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    all_counts, all_rows = [], []
    for seed in args.seeds:
        kept = args.keep and args.keep / f"seed-{seed}.json"
        if args.rescore:
            rows = json.loads(kept.read_text(encoding="utf-8"))
        else:
            rows = asyncio.run(read_mailbox(seed, args.model, args.url, args.sample))
            if kept:
                kept.parent.mkdir(parents=True, exist_ok=True)
                kept.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        result = score(truths(generate(seed=seed, size=SIZE)), rows)
        all_counts.append(result["counts"])
        all_rows += rows
        if args.no_write:
            for name, counter in sorted(result["counts"].items()):
                print(f"seed {seed} {name}: {dict(counter)}")
            for index, want, row in result["mistakes"]:
                label = want["label"]
                print(f"seed {seed} #{index} {label['kind']}/{label['event']}: {label['subject']}")
                print(f"   want {want['kind']} {sorted(want['sums'])} {sorted(want['dates'])}")
                print(f"   got  {json.dumps(row['reading'], ensure_ascii=False)} {row['problem']}")
    summary = report(all_counts, all_rows)
    summary["values"] = {str(seed): measure_values(seed) for seed in args.seeds}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if not args.no_write:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        written = {
            "what": "The Reader against the labels of synthetic mailboxes",
            "command": f"python scripts/eval_reader.py --model {args.model}",
            "date": datetime.now(UTC).date().isoformat(),
            "quietpost": project["version"],
            "reader_version": VERSION,
            "model": {"name": args.model} | server_details(args.url, args.model),
            "mailbox": {
                "format": FORMAT, "version": MAILBOX_VERSION, "size": SIZE, "seeds": args.seeds,
            },
            "sample": args.sample,
            "python": platform.python_version(),
            "platform": platform.system(),
            "definitions": DEFINITIONS,
            "result": summary,
        }  # fmt: skip
        args.out.write_text(
            json.dumps(written, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
