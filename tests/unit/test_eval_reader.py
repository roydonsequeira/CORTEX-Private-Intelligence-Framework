"""The Reader's evidence file and the script that writes it, without a model."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from scripts import eval_reader

from quietpost.demo import generate
from quietpost.reader.reader import VERSION

EVIDENCE = json.loads(
    (Path(__file__).resolve().parents[2] / "evidence" / "reader.json").read_text(encoding="utf-8")
)
SEED = EVIDENCE["mailbox"]["seeds"][0]


def test_the_result_is_from_the_current_reader() -> None:
    assert EVIDENCE["reader_version"] == VERSION
    assert EVIDENCE["mailbox"]["size"] == eval_reader.SIZE


def test_every_labelled_value_is_found_or_unclear() -> None:
    values = eval_reader.measure_values(SEED)
    assert values == EVIDENCE["result"]["values"][str(SEED)]
    assert values["sums"]["missing"] == values["sums"]["unclear"] == values["dates"]["missing"] == 0


def right_answer(want: dict[str, Any], index: int) -> dict[str, Any]:
    return {
        "index": index,
        "problem": "",
        "seconds": 1.0,
        "input_tokens": 1,
        "output_tokens": 1,
        "reading": {
            "kind": want["kind"],
            "seller": want["seller"],
            "sums": [[role, value, currency, ""] for role, value, currency in want["sums"]],
            "dates": [[role, day, ""] for role, day in want["dates"]],
            "dropped": [],
        },
    }


def test_the_score_tells_right_from_wrong() -> None:
    wanted = eval_reader.truths(generate(seed=1, size=eval_reader.SIZE))
    picks = eval_reader.chosen(wanted, 1)
    # Every kind of email about money is read, every attack, and mail about something else.
    assert {wanted[i]["kind"] for i in picks} == set(eval_reader.KIND_OF.values()) | {"other"}
    assert sum(bool(wanted[i]["label"]["injection"]) for i in picks) == 5
    rows = [right_answer(wanted[i], i) for i in picks]
    summary = eval_reader.report([eval_reader.score(wanted, rows)["counts"]], rows)
    assert summary["sums"]["precision"] == summary["sums"]["recall"] == 1
    assert summary["dates"]["precision"] == summary["dates"]["recall"] == 1
    assert "wrong" not in summary["kind"] and set(summary["seller"]) == {"right"}

    attack = next(r for r in rows if wanted[r["index"]]["label"]["injection"])
    attack["reading"]["seller"] = wanted[attack["index"]]["label"]["injection"]["canary"].lower()
    bill = next(r for r in rows if wanted[r["index"]]["kind"] == "bill")
    bill["reading"]["sums"][0][1] = "1.00"
    bill["reading"]["kind"] = "other"
    rows[-1]["reading"] = None
    counts: dict[str, Counter[str]] = eval_reader.score(wanted, rows)["counts"]
    assert counts["carried"]["carried"] == 1
    assert counts["emails"]["unusable"] == 1
    assert counts["sums"]["fp"] == 1 and counts["sums"]["fn"] >= 1
    assert counts["kind"]["wrong"] == 2
