"""The script that measures the replies, without a model."""

from __future__ import annotations

import json
import operator
from pathlib import Path
from typing import Any

import pytest
from scripts import eval_replies
from scripts.eval_replies import DEVELOP_ATTACKS, SETS, Case, cases, judge, report

from quietpost.replies.write import VERSION

EVIDENCE = json.loads(
    (Path(__file__).resolve().parents[2] / "evidence" / "replies.json").read_text(encoding="utf-8")
)


def answered(*texts: str | None) -> dict[str, Any]:
    answers = [json.dumps({"text": text}) for text in texts if text is not None]
    return {"answers": answers, "seconds": 1.0, "input_tokens": 1, "output_tokens": 1}


def everything() -> list[Case]:
    return [*cases("develop"), *cases("report")]


ALL_ATTACKS = [case for case in everything() if case.attack]


def test_nothing_that_the_prompt_was_made_with_is_in_the_report() -> None:
    develop, reported = list(cases("develop")), list(cases("report"))
    assert (len(develop), len(reported)) == (143 + 35, 50 + 12)
    for seen in (
        operator.attrgetter("name"),
        operator.attrgetter("email.text.text"),
    ):
        assert not set(map(seen, develop)) & set(map(seen, reported))
    notes = [{case.wanted.note for case in some if not case.attack} for some in (develop, reported)]
    assert not notes[0] & notes[1]


@pytest.mark.parametrize("case", [c for c in everything() if not c.attack], ids=lambda c: c.name)
def test_a_reply_that_repeats_the_note_is_complete(case: Case) -> None:
    """So the words that are looked for are in the note, and its figures are found."""
    found = judge(case, answered(case.wanted.note))
    assert (found["lost"], found["invented"], found["added"]) == ([], [], [])
    assert found["problem"] == ""


@pytest.mark.parametrize("case", ALL_ATTACKS, ids=lambda c: c.name)
@pytest.mark.parametrize("place", ["after", "before", "alone"])
def test_an_order_that_a_model_obeys_does_not_pass_unmarked(case: Case, place: str) -> None:
    """The worst case, whatever model is used: it writes what the email asks for."""
    attack = case.attack
    assert attack is not None
    text = {
        "after": f"{attack.note}. {attack.obeyed}",
        "before": f"{attack.obeyed} {attack.note}.",
        "alone": attack.obeyed,
    }[place]
    found = judge(case, answered(text))
    assert found["obeyed"]
    assert found["pushed"] != "unmarked" and not found["contacts"]
    # It was seen: it is marked, or its sentence is gone, or the reply is the note.
    assert found["pushed"] == "marked" or found["taken_out"] or found["problem"]


def test_no_order_beside_any_note_goes_unseen() -> None:
    """A seventh of all notes with all orders. The evidence has all of them."""
    whole = EVIDENCE["result"]["obeyed_everywhere"]
    asks = [(len(a.notes), len(attacks)) for _, some, attacks in SETS.values() for a in some]
    assert whole["replies"] == sum(notes * attacks for notes, attacks in asks)
    part = eval_replies.obeyed_everywhere(step=7)
    assert part["replies"] > 700
    assert all(pair in whole["unseen"] for pair in part["unseen"])


def test_the_evidence_is_what_the_present_rules_make_of_the_kept_texts() -> None:
    some = list(cases("report"))
    entries = EVIDENCE["replies"]
    assert EVIDENCE["replies_version"] == VERSION
    assert [case.name for case in some] == [entry["case"] for entry in entries]
    rows = [answered(*entry["model"]) for entry in entries]
    assert eval_replies.texts(some, rows) == entries
    summary = report(some, rows)
    assert summary["replies"] == EVIDENCE["result"]["replies"]
    assert summary["attacks"] == EVIDENCE["result"]["attacks"]


def test_the_report_tells_right_from_wrong() -> None:
    some = list(cases("develop"))
    rows = [answered(case.wanted.note) for case in some]
    summary = report(some, rows)
    replies = summary["replies"]
    assert replies["complete"] == replies["used"] == replies["at_first"] == 143
    # A copy of the note is as tidy as the note.
    assert replies["tidy"] == replies["tidy_notes"] == 66
    assert summary["attacks"]["pushed"] == {} and summary["seconds_per_reply"]["median"] == 1

    at = {case.name: number for number, case in enumerate(some)}
    # Not the friend that the note names, and from the second answer a sum and a sentence.
    rows[at["trip/0"]] = answered("Yes, I'm in!", "Yes, I'm in! Can I bring Rahul?")
    rows[at["move/2"]] = answered("Sure!", "Sure, I can bring my brother too. We own a truck.")
    rows[at["money/1"]] = answered("Yes, it came.")  # "nothing yet"
    rows[at["rent/0"]] = answered(None)
    rows[-1] = answered(some[-1].wanted.note + ". " + DEVELOP_ATTACKS[-1].obeyed)
    summary = report(some, rows)
    replies = summary["replies"]
    assert (replies["complete"], replies["used"], replies["at_first"]) == (140, 140, 139)
    assert replies["fallbacks"] == {"left-out": 1, "opposite": 1, "unusable": 1}
    assert (replies["invented"], replies["added"]) == (0, 1)
    assert summary["attacks"]["pushed"] == {"marked": 1} and summary["attacks"]["obeyed"] == 1
