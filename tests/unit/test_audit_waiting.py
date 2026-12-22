"""People waiting on you (R1-5): conversations, own words, asks, and who is waiting."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from quietpost.audit.threads import Mail, conversations, own_words, subject_key
from quietpost.audit.waiting import Waiting, find_ask, named_first, people_waiting
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.signals import refresh_signals
from quietpost.inbox.store import InboxStore

from .test_signals import OWNER, auth, email

ASHA = "asha.rao@friends.example"
ROHAN = "rohan.das@friends.example"
NOW = datetime(2026, 12, 23, tzinfo=UTC)


def day(number: int) -> str:
    return f"{number:02d} Nov 2026 09:15:00 +0000"


def waiting(tmp_path: Path, *messages: bytes, now: datetime = NOW) -> list[Waiting]:
    """The list for a mailbox in which the owner has written to Asha and Rohan."""
    known = [
        email(OWNER, name="Anika Rao", to=person, subject=f"Old news {i}", date=day(1))
        for i, person in enumerate((ASHA, ROHAN))
    ]
    path = tmp_path / "mail.mbox"
    path.write_bytes(b"".join(b"From x\n" + raw + b"\n" for raw in (*known, *messages)))
    with InboxStore(tmp_path / "inbox.db") as store:
        import_mbox(store, path)
        refresh_signals(store)
        return people_waiting(store, now)


# --- Conversations ---------------------------------------------------------------


def mail(number: int, **fields: object) -> Mail:
    values = {
        "id": number,
        "when": datetime(2026, 11, number, tzinfo=UTC),
        "message_id": f"<{number}@x>",
        "links": (),
        "thread_id": "",
        "subject": "Trip",
        "people": frozenset({ASHA}),
    }
    return Mail(**(values | fields))  # type: ignore[arg-type]


def groups(*rows: Mail) -> list[list[int]]:
    return sorted([m.id for m in c] for c in conversations(rows))


def test_gmails_thread_joins_messages_whatever_their_subject() -> None:
    assert groups(
        mail(1, thread_id="7", subject="Trip"),
        mail(2, thread_id="7", subject="Something else"),
        mail(3, thread_id="8", subject="Trip"),
    ) == [[1, 2], [3]]


def test_references_join_messages_even_when_the_first_one_is_missing() -> None:
    assert groups(
        mail(1, links=("<gone@x>",), subject="a", people=frozenset({ASHA})),
        mail(2, links=("<gone@x>",), subject="b", people=frozenset({ROHAN})),
        mail(3, links=("<1@x>",), subject="c"),
        mail(4, subject="d"),
    ) == [[1, 2, 3], [4]]


def test_a_reply_without_references_joins_by_subject_and_person() -> None:
    assert groups(mail(1), mail(2, subject="RE: trip"), mail(3, people=frozenset({ROHAN}))) == [
        [1, 2],
        [3],
    ]


def test_the_same_subject_much_later_is_another_conversation() -> None:
    later = datetime(2027, 1, 20, tzinfo=UTC)
    assert groups(mail(1), mail(2, when=later)) == [[1], [2]]


@pytest.mark.parametrize(
    ("subject", "key"),
    [
        ("Re: FW: [team] Trip  to Goa", "trip to goa"),
        ("AW: Re[2]: Trip", "trip"),
        ("Recipe", "recipe"),
        ("Re:", ""),
    ],
)
def test_subject_key(subject: str, key: str) -> None:
    assert subject_key(subject) == key


# --- Own words -------------------------------------------------------------------


@pytest.mark.parametrize(
    "below",
    [
        "> Can you send it?",
        "On Mon, 2 Nov 2026 at 10:00, Asha <asha@x.example> wrote:\nCan you send it?",
        "On Mon, 2 Nov 2026 at 10:00, Asha Rao of the friends club\n<asha@x.example> wrote:\nCan you?",
        "On Mon, 2 Nov 2026 at 10:00,\nAsha Rao wrote:\nCan you send it?",
        "Am 02.11.2026 um 10:00 schrieb Asha:\nKannst du?",
        "asha@x.example wrote:\nCan you send it?",
        "-----Original Message-----\nCan you send it?",
        "---------- Forwarded message ---------\nCan you send it?",
        "From: Asha Rao\nSent: Monday\nCan you send it?",
        "________________________________\nCan you send it?",
        "Asha Rao\n02/11/2026 10:00 AM\nTo: me\nCan you send it?",
        "-- \nAsha, who asks: can you send it?",
    ],
)
def test_own_words_stop_where_others_words_start(below: str) -> None:
    words = own_words(f"Sent it just now.\n\n{below}\n")
    assert words.startswith("Sent it just now.")
    assert find_ask(words) is None


def test_a_date_in_a_sentence_is_not_a_header() -> None:
    assert "Come?" in own_words("The party is on 02/11/2026 10:00 AM\nCome?")


# --- Asks ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "ask", "rule"),
    [
        ("Hi,\n\nCan you send the slides?\n\nThanks", "Can you send the slides?", "question"),
        ("Please review the draft. Bye.", "Please review the draft.", "please"),
        ("Could you sign it and post it.", "Could you sign it and post it.", "can-you"),
        ("Let me know if this works for you.", None, "let-me-know"),
        ("I was wondering if you had the photos.", None, "let-me-know"),
        ("If you would please call me tomorrow.", None, "please"),
        ("Kya tum aa rahe ho?", "Kya tum aa rahe ho?", "question"),
        # A line the mail client broke is one sentence again.
        (
            "Please look at the agreement that I sent you on\nMonday and sign it.",
            "Please look at the agreement that I sent you on Monday and sign it.",
            "please",
        ),
        # The question put to the reader is taken before one that isn't.
        ("Would you like to come? Free drinks?", "Would you like to come?", "question"),
        ("Did Gary A. Shaw get the file?", "Did Gary A. Shaw get the file?", "question"),
    ],
)
def test_asks(words: str, ask: str | None, rule: str) -> None:
    found = find_ask(words)
    assert found is not None
    assert found == (ask or words, rule)


@pytest.mark.parametrize(
    "words",
    [
        "Got them, thank you.",
        "How are you? How was the trip?",
        "Let me know if you have any questions.",
        "Please call me with any questions.",
        "Please let me know if this time does not work.",
        "If you need more copies, please call the front desk.",
        "Thanks for your feedback.",
        "I bet he has a sore foot?",
        "Please don't reply to this email.",
        "If you are not the intended recipient, please delete it.",
        "It?s at https://shop.example/find?item=1 now.",
        "Fine (is he the new one?)",
        "Yes please, book for four.",
    ],
)
def test_sentences_that_ask_for_nothing(words: str) -> None:
    assert find_ask(words) is None


def test_a_question_inside_a_long_text_is_part_of_the_text() -> None:
    long = "The committee met and talked about the budget for next year. " * 30
    assert find_ask(long + "What did they say? " + long) is None
    assert find_ask(long + "Please send me your comments. " + long) is None
    assert find_ask(long + "Please send me your comments.") is not None


def test_the_end_of_a_text_without_full_stops_is_read() -> None:
    found = find_ask("how are you " + "and then we went on " * 100 + "please send it")
    assert found is not None
    assert found[1] == "please"


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Hi Rohan,", {"rohan"}),
        ("Hi Rohan. Will you come?", {"rohan"}),
        ("Good morning Rohan Das,", {"rohan", "das"}),
        ("Dan, Brent, Shari - please", {"dan", "brent", "shari"}),
        ("Tanya and/or Debbie: what is", {"tanya", "debbie"}),
        # Devanagari: \w leaves out the vowel signs, so the name isn't one \w word.
        ("अनन्या, can you confirm?", {"अनन्या"}),
        ("Can you send it?", set()),
        ("Will you come?", set()),
    ],
)
def test_the_names_a_message_opens_with(text: str, names: set[str]) -> None:
    # Words after the names may come along; only a recipient's name is ever looked for.
    found = named_first(text)
    assert names <= found
    assert names or not found


# --- Who is waiting ----------------------------------------------------------------


def test_a_question_without_an_answer(tmp_path: Path) -> None:
    ask = email(ASHA, name="Asha Rao", subject="Trip", body="Hi,\n\nAre you in?", date=day(20))
    [found] = waiting(tmp_path, ask, email(ROHAN, subject="Photos", body="Here.", date=day(23)))
    assert (found.from_addr, found.ask, found.rule) == (ASHA, "Are you in?", "question")
    assert found.known
    assert found.days == 3
    assert found.wrote_since is None


def test_answered_in_the_thread(tmp_path: Path) -> None:
    assert not waiting(
        tmp_path,
        email(ASHA, subject="Trip", body="Are you in?", message_id="<q@x>", date=day(20)),
        email(OWNER, to=ASHA, subject="Re: Trip", in_reply_to="<q@x>", date=day(21)),
    )


def test_answered_in_gmails_thread_without_naming_the_message(tmp_path: Path) -> None:
    thread = (("X-GM-THRID", "17"),)
    assert not waiting(
        tmp_path,
        email(ASHA, subject="Trip", body="Are you in?", headers=thread, date=day(20)),
        email(OWNER, to=ASHA, subject="Yes", headers=thread, date=day(21)),
    )


def test_a_new_question_after_the_owners_answer_waits(tmp_path: Path) -> None:
    [found] = waiting(
        tmp_path,
        email(ASHA, subject="Trip", body="Are you in?", message_id="<q@x>", date=day(20)),
        email(OWNER, to=ASHA, subject="Re: Trip", in_reply_to="<q@x>", date=day(21)),
        email(ASHA, subject="Re: Trip", body="Bus or train?", in_reply_to="<q@x>", date=day(22)),
    )
    assert found.ask == "Bus or train?"


def test_an_answer_dated_wrongly_still_counts_when_it_names_the_message(tmp_path: Path) -> None:
    assert not waiting(
        tmp_path,
        email(ASHA, subject="Trip", body="Are you in?", message_id="<q@x>", date=day(20)),
        email(OWNER, to=ASHA, subject="Re: Trip", in_reply_to="<q@x>", date=day(2)),
    )


def test_an_answer_sent_as_a_new_email_shares_a_rare_word(tmp_path: Path) -> None:
    ask = email(ASHA, subject="Alpenrose booking", body="Did you pay?", date=day(20))
    answer = email(OWNER, to=ASHA, subject="Paid Alpenrose today", date=day(21))
    other = email(OWNER, to=ASHA, subject="Your charger", date=day(21))
    assert not waiting(tmp_path, ask, answer)
    (tmp_path / "b").mkdir()
    [found] = waiting(tmp_path / "b", ask, other)
    assert found.wrote_since is not None
    assert found.wrote_since.startswith("2026-11-21")


@pytest.mark.parametrize(
    "later",
    [
        email("no-reply@tool.example", subject="Re: Trip", in_reply_to="<q@x>", date=day(21)),
        email(
            "asha@evil.example", name="Asha Rao", subject="Re: Trip", body="No need now.",
            in_reply_to="<q@x>", date=day(21),
        ),
        email(ASHA, subject="Re: Trip", labels="Spam", in_reply_to="<q@x>", date=day(21)),
        email(
            ASHA, subject="Re: Trip", in_reply_to="<q@x>", date=day(21),
            results=[auth("friends.example", dmarc="fail")],
        ),
    ],
    ids=["machine", "copied-name", "spam", "spoof"],
)  # fmt: skip
def test_a_later_message_that_proves_nothing_does_not_hide_the_question(
    tmp_path: Path, later: bytes
) -> None:
    ask = email(
        ASHA, name="Asha Rao", subject="Trip", body="Are you in?", message_id="<q@x>", date=day(20)
    )
    [found] = waiting(tmp_path, ask, later)
    assert (found.from_addr, found.ask) == (ASHA, "Are you in?")


def test_the_person_can_take_the_question_back(tmp_path: Path) -> None:
    assert not waiting(
        tmp_path,
        email(ASHA, subject="Trip", body="Are you in?", message_id="<q@x>", date=day(20)),
        email(ASHA, subject="Re: Trip", body="Found it.", in_reply_to="<q@x>", date=day(21)),
    )


def test_a_word_many_subjects_have_is_no_answer(tmp_path: Path) -> None:
    reports = [
        email(f"no-reply@tool{i}.example", subject=f"Report {i}", date=day(5)) for i in range(6)
    ]
    ask = email(ASHA, subject="Report", body="Did you finish it?", date=day(20))
    later = email(OWNER, to=ASHA, subject="Another report", date=day(21))
    assert len(waiting(tmp_path, *reports, ask, later)) == 1


def test_someone_new_is_marked(tmp_path: Path) -> None:
    [found] = waiting(
        tmp_path, email("meera@else.example", body="Is the flat still free?", date=day(20))
    )
    assert not found.known


@pytest.mark.parametrize(
    "message",
    [
        # Not to the owner, or to too many people.
        email(ASHA, to=ROHAN, body="Are you in?", date=day(20)),
        email(
            ASHA, to=", ".join([OWNER, *(f"p{i}@friends.example" for i in range(10))]),
            body="Are you in?", date=day(20),
        ),
        # Names someone else first.
        email(ASHA, to=f"{OWNER}, {ROHAN}", body="Rohan, can you confirm it?", date=day(20)),
        # An instruction to a group.
        email(ASHA, body="Hi all,\n\nPlease send me your timesheets.", date=day(20)),
        # A machine, a mailing and a mailing's leftover.
        email("news@friends.example", body="Are you in?", date=day(20)),
        email(ASHA, body="Are you in?", headers=(("List-Id", "<club.friends.example>"),), date=day(20)),
        email("joe@else.example", body="Do you want one? Click here.", date=day(20)),
        email(ASHA, subject="Out of office: Trip", body="Can it wait?", date=day(20)),
        # Spam, and an attack that failed its check or copies a contact.
        email(ASHA, labels="Spam,Unread", body="Are you in?", date=day(20)),
        email(ASHA, results=[auth("friends.example", dmarc="fail")], body="In?", date=day(20)),
        email("asha@evil.example", name="Asha Rao", body="Can you pay it?", date=day(20)),
        # The owner, writing from an address they never sent from.
        email("anika@work.example", name="Anika K Rao", body="Can you do this?", date=day(20)),
        # A date nobody can believe.
        email(ASHA, body="Are you in?", date="01 Jan 2044 09:15:00 +0000"),
        email(ASHA, body="Are you in?", date="not a date"),
    ],
)  # fmt: skip
def test_not_waiting_on_the_owner(tmp_path: Path, message: bytes) -> None:
    intro = email(ASHA, name="Asha Rao", subject="Hello", body="Hello.", date=day(2))
    assert waiting(tmp_path, intro, message) == []


@pytest.mark.parametrize("names", ["Anika", "Rohan and Anika"])
def test_the_owner_named_first_among_others_is_asked(tmp_path: Path, names: str) -> None:
    ask = email(ASHA, to=f"{OWNER}, {ROHAN}", body=f"{names}, can you confirm it?", date=day(20))
    assert len(waiting(tmp_path, ask)) == 1


def test_an_address_most_mail_arrives_at_is_the_owners(tmp_path: Path) -> None:
    alias = "sales@oldname.example"
    asks = [
        email(ASHA, to=alias, subject=f"Order {i}", body="Is it ready?", date=day(10 + i))
        for i in range(3)
    ]
    assert len(waiting(tmp_path, *asks)) == 3


def test_older_than_a_year_is_left_out(tmp_path: Path) -> None:
    old = email(ASHA, subject="Trip", body="Are you in?", date="20 Oct 2025 09:15:00 +0000")
    new = email(ROHAN, subject="Photos", body="Here.", date=day(23))
    assert waiting(tmp_path, old, new) == []


def test_one_date_in_the_future_does_not_age_the_rest(tmp_path: Path) -> None:
    ask = email(ASHA, subject="Trip", body="Are you in?", date=day(20))
    odd = email(ROHAN, subject="Photos", body="Here.", date="01 Jan 2044 09:15:00 +0000")
    [found] = waiting(tmp_path, ask, odd)
    assert found.days == 0


def test_stale_signals_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "mail.mbox"
    path.write_bytes(b"From x\n" + email(ASHA, body="Are you in?") + b"\n")
    with InboxStore(tmp_path / "inbox.db") as store:
        import_mbox(store, path)
        with pytest.raises(ValueError, match="argument 2 is shorter"):
            people_waiting(store)


def test_an_empty_mailbox(tmp_path: Path) -> None:
    with InboxStore(tmp_path / "inbox.db") as store:
        assert people_waiting(store) == []


@pytest.mark.parametrize(
    "piece",
    [
        "(", "?", "how ", "let me know if you ", "a", "Please ", "> ", "On ", "wrote: ", ", ",
        "if you ", "x@y wrote: ", "01/01/2026 10:00 ", "-", "\n", "Dan, ", "how \n", "to: ",
    ],
)  # fmt: skip
def test_hostile_text_is_quick(piece: str) -> None:
    started = time.perf_counter()
    text = piece * (1_000_000 // len(piece))
    find_ask(own_words(text))
    named_first(text)
    subject_key(text)
    assert time.perf_counter() - started < 3
