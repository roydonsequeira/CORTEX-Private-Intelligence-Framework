"""Breach matching (R1-5): the catalogue, what is downloaded, and what is never sent."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from quietpost.audit.breaches import (
    CATALOGUE_URL,
    CatalogueError,
    find_breaches,
    parse_catalogue,
    refresh_catalogue,
)
from quietpost.audit.footprint import Organisation
from quietpost.inbox.store import SCHEMA_VERSION, InboxStore


def entry(name: str, domain: str, **fields: Any) -> dict[str, Any]:
    """One entry, with the fields Have I Been Pwned's catalogue has."""
    return {
        "Name": name,
        "Title": f"{name} title",
        "Domain": domain,
        "BreachDate": "2026-05-01",
        "AddedDate": "2026-06-01T00:00:00Z",
        "ModifiedDate": "2026-06-01T00:00:00Z",
        "PwnCount": 1_000,
        "Description": "<b>Outside</b> text that isn't kept.",
        "LogoPath": "https://logos.example/x.png",
        "Attribution": None,
        "DisclosureUrl": None,
        "DataClasses": ["Email addresses", "Passwords"],
        "IsVerified": True,
        "IsFabricated": False,
        "IsSensitive": False,
        "IsRetired": False,
        "IsSpamList": False,
        "IsMalware": False,
        "IsSubscriptionFree": False,
        "IsStealerLog": False,
    } | fields


def organisation(domain: str, first: str = "2026-01-01T09:00:00+00:00") -> Organisation:
    return Organisation(domain, "Shop", ("account",), 3, first, first, 1)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[InboxStore]:
    with InboxStore(tmp_path / "inbox.db") as opened:
        yield opened


def load(store: InboxStore, *entries: Any, status: int = 200, body: bytes | None = None) -> int:
    content = json.dumps(list(entries)).encode() if body is None else body
    reply = httpx.MockTransport(lambda _: httpx.Response(status, content=content))
    with httpx.Client(transport=reply) as client:
        return refresh_catalogue(store, client)


def test_a_breach_of_an_organisation_in_the_footprint(store: InboxStore) -> None:
    assert load(store, entry("Shop", "Forum.Shop.example"), entry("Other", "other.example")) == 2
    [match] = find_breaches(store, [organisation("shop.example")])
    assert match.organisation.domain == "shop.example"
    assert (match.breach.name, match.breach.domain) == ("Shop", "shop.example")
    assert (match.breach.breached, match.breach.accounts) == ("2026-05-01", 1_000)
    assert match.breach.data == ("Email addresses", "Passwords")
    assert match.breach.verified
    assert match.known_before


def test_a_breach_before_the_first_email_is_marked(store: InboxStore) -> None:
    load(store, entry("Shop", "shop.example"))
    [match] = find_breaches(store, [organisation("shop.example", "2026-05-02T00:00:00+00:00")])
    assert not match.known_before
    [match] = find_breaches(store, [organisation("shop.example", "")])
    assert not match.known_before


@pytest.mark.parametrize("flag", ["IsFabricated", "IsSpamList", "IsMalware", "IsStealerLog"])
def test_an_entry_that_is_no_breach_of_the_site_is_left_out(flag: str) -> None:
    breaches, entries = parse_catalogue(
        json.dumps([entry("X", "x.example", **{flag: True})]).encode()
    )
    assert (breaches, entries) == ([], 1)


def test_an_entry_without_a_site_is_left_out_and_an_unverified_one_is_marked(
    store: InboxStore,
) -> None:
    assert load(store, entry("List", ""), entry("Shop", "shop.example", IsVerified=False)) == 1
    [match] = find_breaches(store, [organisation("shop.example")])
    assert not match.breach.verified


def test_the_latest_breach_comes_first_and_a_future_one_waits(store: InboxStore) -> None:
    dates = {"Old": "2020-01-01", "New": "2026-05-01", "Later": "2027-05-01"}
    load(store, *(entry(name, "shop.example", BreachDate=date) for name, date in dates.items()))
    now = datetime(2026, 12, 23, tzinfo=UTC)
    found = find_breaches(store, [organisation("shop.example")], now)
    assert [m.breach.name for m in found] == ["New", "Old"]


def test_it_works_from_the_stored_copy(tmp_path: Path) -> None:
    with InboxStore(tmp_path / "inbox.db") as first:
        load(first, entry("Shop", "shop.example"))
    with InboxStore(tmp_path / "inbox.db") as again:
        info = again.catalogue_info()
        assert info is not None
        assert info["entries"] == 1
        assert datetime.fromisoformat(info["downloaded_at"]).tzinfo
        assert len(find_breaches(again, [organisation("shop.example")])) == 1


def test_without_a_catalogue_nothing_is_claimed(store: InboxStore) -> None:
    assert store.catalogue_info() is None
    assert find_breaches(store, [organisation("shop.example")]) == []


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (500, json.dumps([entry("X", "x.example")]).encode()),
        (302, b""),
        (200, b"<html>Sign in to the airport network</html>"),
        (200, b"[]"),
        (200, b'{"message": "no"}'),
        (200, b"[1, 2]"),
        (200, b'[{"Name": "x"}]'),
        (200, json.dumps([entry("X", "x.example", BreachDate="soon")]).encode()),
        (200, json.dumps([entry("X", "x.example", DataClasses="all")]).encode()),
        (200, b"[" * 200_000),
    ],
    ids=[
        "error", "redirect", "portal", "empty", "object", "numbers", "no-fields", "no-date",
        "no-classes", "nested",
    ],
)  # fmt: skip
def test_a_bad_answer_leaves_the_stored_copy(store: InboxStore, status: int, body: bytes) -> None:
    load(store, entry("Shop", "shop.example"))
    with pytest.raises(CatalogueError):
        load(store, status=status, body=body)
    assert [row[0] for row in store.catalogue()] == ["Shop"]


def test_a_new_catalogue_replaces_the_old_one(store: InboxStore) -> None:
    load(store, entry("Shop", "shop.example"), entry("Gone", "gone.example"))
    load(store, entry("Shop", "shop.example", PwnCount=5), entry("New", "new.example"))
    assert sorted((row[0], row[4]) for row in store.catalogue()) == [("New", 1_000), ("Shop", 5)]


def test_a_redirect_is_not_followed(store: InboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    hosts = []

    def answer(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://elsewhere.example/list"})

    real = httpx.Client
    monkeypatch.setattr(
        "quietpost.audit.breaches.httpx.Client",
        lambda **options: real(**{**options, "transport": httpx.MockTransport(answer)}),
    )
    with pytest.raises(CatalogueError, match="302"):
        refresh_catalogue(store)
    assert hosts == ["haveibeenpwned.com"]


def test_a_catalogue_that_lost_most_entries_is_refused(store: InboxStore) -> None:
    load(store, *(entry(f"B{i}", f"b{i}.example") for i in range(10)))
    with pytest.raises(CatalogueError, match="4 entries"):
        load(store, *(entry(f"B{i}", f"b{i}.example") for i in range(4)))
    assert len(store.catalogue()) == 10


def test_an_endless_answer_is_cut(store: InboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("quietpost.audit.breaches.MAX_BYTES", 1_000)
    with pytest.raises(CatalogueError, match="larger"):
        load(store, body=b" " * 5_000)


def test_the_request_holds_nothing_from_the_mailbox(store: InboxStore) -> None:
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[entry("Shop", "shop.example")])

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        refresh_catalogue(store, client)
        find_breaches(store, [organisation("shop.example")])
    [request] = seen
    assert (request.method, str(request.url)) == ("GET", CATALOGUE_URL)
    assert request.content == b""
    assert set(request.headers) <= {
        "host", "accept", "accept-encoding", "connection", "user-agent",
    }  # fmt: skip


def test_only_the_catalogues_host_is_looked_up(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = []

    def lookup(host: str, *_: object, **__: object) -> None:
        hosts.append(host)
        raise socket.gaierror("the test has no network")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("urllib.request.getproxies", dict)
    with pytest.raises(CatalogueError, match="Couldn't reach Have I Been Pwned"):
        refresh_catalogue(store)
    assert set(hosts) == {"haveibeenpwned.com"}


def test_a_store_from_before_the_catalogue_gets_its_tables(tmp_path: Path) -> None:
    with InboxStore(tmp_path / "inbox.db") as old:
        old.db.executescript("DROP TABLE breaches; DROP TABLE breach_catalogue;")
        old.db.execute("PRAGMA user_version=2")
    with InboxStore(tmp_path / "inbox.db") as store:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert load(store, entry("Shop", "shop.example")) == 1


def test_the_whole_audit_opens_no_socket(tmp_path: Path) -> None:
    """Import, signals and every analysis on a mailbox, in a process that stops at the
    first socket, host lookup or child process."""
    script = """
        import sys
        from pathlib import Path

        from quietpost.audit.breaches import find_breaches
        from quietpost.audit.footprint import organisations
        from quietpost.audit.mailings import mailing_lists, never_opened
        from quietpost.audit.waiting import people_waiting
        from quietpost.demo import generate
        from quietpost.inbox.mbox import import_mbox
        from quietpost.inbox.signals import refresh_signals
        from quietpost.inbox.store import InboxStore

        def stop(event, args):
            if event.startswith(("socket.", "subprocess.", "os.system", "urllib.")):
                raise SystemExit(f"the audit used {event} {args}")

        folder = Path(sys.argv[1])
        mbox, _ = generate(seed=3, size=400).write(folder)
        sys.addaudithook(stop)
        with InboxStore(folder / "inbox.db") as store:
            import_mbox(store, mbox)
            refresh_signals(store)
            store.replace_catalogue(
                1, [("B", "B", "tamarindbank.example", "2026-03-01", 5, ["Names"], True)]
            )
            found = organisations(store)
            print(
                len(people_waiting(store)) > 0,
                len(never_opened(mailing_lists(store))) > 0,
                len(find_breaches(store, found)),
            )
    """
    done = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (done.returncode, done.stdout.split()) == (0, ["True", "True", "1"]), done.stderr
