"""The owner's reply to an email over HTTP (api/routes/replies.py), and how the store keeps it."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from quietpost.api.routes import replies
from quietpost.api.server import create_app
from quietpost.config import get_settings
from quietpost.exceptions import QuietpostModelError
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.mime import parse_message
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore, StoredReply
from quietpost.mail_cli import import_file
from quietpost.models.provider import ModelResponse
from quietpost.replies.write import MAX_NOTE_CHARS
from tests.unit.test_inbox import write_mbox
from tests.unit.test_inbox_api import OTHER_PAGES
from tests.unit.test_reader import FakeModel


def mail(
    number: int = 1,
    sender: str = "Priya Menon <priya@mail.example>",
    text: str = "",
    **headers: str,
) -> bytes:
    fields = {
        "From": sender,
        "To": "Anika Rao <anika@home.example>",
        "Subject": f"Dinner bill {number}",
        "Message-ID": f"<ask-{number}@mail.example>",
        "Date": "Fri, 20 Mar 2026 10:00:00 +0000",
    } | {name.replace("_", "-"): value for name, value in headers.items()}
    head = "".join(f"{name}: {value}\n" for name, value in fields.items())
    text = text or "Hi Anika,\n\nI sent ₹1,500 for the dinner bill. Did it come through?\n\nPriya"
    return f"{head}Content-Type: text/plain; charset=utf-8\n\n{text}\n".encode()


SENT = mail(
    9, "Anika Rao <anika@home.example>", "Hi Priya, see you!", To="priya@mail.example",
    X_Gmail_Labels="Sent", Subject="Dinner",
)  # fmt: skip


def fill(tmp_path: Path, *messages: bytes, signals: bool = True) -> None:
    with InboxStore(get_settings().inbox_file) as store:
        import_mbox(store, write_mbox(tmp_path / "mail.mbox", *messages))
        if signals:
            refresh_signals(store)


@pytest.fixture
def app() -> FastAPI:
    made = create_app()
    made.state.model_provider = FakeModel(
        {"text": "Yes, the ₹1,500 came through, thank you! I'll pay her back on Friday."}
    )
    return made


@pytest_asyncio.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as opened:
        yield opened


async def ask(
    client: httpx.AsyncClient, method: str, message: int = 1, status: int = 200, **body: Any
) -> dict[str, Any]:
    response = await client.request(method, f"/inbox/messages/{message}/reply", json=body or None)
    assert response.status_code == status, response.text
    found: dict[str, Any] = response.json() if response.content else {}
    return found


# --- Over HTTP --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_reply_is_written_changed_kept_and_deleted(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    fill(tmp_path, mail(), SENT)
    before = await ask(client, "GET")
    assert before["reply"] is None
    assert before["receiver"] == {
        "addresses": ["priya@mail.example"], "stops": [], "new_address": False,
        "subject": "Re: Dinner bill 1", "own_address": "anika@home.example",
    }  # fmt: skip

    written = (await ask(client, "POST", note="  yes it came thx, pay her fri "))["reply"]
    assert written["text"] == (
        "Hi Priya,\n\nYes, the ₹1,500 came through, thank you! I'll pay her back on Friday.\n\nAnika"
    )
    assert (written["note"], written["model"]) == ("yes it came thx, pay her fri", "qwen2.5:7b")
    assert (written["to"], written["notice"]) == ("priya@mail.example", "")
    assert written["mailto"].startswith("mailto:priya@mail.example?subject=Re%3A%20Dinner")
    [mark] = written["marks"]
    assert (mark["kind"], mark["source"], mark["quote"]["text"]) == ("sum", "email", "₹1,500")
    assert written["text"][mark["start"] : mark["end"]] == "₹1,500"

    text = written["text"].replace("Friday.", "Friday at 9 pm.")
    changed = (await ask(client, "PUT", text=text, to="priya@mail.example"))["reply"]
    assert changed["text"] == text
    assert changed["marks"] == [mark]  # what the owner typed needs none
    assert (await ask(client, "GET"))["reply"] == changed

    await ask(client, "DELETE", status=204)
    assert (await ask(client, "GET"))["reply"] is None
    await ask(client, "PUT", status=404, text="x")


@pytest.mark.asyncio
async def test_with_two_addresses_the_owner_chooses(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    fill(tmp_path, mail(Reply_To="Priya <p@evil.example>"), SENT)
    written = await ask(client, "POST", note="yes, fri")
    assert written["receiver"]["addresses"] == ["priya@mail.example", "p@evil.example"]
    assert (written["reply"]["to"], written["reply"]["mailto"]) == ("", None)
    text = written["reply"]["text"]
    chosen = (await ask(client, "PUT", text=text, to="p@evil.example"))["reply"]
    assert chosen["mailto"].startswith("mailto:p@evil.example?")
    # Writing it again keeps the choice, and no other address is taken.
    assert (await ask(client, "POST", note="yes, fri"))["reply"]["to"] == "p@evil.example"
    await ask(client, "PUT", status=409, text=text, to="someone@else.example")


@pytest.mark.asyncio
async def test_an_address_that_was_chosen_goes_when_its_sender_fails_a_check(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    fill(tmp_path, mail(), SENT)
    assert (await ask(client, "POST", note="yes, fri"))["reply"]["to"] == "priya@mail.example"
    with InboxStore(get_settings().inbox_file) as store, store.db:
        store.db.execute("UPDATE signals SET dmarc = 'fail'")
    found = await ask(client, "GET")
    assert found["receiver"]["stops"] == ["failed-sender-check"]
    assert (found["reply"]["to"], found["reply"]["mailto"]) == ("", None)


@pytest.mark.asyncio
async def test_a_reply_to_a_risky_sender_gets_no_address(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    fill(tmp_path, mail(List_Id="<news.mail.example>"), SENT)
    written = await ask(client, "POST", note="yes, fri")
    assert written["receiver"]["stops"] == ["mailing-list"]
    assert written["receiver"]["addresses"] == []
    # The text is there to be copied.
    assert written["reply"]["mailto"] is None and "Friday" in written["reply"]["text"]


@pytest.mark.asyncio
async def test_without_a_model_the_note_becomes_the_reply(
    client: httpx.AsyncClient, app: FastAPI, tmp_path: Path
) -> None:
    class Down(FakeModel):
        async def complete(self, *_: Any, **__: Any) -> ModelResponse:
            raise QuietpostModelError("Cannot reach Ollama")

    app.state.model_provider = Down({})
    fill(tmp_path, mail(), SENT)
    written = (await ask(client, "POST", note="yes it came"))["reply"]
    assert written["text"] == "Hi Priya,\n\nYes it came.\n\nAnika"
    assert (written["model"], written["notice"], written["marks"]) == ("", "no-model", [])


@pytest.mark.asyncio
async def test_mail_from_before_and_mail_that_was_not_analysed_get_no_address(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    fill(tmp_path, mail(), SENT, signals=False)
    assert (await ask(client, "GET"))["receiver"]["stops"] == ["not-checked"]
    with InboxStore(get_settings().inbox_file) as store:
        refresh_signals(store)
        with store.db:
            store.db.execute("UPDATE messages SET reply_to = NULL")
    assert (await ask(client, "GET"))["receiver"]["stops"] == ["reply-to-unknown"]


@pytest.mark.asyncio
async def test_what_can_not_be_answered(client: httpx.AsyncClient, tmp_path: Path) -> None:
    await ask(client, "GET", status=409)  # no mail has been read
    assert not get_settings().inbox_file.exists()
    fill(tmp_path, mail(), SENT)
    for method, body in (("GET", {}), ("POST", {"note": "x"}), ("DELETE", {})):
        await ask(client, method, 999, status=404, **body)
    for method, body in (("GET", {}), ("POST", {"note": "x"})):
        detail = await ask(client, method, 2, status=409, **body)
        assert detail["detail"] == "You wrote this email yourself."
    for note in ("", "   ", "x" * (MAX_NOTE_CHARS + 1)):
        await ask(client, "POST", status=422, note=note)
    await ask(client, "PUT", status=422, text="x" * (replies.MAX_TEXT_CHARS + 1))


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", OTHER_PAGES)
async def test_another_page_can_not_use_it(
    client: httpx.AsyncClient, app: FastAPI, tmp_path: Path, headers: dict[str, str]
) -> None:
    fill(tmp_path, mail(), SENT)
    methods = {method for route in replies.router.routes for method in route.methods}  # type: ignore[attr-defined]
    assert methods == {"GET", "POST", "PUT", "DELETE"}
    for method in methods:
        response = await client.request(
            method, "/inbox/messages/1/reply", json={"note": "x", "text": "x"}, headers=headers
        )
        assert response.status_code == 403
    assert app.state.model_provider.calls == []
    assert (await ask(client, "GET"))["reply"] is None


# --- In the store --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "addresses"),
    [
        ("Reply-To: Priya <P@Other.example>\n", ["p@other.example"]),
        ("Reply-To: a@x.example, B <b@y.example>\n", ["a@x.example", "b@y.example"]),
        # Programs differ in which of two headers they use, so both are kept.
        ("Reply-To: a@x.example\nReply-To: b@y.example\n", ["a@x.example", "b@y.example"]),
        # A name that hides another address in front, as in From.
        ("Reply-To: =?utf-8?q?Bank_=3Cbilling=40bank.example=3E=2C?= <a@evil.example>\n",
         ["a@evil.example"]),
        ("Reply-To: nobody\n", []),
        ("", []),
    ],
)  # fmt: skip
def test_the_address_for_answers_is_read(header: str, addresses: list[str]) -> None:
    assert parse_message(header.encode() + mail()).reply_to == addresses


def reply(text: str = "Yes") -> StoredReply:
    return StoredReply("yes", text, text, "", "m", "", "2026-03-21T10:00:00+00:00")


def test_an_older_store_does_not_know_the_address_for_answers(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with InboxStore(path) as store:
        import_mbox(store, write_mbox(tmp_path / "a.mbox", mail(Reply_To="a@x.example")))
    with sqlite3.connect(path) as raw:
        raw.execute("ALTER TABLE messages DROP COLUMN reply_to")
        raw.execute("DROP TABLE replies")
        raw.execute("PRAGMA user_version=6")
    raw.close()
    with InboxStore(path) as store:
        old = store.get_message(1)
        assert old is not None and old["reply_to"] is None
        store.save_reply(old, reply())
        assert store.get_reply(old) == reply()
        import_mbox(store, write_mbox(tmp_path / "b.mbox", mail(2, Reply_To="b@x.example")))
        new = store.get_message(2)
        assert new is not None and new["reply_to"] == ["b@x.example"]


def test_a_reply_outlives_a_newer_export_and_goes_with_its_email(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def imported(name: str, *messages: bytes) -> None:
        assert import_file(write_mbox(tmp_path / name, *messages), replace=True) == 0

    (tmp_path / "quietpost.yaml").write_text("", encoding="utf-8")
    get_settings.cache_clear()
    path = get_settings().inbox_file
    imported("a.mbox", mail(1), mail(2), SENT)
    with InboxStore(path) as store:
        for number in (1, 2):
            message = store.get_message(number)
            assert message is not None
            store.save_reply(message, reply(f"zebra{number}"))
    # The same mailbox, exported again: other places, and one email is gone.
    imported("b.mbox", SENT, mail(2))
    with InboxStore(path) as store:
        found = [store.get_message(number) for number in (1, 2)]
        kept = [store.get_reply(message) for message in found if message]
        assert kept == [None, reply("zebra2")]
    left = path.read_bytes()
    assert b"zebra2" in left and b"zebra1" not in left
    capsys.readouterr()


def test_a_reply_that_is_deleted_leaves_the_file(tmp_path: Path) -> None:
    path = tmp_path / "inbox.db"
    with InboxStore(path) as store:
        import_mbox(store, write_mbox(tmp_path / "a.mbox", mail()))
        message = store.get_message(1)
        assert message is not None
        store.save_reply(message, reply("zebra " * 2_000))
        store.save_reply(message, reply("horse " * 2_000))
        assert b"zebra" not in _files(path)
        store.delete_reply(message)
        assert store.get_reply(message) is None and store.drop_orphaned_replies() == 0
        assert b"horse" not in _files(path)


def _files(path: Path) -> bytes:
    """What the database and the files beside it hold."""
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    return b"".join(file.read_bytes() for file in path.parent.glob("inbox.db*"))


def test_the_owner_s_names(tmp_path: Path) -> None:
    messages = [
        mail(n, sender, "x", X_Gmail_Labels="Sent", To="p@mail.example")
        for n, sender in enumerate(
            ["Anika Rao <a@home.example>", "a@home.example", "Anika Rao <a@home.example>",
             "A. Rao <work@corp.example>"]
        )
    ]  # fmt: skip
    with InboxStore(tmp_path / "inbox.db") as store:
        import_mbox(store, write_mbox(tmp_path / "a.mbox", *messages, mail(7)))
        assert store.owner_names() == []
        refresh_signals(store)
        assert store.owner_names() == [
            ("a@home.example", "Anika Rao"), ("work@corp.example", "A. Rao"), ("a@home.example", ""),
        ]  # fmt: skip
