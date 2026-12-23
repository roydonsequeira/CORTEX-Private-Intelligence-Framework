"""Measures how long a large mailbox takes from the .mbox file to the audit's first result,
and writes it to evidence/import-speed.json.

    python scripts/measure_import.py WORK
    python scripts/measure_import.py WORK --messages 20000 --attachments-gb 0 --no-write

The mailbox is synthetic (src/quietpost/demo), built 20,000 messages at a time from
several seeds, all for the same made-up owner. Its messages are short, so a quarter of the
mailbox is newsletters of about 14,000 characters with 50 KB of HTML, a third of them with
no plain text. That makes the average message about 3,800 characters long, as in the
longest mailbox of real mail measured so far (docs/design/signals.md). One message in 40
carries a file of 0.1 to 20 MB.

Everything is written to WORK, which needs room for the file and the mail store. The file
is kept, so a second run doesn't build it again.

The import, the signals and each part of the audit run in a process of their own, so that
its peak memory is theirs alone. Nothing reaches the network.
"""

from __future__ import annotations

import argparse
import base64
import json
import multiprocessing
import os
import platform
import quopri
import random
import re
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from quietpost.audit.footprint import organisations
from quietpost.audit.mailings import mailing_lists
from quietpost.audit.risky import risky_senders
from quietpost.audit.waiting import people_waiting
from quietpost.demo import generate
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore
from quietpost.mail_cli import workers_for

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "evidence" / "import-speed.json"
SEED_MESSAGES = 20_000
FIRST_SEED = 12
# One message in this many carries a large file, and one in this many is a newsletter.
FILES_ONE_IN = 40
LETTERS_ONE_IN = 4
LETTER_CHARS = 14_000
# How large the files are next to each other, and how often each size comes up.
SIZES = ((0.2, 40), (1.0, 30), (3.0, 18), (8.0, 9), (20.0, 3))
END = date(2026, 11, 30)
WORDS = (
    "the a to of and in for you your we our this that with from on is are it be have new now "
    "more week today order offer price sale product team market design travel recipe garden "
    "market report people time work city music book school health energy weather city game "
    "reader story photo video project idea change season summer winter morning evening said "
    "available again details email website free shipping members early access save percent"
)


def _headers(number: int, sender: str, subject: str) -> str:
    return (
        f"From {number}@xxx Mon Nov 02 09:15:00 +0000 2026\n"
        f"X-GM-THRID: {8_000_000_000_000_000_000 + number}\n"
        f"X-Gmail-Labels: Inbox,{'Opened' if number % 3 else 'Unread'}\n"
        f"Message-ID: <{number}@{sender}.example>\n"
        f"Date: {1 + number % 28:02d} Jun 2026 09:15:00 +0000\n"
        f"From: {sender} <news@{sender}.example>\nTo: anika.rao@postbox.example\n"
        f"Subject: {subject} {number}\nMIME-Version: 1.0\n"
    )


def _file(number: int, size: int, block: bytes) -> Iterator[bytes]:
    """An email with a file of about `size` bytes, as Takeout writes it."""
    yield (
        _headers(number, "scanner", "Scan") + "Content-Type: multipart/mixed; boundary=part\n\n"
        "--part\nContent-Type: text/plain; charset=utf-8\n\nThe scan is attached.\n"
        f'--part\nContent-Type: application/pdf; name="scan-{number}.pdf"\n'
        f'Content-Disposition: attachment; filename="scan-{number}.pdf"\n'
        "Content-Transfer-Encoding: base64\n\n"
    ).encode()
    written = 0
    while written < size:
        yield block
        written += len(block) * 57 // 77
    yield b"--part--\n\n"


def _letters(rng: random.Random) -> list[tuple[bytes, bytes]]:
    """The plain text and the HTML of forty newsletters, encoded as mailing services do."""
    words = WORDS.split()
    found = []
    for issue in range(40):
        lines: list[str] = []
        while sum(map(len, lines)) < LETTER_CHARS:
            lines.append(" ".join(rng.choice(words) for _ in range(12)).capitalize() + ".")
        page = "".join(
            '<table role="presentation" width="600"><tr><td style="font-family:Arial,sans-serif;'
            f'font-size:14px;color:#333333"><p>{line}</p><a href="https://letter.example/c/{issue}'
            f'/{n}?u=4f1c2a9d" style="color:#0055aa">Read more</a></td></tr></table>\n'
            for n, line in enumerate(lines)
        )
        html = f"<html><head><title>News</title></head><body>{page}</body></html>\n"
        plain = "\n\n".join(lines) + "\n"
        found.append((_encoded(plain), _encoded(html)))
    return found


def _encoded(text: str) -> bytes:
    """Quoted-printable, with "From " at the start of a line escaped as Takeout does."""
    return re.sub(rb"(?m)^(>*From )", rb">\1", quopri.encodestring(text.encode()))


def _letter(number: int, plain: bytes, html: bytes) -> bytes:
    sender = f"letter{number % 60}"
    encoded = "charset=utf-8\nContent-Transfer-Encoding: quoted-printable\n\n"
    head = _headers(number, sender, "Issue") + (
        f"List-Id: <{sender}.example>\nList-Unsubscribe: <https://{sender}.example/u/{number}>\n"
    )
    if number % 3 == 0:
        return f"{head}Content-Type: text/html; {encoded}".encode() + html + b"\n"
    return b"".join(
        (
            f"{head}Content-Type: multipart/alternative; boundary=alt\n\n--alt\n".encode(),
            f"Content-Type: text/plain; {encoded}".encode() + plain + b"--alt\n",
            f"Content-Type: text/html; {encoded}".encode() + html + b"--alt--\n\n",
        )
    )


def build(path: Path, messages: int, attachment_bytes: int) -> dict[str, Any]:
    """Write the mailbox, or read back what an earlier run wrote about it."""
    about = path.with_suffix(".json")
    if about.is_file() and path.is_file():
        known: dict[str, Any] = json.loads(about.read_text(encoding="utf-8"))
        return known
    rng = random.Random(f"import-{messages}")
    # The same random bytes over and over: the importer has no use for what they say.
    block = base64.encodebytes(rng.randbytes(57 * 500))
    letters = _letters(rng)
    files = messages // FILES_ONE_IN if attachment_bytes else 0
    # Scaled, so that the files add up to about what was asked for.
    mean = sum(size * weight for size, weight in SIZES) / sum(weight for _, weight in SIZES)
    scale = attachment_bytes / files / mean if files else 0.0
    count = {"file": 0, "letter": 0, "written": 0}
    in_files = 0
    partial = path.with_suffix(".partial")
    with open(partial, "wb") as out:

        def add_what_is_due() -> None:
            """Keep each kind at its share of the messages written so far."""
            nonlocal in_files
            while files and count["file"] < count["written"] // FILES_ONE_IN:
                relative = rng.choices([s for s, _ in SIZES], [w for _, w in SIZES])[0]
                before = out.tell()
                for piece in _file(count["file"], int(relative * scale), block):
                    out.write(piece)
                in_files += out.tell() - before
                count["file"] += 1
                count["written"] += 1
            while count["letter"] < count["written"] // LETTERS_ONE_IN:
                number = 10_000_000 + count["letter"]
                out.write(_letter(number, *letters[number % len(letters)]))
                count["letter"] += 1
                count["written"] += 1

        for start in range(0, messages, SEED_MESSAGES):
            stop = min(messages, start + SEED_MESSAGES)
            for message in generate(FIRST_SEED + start // SEED_MESSAGES, SEED_MESSAGES, END).messages:
                if count["written"] >= stop:
                    break
                out.write(message.entry)
                count["written"] += 1
                add_what_is_due()
    partial.replace(path)
    known = {
        "messages": count["written"],
        "newsletters": count["letter"],
        "with_a_large_file": count["file"],
        "file_bytes": path.stat().st_size,
        "in_large_files_bytes": in_files,
    }
    about.write_text(json.dumps(known), encoding="utf-8")
    return known


def peak_memory(process: int = 0) -> int:
    """The most memory a process has held, in bytes: this one, or the one with this id."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = Counters()
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        read = kernel.K32GetProcessMemoryInfo
        read.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        # PROCESS_QUERY_LIMITED_INFORMATION
        handle = kernel.OpenProcess(0x1000, False, process or os.getpid())
        read(handle, ctypes.byref(counters), ctypes.sizeof(counters))
        kernel.CloseHandle(handle)
        return int(counters.PeakWorkingSetSize)
    if process:
        status = Path(f"/proc/{process}/status").read_text(encoding="ascii")
        return int(status.partition("VmHWM:")[2].split()[0]) * 1024
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == "darwin" else peak * 1024)


def measure(mbox: Path, database: Path) -> dict[str, Any]:
    """Import and analyse, in this process. The steps are in the order the app takes them."""
    seconds: dict[str, float] = {}
    counts: dict[str, int] = {}

    def timed(name: str, work: Callable[[], Any]) -> Any:
        started = time.perf_counter()
        result = work()
        seconds[name] = round(time.perf_counter() - started, 1)
        return result

    workers = workers_for(mbox.stat().st_size)
    held: dict[int, int] = {}

    def watch(_done: int, _size: int) -> None:
        for child in multiprocessing.active_children():
            if child.pid:
                held[child.pid] = peak_memory(child.pid)

    with InboxStore(database) as store:
        result = timed(
            "import", lambda: import_mbox(store, mbox, progress=watch, workers=workers)
        )
        counts["imported"], counts["problems"] = result.added, result.with_problems
        timed("signals", lambda: refresh_signals(store))
        counts["waiting"] = len(timed("waiting", lambda: people_waiting(store)))
        counts["lists"] = len(timed("newsletters", lambda: mailing_lists(store)))
        counts["organisations"] = len(timed("organisations", lambda: organisations(store)))
        counts["risky"] = len(timed("risky", lambda: risky_senders(store)))
        chars = sum(len(row["text"]) for row in store.iter_messages(("text",)))
    return {
        "seconds": seconds,
        "first_result_seconds": round(sum(seconds[s] for s in ("import", "signals", "waiting")), 1),
        "whole_audit_seconds": round(sum(seconds.values()), 1),
        "peak_memory_mb": round(peak_memory() / 2**20),
        "workers": workers,
        "peak_memory_of_each_worker_mb": sorted(round(v / 2**20) for v in held.values()),
        "store_mb": round(database.stat().st_size / 2**20),
        "mean_text_chars": round(chars / result.added),
        "found": counts,
    }


def _run(work: Path, messages: int, attachment_bytes: int) -> dict[str, Any]:
    name = f"mail-{messages}-{attachment_bytes // 2**20}mb"
    mbox, database = work / f"{name}.mbox", work / f"{name}.db"
    about = build(mbox, messages, attachment_bytes)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{database}{suffix}").unlink(missing_ok=True)
    command = [sys.executable, str(Path(__file__).resolve()), "--measure", str(mbox), str(database)]
    try:
        done = subprocess.run(command, check=True, capture_output=True, text=True)
    finally:
        for suffix in ("", "-wal", "-shm"):
            Path(f"{database}{suffix}").unlink(missing_ok=True)
    found: dict[str, Any] = about | json.loads(done.stdout)
    if found["found"]["imported"] != found["messages"]:
        raise RuntimeError(f"wrote {found['messages']} messages and read {found['found']}")
    return found


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == ["--measure"]:
        print(json.dumps(measure(Path(arguments[1]), Path(arguments[2]))))
        return 0
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("work", type=Path, help="a folder for the mailbox and the mail store")
    parser.add_argument("--messages", type=int, default=100_000)
    parser.add_argument("--attachments-gb", type=float, default=4.0)
    parser.add_argument("--no-write", action="store_true", help="print the result only")
    args = parser.parse_args(arguments)
    args.work.mkdir(parents=True, exist_ok=True)
    result = _run(args.work, args.messages, int(args.attachments_gb * 2**30))
    with open(ROOT / "pyproject.toml", "rb") as stream:
        version = tomllib.load(stream)["project"]["version"]
    document = {
        "what": "Time from a Google Takeout file to the audit's first result, on a synthetic "
        "mailbox with large attachments.",
        "command": "python scripts/measure_import.py WORK",
        "date": datetime.now(UTC).date().isoformat(),
        "quietpost": version,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "processor": platform.processor(),
        "logical_processors": os.cpu_count(),
        "result": result,
    }
    print(json.dumps(document, indent=1))
    if not args.no_write:
        DEFAULT_OUT.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
