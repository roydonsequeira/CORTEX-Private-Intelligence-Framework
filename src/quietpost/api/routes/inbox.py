"""The mailbox and the audit without a model, for the UI.

Everything here answers a person's own browser. The agent has no tool that reaches these
routes: web_fetch refuses addresses on this computer, and generated code has no network
(ADR-006).

Names, subjects, the sentence that asks and the text of a message are the sender's words.
The UI has to show them as quoted content (I6).
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict

from quietpost.audit import breaches
from quietpost.audit.footprint import organisations
from quietpost.audit.mailings import mailing_lists, never_opened
from quietpost.audit.risky import lookalike_characters, risk_reasons, risky_senders
from quietpost.audit.waiting import EARLIEST, people_waiting
from quietpost.config import get_settings
from quietpost.inbox.letter import letter_blocks
from quietpost.inbox.signals import VERSION as SIGNALS_VERSION
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore

NO_MAIL = "No mail has been read yet. Run `quietpost import FILE` with a Google Takeout .mbox file."
STILL_READING = (
    "The mail file hasn't been read to its end. If no import is running, run the same "
    "`quietpost import` command again: it goes on where it stopped."
)


def own_page_only(request: Request, response: Response) -> None:
    """Refuse a request that a web page other than Quietpost's own UI caused.

    CORS doesn't cover this. It lets a page on any local port read the API, which is
    more than mail should allow, and it doesn't stop another site from sending a POST
    with no body. A browser names the page in Origin, or says in Sec-Fetch-Site that it
    is another one; a program on this computer sends neither.
    """
    response.headers["Cache-Control"] = "no-store"
    origin = request.headers.get("origin")
    if origin is None:
        own = request.headers.get("sec-fetch-site", "none") in ("none", "same-origin")
    else:
        allowed = get_settings().cors_origins
        same = origin.partition("://")[2] == request.headers.get("host")
        own = same or origin in allowed or "*" in allowed
    if not own:
        raise HTTPException(403, "Only Quietpost's own pages can read mail.")


router = APIRouter(prefix="/inbox", tags=["inbox"], dependencies=[Depends(own_page_only)])


class _Entry(BaseModel):
    """Read from the audit's own objects, by attribute."""

    model_config = ConfigDict(from_attributes=True)


class BreachList(BaseModel):
    """The breach list in use, and whom to name wherever a breach is shown."""

    saved_at: str
    entries: int
    # None for the demo's list, which is made up.
    source: str | None
    source_url: str | None


class Mailbox(BaseModel):
    """What has been read. `reading` also stands for an import that stopped half-way."""

    state: Literal["empty", "reading", "ready"]
    demo: bool = False
    file: str = ""
    # How far into the file the import is.
    read_bytes: int = 0
    total_bytes: int = 0
    # When the import last saved its progress.
    read_at: str | None = None
    messages: int = 0
    # Messages over the size limit.
    skipped: int = 0
    first: str | None = None
    last: str | None = None


class WaitingEntry(_Entry):
    message_id: int
    date: str
    days: int
    from_name: str
    from_addr: str
    subject: str
    ask: str
    # False for a sender the owner never wrote to: shown apart.
    known: bool
    wrote_since: str | None
    dismissed: bool = False


class Waiting(BaseModel):
    entries: list[WaitingEntry]


class Newsletter(_Entry):
    name: str
    address: str
    domain: str
    messages: int
    first: str
    last: str
    unsubscribe: Literal["one-click", "link", "email", "none"]
    message_id: int


class Newsletters(BaseModel):
    # Every list, opened or not.
    lists: int
    # False when no message says whether it was opened, as outside Gmail's export.
    opens_known: bool
    never_opened: list[Newsletter]


class BreachEntry(_Entry):
    title: str
    breached: str
    accounts: int
    data: list[str]
    # False when the catalogue marks the breach as unconfirmed.
    verified: bool
    # Whether there was already mail from the organisation when it was breached.
    known_before: bool


class OrganisationEntry(_Entry):
    domain: str
    name: str
    evidence: list[Literal["account", "purchase", "mailing", "notice"]]
    has_account: bool
    messages: int
    first: str
    last: str
    message_id: int
    breaches: list[BreachEntry] = []


class Organisations(BaseModel):
    organisations: list[OrganisationEntry]
    # None until the list is downloaded, which only a click does.
    breach_list: BreachList | None


class RiskyEntry(_Entry):
    from_name: str
    from_addr: str
    # The characters that make the address look like another one.
    marked: list[tuple[int, int]]
    reasons: list[str]
    imitates: str
    messages: int
    subject: str
    date: str
    message_id: int


class Risky(BaseModel):
    senders: list[RiskyEntry]
    # A contact's name on an address the owner doesn't know, and nothing else to say.
    new_addresses: list[RiskyEntry]


class Attachment(BaseModel):
    name: str
    size: int


class LetterLink(_Entry):
    address: str
    # "" for an address that names no site, such as a phone number.
    host: str
    # The site its text names, when it goes to another one.
    claims: str


class LetterPiece(_Entry):
    text: str
    link: LetterLink | None


class LetterBlock(_Entry):
    """A paragraph, a hidden one, or an image that wasn't loaded (inbox/letter.py)."""

    kind: Literal["text", "hidden", "image"]
    pieces: list[LetterPiece]
    name: str
    host: str
    links: list[LetterLink]


class Message(BaseModel):
    """One email, for the sheet that shows where a finding comes from."""

    id: int
    message_id: str
    date: str | None
    date_raw: str
    from_name: str
    from_addr: str
    to: list[str]
    cc: list[str]
    subject: str
    blocks: list[LetterBlock]
    text_truncated: bool
    # The email also came in an HTML version, whose text isn't kept, with these links.
    other_links: list[LetterLink]
    attachments: list[Attachment]
    problems: list[str]
    auth_results: list[str]
    # What inbox/signals.py found; empty until the mailbox has been analysed.
    signals: dict[str, Any]
    # What it fails (audit/risky.py), and the characters that make its sender's address
    # look like the one in signals["lookalike_of"].
    reasons: list[str]
    marked: list[tuple[int, int]]


class AuditResults:
    """The last result of each section, kept until the mailbox or the day changes.

    A section takes seconds on a large mailbox, and the UI asks for it on every visit.
    One lock for all of them: the work is plain Python, so two at once finish no sooner.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._kept: dict[str, tuple[object, Any]] = {}

    def get[T](self, section: str, store: InboxStore, work: Callable[[InboxStore], T]) -> T:
        """The section's result, worked out by `work` unless nothing changed."""
        with self._lock:
            for _ in range(2):
                with store.snapshot():
                    if mailbox_state(store) == "ready":
                        stamp = _stamp(store)
                        kept = self._kept.get(section)
                        if kept is None or kept[0] != stamp:
                            kept = (stamp, work(store))
                            self._kept[section] = kept
                        result: T = kept[1]
                        return result
                _analyse(store)
        raise HTTPException(409, "The mailbox changed while it was being read. Try again.")


def mailbox_state(store: InboxStore) -> Literal["empty", "reading", "unanalysed", "ready"]:
    sources = store.sources()
    if not sources:
        return "empty"
    if not all(source.finished for source in sources):
        return "reading"
    count, version = store.signals_state()
    if count != store.message_count() or (count and version != SIGNALS_VERSION):
        return "unanalysed"
    return "ready"


def _analyse(store: InboxStore) -> None:
    """Compute the signals when an import was stopped before it did, or when they were
    made by an earlier version's rules. 409 when there's nothing to compute them from."""
    state = mailbox_state(store)
    if state == "empty":
        raise HTTPException(409, NO_MAIL)
    if state == "reading":
        raise HTTPException(409, STILL_READING)
    try:
        refresh_signals(store)
    except sqlite3.IntegrityError as error:
        # An import removed messages meanwhile.
        raise HTTPException(409, STILL_READING) from error


def _stamp(store: InboxStore) -> object:
    """Differs whenever a section could come out differently."""
    return (
        [(s.id, s.path, s.offset, s.updated_at) for s in store.sources()],
        store.message_count(),
        store.catalogue_info(),
        datetime.now(UTC).date(),
    )


@contextmanager
def open_store() -> Iterator[InboxStore]:
    """The mail store, for one request. 409 when no mail has been read, so that asking
    never creates an empty one."""
    path = get_settings().inbox_file
    if not path.is_file():
        raise HTTPException(409, NO_MAIL)
    with InboxStore(path) as store:
        yield store


def _section[T](request: Request, name: str, work: Callable[[InboxStore], T]) -> T:
    results: AuditResults = request.app.state.audit_results
    with open_store() as store:
        return results.get(name, store, work)


def _is_demo(store: InboxStore) -> bool:
    return any(source.demo for source in store.sources())


def _breach_list(store: InboxStore) -> BreachList | None:
    info = store.catalogue_info()
    if info is None:
        return None
    demo = _is_demo(store)
    return BreachList(
        saved_at=info["downloaded_at"],
        entries=info["entries"],
        source=None if demo else breaches.SOURCE,
        source_url=None if demo else breaches.SOURCE_URL,
    )


# These are plain functions, so FastAPI runs them in threads: reading a large mailbox
# must not hold up the rest of the API.


@router.get("")
def mailbox() -> Mailbox:
    """What has been read so far. Answers during an import too."""
    path = get_settings().inbox_file
    if not path.is_file():
        return Mailbox(state="empty")
    with InboxStore(path) as store, store.snapshot():
        sources = store.sources()
        if not sources:
            return Mailbox(state="empty")
        latest = max(sources, key=lambda s: (not s.finished, s.updated_at))
        tomorrow = datetime.now(UTC) + timedelta(days=1)
        dates = store.date_range(EARLIEST.isoformat(), tomorrow.isoformat())
        return Mailbox(
            state="ready" if all(s.finished for s in sources) else "reading",
            demo=_is_demo(store),
            file=Path(latest.path).name,
            read_bytes=latest.offset,
            total_bytes=latest.size,
            read_at=latest.updated_at,
            messages=store.message_count(),
            skipped=store.skipped_count(),
            first=dates[0] if dates else None,
            last=dates[1] if dates else None,
        )


@router.get("/waiting")
def waiting(request: Request) -> Waiting:
    """People waiting on you, the newest first, with the ones you dismissed marked."""
    with open_store() as store:
        results: AuditResults = request.app.state.audit_results
        # The keys are kept with the list, so a dismissal doesn't work it out again.
        found = results.get(
            "waiting",
            store,
            lambda s: [(w, s.dismissal_key(w.message_id)) for w in people_waiting(s)],
        )
        dismissed = store.dismissed_keys()
    entries = []
    for entry, key in found:
        shown = WaitingEntry.model_validate(entry)
        shown.dismissed = key in dismissed
        entries.append(shown)
    return Waiting(entries=entries)


MessageId = Annotated[int, PathParam(ge=1, le=2**63 - 1)]


@router.put("/waiting/{message_id}/dismissed", status_code=204)
def dismiss(message_id: MessageId) -> None:
    """Take an entry off the list of people waiting."""
    _set_dismissed(message_id, True)


@router.delete("/waiting/{message_id}/dismissed", status_code=204)
def restore(message_id: MessageId) -> None:
    """Put a dismissed entry back."""
    _set_dismissed(message_id, False)


def _set_dismissed(message_id: int, dismissed: bool) -> None:
    with open_store() as store:
        key = store.dismissal_key(message_id)
        if key is None:
            raise HTTPException(404, "There is no such message.")
        store.set_dismissed(key, dismissed)


@router.get("/newsletters")
def newsletters(request: Request) -> Newsletters:
    """The newsletters you never open."""
    lists = _section(request, "newsletters", mailing_lists)
    return Newsletters(
        lists=len(lists),
        opens_known=any(found.opened or found.unopened for found in lists),
        never_opened=[Newsletter.model_validate(found) for found in never_opened(lists)],
    )


@router.get("/organisations")
def organisation_list(request: Request) -> Organisations:
    """Who has your data, with the known breaches of each."""

    def work(store: InboxStore) -> Organisations:
        found = organisations(store)
        entries = {o.domain: OrganisationEntry.model_validate(o) for o in found}
        for match in breaches.find_breaches(store, found):
            breach = match.breach
            entries[match.organisation.domain].breaches.append(
                BreachEntry(
                    title=breach.title,
                    breached=breach.breached,
                    accounts=breach.accounts,
                    data=list(breach.data),
                    verified=breach.verified,
                    known_before=match.known_before,
                )
            )
        return Organisations(
            organisations=list(entries.values()), breach_list=_breach_list(store)
        )

    return _section(request, "organisations", work)


@router.post("/breach-list")
def download_breach_list() -> BreachList:
    """Download the public breach list. The one route here that connects to anything: it
    sends one request, with nothing from the mailbox in it."""
    with open_store() as store:
        if _is_demo(store):
            raise HTTPException(409, "The demo has a made-up breach list and downloads nothing.")
        try:
            breaches.refresh_catalogue(store)
        except breaches.CatalogueError as error:
            raise HTTPException(502, str(error)) from error
        found = _breach_list(store)
    assert found is not None
    return found


@router.get("/risky")
def risky(request: Request) -> Risky:
    """Senders whose mail fails a check."""
    found = _section(request, "risky", risky_senders)
    return Risky(
        senders=[RiskyEntry.model_validate(r) for r in found if not r.only_new_address],
        new_addresses=[RiskyEntry.model_validate(r) for r in found if r.only_new_address],
    )


@router.get("/messages/{message_id}")
def message(message_id: MessageId) -> Message:
    """One email as text. Nothing in it is loaded or followed."""
    with open_store() as store:
        found = store.get_message(message_id)
        signals = store.get_signals(message_id)
    if found is None:
        raise HTTPException(404, "There is no such message.")
    names = ("message_id", "date", "date_raw", "from_name", "from_addr", "subject")
    marks = found["marks"]
    reasons = risk_reasons(signals) if signals else ()
    imitates = signals["lookalike_of"] if signals and "lookalike-domain" in reasons else ""
    return Message(
        id=found["id"],
        to=found["to_addrs"],
        cc=found["cc_addrs"],
        blocks=[LetterBlock.model_validate(b) for b in letter_blocks(found["text"], marks)],
        text_truncated=found["text_truncated"],
        other_links=[
            LetterLink(address=m.value, host=m.host, claims=m.claims)
            for m in marks
            if m.kind == "other-link"
        ],
        attachments=[Attachment(name=name, size=size) for name, size in found["attachments"]],
        problems=found["problems"],
        auth_results=found["auth_results"],
        signals={k: v for k, v in (signals or {}).items() if k not in ("message_id", "version")},
        reasons=list(reasons),
        marked=lookalike_characters(found["from_addr"], imitates),
        **{name: found[name] for name in names},
    )
