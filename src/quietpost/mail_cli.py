"""`quietpost import`, `quietpost delete-mail` and `quietpost demo`: the mail store's commands.
`quietpost sync` is in sync_cli.py.

They print counts only. A name or a subject comes from whoever sent the email, and a
terminal acts on control characters.
"""

from __future__ import annotations

import gc
import os
import shutil
import signal
import sqlite3
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import FrameType

from quietpost import cli
from quietpost.audit.breaches import find_breaches
from quietpost.audit.footprint import organisations
from quietpost.audit.mailings import mailing_lists, never_opened
from quietpost.audit.risky import risky_senders
from quietpost.audit.waiting import people_waiting
from quietpost.config import get_settings
from quietpost.inbox import password
from quietpost.inbox.imap import Account
from quietpost.inbox.mbox import NotAnMboxError, import_mbox
from quietpost.inbox.mime import Limits
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import (
    InboxStore,
    NotAStoreError,
    Source,
    StoreInUseError,
    delete_store,
    store_files,
)
from quietpost.trust.disk import encryption

_FAIL = "[FAIL]"
# About a second of work, and enough mail for every section to have something in it.
DEMO_MESSAGES = 1_000
_ARCHIVES = (".zip", ".tgz", ".gz", ".tar")
# A file at least this large is parsed by several processes, but no more than this many:
# each needs memory, and one process still has to write what they return.
_LARGE_FILE = 50 * 2**20
_MOST_WORKERS = 4


# --- quietpost import -------------------------------------------------------------


def import_file(path: Path, replace: bool = False) -> int:
    """Read an mbox file into the mail store, or go on where an earlier run stopped."""
    problem = cli.missing_config_file() or not_a_mail_file(path)
    if problem:
        print(f"{_FAIL} {problem}")
        return 1
    settings = get_settings()
    if not cli.print_config_problem(settings):
        return 1
    try:
        with InboxStore(settings.inbox_file) as store:
            others = [s for s in store.sources() if s.path != str(path.resolve())]
            if others and not replace:
                print(f"{_FAIL} The mail store already holds the mail from {source_name(others[0])}")
                print("       Quietpost reads one mailbox at a time: the same email in two places would")
                print("       count twice. To read this file instead, add --replace.")
                return 1
            remove_sources(store, others)
            return _read(store, path)
    except KeyboardInterrupt:
        print("\nStopped. What was read is kept: run the same command again to go on from there.")
        return 130
    except (NotAnMboxError, OSError) as error:
        print(f"{_FAIL} {error}")
        return 1


def source_name(source: Source) -> str:
    """Where mail was read from, for a person."""
    account = Account.of(source.path)
    return f"{account.name} on {account.host}" if account else source.path


def remove_sources(store: InboxStore, sources: list[Source]) -> None:
    """Take out the mail of other mailboxes, and their saved passwords."""
    for source in sources:
        store.remove_source(source.id)
    forget_passwords({account for s in sources if (account := Account.of(s.path))})


def forget_passwords(accounts: set[Account]) -> None:
    for account in sorted(accounts, key=lambda a: (a.name, a.host)):
        if password.forget(account):
            print(f"The saved password for {account.name} is deleted.")


def not_a_mail_file(path: Path) -> str | None:
    """What to do when `path` isn't an mbox file. Checked before anything is removed."""
    if path.is_dir():
        found = sorted(path.rglob("*.mbox"))[:5]
        if not found:
            return f"{path} is a folder with no .mbox file in it."
        return f"{path} is a folder. Name the file in it: " + ", ".join(f'"{f}"' for f in found)
    if not path.is_file():
        return f"There is no file {path}."
    if path.suffix.lower() in _ARCHIVES:
        return f"{path.name} is an archive. Unpack it first, then name the .mbox file inside it."
    with open(path, "rb") as stream:
        if stream.read(64).lstrip(b"\r\n")[:5] != b"From ":
            return f"{path} isn't an mbox file: it doesn't start with 'From '."
    return None


def _read(store: InboxStore, path: Path) -> int:
    started = time.monotonic()
    result = import_mbox(
        store,
        path,
        progress=show_progress if sys.stdout.isatty() else None,
        workers=workers_for(path.stat().st_size),
    )
    if sys.stdout.isatty():
        print("\r" + " " * 60 + "\r", end="")
    total = store.message_count()
    refresh_signals(store)
    store.drop_orphaned_replies()
    print(f"Read {result.added:,} emails in {time.monotonic() - started:.0f} s; {total:,} in the store.")
    if result.skipped_too_large:
        limit = Limits().max_message_bytes // 2**20
        print(f"{result.skipped_too_large:,} were over {limit} MB and were left out.")
    print_audit(store)
    print_encryption(store)
    print("\nThe file wasn't changed, and nothing was sent anywhere. Next: quietpost serve")
    return 0


def print_encryption(store: InboxStore) -> None:
    """Say so when the system doesn't confirm that the drive with the store is encrypted."""
    disk = encryption(store.path.parent)
    if disk.state != "on":
        print(f"\n{disk.says}")
        print("Unless the drive is encrypted, whoever has this computer can read your mail in the")
        print("store. `quietpost doctor` says how to turn encryption on, and `quietpost delete-mail`")
        print("deletes the store.")


def workers_for(size: int) -> int:
    """How many processes should parse a file of `size` bytes."""
    if size < _LARGE_FILE:
        return 1
    return max(1, min(_MOST_WORKERS, (os.cpu_count() or 1) - 1))


def show_progress(done: int, size: int) -> None:
    share = 100 * done // size if size else 100
    print(f"\rRead {share}% of {size / 2**20:,.0f} MB", end="", flush=True)


def print_audit(store: InboxStore) -> None:
    """The audit's counts."""
    now = datetime.now(UTC)
    waiting = people_waiting(store, now)
    lists = mailing_lists(store, now)
    found = organisations(store, now)
    risky = [r for r in risky_senders(store, now) if not r.only_new_address]
    known = sum(w.known for w in waiting)
    print(f"\n{known:>7,}  {'email waits' if known == 1 else 'emails wait'} for your answer")
    if known < len(waiting):
        print(f"{len(waiting) - known:>7,}  more, from people you never wrote to")
    print(f"{len(never_opened(lists)):>7,}  of {len(lists):,} newsletters you never open")
    accounts = sum(o.has_account for o in found)
    have = "organisation has" if len(found) == 1 else "organisations have"
    print(f"{len(found):>7,}  {have} your address; you have an account with {accounts:,}")
    if store.catalogue_info():
        breached = {m.organisation.domain for m in find_breaches(store, found, now)}
        print(f"{len(breached):>7,}  of them had a known breach")
    print(f"{len(risky):>7,}  {'sender looks' if len(risky) == 1 else 'senders look'} risky")


# --- quietpost delete-mail --------------------------------------------------------


def delete_mail(confirmed: bool = False) -> int:
    """Delete the stored mail, with its index and what was worked out from it.

    The store is a file of its own, so memory and the record of connections stay. The
    password for a mail server is of no use without it, so that goes too.
    """
    from quietpost import check_cli

    problem = cli.missing_config_file()
    if problem:
        print(f"{_FAIL} {problem}")
        return 1
    settings = get_settings()
    path = settings.inbox_file
    if path.resolve() in (settings.db_path.resolve(), settings.task_db_path.resolve()):
        print(f"{_FAIL} inbox_path names {path}, which also holds memory or tasks. Nothing was deleted.")
        return 1
    files, copies = store_files(path), check_cli.leftover_copies()
    if not files and not copies:
        print(f"No mail is stored: there is no {path}.")
        return 0
    exports, accounts = _describe_store(path, files)
    for folder in copies:
        print(f"A copy of your mail that an interrupted check left: {folder}")
    if not confirmed:
        try:
            answer = input("Delete it? This can't be undone. [y/N] ")
        except EOFError:
            print("\nNothing was deleted. Without a terminal to answer in, add --yes.")
            return 1
        except KeyboardInterrupt:
            print("\nNothing was deleted.")
            return 130
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing was deleted.")
            return 1
    try:
        delete_store(path)
    except StoreInUseError as error:
        print(f"{_FAIL} {error} If an import is running, stop it, then try again.")
        return 1
    except (NotAStoreError, OSError) as error:
        print(f"{_FAIL} {error}")
        return 1
    kept = store_files(path)
    kept += [folder for folder in copies if not delete_folder(folder, "a copy of your mail")]
    if kept:
        print(f"{_FAIL} Still there: {', '.join(str(file) for file in kept)}")
        return 1
    forget_passwords(accounts)
    print("Deleted. Memory and the record of connections are kept.")
    for export in exports:
        if export.is_file():
            print(f"The file it was read from is still there: {export}")
    return 0


def _describe_store(path: Path, files: list[Path]) -> tuple[list[Path], set[Account]]:
    """Print what the store holds. Returns the files and the accounts it was read from."""
    if not files:
        return [], set()
    size = sum(file.stat().st_size for file in files if not file.is_symlink())
    print(f"The mail store: {path} ({size / 2**20:,.1f} MB)")
    try:
        # Not through InboxStore, which refuses a store from a newer version.
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            count = db.execute("SELECT count(*) FROM messages").fetchone()[0]
            paths = [row[0] for row in db.execute("SELECT path FROM sources ORDER BY id")]
    except sqlite3.Error:
        print("What it holds can't be read.")
        return [], set()
    print(f"It holds {count:,} emails, their index and what the audit worked out.")
    accounts = {account for path in paths if (account := Account.of(path))}
    for account in accounts:
        if password.saved(account) is not None:
            print(f"The password for {account.name}, in {password.vault_name()}, goes with it.")
    return [Path(path) for path in paths if not Account.of(path)], accounts


# --- quietpost demo ---------------------------------------------------------------


def demo(port: int | None = None) -> int:
    """Serve the audit of a made-up mailbox from a temporary folder.

    It needs no config and no model, and it never opens the user's own data: every
    data path points into the folder, which is deleted when the server stops.
    """
    from quietpost.api.web import has_page

    problem = cli.missing_config_file()
    if problem:
        print(f"{_FAIL} {problem}")
        return 1
    folder = Path(tempfile.mkdtemp(prefix="quietpost-demo-"))
    try:
        with stopping_cleans_up(), _demo_settings(folder):
            settings = get_settings()
            started = time.monotonic()
            with InboxStore(settings.inbox_file) as store:
                _fill_demo(store, folder)
                print(
                    f"Made up {store.message_count():,} emails and read them in "
                    f"{time.monotonic() - started:.1f} s. None of them is real."
                )
                print_audit(store)
            print("\nThe audit needs no model. Press Ctrl+C to stop; everything here is then deleted.")
            page = "/audit" if has_page("audit") else ""
            if not page:
                print("This build has no Audit page. The API has its data: see /inbox in /docs.")
            return cli.run_server(settings, "127.0.0.1", port or settings.api_port, page=page)
    finally:
        _delete(folder)


def _fill_demo(store: InboxStore, folder: Path) -> None:
    from quietpost.demo import generate
    from quietpost.demo.breaches import made_up_breaches

    mailbox = generate(size=DEMO_MESSAGES, end=date.today())
    mbox, _ = mailbox.write(folder)
    import_mbox(store, mbox, demo=True)
    refresh_signals(store)
    breaches = made_up_breaches(mailbox.labels)
    store.replace_catalogue(len(breaches), breaches)


@contextmanager
def _demo_settings(folder: Path) -> Iterator[None]:
    """Point every data path into `folder` for as long as the demo runs.

    Environment variables win over the config file, so the rest of the user's config,
    such as the port and the model names, still applies.
    """
    values = {
        "QUIETPOST_DB_PATH": str(folder / "quietpost.db"),
        "QUIETPOST_INBOX_PATH": str(folder / "inbox.db"),
        "QUIETPOST_CHROMA_PATH": str(folder / "chroma"),
        "QUIETPOST_TASK_DB_PATH": str(folder / "tasks.db"),
        "QUIETPOST_ALLOWED_ROOT": str(folder / "workspace"),
        # Loading a model of several gigabytes for a page that doesn't use it helps nobody.
        "QUIETPOST_WARMUP_ON_STARTUP": "false",
        # A line for every request would push the address off the screen.
        "QUIETPOST_LOG_LEVEL": "WARNING",
    }
    before = {name: os.environ.get(name) for name in values}
    os.environ.update(values)
    get_settings.cache_clear()
    try:
        yield
    finally:
        for name, value in before.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        get_settings.cache_clear()


@contextmanager
def stopping_cleans_up() -> Iterator[None]:
    """Turn the signals that end a process at once into an exit that runs `finally`.

    The web server shuts down on them and then sends them again, and by default the
    second one ends the process before the folder is deleted. Ctrl+C already works.
    """

    def leave(number: int, _frame: FrameType | None) -> None:
        raise SystemExit(128 + number)

    names = ("SIGTERM", "SIGBREAK", "SIGHUP")
    signals = [getattr(signal, name) for name in names if hasattr(signal, name)]
    before = [(number, signal.signal(number, leave)) for number in signals]
    try:
        yield
    finally:
        for number, handler in before:
            signal.signal(number, handler)


def _delete(folder: Path) -> None:
    """Delete the demo's folder."""
    from quietpost.memory.chroma import close_chroma_client

    close_chroma_client(folder / "chroma")
    delete_folder(folder, "only the made-up mailbox")


def delete_folder(folder: Path, holds: str) -> bool:
    """Delete a temporary folder, and say so when Windows still holds a file in it."""
    gc.collect()
    for _ in range(10):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return True
        time.sleep(0.2)
    print(f"Couldn't delete all of {folder}. It holds {holds}; delete it by hand.")
    return False
