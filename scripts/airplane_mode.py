"""Imports a mailbox and audits it with the network taken away, and compares the result with
a run that has one. Writes evidence/airplane-mode.json.

    python scripts/airplane_mode.py
    python scripts/airplane_mode.py --size 400 --no-write

The network is taken away in two ways:

- Everywhere, Python can't make an internet socket or look a name up, and each attempt is
  counted (airplane/sitecustomize.py). An attempt that Quietpost survived would still show.
- On Linux the process also runs in a network namespace of its own, which has no way out.
  That stops sockets that a library opens in C, which Python can't see.

The mailbox is synthetic (src/quietpost/demo), with a breach list saved before. It is read
with `quietpost import`, once by one process and once by several, as for a file of 50 MB
or more. The file keeps the last result for each operating system.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from quietpost import __version__
from quietpost.demo import generate
from quietpost.demo.breaches import made_up_breaches
from quietpost.inbox.store import InboxStore

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "evidence" / "airplane-mode.json"
_HOOK = Path(__file__).resolve().parent / "airplane"
_IMPORT = "from quietpost import cli; raise SystemExit(cli.main(['import', {path!r}]))"
_KEPT = ("QUIETPOST_", "AIRPLANE_", "PYTHON", "PATH", "HOME", "LANG", "LD_LIBRARY_PATH", "TMPDIR")
_IN_PARTS = "from quietpost import mail_cli; mail_cli._LARGE_FILE = 0; "


@dataclass(frozen=True)
class Run:
    code: int
    output: str
    errors: str
    # What it tried to do on the network, a line each, and how many processes were watched
    # for that. None are in a run without the hook.
    attempts: list[str]
    processes: int


def run(script: str, folder: Path, *, offline: bool, prefix: tuple[str, ...] = ()) -> Run:
    """Run Python code in a process of its own, with Quietpost's data in `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    log = folder / "attempts.txt"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("QUIETPOST_", "CORTEX_"))}
    env |= {
        "QUIETPOST_DB_PATH": str(folder / "quietpost.db"),
        "QUIETPOST_CHROMA_PATH": str(folder / "chroma"),
        "AIRPLANE_LOG": str(log),
        "PYTHONUTF8": "1",
    }
    if offline:
        env["PYTHONPATH"] = os.pathsep.join(
            path for path in (str(_HOOK), env.get("PYTHONPATH", "")) if path
        )
    if prefix:
        # sudo drops variables such as PYTHONPATH, so what the run needs is named again.
        given = [f"{name}={env[name]}" for name in sorted(env) if name.startswith(_KEPT)]
        prefix = (*prefix, "env", "-i", *given)
    done = subprocess.run(
        [*prefix, sys.executable, "-c", script],
        cwd=folder,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=300,
    )
    attempts, processes = _lines(log), _lines(Path(f"{log}.processes"))
    return Run(done.returncode, done.stdout, done.stderr, attempts, len(set(processes)))


def _lines(path: Path) -> list[str]:
    return path.read_text("utf-8").splitlines() if path.exists() else []


def namespace() -> tuple[str, ...] | None:
    """The command that runs another one with no way out on Linux, or None without one."""
    if sys.platform != "linux":
        return None
    own = ("unshare", "--net", "--map-root-user")
    # Ubuntu 24.04 lets only root do that. CI's user has sudo, and is itself again inside.
    me = ("--reuid", str(os.getuid()), "--regid", str(os.getgid()), "--clear-groups")
    root = ("sudo", "-n", "unshare", "--net", "setpriv", *me)
    for command in (own, root):
        if (
            shutil.which(command[0])
            and subprocess.run([*command, "true"], capture_output=True).returncode == 0
        ):
            return command
    return None


def result_of(output: str) -> list[str]:
    """What the import found, without the lines about folders before it and how long it took."""
    _, read, found = output.partition("Read ")
    return re.sub(r" in [\d,]+ s", "", read + found).split("\n")


def check(work: Path, size: int) -> dict[str, Any]:
    """Import and audit a mailbox with and without a network."""
    mailbox = generate(size=size, end=date.today())
    mbox, _ = mailbox.write(work / "takeout")

    def read(name: str, before: str = "", **how: Any) -> Run:
        folder = work / name
        folder.mkdir()
        with InboxStore(folder / "inbox.db") as store:
            store.replace_catalogue(3, made_up_breaches(mailbox.labels))
        return run(before + _IMPORT.format(path=str(mbox)), folder, **how)

    online = read("online", offline=False)
    if online.code != 0:
        raise RuntimeError(f"The import failed with a network too:\n{online.output}{online.errors}")
    runs = {
        "one process": read("offline", offline=True),
        "several processes": read("offline-parts", _IN_PARTS, offline=True),
    }
    apart = namespace()
    if apart:
        runs["no network for the whole process"] = read(
            "apart", _IN_PARTS, offline=False, prefix=apart
        )
    return {
        "date": datetime.now(UTC).date().isoformat(),
        "quietpost": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "messages": size,
        "printed": [line for line in result_of(online.output) if line],
        "runs": {
            name: {
                "finished": done.code == 0,
                "same_result": result_of(done.output) == result_of(online.output),
                # Counted by the hook, which also counts the processes it ran in.
                "attempts": len(done.attempts) if done.processes else None,
                "processes": done.processes or None,
            }
            for name, done in runs.items()
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n\n")[0])
    parser.add_argument("--size", type=int, default=5_000, help="messages in the mailbox")
    parser.add_argument("--no-write", action="store_true", help="only print the result")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(
        prefix="quietpost-airplane-", ignore_cleanup_errors=True
    ) as work:
        found = check(Path(work), options.size)
    print(json.dumps(found, indent=1))
    if not options.no_write:
        kept = json.loads(EVIDENCE.read_text("utf-8")) if EVIDENCE.exists() else {}
        EVIDENCE.write_text(
            json.dumps(
                {
                    "what": "Reading a synthetic mailbox and auditing it with the network taken away.",
                    "command": "python scripts/airplane_mode.py",
                    "results": {**kept.get("results", {}), platform.system(): found},
                },
                indent=1,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
    good = all(
        r["finished"] and r["same_result"] and not r["attempts"] for r in found["runs"].values()
    )
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
