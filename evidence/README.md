# Evidence

The measurements that Quietpost's public numbers come from. Each file is written
by a command anyone can run from a clone (after `pip install -e ".[dev]"`), and
records the date, the Python version, the platform and the version of the code
that produced it.

| File | What it measures | Command |
|---|---|---|
| `signals.json` | The inbox signals (`src/quietpost/inbox/signals.py`) against the labels of synthetic mailboxes | `python scripts/eval_signals.py` |
| `signals-public.json` | The same signals on real mail: the SpamAssassin, Enron and Nazario phishing collections | `python scripts/eval_signals_public.py report CORPORA --work WORK` |
| `signals-public-v1.json` | The first measurement on those collections, with the rules as they were before it (version 1). Kept to compare with; the current code can't write it again | the same, at version 1 |
| `signals-public-labels.csv` | The verdicts on the messages that were read, by question and the SHA-256 of the message: 1,237 from round 1, before the rules were changed, and 689 from round 2, on new messages. A sender verdict also says how many received messages it stands for | `python scripts/eval_signals_public.py review CORPORA --work WORK` lists what still needs one |
| `audit.json` | The audit without a model (`src/quietpost/audit/`) against the labels of synthetic mailboxes | `python scripts/eval_audit.py` |
| `import-speed.json` | Time from a Google Takeout file to the audit's first result, on a synthetic mailbox of 100,000 messages with large attachments. Needs 9 GB in `WORK` | `python scripts/measure_import.py WORK` |
| `reader.json` | The Reader (`src/quietpost/reader/`) with a local model, against the labels of synthetic mailboxes. Needs a running Ollama; the numbers depend on the model, and the file names it | `python scripts/eval_reader.py` |
| `replies.json` | Replies written from made-up notes with a local model, judged by code: what is lost, added or marked, and what 12 emails with an order get in. It has every note and every reply, to be read. Needs a running Ollama; the numbers depend on the model, and the file names it | `python scripts/eval_replies.py` |
| `airplane-mode.json` | Reading a synthetic mailbox and auditing it with the network taken away: whether it finds the same, and how often it tried to use a network. One result for each operating system | `python scripts/airplane_mode.py` |
| `audit-public.json` | The audit's list of people waiting, its organisations and how many senders look risky, on the mailboxes of the Enron collection | `python scripts/eval_audit_public.py report CORPORA --work WORK` |
| `audit-public-labels.csv` | The 550 verdicts behind `audit-public.json`, by question, the SHA-256 of the message and the round it was read in | `python scripts/eval_audit_public.py review CORPORA --work WORK` lists what would be read next |

`tests/unit/test_signals.py` measures the first mailbox in `signals.json` again
and fails when its counts differ, so the file can't fall behind the code
unnoticed. The public collections aren't in the repository, so
`tests/unit/test_eval_signals_public.py` checks that `signals-public.json` was made
with the current version of the rules and that every verdict it counts is on file.
`tests/unit/test_eval_audit.py` does both for the audit's files,
`tests/unit/test_eval_reader.py` repeats the part of `reader.json` that needs no model,
`tests/unit/test_eval_replies.py` judges the texts in `replies.json` again, and
`tests/security/test_airplane_mode.py` repeats that check on a small mailbox.

To run the public measurement, download the collections from the pages linked in
[the design note](../docs/design/signals.md#measured-on-real-mail) into
`CORPORA/spamassassin` (the `.tar.bz2` files whose hashes the result lists),
`CORPORA/enron` (the `.tar.gz` file) and `CORPORA/nazario` (`phishing-2015` to
`phishing-2025`). The first run took about 3 minutes on a laptop and needs 2.1 GB in
`WORK`. The collections hold real people's mail: nothing from them but counts and
hashes is kept here, and a test fails if a file in this folder holds an email address
outside `.example`.
