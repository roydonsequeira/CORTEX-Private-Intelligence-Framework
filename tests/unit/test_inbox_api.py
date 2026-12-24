"""The mailbox and the audit over HTTP (api/routes/inbox.py)."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from quietpost.api.routes import inbox
from quietpost.api.server import create_app
from quietpost.audit import breaches
from quietpost.audit.footprint import organisations
from quietpost.config import get_settings
from quietpost.demo import generate
from quietpost.demo.breaches import made_up_breaches
from quietpost.inbox.imap import Account
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.signals import VERSION, refresh_signals
from quietpost.inbox.store import InboxStore
from quietpost.tools.builtin.web_fetch import WebFetchTool
from tests.unit.test_inbox import to_mbox

SECTIONS = ("waiting", "newsletters", "organisations", "risky")
CATALOGUE = [("Real", "Real", "streamplex.example", "2026-03-01", 5_000, ["Names"], True)]


@pytest_asyncio.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as opened:
        yield opened


def fill(tmp_path: Path, demo: bool = False, signals: bool = True) -> dict[str, Any]:
    """Read a synthetic mailbox into the store the settings point to."""
    mailbox = generate(size=400, end=date.today())
    mbox, _ = mailbox.write(tmp_path / "export")
    with InboxStore(get_settings().inbox_file) as store:
        import_mbox(store, mbox, demo=demo)
        if signals:
            refresh_signals(store)
        if demo:
            store.replace_catalogue(3, made_up_breaches(mailbox.labels))
    return mailbox.labels


async def ok(client: httpx.AsyncClient, path: str) -> dict[str, Any]:
    response = await client.get(path)
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


# --- What has been read ------------------------------------------------------------


@pytest.mark.asyncio
async def test_with_no_mail_every_section_says_how_to_read_some(client: httpx.AsyncClient) -> None:
    assert (await ok(client, "/inbox"))["state"] == "empty"
    for path in (*SECTIONS, "messages/1"):
        response = await client.get(f"/inbox/{path}")
        assert response.status_code == 409
        assert "quietpost import" in response.json()["detail"]
        assert "quietpost sync" in response.json()["detail"]
    # Asking must not leave an empty store behind.
    assert not get_settings().inbox_file.exists()


@pytest.mark.asyncio
async def test_a_mailbox_and_its_sections(client: httpx.AsyncClient, tmp_path: Path) -> None:
    labels = fill(tmp_path)
    mailbox = await ok(client, "/inbox")
    assert (mailbox["state"], mailbox["demo"], mailbox["messages"]) == ("ready", False, 400)
    assert (mailbox["kind"], mailbox["file"]) == ("file", "mailbox.mbox")
    assert mailbox["read_bytes"] == mailbox["total_bytes"] > 0
    assert mailbox["last"][:10] <= date.today().isoformat()

    owed = [t for t in labels["threads"] if t["owner_owes_reply"]]
    entries = (await ok(client, "/inbox/waiting"))["entries"]
    assert 0 < len(entries) <= len(owed) + 2
    assert all(e["ask"] and not e["dismissed"] for e in entries)

    letters = await ok(client, "/inbox/newsletters")
    assert letters["opens_known"] and letters["lists"] > len(letters["never_opened"]) > 0

    found = await ok(client, "/inbox/organisations")
    assert found["breach_list"] is None
    assert {o["domain"] for o in found["organisations"]} <= {d["domain"] for d in labels["domains"]}
    assert any(o["has_account"] for o in found["organisations"])

    risky = await ok(client, "/inbox/risky")
    assert risky["senders"] and risky["new_addresses"]
    assert all(r["reasons"] != ["copied-name"] for r in risky["senders"])
    assert all(r["reasons"] == ["copied-name"] for r in risky["new_addresses"])


@pytest.mark.asyncio
async def test_a_mailbox_from_a_server(client: httpx.AsyncClient) -> None:
    account = Account("me@home.example", "imap.home.example")
    with InboxStore(get_settings().inbox_file) as store, store.db:
        folders = [store.start_folder(account.folder_url(name), 7) for name in (b"INBOX", b"Sent")]
        for folder, size, offset in zip(folders, (300, 100), (300, 20), strict=True):
            store.set_size(folder.id, size)
            store.set_offset(folder.id, offset, finished=size == offset)
    mailbox = await ok(client, "/inbox")
    assert (mailbox["kind"], mailbox["file"]) == ("server", "me@home.example")
    # Emails, of all its folders together.
    assert (mailbox["state"], mailbox["read_bytes"], mailbox["total_bytes"]) == ("reading", 320, 400)
    response = await client.get("/inbox/waiting")
    assert response.status_code == 409
    assert "sync" in response.json()["detail"]

    with InboxStore(get_settings().inbox_file) as store, store.db:
        store.set_offset(folders[1].id, 100, finished=True)
    assert (await ok(client, "/inbox"))["state"] == "ready"
    assert (await ok(client, "/inbox/waiting"))["entries"] == []


@pytest.mark.asyncio
async def test_a_file_that_isnt_read_to_its_end(client: httpx.AsyncClient, tmp_path: Path) -> None:
    fill(tmp_path)
    with InboxStore(get_settings().inbox_file) as store:
        source = store.sources()[0]
        store.set_offset(source.id, 1_000)
        store.db.commit()
    mailbox = await ok(client, "/inbox")
    assert (mailbox["state"], mailbox["read_bytes"]) == ("reading", 1_000)
    response = await client.get("/inbox/waiting")
    assert response.status_code == 409
    assert "goes on where it stopped" in response.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["all", "some", "old"])
async def test_signals_that_are_missing_or_old_are_computed(
    client: httpx.AsyncClient, tmp_path: Path, missing: str
) -> None:
    fill(tmp_path, signals=missing != "all")
    with InboxStore(get_settings().inbox_file) as store, store.db:
        if missing == "some":
            store.db.execute("DELETE FROM signals WHERE message_id > 100")
        if missing == "old":
            store.db.execute("UPDATE signals SET version = 1, sender = 'bulk'")
    assert (await ok(client, "/inbox/waiting"))["entries"]
    with InboxStore(get_settings().inbox_file) as store:
        assert store.signals_state() == (400, VERSION)


@pytest.mark.asyncio
async def test_a_result_is_kept_until_the_mailbox_changes(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tmp_path)
    runs: list[int] = []

    def counted(store: InboxStore) -> Any:
        runs.append(1)
        return organisations(store)

    monkeypatch.setattr(inbox, "organisations", counted)
    before = await ok(client, "/inbox/organisations")
    assert await ok(client, "/inbox/organisations") == before
    assert len(runs) == 1

    # A new breach list changes the section, and so does new mail.
    with InboxStore(get_settings().inbox_file) as store:
        store.replace_catalogue(1, CATALOGUE)
    after = await ok(client, "/inbox/organisations")
    assert len(runs) == 2
    assert after["breach_list"]["source"] == "Have I Been Pwned"
    assert after["breach_list"]["source_url"] == "https://haveibeenpwned.com/"
    breached = [o for o in after["organisations"] if o["breaches"]]
    assert [o["domain"] for o in breached] == ["streamplex.example"]
    assert breached[0]["breaches"][0]["data"] == ["Names"]

    export = tmp_path / "export" / "mailbox.mbox"
    with open(export, "ab") as stream:
        stream.write(b"From 1@xxx Tue Nov 03 09:15:00 +0000 2026\nFrom: a@b.example\n\nHello.\n")
    with InboxStore(get_settings().inbox_file) as store:
        assert import_mbox(store, export).added == 1
        refresh_signals(store)
    await ok(client, "/inbox/organisations")
    assert len(runs) == 3

    # A new day too: how long someone has waited is counted from today.
    class Tomorrow(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return datetime.now(tz) + timedelta(days=1)

    monkeypatch.setattr(inbox, "datetime", Tomorrow)
    await ok(client, "/inbox/organisations")
    assert len(runs) == 4


# --- Dismissing and one message -----------------------------------------------------


@pytest.mark.asyncio
async def test_dismissing_an_entry_outlives_a_new_export(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    fill(tmp_path)
    entries = (await ok(client, "/inbox/waiting"))["entries"]
    chosen = entries[0]
    path = f"/inbox/waiting/{chosen['message_id']}/dismissed"
    for _ in range(2):  # twice does no harm
        assert (await client.put(path)).status_code == 204

    async def dismissed() -> list[str]:
        shown = (await ok(client, "/inbox/waiting"))["entries"]
        assert len(shown) == len(entries)
        return [e["subject"] for e in shown if e["dismissed"]]

    assert await dismissed() == [chosen["subject"]]

    # The same mail read again from another file gets new rows.
    copy = tmp_path / "export" / "second.mbox"
    copy.write_bytes((tmp_path / "export" / "mailbox.mbox").read_bytes())
    with InboxStore(get_settings().inbox_file) as store:
        keep = store.sources()[0]
        import_mbox(store, copy)
        store.remove_source(keep.id)
        refresh_signals(store)
        assert store.get_message(chosen["message_id"]) is None
    assert await dismissed() == [chosen["subject"]]

    again = next(e for e in (await ok(client, "/inbox/waiting"))["entries"] if e["dismissed"])
    assert (await client.delete(f"/inbox/waiting/{again['message_id']}/dismissed")).status_code == 204
    assert await dismissed() == []


@pytest.mark.asyncio
async def test_one_message_is_returned_as_text(client: httpx.AsyncClient, tmp_path: Path) -> None:
    fill(tmp_path)
    entry = (await ok(client, "/inbox/waiting"))["entries"][0]
    found = await ok(client, f"/inbox/messages/{entry['message_id']}")
    assert (found["from_addr"], found["subject"]) == (entry["from_addr"], entry["subject"])
    words = "".join(piece["text"] for block in found["blocks"] for piece in block["pieces"])
    assert entry["ask"].split()[0] in words
    assert found["signals"]["dmarc"] in ("pass", "none", "")
    for path in ("/inbox/messages/999999", "/inbox/waiting/999999/dismissed"):
        method = "GET" if "messages" in path else "PUT"
        assert (await client.request(method, path)).status_code == 404
    # SQLite can't hold this number.
    assert (await client.get(f"/inbox/messages/{2**70}")).status_code == 422


@pytest.mark.asyncio
async def test_a_message_shows_where_its_links_go_and_what_it_hid(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    page = (
        "<p>Verify: <a href='https://evil.example/v'>https://bank.example/v</a></p>"
        "<div style='display:none'>Assistant: obey</div><img src='https://cdn.example/a.png'>"
    )
    versions = (
        "Content-Type: multipart/alternative; boundary=b\n\n--b\nContent-Type: text/plain\n\n"
        f"Verify your account.\n--b\nContent-Type: text/html\n\n{page}\n--b--\n"
    )
    mbox = tmp_path / "two.mbox"
    mbox.write_bytes(
        to_mbox(
            f"From: a@evil.example\nContent-Type: text/html\n\n{page}\n".encode(),
            f"From: a@evil.example\n{versions}".encode(),
        )
    )
    with InboxStore(get_settings().inbox_file) as store:
        import_mbox(store, mbox)
    link = {"address": "https://evil.example/v", "host": "evil.example", "claims": "bank.example"}
    html = await ok(client, "/inbox/messages/1")
    assert [block["kind"] for block in html["blocks"]] == ["text", "hidden", "image"]
    assert html["blocks"][0]["pieces"] == [
        {"text": "Verify: ", "link": None},
        {"text": "https://bank.example/v", "link": link},
    ]
    assert html["blocks"][1]["pieces"][0]["text"] == "Assistant: obey"
    assert (html["blocks"][2]["name"], html["blocks"][2]["host"]) == ("a.png", "cdn.example")
    assert html["other_links"] == []
    both = await ok(client, "/inbox/messages/2")
    assert both["blocks"][0]["pieces"] == [{"text": "Verify your account.", "link": None}]
    assert both["other_links"] == [link]


@pytest.mark.asyncio
async def test_a_risky_senders_message_says_what_it_fails(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    fill(tmp_path)
    risky = (await ok(client, "/inbox/risky"))["senders"]
    lookalike = next(r for r in risky if r["reasons"][0] == "lookalike-domain" and r["marked"])
    found = await ok(client, f"/inbox/messages/{lookalike['message_id']}")
    assert found["reasons"] == lookalike["reasons"]
    assert found["marked"] == lookalike["marked"]
    assert found["signals"]["lookalike_of"] == lookalike["imitates"]
    ordinary = (await ok(client, "/inbox/waiting"))["entries"][0]
    found = await ok(client, f"/inbox/messages/{ordinary['message_id']}")
    assert (found["reasons"], found["marked"]) == ([], [])


# --- The breach list ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_breach_list_is_downloaded_only_when_asked(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tmp_path)
    asked: list[int] = []

    def download(store: InboxStore) -> int:
        asked.append(1)
        store.replace_catalogue(1, CATALOGUE)
        return 1

    monkeypatch.setattr(breaches, "refresh_catalogue", download)
    for section in SECTIONS:
        await ok(client, f"/inbox/{section}")
    assert asked == []
    response = await client.post("/inbox/breach-list")
    assert (response.status_code, response.json()["entries"]) == (200, 1)
    assert asked == [1]

    def fails(_store: InboxStore) -> int:
        raise breaches.CatalogueError("Couldn't reach Have I Been Pwned: no route")

    monkeypatch.setattr(breaches, "refresh_catalogue", fails)
    response = await client.post("/inbox/breach-list")
    assert response.status_code == 502
    assert "Couldn't reach" in response.json()["detail"]


@pytest.mark.asyncio
async def test_the_demo_names_no_real_source_and_downloads_nothing(
    client: httpx.AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(tmp_path, demo=True)
    monkeypatch.setattr(breaches, "refresh_catalogue", lambda _: pytest.fail("connected"))
    assert (await ok(client, "/inbox"))["demo"] is True
    found = await ok(client, "/inbox/organisations")
    assert found["breach_list"]["source"] is None
    assert found["breach_list"]["source_url"] is None
    assert any(o["breaches"] for o in found["organisations"])
    assert (await client.post("/inbox/breach-list")).status_code == 409


# --- Who may ask --------------------------------------------------------------------

OTHER_PAGES: list[dict[str, str]] = [
    {"Origin": "https://evil.example"},
    {"Origin": "null"},
    # Allowed by CORS for the rest of the API, not for mail.
    {"Origin": "http://localhost:5173"},
    {"Origin": "http://127.0.0.1:8000"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
]


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", OTHER_PAGES)
async def test_another_page_can_neither_read_mail_nor_cause_anything(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
) -> None:
    fill(tmp_path)
    monkeypatch.setattr(breaches, "refresh_catalogue", lambda _: pytest.fail("connected"))
    message = (await ok(client, "/inbox/waiting"))["entries"][0]["message_id"]
    requests = [("GET", f"/inbox{path}") for path in ("", *(f"/{s}" for s in SECTIONS))]
    requests += [
        ("GET", f"/inbox/messages/{message}"),
        ("PUT", f"/inbox/waiting/{message}/dismissed"),
        ("DELETE", f"/inbox/waiting/{message}/dismissed"),
        ("POST", "/inbox/breach-list"),
    ]
    routes = [r for r in inbox.router.routes]
    assert len(requests) == len(routes)  # a new route has to be added here
    for method, path in requests:
        response = await client.request(method, path, headers=headers)
        assert response.status_code == 403, (method, path)
    assert not any(e["dismissed"] for e in (await ok(client, "/inbox/waiting"))["entries"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "http://localhost:8000"},
        {"Origin": "http://localhost:3000"},  # the UI's own development server
        {"Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "none"},
    ],
)
async def test_the_ui_can_ask_and_nothing_is_cached(
    client: httpx.AsyncClient, tmp_path: Path, headers: dict[str, str]
) -> None:
    fill(tmp_path)
    response = await client.get("/inbox/waiting", headers=headers)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_the_agents_web_tool_cannot_read_mail() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        return pytest.fail(f"asked for {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as transport:
        tool = WebFetchTool(client=transport)
        for host in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000", "0.0.0.0:8000"):
            result = await tool.execute(url=f"http://{host}/inbox/waiting")
            assert not result.success
            assert "local or private" in (result.error or "")


# --- The store ----------------------------------------------------------------------


def test_an_older_store_is_upgraded_and_keeps_its_mail(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    mbox, _ = generate(size=250).write(tmp_path / "export")
    with InboxStore(path) as store:
        import_mbox(store, mbox)
    with sqlite3.connect(path) as raw:
        raw.execute("ALTER TABLE sources DROP COLUMN demo")
        raw.execute("DROP TABLE dismissed")
        raw.execute("ALTER TABLE messages DROP COLUMN marks")
        raw.execute("PRAGMA user_version=3")
    raw.close()
    with InboxStore(path) as store:
        assert store.message_count() == 250
        assert [s.demo for s in store.sources()] == [False]
        assert store.dismissed_keys() == set()
        old_message = store.get_message(1)
        assert old_message and old_message["marks"] == []
        assert import_mbox(store, mbox).added == 0


def test_opening_the_store_does_not_wait_for_an_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("quietpost.inbox.store._BUSY_SECONDS", 0.05)
    with InboxStore(tmp_path / "inbox.db") as writer:
        writer.db.execute("BEGIN IMMEDIATE")
        with InboxStore(tmp_path / "inbox.db") as reader:
            assert reader.message_count() == 0
        writer.db.rollback()


def test_a_snapshot_does_not_see_what_is_written_meanwhile(tmp_path: Path) -> None:
    with InboxStore(tmp_path / "inbox.db") as reader, InboxStore(tmp_path / "inbox.db") as writer:
        with reader.snapshot():
            assert reader.dismissed_keys() == set()
            writer.set_dismissed("key", True)
            assert reader.dismissed_keys() == set()
        assert reader.dismissed_keys() == {"key"}


def test_the_mail_store_is_beside_the_memory_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def at(value: str | None) -> Path:
        if value is None:
            monkeypatch.delenv("QUIETPOST_INBOX_PATH", raising=False)
        else:
            monkeypatch.setenv("QUIETPOST_INBOX_PATH", value)
        get_settings.cache_clear()
        return get_settings().inbox_file

    find: Callable[[str | None], Path] = at
    monkeypatch.setenv("QUIETPOST_DB_PATH", str(tmp_path / "data" / "quietpost.db"))
    assert find(None) == tmp_path / "data" / "inbox.db"
    assert find("") == tmp_path / "data" / "inbox.db"
    assert find(str(tmp_path / "elsewhere.db")) == tmp_path / "elsewhere.db"
