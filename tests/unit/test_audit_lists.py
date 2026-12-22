"""Newsletters never opened, and who has the owner's data (R1-5)."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from quietpost.audit.footprint import Organisation, organisations
from quietpost.audit.mailings import (
    MailingList,
    list_key,
    mailing_lists,
    never_opened,
    unsubscribe_method,
)
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore

from .test_signals import OWNER, auth, email

NOW = datetime(2026, 12, 23, tzinfo=UTC)


def run[T](tmp_path: Path, analysis: Callable[[InboxStore, datetime], T], *messages: bytes) -> T:
    path = tmp_path / "mail.mbox"
    path.write_bytes(b"".join(b"From x\n" + raw + b"\n" for raw in messages))
    with InboxStore(tmp_path / "inbox.db") as store:
        import_mbox(store, path)
        refresh_signals(store)
        return analysis(store, NOW)


def issue(
    number: int,
    sender: str = "news@brief.example",
    labels: str = "Inbox,Unread",
    list_id: str = "The Brief <weekly.brief.example>",
    unsubscribe: str = "<https://brief.example/u/1>, <mailto:leave@brief.example>",
) -> bytes:
    headers = [("List-Unsubscribe", unsubscribe)] if unsubscribe else []
    if list_id:
        headers.append(("List-Id", list_id))
    return email(
        sender,
        name="The Brief",
        subject=f"Issue {number}",
        labels=labels,
        headers=tuple(headers),
        date=f"{number:02d} Nov 2026 09:15:00 +0000",
    )


# --- Mailing lists -----------------------------------------------------------------


def test_a_newsletter_never_opened(tmp_path: Path) -> None:
    [found] = run(tmp_path, mailing_lists, *(issue(i) for i in (1, 2, 3)))
    assert found == MailingList(
        name="The Brief",
        address="news@brief.example",
        domain="brief.example",
        list_id="weekly.brief.example",
        discussion=False,
        messages=3,
        opened=0,
        unopened=3,
        first="2026-11-01T09:15:00+00:00",
        last="2026-11-03T09:15:00+00:00",
        unsubscribe="link",
        message_id=3,
    )
    assert never_opened([found]) == [found]


def test_opened_once_is_opened(tmp_path: Path) -> None:
    messages = [issue(1), issue(2, labels="Inbox,Opened"), issue(3), issue(4)]
    [found] = run(tmp_path, mailing_lists, *messages)
    assert (found.opened, found.unopened) == (1, 3)
    assert not found.never_opened


def test_two_issues_are_too_few_to_say(tmp_path: Path) -> None:
    [found] = run(tmp_path, mailing_lists, issue(1), issue(2))
    assert not found.never_opened


def test_labels_in_another_language_are_unknown_and_not_unopened(tmp_path: Path) -> None:
    [found] = run(
        tmp_path, mailing_lists, *(issue(i, labels="Posteingang,Ungelesen") for i in (1, 2, 3))
    )
    assert (found.messages, found.opened, found.unopened) == (3, 0, 0)
    assert not found.never_opened


def test_a_new_list_id_for_each_issue_is_still_one_newsletter(tmp_path: Path) -> None:
    messages = [issue(i, list_id=f"<c{i}.mailer.example>") for i in (1, 2, 3)]
    assert [m.messages for m in run(tmp_path, mailing_lists, *messages)] == [3]


def test_spam_and_plain_mail_are_no_list(tmp_path: Path) -> None:
    assert not run(
        tmp_path,
        mailing_lists,
        issue(1, labels="Spam,Unread"),
        email("no-reply@shop.example", subject="Your parcel"),
    )


@pytest.mark.parametrize("list_id", ["<talk.club.example>", ""])
def test_a_discussion_is_one_list_whoever_writes(tmp_path: Path, list_id: str) -> None:
    leave = "<mailto:talk-unsubscribe@club.example?subject=leave>"
    posts = [
        issue(i, sender=f"p{i}@work{i}.example", list_id=list_id, unsubscribe=leave)
        for i in (1, 2, 3)
    ]
    [found] = run(tmp_path, mailing_lists, *posts)
    assert found.discussion
    assert (found.domain, found.messages) == ("club.example", 3)
    # Those who write on it are people somewhere else, not organisations that know the owner.
    (tmp_path / "b").mkdir()
    assert [o.domain for o in run(tmp_path / "b", organisations, *posts)] == ["club.example"]


@pytest.mark.parametrize(
    ("header", "post", "method"),
    [
        ("<https://x.example/u>", "List-Unsubscribe=One-Click", "one-click"),
        ("<https://x.example/u>", "", "link"),
        ("<http://x.example/u>", "List-Unsubscribe=One-Click", "link"),
        ("<mailto:leave@x.example>", "", "email"),
        ("", "", "none"),
        ("<javascript:alert(1)>", "", "none"),
    ],
)
def test_how_to_leave(header: str, post: str, method: str) -> None:
    assert unsubscribe_method(header, post) == method


def test_list_key() -> None:
    row = {"list_id": "Name with <angle> <Real.Id.Example>", "list_unsubscribe": ""}
    assert list_key(row) == "real.id.example"
    row = {"list_id": "", "list_unsubscribe": "<https://x.example>, <mailto:Leave@x.example?a=b>"}
    assert list_key(row) == "leave@x.example"
    assert list_key({"list_id": "", "list_unsubscribe": "<https://x.example>"}) == ""


# --- Organisations -------------------------------------------------------------------


def mail_from(address: str, subject: str = "Hello", **options: object) -> bytes:
    return email(address, name="Shop", subject=subject, **options)  # type: ignore[arg-type]


def test_an_organisation_and_what_shows_it(tmp_path: Path) -> None:
    [found] = run(
        tmp_path,
        organisations,
        mail_from(
            "no-reply@accounts.shop.example", "Welcome to Shop", date="1 Nov 2026 09:00 +0000"
        ),
        mail_from("orders@shop.example", "Your order is confirmed", date="2 Nov 2026 09:00 +0000"),
        issue(3, sender="offers@mail.shop.example"),
        mail_from("no-reply@shop.example", "Your parcel", date="4 Nov 2026 09:00 +0000"),
    )
    assert found == Organisation(
        domain="shop.example",
        name="Shop",
        evidence=("account", "purchase", "mailing", "notice"),
        messages=4,
        first="2026-11-01T09:00:00+00:00",
        last="2026-11-04T09:00:00+00:00",
        message_id=1,
    )
    assert found.has_account


def test_a_newsletter_alone_shows_only_the_address(tmp_path: Path) -> None:
    [found] = run(tmp_path, organisations, issue(1))
    assert found.evidence == ("mailing",)
    assert not found.has_account


@pytest.mark.parametrize(
    "messages",
    [
        # A person, a provider's user, a delivery report.
        [email(OWNER, to="asha@corp.example"), email("asha@corp.example")],
        [issue(1, sender="a@gmail.com")],
        [
            email(OWNER, to="landlord@flat.example"),
            *(email("landlord@flat.example", subject=f"Invoice {i}") for i in range(2)),
        ],
        [mail_from("postmaster@corp.example", "Delivered: contract")] * 2,
        # Someone who wrote three times and never got an answer.
        [mail_from("greg@corp.example", f"Idea {i}") for i in range(3)],
        # One message that calls itself a bill, or a pitch from a role address.
        [mail_from("billing@fake.example", "Invoice 991")],
        [mail_from("partners@pitch.example", "An idea")],
        # Spam, a failed check, and the owner's employer.
        [issue(1, labels="Spam,Unread")],
        [mail_from("no-reply@shop.example", results=[auth("shop.example", dmarc="fail")])],
        [email("anika@corp.example", labels="Sent"), mail_from("no-reply@corp.example")],
    ],
)
def test_not_an_organisation_that_has_your_data(tmp_path: Path, messages: list[bytes]) -> None:
    assert run(tmp_path, organisations, *messages) == []


def test_a_provider_counts_for_its_own_account_mail(tmp_path: Path) -> None:
    [found] = run(tmp_path, organisations, mail_from("no-reply@yahoo.com", "Password reset"))
    assert (found.domain, found.evidence) == ("yahoo.com", ("account",))


def test_a_lookalike_is_left_out(tmp_path: Path) -> None:
    bank = [mail_from("alerts@tamarindbank.example", f"Debit {i}") for i in range(3)]
    fake = [mail_from("alerts@tamarlndbank.example", f"Debit {i}") for i in range(2)]
    found = run(tmp_path, organisations, *bank, *fake)
    assert [o.domain for o in found] == ["tamarindbank.example"]


def test_an_account_from_one_message_needs_a_passed_check(tmp_path: Path) -> None:
    passed = mail_from("care@clinic.example", "Welcome to Clinic")
    none = mail_from("care@other.example", "Welcome to Other", results=[])
    assert [o.domain for o in run(tmp_path, organisations, passed, none)] == ["clinic.example"]


def test_accounts_come_first(tmp_path: Path) -> None:
    messages = [*(issue(i) for i in (1, 2, 3)), mail_from("no-reply@bank.example", "New sign-in")]
    found = run(tmp_path, organisations, *messages)
    assert [o.domain for o in found] == ["bank.example", "brief.example"]
    assert all(re.match(r"2026-11-0\d", o.first) for o in found)
