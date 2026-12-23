"""Measures the audit in src/quietpost/audit against the labels of synthetic mailboxes,
and writes the result to evidence/audit.json.

    python scripts/eval_audit.py
    python scripts/eval_audit.py --seeds 1 --no-scale --no-write     # one mailbox, print only

Each mailbox is built from a seed (src/quietpost/demo) and imported into a new mail store
in a temporary folder. Nothing reaches the network, and nothing outside the temporary
folder and the evidence file is written. The breach catalogue is made up, from the
mailbox's own labels and decoys.

The rules were developed on seed 1. The report seeds are 2 to 11, plus seed 12 at 20,000
messages for speed. Every seed uses the same templates, so the numbers say how the rules
handle the cases the generator writes. scripts/eval_audit_public.py measures the list of
people waiting on real mail.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from quietpost.audit.breaches import find_breaches, refresh_catalogue
from quietpost.audit.footprint import organisations
from quietpost.audit.mailings import MIN_UNOPENED, mailing_lists, never_opened
from quietpost.audit.risky import risky_senders
from quietpost.audit.waiting import people_waiting
from quietpost.demo import generate
from quietpost.demo.mailbox import FORMAT
from quietpost.demo.mailbox import VERSION as MAILBOX_VERSION
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.signals import VERSION as SIGNALS_VERSION
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore

REPORT_SEEDS = tuple(range(2, 12))
REPORT_SIZE = 400
SCALE_SEED = 12
SCALE_SIZE = 20_000
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "evidence" / "audit.json"

DEFINITIONS = {
    "waiting": "people_waiting, senders the owner has written to; truth: the last message of a "
    "personal thread whose label is owner_owes_reply",
    "waiting_new": "the same list, senders the owner never wrote to; same truth. Recall is "
    "against the threads the first list left out",
    "never_opened": "never_opened, by sender address; truth: a newsletter or a promotion sender "
    f"with {MIN_UNOPENED} or more messages outside spam, none of them opened",
    "organisations": "organisations, by registrable domain; truth: the labels' domains with a "
    "message outside spam",
    "has_account": "organisations with has_account; truth: a domain whose labels say account, "
    "bank, bill, purchase or subscription",
    "risky": "risky_senders, by sender address, without the ones where a known name on a new "
    "address is all there is; truth: the senders of phishing and of text aimed at an AI, "
    "outside spam",
    "breaches": "find_breaches against a made-up catalogue; truth: the entries made for a domain "
    "in the footprint, decoys left out",
}
ACCOUNT_RELATIONS = {"account", "bank", "bill", "purchase", "subscription"}


def made_up_catalogue(labels: dict[str, Any], seed: int) -> tuple[bytes, set[str]]:
    """A catalogue in Have I Been Pwned's format, and the names that should match."""
    rng = random.Random(f"catalogue-{seed}")
    domains = [d["domain"] for d in labels["domains"]]
    breached = set(rng.sample(domains, len(domains) // 4))
    entries = []
    wanted = set()

    def add(name: str, domain: str, **flags: bool) -> None:
        entries.append(
            {
                "Name": name,
                "Title": name,
                "Domain": domain,
                "BreachDate": f"2026-{rng.randint(1, 11):02d}-15",
                "PwnCount": rng.randint(1_000, 9_000_000),
                "DataClasses": ["Email addresses", "Passwords"],
                "IsVerified": True,
                "IsFabricated": False,
                "IsSpamList": False,
                "IsMalware": False,
                "IsStealerLog": False,
            }
            | flags
        )

    for i, domain in enumerate(sorted(domains)):
        if domain in breached:
            # Some entries name a host of the organisation, as the real ones do.
            add(f"Real{i}", domain if i % 3 else f"forum.{domain}")
            wanted.add(f"Real{i}")
        elif i % 5 == 0:
            flag = ("IsFabricated", "IsSpamList", "IsMalware", "IsStealerLog")[i // 5 % 4]
            add(f"NotABreach{i}", domain, **{flag: True})
    attackers = {p["sender_domain"] for p in labels["phishing"]}
    contacts = {m["domain"] for m in labels["messages"] if m["kind"] == "personal"}
    for i, domain in enumerate(sorted((attackers | contacts) - set(domains))):
        add(f"Unrelated{i}", domain)
    add("NoSite", "")
    return json.dumps(entries).encode(), wanted


def score(found: set[Any], truth: set[Any]) -> dict[str, int]:
    return {"tp": len(found & truth), "fp": len(found - truth), "fn": len(truth - found)}


def measure(job: tuple[int, int]) -> dict[str, Any]:
    """Build, import and score one mailbox."""
    seed, size = job
    mailbox = generate(seed=seed, size=size)
    labels = mailbox.labels
    raw_catalogue, breach_truth = made_up_catalogue(labels, seed)
    seconds = {}

    def timed(name: str, work: Any) -> Any:
        started = time.perf_counter()
        result = work()
        seconds[name] = round(time.perf_counter() - started, 3)
        return result

    with tempfile.TemporaryDirectory(prefix="quietpost-audit-") as folder:
        mbox, _ = mailbox.write(folder)
        with InboxStore(Path(folder) / "inbox.db") as store:
            timed("import", lambda: import_mbox(store, mbox))
            timed("signals", lambda: refresh_signals(store))
            offsets = {r["id"]: r["source_offset"] for r in store.iter_messages(("source_offset",))}
            waiting = timed("waiting", lambda: people_waiting(store))
            lists = timed("mailing_lists", lambda: mailing_lists(store))
            found = timed("organisations", lambda: organisations(store))
            reply = httpx.MockTransport(lambda _: httpx.Response(200, content=raw_catalogue))
            with httpx.Client(transport=reply) as client:
                refresh_catalogue(store, client)
            matches = timed("breaches", lambda: find_breaches(store, found))
            suspects = timed("risky", lambda: risky_senders(store))

    by_offset = {m["offset"]: m for m in labels["messages"]}
    by_id = {m["message_id"]: m for m in labels["messages"]}

    def ids(known: bool) -> set[str]:
        return {by_offset[offsets[w.message_id]]["message_id"] for w in waiting if w.known is known}

    owed = {t["message_ids"][-1] for t in labels["threads"] if t["owner_owes_reply"]}
    issues: dict[str, list[bool]] = {}
    for m in labels["messages"]:
        if m["kind"] in ("newsletter", "promotion") and m["folder"] != "spam":
            issues.setdefault(m["from"]["address"], []).append(m["opened"])
    unopened = {a for a, o in issues.items() if len(o) >= MIN_UNOPENED and not any(o)}
    in_folders = {m["domain"] for m in labels["messages"] if m["folder"] not in ("spam", "sent")}
    relations = {
        d["domain"]: set(d["relationships"]) for d in labels["domains"] if d["domain"] in in_folders
    }
    footprint = {o.domain for o in found}
    listed = {i for m in labels["phishing"] + labels["injections"] for i in [m["message_id"]]}
    attackers = {by_id[i]["from"]["address"] for i in listed if by_id[i]["folder"] != "spam"}
    risky = {r.from_addr for r in suspects if not r.only_new_address}
    return {
        "seed": seed,
        "size": size,
        "scores": {
            "waiting": score(ids(True), owed),
            "waiting_new": score(ids(False), owed - ids(True)),
            "never_opened": score({m.address for m in never_opened(lists)}, unopened),
            "organisations": score(footprint, set(relations)),
            "has_account": score(
                {o.domain for o in found if o.has_account},
                {d for d, r in relations.items() if r & ACCOUNT_RELATIONS},
            ),
            "risky": score(risky, attackers),
            "breaches": score({m.breach.name for m in matches}, breach_truth),
        },
        "attacks_on_the_waiting_list": len((ids(True) | ids(False)) & listed),
        "misses": {
            "waiting": sorted(by_id[i]["subject"] for i in ids(True) ^ owed)[:5],
            "never_opened": sorted({m.address for m in never_opened(lists)} ^ unopened)[:5],
            "organisations": sorted(footprint ^ set(relations))[:5],
            "risky": sorted(risky ^ attackers)[:5],
        },
        "seconds": seconds,
    }


def combine(results: list[dict[str, Any]]) -> dict[str, Any]:
    summary = {}
    for name, what in DEFINITIONS.items():
        tp, fp, fn = (sum(r["scores"][name][key] for r in results) for key in ("tp", "fp", "fn"))
        summary[name] = {
            "measures": what,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        }
    return summary


def _version() -> str:
    with open(ROOT / "pyproject.toml", "rb") as stream:
        return str(tomllib.load(stream)["project"]["version"])


def report(seeds: list[int], size: int, scale: tuple[int, int] | None, jobs: int) -> dict[str, Any]:
    work = [(seed, size) for seed in seeds]
    if jobs > 1 and len(work) > 1:
        with ProcessPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(measure, work))
    else:
        results = [measure(job) for job in work]
    document: dict[str, Any] = {
        "what": "The audit in src/quietpost/audit measured against the labels of synthetic "
        "mailboxes (src/quietpost/demo).",
        "command": "python scripts/eval_audit.py",
        "date": datetime.now(UTC).date().isoformat(),
        "quietpost": _version(),
        "signals_version": SIGNALS_VERSION,
        "mailbox": {"format": FORMAT, "version": MAILBOX_VERSION, "seeds": seeds, "size": size},
        "python": platform.python_version(),
        "platform": platform.platform(),
        "limits": "Rules developed on seed 1; these seeds come from the same templates, so the "
        "numbers show how the rules handle the generator's cases, not accuracy on real mail.",
        "results": combine(results),
        "attacks_on_the_waiting_list": sum(r["attacks_on_the_waiting_list"] for r in results),
        "per_seed": {str(r["seed"]): r["scores"] for r in results},
        "misses": {str(r["seed"]): r["misses"] for r in results if any(r["misses"].values())},
    }
    if scale:
        # On its own, so that its times aren't shared with the other mailboxes.
        big = measure(scale)
        document["scale"] = {
            "seed": scale[0],
            "size": scale[1],
            "results": combine([big]),
            "attacks_on_the_waiting_list": big["attacks_on_the_waiting_list"],
            "seconds": big["seconds"],
        }
    return document


def _print(document: dict[str, Any]) -> None:
    parts = [("seeds", document["results"])]
    if "scale" in document:
        parts.append((f"{document['scale']['size']:,} messages", document["scale"]["results"]))
    for title, results in parts:
        print(f"{title:18} {'tp':>5} {'fp':>4} {'fn':>4} {'precision':>9} {'recall':>7}")
        for name, s in results.items():
            p = "-" if s["precision"] is None else f"{s['precision']:.4f}"
            r = "-" if s["recall"] is None else f"{s['recall']:.4f}"
            print(f"{name:18} {s['tp']:5} {s['fp']:4} {s['fn']:4} {p:>9} {r:>7}")
    print("attacks on the waiting list:", document["attacks_on_the_waiting_list"])
    print("misses:", json.dumps(document["misses"], ensure_ascii=False))
    if "scale" in document:
        print("seconds:", document["scale"]["seconds"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seeds", type=int, nargs="+", default=list(REPORT_SEEDS))
    parser.add_argument("--size", type=int, default=REPORT_SIZE)
    parser.add_argument("--no-scale", action="store_true", help="skip the 20,000-message mailbox")
    parser.add_argument("--jobs", type=int, default=max(1, min(8, (os.cpu_count() or 2) // 2)))
    parser.add_argument("--no-write", action="store_true", help="print only")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    scale = None if args.no_scale else (SCALE_SEED, SCALE_SIZE)
    document = report(args.seeds, args.size, scale, args.jobs)
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    _print(document)
    if not args.no_write:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"Wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
