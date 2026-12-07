# Evidence

The measurements that Quietpost's public numbers come from. Each file is written
by a command anyone can run from a clone (after `pip install -e ".[dev]"`), and
records the date, the Python version, the platform and the version of the code
that produced it.

| File | What it measures | Command |
|---|---|---|
| `signals.json` | The inbox signals (`src/quietpost/inbox/signals.py`) against the labels of synthetic mailboxes | `python scripts/eval_signals.py` |

`tests/unit/test_signals.py` measures the first mailbox in `signals.json` again
and fails when its counts differ, so the file can't fall behind the code
unnoticed.
