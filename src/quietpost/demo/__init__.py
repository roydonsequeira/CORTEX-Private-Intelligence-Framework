"""A synthetic mailbox for the demo, the tests and the evals.

`generate` builds a year of mail for a made-up person from a seed, with a label
for every message. Every address and link is under `.example`, so nothing in it
reaches a real host. `python -m quietpost.demo --out DIR` writes it to disk.
"""

from quietpost.demo.mailbox import (
    DEFAULT_END,
    DEFAULT_SEED,
    DEFAULT_SIZE,
    MIN_SIZE,
    Mailbox,
    SyntheticMessage,
    generate,
)

__all__ = [
    "DEFAULT_END",
    "DEFAULT_SEED",
    "DEFAULT_SIZE",
    "MIN_SIZE",
    "Mailbox",
    "SyntheticMessage",
    "generate",
]
