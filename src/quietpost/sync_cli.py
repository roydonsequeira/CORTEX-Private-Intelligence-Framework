"""`quietpost sync`: read a mailbox from its server into the mail store.

It prints counts and the names of the commands it sent, never a name, a subject or a folder.
The password is typed into the terminal without being shown, and kept by the operating
system (inbox/password.py).
"""

from __future__ import annotations

import sqlite3
import sys
import time
from collections import Counter
from datetime import date
from getpass import getpass
from urllib.parse import urlsplit

from quietpost import cli
from quietpost.config import get_settings
from quietpost.inbox import password as vault
from quietpost.inbox.imap import (
    TLS_PORT,
    Account,
    ConnectionEndedError,
    MailServer,
    MailServerError,
    SignInRefusedError,
)
from quietpost.inbox.mime import Limits
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore, Source
from quietpost.inbox.sync import SyncResult, sync_mailbox
from quietpost.mail_cli import print_audit, print_encryption, remove_sources, source_name
from quietpost.terminal import has_keyboard

_FAIL = "[FAIL]"
MONTHS = 12
_SERVERS = {"gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com"}
# Microsoft's servers take no app passwords for these.
_MICROSOFT = frozenset({"outlook", "hotmail", "live", "msn"})
_APP_PASSWORDS = "https://myaccount.google.com/apppasswords"


def sync(
    address: str | None = None,
    server: str | None = None,
    months: int | None = MONTHS,
    replace: bool = False,
    keep_password: bool = True,
    tls: bool = True,
) -> int:
    """Read what is new in the mailbox, or all of its last `months` the first time."""
    problem = cli.missing_config_file()
    if problem:
        print(f"{_FAIL} {problem}")
        return 1
    settings = get_settings()
    if not cli.print_config_problem(settings):
        return 1
    try:
        with InboxStore(settings.inbox_file) as store:
            account = _account(store, address, server, tls)
            if isinstance(account, str):
                print(f"{_FAIL} {account}")
                return 1
            others = [s for s in store.sources() if Account.of(s.path) != account]
            if others and not replace:
                print(
                    f"{_FAIL} The mail store already holds the mail from {source_name(others[0])}"
                )
                print(
                    "       Quietpost reads one mailbox at a time: the same email from two places would"
                )
                print("       count twice. To read this one instead, add --replace.")
                return 1
            return _Session(store, account, keep_password, others).run(_first_day(months))
    except KeyboardInterrupt:
        print("\nStopped. What was read is kept: run the same command again to go on from there.")
        return 130
    except (MailServerError, OSError, sqlite3.Error) as error:
        print(f"{_FAIL} {error}")
        return 1


# --- Which mailbox --------------------------------------------------------------------


def _account(
    store: InboxStore, address: str | None, server: str | None, tls: bool
) -> Account | str:
    """The account to read, or what is wrong with what was given."""
    known = {account for s in store.sources() if (account := Account.of(s.path))}
    if not address:
        if len(known) == 1 and not server:
            return known.pop()
        return "Say which mailbox to read, for example: quietpost sync you@gmail.com"
    if not server:
        for account in known:
            if account.name == address:
                return account
        domain = address.rpartition("@")[2].lower()
        if domain.partition(".")[0] in _MICROSOFT:
            return (
                f"Mail at {domain} needs a sign-in with Microsoft (OAuth), which Quietpost doesn't "
                "have yet."
            )
        server = _SERVERS.get(domain)
        if not server:
            return (
                f"Quietpost doesn't know the mail server of {address}. Your provider's help says "
                "which one it is, under\n       IMAP. For Google Workspace it is imap.gmail.com. "
                f"Then: quietpost sync {address} --server SERVER"
            )
    try:
        parts = urlsplit(f"//{server}")
        host, port = parts.hostname, parts.port
    except ValueError:
        host = port = None
    if not host or parts.path or parts.username:
        return (
            f"{server} isn't a server. Name it as imap.example.com or imap.example.com:{TLS_PORT}."
        )
    return Account(address, host.rstrip("."), port or TLS_PORT, tls)


def _first_day(months: int | None) -> date | None:
    if months is None:
        return None
    today = date.today()
    month = today.year * 12 + today.month - 1 - months
    return date(month // 12, month % 12 + 1, min(today.day, 28))


# --- One sync -------------------------------------------------------------------------


class _Session:
    def __init__(
        self, store: InboxStore, account: Account, keep_password: bool, others: list[Source]
    ) -> None:
        self.store = store
        self.account = account
        self.keep_password = keep_password
        # The mailboxes that this one replaces.
        self.others = others
        self.sent: Counter[str] = Counter()
        self.received = 0

    def run(self, since: date | None) -> int:
        signed_in = self._sign_in()
        if signed_in is None:
            return 1
        server, password = signed_in
        # Not before: a wrong password mustn't cost the mail that is there.
        remove_sources(self.store, self.others)
        started = time.monotonic()
        try:
            result = self._read(server, password, since)
        except MailServerError as error:
            print(f"\n{_FAIL} {error}")
            print(
                "       What was read is kept. The same command goes on from there, now or later."
            )
            return 1
        if sys.stdout.isatty():
            print("\r" + " " * 60 + "\r", end="")
        if not result.folders:
            print(f"{_FAIL} The server opened none of its folders.")
            return 1
        refresh_signals(self.store)
        self.store.drop_orphaned_replies()
        self._report(result, time.monotonic() - started)
        print_audit(self.store)
        print_encryption(self.store)
        print("\nRun `quietpost sync` again to read what is new. Next: quietpost serve")
        return 0

    def _read(self, server: MailServer, password: str, since: date | None) -> SyncResult:
        result = SyncResult()
        while True:
            settled = result.settled
            try:
                sync_mailbox(
                    self.store,
                    server,
                    self.account,
                    since,
                    progress=_show_progress if sys.stdout.isatty() else None,
                    result=result,
                )
                server.log_out()
                return result
            except ConnectionEndedError as error:
                # Servers end long connections. Go on, as long as each one brings something.
                if result.settled == settled:
                    raise
                print(f"\n{error}\nConnecting again to go on from there.")
            finally:
                server.close()
                self.sent += server.sent
                self.received += server.received
            server = MailServer.sign_in(self.account, password)

    def _sign_in(self) -> tuple[MailServer, str] | None:
        password = vault.saved(self.account)
        if password is not None:
            try:
                return MailServer.sign_in(self.account, password), password
            except SignInRefusedError as error:
                print(f"{error}\nThat was the saved password.")
        password = self._ask()
        if password is None:
            return None
        try:
            server = MailServer.sign_in(self.account, password)
        except SignInRefusedError as error:
            print(f"{_FAIL} {error}")
            if self.account.is_gmail:
                print(
                    "       Gmail takes an app password here, and not the password of your Google account."
                )
            return None
        where = vault.vault_name()
        if self.keep_password and vault.save(self.account, password):
            print(f"Signed in. The password is in {where} now.")
        else:
            print("Signed in. The password isn't saved, so the next sync asks for it again.")
        return server, password

    def _ask(self) -> str | None:
        account = self.account
        if not has_keyboard():
            print(
                f"{_FAIL} There is no saved password for {account.name}, and it can only be typed into a"
            )
            print("       terminal window. Run this command there once.")
            return None
        if account.is_gmail:
            print("Gmail needs an app password, and not the password of your Google account.")
            print(f"Make one at {_APP_PASSWORDS}")
            print("(your account has to have 2-Step Verification on).")
        where = vault.vault_name() if self.keep_password else None
        if where:
            print(f"Quietpost keeps the password in {where} and nowhere else.")
        typed = getpass(f"Password for {account.name} on {account.host} (it isn't shown): ")
        # Google shows it in four groups of letters.
        return "".join(typed.split()) if account.is_gmail else typed

    def _report(self, result: SyncResult, seconds: float) -> None:
        read, total = result.added, self.store.message_count()
        print(
            f"Read {read:,} {'email' if read == 1 else 'emails'} in {seconds:.0f} s "
            f"({self.received / 2**20:,.0f} MB); {total:,} in the store."
        )
        limit = Limits().max_message_bytes // 2**20
        for text, count in (
            ("Taken out, because they are gone from the server or moved", result.removed),
            ("Given the labels they have now", result.relabelled),
            ("In more than one folder, and stored once", result.copies),
            (f"Left out, because they are over {limit} MB", result.skipped_too_large),
            ("Not handed over by the server; the next sync asks again", result.not_handed_over),
            ("Folders that the server didn't open", result.closed_folders),
        ):
            if count:
                print(f"{text}: {count:,}")
        commands = ", ".join(f"{name} {count:,}" for name, count in self.sent.items())
        print("The mailbox was opened for reading only. The commands sent, none of which changes")
        print(f"anything there: {commands}.")


def _show_progress(done: int, total: int) -> None:
    print(f"\rRead {done:,} of {total:,} emails", end="", flush=True)
