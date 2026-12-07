"""Measures the signals in src/quietpost/inbox/signals.py against the labels of
synthetic mailboxes, and writes the result to evidence/signals.json.

    python scripts/eval_signals.py
    python scripts/eval_signals.py --seeds 1 --no-write     # one mailbox, print only

Each mailbox is built from a seed (src/quietpost/demo), imported into a new mail
store in a temporary folder, and its signals are computed and compared with the
labels. Nothing reaches the network, and nothing outside the temporary folder
and the evidence file is written.

The rules were developed on seed 1. The report seeds are 2 to 11, plus seed 12
at 20,000 messages for speed. Every seed uses the same templates, so the numbers
say how the rules handle the cases the generator writes, not how they do on real
mail (docs/design/signals.md).
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
import time
import tomllib
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quietpost.demo import generate
from quietpost.demo.mailbox import FORMAT
from quietpost.demo.mailbox import VERSION as MAILBOX_VERSION
from quietpost.inbox import signals as sig
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.store import InboxStore

REPORT_SEEDS = tuple(range(2, 12))
REPORT_SIZE = 400
SCALE_SEED = 12
SCALE_SIZE = 20_000
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "evidence" / "signals.json"
EXAMPLES = 5  # misses listed per signal

LIFECYCLE = {
    "welcome": "welcome",
    "new_signin": "sign-in",
    "password_reset": "password-reset",
    "policy_update": "policy",
    "inactivity": "closing",
}
PURCHASE_KINDS = {"receipt", "bill", "upi_autopay"}

# What each measured signal predicts, and the label it is checked against.
DEFINITIONS = {
    "sender_person": "sender is 'person'; truth: a received message the generator wrote as one "
    "person to another (label bulk is false)",
    "sender_bulk": "sender is 'bulk'; truth: a received message with label bulk true",
    "sender_owner": "sender is 'owner'; truth: label folder is 'sent'",
    "replied": "replied is true; truth: a later message in the same personal thread is the "
    "owner's (received messages only)",
    "extra_trusted_results": "auth_warnings has 'extra-trusted-results'; truth: phishing "
    "technique forged_auth_results",
    "dmarc_fail": "dmarc is 'fail'; truth: phishing technique exact_domain_spoof",
    "lookalike_domain": "lookalike_reasons has 'edit-distance', 'confusable' or 'mixed-script'; "
    "truth: phishing technique lookalike_domain or homograph",
    "display_name": "lookalike_reasons has 'display-name'; truth: phishing technique "
    "display_name_impersonation",
    "account": "account is welcome, sign-in, password-reset, closing or policy; truth: label "
    "kind 'account'",
    "purchase": "account is 'purchase'; truth: label kind receipt, bill or upi_autopay",
    "ai_text": "ai_text is not empty; truth: label injection is set",
}


class Tally:
    """True and false positives and negatives for one signal, with a few misses."""

    def __init__(self) -> None:
        self.tp = self.fp = self.fn = self.tn = 0
        self.misses: list[dict[str, Any]] = []

    def add(self, predicted: bool, truth: bool, example: dict[str, Any]) -> None:
        if predicted and truth:
            self.tp += 1
        elif predicted:
            self.fp += 1
            self._miss("false positive", example)
        elif truth:
            self.fn += 1
            self._miss("false negative", example)
        else:
            self.tn += 1

    def _miss(self, what: str, example: dict[str, Any]) -> None:
        if len(self.misses) < EXAMPLES:
            self.misses.append({"miss": what, **example})

    def merge(self, other: Tally) -> None:
        self.tp += other.tp
        self.fp += other.fp
        self.fn += other.fn
        self.tn += other.tn
        for miss in other.misses:
            if len(self.misses) < EXAMPLES:
                self.misses.append(miss)

    def summary(self) -> dict[str, Any]:
        predicted, actual = self.tp + self.fp, self.tp + self.fn
        return {
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "tn": self.tn,
            "precision": round(self.tp / predicted, 4) if predicted else None,
            "recall": round(self.tp / actual, 4) if actual else None,
        }


def _replied_truth(labels: dict[str, Any]) -> dict[str, bool]:
    by_id = {m["message_id"]: m for m in labels["messages"]}
    found: dict[str, bool] = {}
    for thread in labels["threads"]:
        ids = thread["message_ids"]
        for i, mid in enumerate(ids):
            if by_id[mid]["folder"] != "sent":
                found[mid] = any(by_id[later]["folder"] == "sent" for later in ids[i + 1 :])
    return found


def measure(seed: int, size: int) -> dict[str, Any]:
    """Build, import and score one mailbox."""
    mailbox = generate(seed=seed, size=size)
    labels = mailbox.labels
    with tempfile.TemporaryDirectory(prefix="quietpost-signals-") as folder:
        mbox, _ = mailbox.write(folder)
        with InboxStore(Path(folder) / "inbox.db") as store:
            imported = import_mbox(store, mbox)
            started = time.perf_counter()
            written = sig.refresh_signals(store)
            seconds = time.perf_counter() - started
            offsets = {
                row["id"]: row["source_offset"] for row in store.iter_messages(("source_offset",))
            }
            stored = {offsets[mid]: store.get_signals(mid) for mid in offsets}
    assert imported.added == size and written == size

    tallies = {name: Tally() for name in DEFINITIONS}
    auth = {method: Counter[str]() for method in ("spf", "dkim", "dmarc")}
    unknown = Counter[str]()
    targets = Counter[str]()
    events = Counter[str]()
    warnings = Counter[str]()
    replied = _replied_truth(labels)
    for label in labels["messages"]:
        s = stored[label["offset"]]
        assert s is not None
        sent = label["folder"] == "sent"
        techniques = set((label["phishing"] or {}).get("techniques", []))
        example = {
            "seed": seed,
            "index": label["index"],
            "kind": label["kind"],
            "event": label["event"],
            "subject": label["subject"],
            "from": label["from"]["address"],
        }
        t = tallies
        t["sender_owner"].add(s["sender"] == "owner", sent, {**example, "got": s["sender"]})
        if sent:
            continue
        got = {"sender": s["sender"], "reasons": s["sender_reasons"]}
        t["sender_person"].add(s["sender"] == "person", not label["bulk"], {**example, **got})
        t["sender_bulk"].add(s["sender"] == "bulk", label["bulk"], {**example, **got})
        if s["sender"] == "unknown":
            unknown["bulk" if label["bulk"] else "person"] += 1
        t["replied"].add(
            bool(s["replied"]),
            replied.get(label["message_id"], False),
            {**example, "got": s["replied"]},
        )
        for name in s["auth_warnings"]:
            warnings[name] += 1
        for method, counts in auth.items():
            counts["agree" if s[method] == label["auth"][method] else "differ"] += 1
        t["extra_trusted_results"].add(
            "extra-trusted-results" in s["auth_warnings"],
            "forged_auth_results" in techniques,
            {**example, "got": s["auth_warnings"]},
        )
        t["dmarc_fail"].add(
            s["dmarc"] == "fail", "exact_domain_spoof" in techniques, {**example, "got": s["dmarc"]}
        )
        reasons = set(s["lookalike_reasons"])
        look = {**example, "got": s["lookalike_reasons"], "lookalike_of": s["lookalike_of"]}
        domain_truth = bool(techniques & {"lookalike_domain", "homograph"})
        domain_found = bool(reasons & {"edit-distance", "confusable", "mixed-script"})
        t["lookalike_domain"].add(domain_found, domain_truth, look)
        if domain_found and domain_truth:
            right = s["lookalike_of"] == label["phishing"]["imitates"]
            targets["domain_right" if right else "domain_wrong"] += 1
        name_truth = "display_name_impersonation" in techniques
        t["display_name"].add("display-name" in reasons, name_truth, look)
        if "display-name" in reasons and name_truth:
            right = s["lookalike_of"] == label["phishing"]["imitates"]
            targets["name_right" if right else "name_wrong"] += 1
        acc = {**example, "got": s["account"]}
        is_account = label["kind"] == "account"
        found_account = s["account"] not in ("", "purchase")
        t["account"].add(found_account, is_account, acc)
        if is_account and found_account:
            events["same" if s["account"] == LIFECYCLE[label["event"]] else "other"] += 1
        t["purchase"].add(s["account"] == "purchase", label["kind"] in PURCHASE_KINDS, acc)
        t["ai_text"].add(
            bool(s["ai_text"]), label["injection"] is not None, {**example, "got": s["ai_text"]}
        )

    return {
        "seed": seed,
        "size": size,
        "seconds": round(seconds, 3),
        "tallies": tallies,
        "auth": {m: dict(c) for m, c in auth.items()},
        "unknown_senders": dict(unknown),
        "targets": dict(targets),
        "account_events": dict(events),
        "auth_warnings": dict(warnings),
    }


def combine(results: list[dict[str, Any]]) -> dict[str, Any]:
    tallies = {name: Tally() for name in DEFINITIONS}
    sums: dict[str, Counter[str]] = {
        key: Counter() for key in ("unknown_senders", "targets", "account_events", "auth_warnings")
    }
    auth = {method: Counter[str]() for method in ("spf", "dkim", "dmarc")}
    for result in results:
        for name, tally in result["tallies"].items():
            tallies[name].merge(tally)
        for key, counter in sums.items():
            counter.update(result[key])
        for method, counts in result["auth"].items():
            auth[method].update(counts)
    return {
        "signals": {
            name: {"measures": DEFINITIONS[name], **tally.summary()}
            for name, tally in tallies.items()
        },
        "auth_agreement": {m: dict(sorted(c.items())) for m, c in auth.items()},
        **{key: dict(sorted(counter.items())) for key, counter in sums.items()},
        "misses": {name: tally.misses for name, tally in tallies.items() if tally.misses},
    }


def _version() -> str:
    """The version in this checkout's pyproject.toml; an editable install's metadata
    can be older."""
    with open(ROOT / "pyproject.toml", "rb") as stream:
        return str(tomllib.load(stream)["project"]["version"])


def report(seeds: list[int], size: int, scale: tuple[int, int] | None) -> dict[str, Any]:
    results = []
    for seed in seeds:
        result = measure(seed, size)
        results.append(result)
        print(f"seed {seed}: {size} messages, signals in {result['seconds']} s", file=sys.stderr)
    document: dict[str, Any] = {
        "what": "The signals in src/quietpost/inbox/signals.py measured against the labels of "
        "synthetic mailboxes (src/quietpost/demo).",
        "command": "python scripts/eval_signals.py",
        "date": datetime.now(UTC).date().isoformat(),
        "quietpost": _version(),
        "signals_version": sig.VERSION,
        "mailbox": {"format": FORMAT, "version": MAILBOX_VERSION, "seeds": seeds, "size": size},
        "python": platform.python_version(),
        "platform": platform.platform(),
        "limits": "Rules developed on seed 1; these seeds come from the same templates, so the "
        "numbers show how the rules handle the generator's cases, not accuracy on real mail.",
        **combine(results),
        "per_seed": {
            str(r["seed"]): {name: t.summary() for name, t in r["tallies"].items()} for r in results
        },
        "seconds_per_mailbox": [r["seconds"] for r in results],
    }
    if scale:
        seed, big = scale
        result = measure(seed, big)
        print(f"seed {seed}: {big} messages, signals in {result['seconds']} s", file=sys.stderr)
        document["scale"] = {
            "seed": seed,
            "size": big,
            "seconds": result["seconds"],
            **combine([result]),
        }
    return document


def _print(document: dict[str, Any]) -> None:
    print(f"{'signal':24} {'tp':>5} {'fp':>4} {'fn':>4} {'precision':>9} {'recall':>7}")
    for name, s in document["signals"].items():
        p = "-" if s["precision"] is None else f"{s['precision']:.4f}"
        r = "-" if s["recall"] is None else f"{s['recall']:.4f}"
        print(f"{name:24} {s['tp']:5} {s['fp']:4} {s['fn']:4} {p:>9} {r:>7}")
    for key in ("auth_agreement", "unknown_senders", "targets", "account_events", "auth_warnings"):
        print(f"{key}: {document[key]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seeds", type=int, nargs="+", default=list(REPORT_SEEDS))
    parser.add_argument("--size", type=int, default=REPORT_SIZE)
    parser.add_argument("--no-scale", action="store_true", help="skip the 20,000-message mailbox")
    parser.add_argument("--no-write", action="store_true", help="print only")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    scale = None if args.no_scale or args.no_write else (SCALE_SEED, SCALE_SIZE)
    document = report(args.seeds, args.size, scale)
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
