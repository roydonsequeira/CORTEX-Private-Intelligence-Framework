"""The owner's answer to one email: written from a note, changed by hand, kept until deleted.

Nothing here can send it. The page offers to copy the text, or to open it in the owner's own mail
program (docs/design/replies.md). The routes answer Quietpost's own pages only, as the rest of
the inbox does.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from quietpost.api.own_page import own_page_only
from quietpost.api.routes.inbox import MessageId, open_store
from quietpost.config import get_settings
from quietpost.inbox.store import StoredReply
from quietpost.reader.view import Email, email_view
from quietpost.replies.address import Receiver, Stop, mailto, receiver
from quietpost.replies.checks import MarkKind, marks, sources
from quietpost.replies.write import MAX_NOTE_CHARS, write_reply

MAX_TEXT_CHARS = 20_000

router = APIRouter(
    prefix="/inbox/messages/{message_id}/reply",
    tags=["inbox"],
    dependencies=[Depends(own_page_only)],
)


class _Entry(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ReceiverEntry(_Entry):
    """Who the reply goes to. With two addresses, the owner has to choose."""

    addresses: list[str]
    # Why the reply gets no address (replies/address.py).
    stops: list[Stop]
    new_address: bool
    subject: str
    own_address: str


class QuoteEntry(_Entry):
    """The sender's words that something in the reply comes from (I6)."""

    part: Literal["sender", "address", "subject", "text"]
    start: int
    end: int
    text: str


class MarkEntry(_Entry):
    """Words of the reply that the owner didn't say."""

    kind: MarkKind
    start: int
    end: int
    source: Literal["email", "nobody"]
    quote: QuoteEntry | None


class ReplyEntry(BaseModel):
    note: str
    text: str
    marks: list[MarkEntry]
    # The address the owner chose, or "".
    to: str
    # The model that wrote it, or "" when it is the owner's note.
    model: str
    # What to say about how it was written (replies/write.py), or "".
    notice: str
    # Opens the owner's mail program with the reply. None without an address, or when the
    # reply is too long for a link.
    mailto: str | None
    updated_at: str


class ReplyState(BaseModel):
    receiver: ReceiverEntry
    # None until the owner has written a note.
    reply: ReplyEntry | None


class Note(BaseModel):
    note: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_NOTE_CHARS)
    ]


class Edit(BaseModel):
    text: Annotated[str, StringConstraints(max_length=MAX_TEXT_CHARS)]
    to: str = ""


@dataclass(frozen=True)
class _Answered:
    """The email that is answered, with what a reply to it needs."""

    message: dict[str, Any]
    email: Email
    to: Receiver
    owner: str

    def state(self, stored: StoredReply | None) -> ReplyState:
        return ReplyState(
            receiver=ReceiverEntry.model_validate(self.to),
            reply=None if stored is None else self._entry(stored),
        )

    def _entry(self, stored: StoredReply) -> ReplyEntry:
        # An address that was chosen before a later import found something out about it.
        chosen = stored.to_addr if stored.to_addr in self.to.addresses else ""
        of = sources(stored.note, self.email, [self.owner])
        return ReplyEntry(
            note=stored.note,
            text=stored.text,
            marks=[MarkEntry.model_validate(m) for m in marks(stored.text, of, stored.draft)],
            to=chosen,
            model=stored.model,
            notice=stored.notice,
            mailto=mailto(self.to, chosen, stored.text),
            updated_at=stored.updated_at,
        )


def _load(message_id: int) -> tuple[_Answered, StoredReply | None]:
    with open_store() as store:
        message = store.get_message(message_id)
        if message is None:
            raise HTTPException(404, "There is no such message.")
        signals = store.get_signals(message_id)
        if signals and signals["sender"] == "owner":
            raise HTTPException(409, "You wrote this email yourself.")
        names = store.owner_names()
        stored = store.get_reply(message)
    own = {address for address, _ in names}
    to = receiver(message, signals, own)
    # The name on the address that the email was sent to, or else the one used most.
    theirs = [name for address, name in names if address == to.own_address]
    owner = next(iter([*theirs, *(name for _, name in names)]), "")
    return _Answered(message, email_view(message), to, owner), stored


def _save(answered: _Answered, reply: StoredReply) -> None:
    with open_store() as store:
        store.save_reply(answered.message, reply)


@router.get("")
def reply(message_id: MessageId) -> ReplyState:
    """Who an answer to this email goes to, and the reply that is being written."""
    answered, stored = _load(message_id)
    return answered.state(stored)


@router.post("")
async def write(message_id: MessageId, wanted: Note, request: Request) -> ReplyState:
    """Write a reply from the owner's note, in place of the one before. Without a model the
    reply is the note itself."""
    answered, before = await asyncio.to_thread(_load, message_id)
    draft = await write_reply(
        request.app.state.model_provider,
        get_settings().configured_models["chat_model"],
        answered.email,
        wanted.note,
        answered.owner,
    )
    # With one address there is nothing to choose.
    only = answered.to.addresses[0] if len(answered.to.addresses) == 1 else ""
    stored = StoredReply(
        note=wanted.note,
        draft=draft.text,
        text=draft.text,
        to_addr=before.to_addr if before and before.to_addr else only,
        model=draft.model,
        notice=draft.notice,
        updated_at=_now(),
    )
    await asyncio.to_thread(_save, answered, stored)
    return answered.state(stored)


@router.put("")
def change(message_id: MessageId, edit: Edit) -> ReplyState:
    """Keep the reply as the owner changed it, and the address they chose."""
    answered, stored = _load(message_id)
    if stored is None:
        raise HTTPException(404, "There is no reply to this email yet.")
    if edit.to and edit.to not in answered.to.addresses:
        raise HTTPException(409, "This reply can't be addressed to that address.")
    changed = replace(stored, text=edit.text, to_addr=edit.to, updated_at=_now())
    _save(answered, changed)
    return answered.state(changed)


@router.delete("", status_code=204)
def discard(message_id: MessageId) -> None:
    """Delete the reply."""
    with open_store() as store:
        message = store.get_message(message_id)
        if message is None:
            raise HTTPException(404, "There is no such message.")
        store.delete_reply(message)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
