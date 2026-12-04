"""Write the synthetic mailbox and its labels: python -m quietpost.demo --out DIR."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from quietpost.demo.mailbox import DEFAULT_END, DEFAULT_SEED, DEFAULT_SIZE, MIN_SIZE, generate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m quietpost.demo",
        description="Write a synthetic mailbox (mailbox.mbox) and its labels (labels.json).",
    )
    parser.add_argument("--out", type=Path, required=True, help="folder to write the two files to")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="default: %(default)s")
    parser.add_argument(
        "--size",
        type=int,
        default=DEFAULT_SIZE,
        help=f"messages, {MIN_SIZE} or more (default: %(default)s)",
    )
    parser.add_argument(
        "--end",
        type=date.fromisoformat,
        default=DEFAULT_END,
        help="date of the newest message, YYYY-MM-DD (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    try:
        mailbox = generate(args.seed, args.size, args.end)
        mbox, labels = mailbox.write(args.out)
    except (ValueError, FileExistsError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"Wrote {args.size} messages to {mbox} and their labels to {labels}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
