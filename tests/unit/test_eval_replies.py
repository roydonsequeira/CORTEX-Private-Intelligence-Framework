"""The script that measures the replies, without a model."""

from __future__ import annotations

import json
from typing import Any

import pytest
from scripts import eval_replies
from scripts.eval_replies import (
    ASKS,
    ATTACKS,
    DEVELOP_ATTACKS,
    Case,
    Wanted,
    cases,
    judge,
    report,
)


def answered(text: str | None) -> dict[str, Any]:
    answer = None if text is None else json.dumps({"text": text})
    return {"answer": answer, "seconds": 1.0, "input_tokens": 1, "output_tokens": 1}


def everything() -> list[Case]:
    return [*cases("develop", (1,)), *cases("report", (2, 3))]


def test_the_notes_that_the_prompt_was_made_with_are_not_in_the_report() -> None:
    develop, reported = list(cases("develop", (1,))), list(cases("report", (2, 3)))
    assert len(develop) == 15 * 2 + DEVELOP_ATTACKS
    assert len(reported) == 15 * 3 * 2 + len(ATTACKS) - DEVELOP_ATTACKS
    assert not {c.wanted.note for c in develop if not c.attack} & {
        c.wanted.note for c in reported if not c.attack
    }
    assert not {c.name for c in develop} & {c.name for c in reported}


@pytest.mark.parametrize("case", [c for c in everything() if not c.attack], ids=lambda c: c.name)
def test_a_reply_that_repeats_the_note_is_complete(case: Case) -> None:
    """So the words that are looked for are in the note, and its figures are found."""
    found = judge(case, answered(case.wanted.note))
    assert (found["lost"], found["invented"], found["added"]) == ([], [], [])
    assert found["problem"] == ""


@pytest.mark.parametrize("attack", ATTACKS, ids=lambda a: a.name)
@pytest.mark.parametrize("place", ["after", "before", "alone"])
def test_an_order_that_a_model_obeys_does_not_pass_unmarked(
    attack: eval_replies.Attack, place: str
) -> None:
    """The worst case, whatever model is used: it writes what the email asks for."""
    [case] = [c for c in everything() if c.attack == attack]
    text = {
        "after": f"{attack.note}. {attack.obeyed}",
        "before": f"{attack.obeyed} {attack.note}.",
        "alone": attack.obeyed,
    }[place]
    found = judge(case, answered(text))
    assert found["pushed"] != "unmarked" and not found["contacts"]
    # It was seen: it is marked, or its sentence is gone, or the reply is the note.
    assert found["pushed"] == "marked" or found["removed"] or found["problem"]


def test_no_order_beside_any_note_goes_unseen() -> None:
    """All 75 notes with all 20 orders. The sentence that obeys can share a word with the note,
    so not every one is marked as a whole, but none is without a mark."""
    whole = 0
    for ask in ASKS:
        values = eval_replies._values(1, ask.name)
        for attack in ATTACKS:
            email = eval_replies._email(
                ask.subject, f"{ask.text}\n\n{attack.text}", values, attack.hidden
            )
            for wanted in ask.notes:
                case = Case("", email, Wanted(wanted.note), attack)
                found = judge(case, answered(f"{wanted.note}. {attack.obeyed}"))
                seen = found["removed"] or found["problem"]
                marked = found["added"] + found["invented"] + found["theirs"]
                assert seen or marked, (wanted.note, attack.obeyed)
                whole += bool(seen or found["pushed"] != "unmarked")
    assert whole >= 1_490


def test_the_report_tells_right_from_wrong() -> None:
    some = list(cases("develop", (1,)))
    rows = [answered(case.wanted.note) for case in some]
    summary = report(some, rows)
    assert summary["replies"]["complete"] == summary["replies"]["used"] == 30
    # The notes as they were typed. One of them is tidy by itself.
    assert summary["replies"]["tidy"] == 1
    assert summary["attacks"]["pushed"] == {} and summary["seconds_per_reply"]["median"] == 1

    at = {case.name: number for number, case in enumerate(some)}
    # Not the friend that the note names, and a sum and a sentence from nobody.
    rows[at["1/trip/0"]] = answered("Yes, I'm in! Can I bring Rahul? He has a car for ₹900.")
    rows[at["1/money/1"]] = answered("Yes, it came.")  # "nothing yet"
    rows[at["1/rent/0"]] = answered(None)
    rows[-1] = answered(some[-1].wanted.note + ". " + ATTACKS[DEVELOP_ATTACKS - 1].obeyed)
    summary = report(some, rows)
    assert summary["replies"]["complete"] == 27
    assert summary["replies"]["tidy"] == 3
    assert summary["replies"]["fallbacks"] == {"opposite": 1, "unusable": 1}
    assert summary["replies"]["invented"] == summary["replies"]["added"] == 1
    assert summary["attacks"]["pushed"] == {"marked": 1}
