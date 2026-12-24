"""Read a mailbox on a mail server into the mail store, and keep the store like it.

Nothing on the server changes (inbox/imap.py). The first sync reads the emails from a day
on. Later ones read what is new, take out what was deleted or moved away, and bring the
labels up to date. What to read is worked out from what the store has, so a sync that was
stopped goes on where it stopped.

Gmail keeps every email once, in its All Mail folder, with its labels; spam and trash are
apart. Elsewhere each folder is read but spam, trash and drafts, and an email that is in
several folders is stored once.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date

from quietpost.inbox.imap import (
    Account,
    CommandRefusedError,
    Folder,
    MailServer,
    MailServerError,
    Value,
    label_text,
    number,
)
from quietpost.inbox.large import read_large
from quietpost.inbox.mime import Limits, ParsedMessage, parse_message
from quietpost.inbox.store import InboxStore, Source, copy_of

# Emails whose details are asked for together.
_BATCH = 200
# Labels are short, so many come at once.
_LABELS_AT_ONCE = 5_000
# Emails up to this size are read whole, so many bytes of them at a time. The attachments
# of larger ones stay on the server.
_LARGE = 128 * 1024
_GROUP_BYTES = 4 * 1024 * 1024
# After so many refused emails in a row, the server has had enough for now.
_MOST_REFUSED = 20

_GMAIL = "X-GM-EXT-1"
# Gmail's own labels, as its export writes them. Other labels have no backslash.
_GMAIL_LABELS = {
    "\\inbox": "Inbox",
    "\\sent": "Sent",
    "\\draft": "Drafts",
    "\\important": "Important",
    "\\starred": "Starred",
    "\\trash": "Trash",
    "\\spam": "Spam",
}
_OPENED, _UNREAD = "Opened", "Unread"
_OWN_LABELS = frozenset(_GMAIL_LABELS.values()) | {_OPENED, _UNREAD}
# The All Mail folder has another name in each language, and this one in the store.
_ALL_MAIL = b"\\All"

_ROLES = {"\\sent": "Sent", "\\drafts": "Drafts", "\\trash": "Trash", "\\junk": "Spam"}
# Names of these folders where the server doesn't say which they are.
_USUAL_NAMES = {
    "Sent": {"sent", "sent items", "sent messages", "sent mail"},
    "Drafts": {"drafts", "draft"},
    "Trash": {"trash", "deleted items", "deleted messages", "deleted", "bin"},
    "Spam": {"spam", "junk", "junk e-mail", "junk email", "bulk mail"},
}
_NOT_READ = frozenset({"Drafts", "Trash", "Spam"})
# Not folders with emails of their own: views on other folders, and names above some.
_VIEWS = frozenset({"\\noselect", "\\nonexistent", "\\all", "\\flagged", "\\important"})

Progress = Callable[[int, int], None]


@dataclass
class SyncResult:
    """Counts of one sync, over all the connections it took."""

    # These three are of the last connection, which looks at everything again.
    folders: int = 0
    # Folders that the server didn't open.
    closed_folders: int = 0
    # Emails that the server lists and didn't hand over. The next sync asks again.
    not_handed_over: int = 0
    added: int = 0
    # Emails that another folder has too.
    copies: int = 0
    removed: int = 0
    relabelled: int = 0
    skipped_too_large: int = 0
    with_problems: int = 0

    @property
    def settled(self) -> int:
        """How many emails the next try needn't ask for again."""
        return self.added + self.copies + self.skipped_too_large


@dataclass
class _Folder:
    """What the server says about a folder."""

    name: bytes
    # What its emails are labelled with, or "" when it says nothing.
    role: str
    path: str
    source: Source | None
    validity: int
    # The numbers of its emails from the chosen day on.
    on_server: list[int]
    # Numbers of stored emails that it doesn't have any more.
    gone: set[int] = field(default_factory=set)
    # The server didn't open it. What was read from it stays.
    closed: bool = False


@dataclass(frozen=True)
class _Reading:
    """What is to be read from a folder."""

    name: bytes
    role: str
    source: Source
    known: int
    new: list[int]


@dataclass(frozen=True)
class _Details:
    size: int
    labels: list[str]
    thread: str


def sync_mailbox(
    store: InboxStore,
    server: MailServer,
    account: Account,
    since: date | None = None,
    limits: Limits | None = None,
    progress: Progress | None = None,
    result: SyncResult | None = None,
) -> SyncResult:
    """Bring the store to what the server has, from the day `since` on, or all of it.

    Emails read earlier stay, also those from before that day, as long as the server has
    them. Raises MailServerError; what was stored until then is kept, and counted in
    `result`, which the next try can go on with.
    """
    result = result or SyncResult()
    result.folders = result.closed_folders = result.not_handed_over = 0
    return _Sync(store, server, account, limits or Limits(), progress, result).run(since)


class _Sync:
    def __init__(
        self,
        store: InboxStore,
        server: MailServer,
        account: Account,
        limits: Limits,
        progress: Progress | None,
        result: SyncResult,
    ) -> None:
        self.store = store
        self.server = server
        self.account = account
        self.limits = limits
        self.progress = progress
        self.gmail = _GMAIL in server.capabilities
        self.result = result
        # Emails that the server refused one after the other.
        self.refused = 0

    def run(self, since: date | None) -> SyncResult:
        # Each step for all folders before the next one: an email that was moved is gone from
        # one folder and new in another.
        folders = self._compare(since)
        self._remove(folders)
        readings = [self._expect(folder) for folder in folders if not folder.closed]
        total, done = sum(len(reading.new) for reading in readings), 0
        for reading in readings:
            if reading.new:
                self.server.examine(reading.name)
            for start in range(0, len(reading.new), _BATCH):
                batch = reading.new[start : start + _BATCH]
                self._read(reading, batch)
                done += len(batch)
                with self.store.db:
                    place = reading.known + start + len(batch)
                    self.store.set_offset(reading.source.id, place, reading.source.finished)
                if self.progress:
                    self.progress(done, total)
            with self.store.db:
                self.store.set_offset(
                    reading.source.id, reading.known + len(reading.new), finished=True
                )
        return self.result

    # --- What is gone, and what is new --------------------------------------------------

    def _compare(self, since: date | None) -> list[_Folder]:
        found = []
        known = {s.path: s for s in self.store.sources()}
        for folder, role in chosen_folders(self.server.folders(), self.gmail):
            path = self.account.folder_url(_ALL_MAIL if self.gmail else folder.name)
            source = known.get(path)
            try:
                validity = self.server.examine(folder.name)
            except CommandRefusedError:
                self.result.closed_folders += 1
                found.append(_Folder(folder.name, role, path, source, 0, [], closed=True))
                continue
            on_server = self.server.search(since)
            seen = _Folder(folder.name, role, path, source, validity, on_server)
            if source and source.uidvalidity == validity:
                seen.gone = self._gone(source, role, on_server)
            found.append(seen)
            self.result.folders += 1
        return found

    def _gone(self, source: Source, role: str, on_server: list[int]) -> set[int]:
        """The emails that were read from an open folder and aren't there any more. Brings
        the labels of the others up to date."""
        labels = self.store.labels_of(source.id)
        known = sorted(self.store.uids(source.id))
        here, changed = set(on_server), {}
        try:
            for start in range(0, len(known), _LABELS_AT_ONCE):
                part = known[start : start + _LABELS_AT_ONCE]
                asked = range(part[0], part[-1] + 1)
                for uid, fields in self.server.fetch(asked, self._items("FLAGS")):
                    if "\\deleted" in _flags(fields):
                        continue
                    here.add(uid)
                    now = self._labels(fields, role)
                    if uid in labels and labels[uid] != now:
                        changed[uid] = now
        except CommandRefusedError:
            # The server left some out, so which ones are gone can't be told.
            here.update(known)
        self.store.set_labels(source.id, changed)
        self.result.relabelled += len(changed)
        return set(known) - here

    def _remove(self, folders: list[_Folder]) -> None:
        """Take out what is gone from the server, folders of this account included."""
        gone: dict[int, Iterable[int]] = {
            folder.source.id: folder.gone for folder in folders if folder.source and folder.gone
        }
        # When a folder's UIDVALIDITY changes, its numbers mean other emails.
        kept = {
            folder.path
            for folder in folders
            if folder.closed or (folder.source and folder.source.uidvalidity == folder.validity)
        }
        emptied = [
            source
            for source in self.store.sources()
            if Account.of(source.path) == self.account and source.path not in kept
        ]
        gone |= {source.id: self.store.uids(source.id) for source in emptied}
        self.result.removed += self.store.remove_messages(gone)
        for source in emptied:
            self.store.remove_source(source.id)

    def _expect(self, folder: _Folder) -> _Reading:
        """Work out what to read, and tell the store how much of it there is."""
        source = self.store.source(folder.path)
        if source is None:
            source = self.store.start_folder(folder.path, folder.validity)
        known = self.store.uids(source.id)
        new = [uid for uid in folder.on_server if uid not in known]
        self.store.set_size(source.id, len(known) + len(new))
        return _Reading(folder.name, folder.role, source, len(known), new)

    # --- Reading ----------------------------------------------------------------------

    def _read(self, reading: _Reading, batch: list[int]) -> None:
        details = self._details(batch, reading.role)
        self.result.not_handed_over += len(batch) - len(details)
        small: list[int] = []
        large: list[int] = []
        for uid, email in details.items():
            if email.size > self.limits.max_message_bytes:
                self._skip(reading.source, uid, email.size)
            else:
                (large if email.size > _LARGE else small).append(uid)
        for group in _groups(small, details):
            self._store(reading.source, self._whole(reading.source, group, details))
        structures = self._structures(large)
        for uid in large:
            found = self._without_attachments(uid, structures.get(uid), details[uid])
            self._store(reading.source, found or self._whole(reading.source, [uid], details))

    def _details(self, uids: list[int], role: str) -> dict[int, _Details]:
        found: dict[int, _Details] = {}
        try:
            for uid, fields in self.server.fetch(uids, self._items("FLAGS", "RFC822.SIZE")):
                size = number(fields.get("RFC822.SIZE"))
                if size is not None:
                    thread = number(fields.get("X-GM-THRID")) if self.gmail else None
                    labels = self._labels(fields, role)
                    found[uid] = _Details(size, labels, "" if thread is None else str(thread))
        except CommandRefusedError:
            if not found:
                raise
        return found

    def _whole(
        self, source: Source, uids: list[int], details: dict[int, _Details]
    ) -> list[tuple[int, ParsedMessage]]:
        found, missing = [], set(uids)
        try:
            for uid, fields in self.server.fetch(uids, ("BODY[]",)):
                if uid not in missing or "BODY[]" not in fields:
                    continue
                missing.discard(uid)
                self.refused = 0
                raw = fields["BODY[]"]
                if isinstance(raw, bytes) and len(raw) <= self.limits.max_message_bytes:
                    found.append((uid, _labelled(parse_message(raw, self.limits), details[uid])))
                else:
                    self._skip(source, uid, details[uid].size)
        except CommandRefusedError:
            if len(uids) > 1:
                # One email that the server can't read mustn't hold up the others.
                for uid in sorted(missing):
                    found += self._whole(source, [uid], details)
                return found
            self.refused += 1
            if self.refused == _MOST_REFUSED:
                # Not a few bad emails: a limit, such as Gmail's on what is read in a day.
                raise
        self.result.not_handed_over += len(missing)
        return found

    def _structures(self, uids: list[int]) -> dict[int, Value]:
        found = {}
        if uids:
            with suppress(CommandRefusedError):
                for uid, fields in self.server.fetch(uids, ("BODYSTRUCTURE",)):
                    found[uid] = fields.get("BODYSTRUCTURE")
        return found

    def _without_attachments(
        self, uid: int, structure: Value, email: _Details
    ) -> list[tuple[int, ParsedMessage]]:
        def ask(items: Sequence[str]) -> dict[str, Value]:
            found: dict[str, Value] = {}
            with suppress(CommandRefusedError):
                for _, fields in self.server.fetch([uid], items):
                    found |= fields
            return found

        parsed = read_large(ask, structure, email.size, self.limits) if structure else None
        return [(uid, _labelled(parsed, email))] if parsed else []

    def _store(self, source: Source, emails: list[tuple[int, ParsedMessage]]) -> None:
        """In one short transaction: the store isn't held while the server is asked."""
        with self.store.db:
            for uid, parsed in emails:
                copy = None if self.gmail else self.store.is_copy(source.id, parsed)
                if copy:
                    self.store.add_skipped(source.id, uid, parsed.size, copy_of(copy))
                    self.result.copies += 1
                elif self.store.add_message(source.id, uid, parsed):
                    self.result.added += 1
                    self.result.with_problems += bool(parsed.problems)

    def _skip(self, source: Source, uid: int, size: int) -> None:
        with self.store.db:
            self.store.add_skipped(source.id, uid, size, "size")
        self.result.skipped_too_large += 1

    # --- Labels -----------------------------------------------------------------------

    def _items(self, *names: str) -> tuple[str, ...]:
        return (*names, "X-GM-LABELS", "X-GM-THRID") if self.gmail else names

    def _labels(self, fields: dict[str, Value], role: str) -> list[str]:
        """An email's labels, as Gmail's export writes them."""
        flags = _flags(fields)
        names = {_OPENED if "\\seen" in flags else _UNREAD}
        if "\\draft" in flags:
            names.add("Drafts")
        if role:
            names.add(role)
        given = fields.get("X-GM-LABELS") if self.gmail else None
        for raw in given if isinstance(given, list) else ():
            if not isinstance(raw, bytes):
                continue
            if raw.startswith(b"\\"):
                own = raw.decode("ascii", "replace")
                names.add(_GMAIL_LABELS.get(own.lower(), own[1:]))
            elif (name := label_text(raw)) not in _OWN_LABELS:
                # Somebody's own label with such a name says nothing about the email.
                names.add(name)
        return sorted(names)


def _flags(fields: dict[str, Value]) -> set[str]:
    flags = fields.get("FLAGS")
    found = flags if isinstance(flags, list) else []
    return {flag.decode("ascii", "replace").lower() for flag in found if isinstance(flag, bytes)}


def _labelled(parsed: ParsedMessage, email: _Details) -> ParsedMessage:
    """With the server's labels and thread, and never with those that the email itself
    claims: a sender can write any header."""
    parsed.gm_labels = email.labels
    parsed.gm_thread_id = email.thread
    return parsed


def _groups(uids: list[int], details: dict[int, _Details]) -> Iterator[list[int]]:
    """The emails in groups that are small enough to be asked for at once."""
    group: list[int] = []
    size = 0
    for uid in uids:
        if group and size + details[uid].size > _GROUP_BYTES:
            yield group
            group, size = [], 0
        group.append(uid)
        size += details[uid].size
    if group:
        yield group


def chosen_folders(folders: list[Folder], gmail: bool) -> list[tuple[Folder, str]]:
    """The folders to read, each with what its emails are labelled with. The Sent folder
    comes first, so that of an email in two folders the store has the one you sent."""
    if gmail:
        for folder in folders:
            if "\\all" in folder.flags:
                return [(folder, "")]
        raise MailServerError(
            "Gmail doesn't show its All Mail folder to other programs. In Gmail's settings, "
            'under Labels, tick "Show in IMAP" for All Mail. Then run the command again.'
        )
    told = {role for folder in folders for flag, role in _ROLES.items() if flag in folder.flags}
    found: dict[bytes, tuple[Folder, str]] = {}
    for folder in folders:
        role = next((role for flag, role in _ROLES.items() if flag in folder.flags), "")
        if folder.name.upper() == b"INBOX":
            role = "Inbox"
        elif not role:
            last = label_text(folder.name).replace(".", "/").rpartition("/")[2].lower()
            usual = next((role for role, names in _USUAL_NAMES.items() if last in names), "")
            role = "" if usual in told else usual
        if role not in _NOT_READ and not _VIEWS & folder.flags:
            found.setdefault(folder.name, (folder, role))
    if not found:
        # Not a mailbox without mail, which would take everything out of the store.
        raise MailServerError("The server lists no folder that could have mail in it.")
    order = {"Sent": 0, "Inbox": 1}
    return sorted(found.values(), key=lambda chosen: order.get(chosen[1], 2))
