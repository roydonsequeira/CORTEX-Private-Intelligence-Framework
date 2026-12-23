"""The audit's evidence files: made by the current rules, and counts and hashes only."""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from scripts import eval_audit, measure_import
from scripts import eval_audit_public as public

from quietpost.audit import waiting
from quietpost.inbox import signals
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.store import InboxStore

from .test_audit_waiting import ASHA, ROHAN, day
from .test_signals import OWNER, email

EVIDENCE = Path(__file__).resolve().parents[2] / "evidence"
SYNTHETIC = json.loads((EVIDENCE / "audit.json").read_text(encoding="utf-8"))
PUBLIC = json.loads((EVIDENCE / "audit-public.json").read_text(encoding="utf-8"))


def test_the_synthetic_result_matches_the_code() -> None:
    assert SYNTHETIC["signals_version"] == signals.VERSION
    seed = SYNTHETIC["mailbox"]["seeds"][0]
    result = eval_audit.measure((seed, SYNTHETIC["mailbox"]["size"]))
    assert result["scores"] == SYNTHETIC["per_seed"][str(seed)]


def test_people_waiting_meets_its_gate() -> None:
    for results in (SYNTHETIC["results"], SYNTHETIC["scale"]["results"]):
        assert results["waiting"]["precision"] >= 0.95
    assert SYNTHETIC["attacks_on_the_waiting_list"] == 0


def test_the_public_result_was_made_with_these_rules() -> None:
    assert PUBLIC["waiting_version"] == waiting.VERSION
    assert PUBLIC["signals_version"] == signals.VERSION


def test_every_public_count_has_its_verdicts() -> None:
    labels = public.read_labels(public.DEFAULT_LABELS)
    assert set(PUBLIC["read"]) == set(public.RUBRIC)
    for question, rounds in PUBLIC["read"].items():
        for turn, counted in rounds.items():
            verdicts = [v for (q, _), (v, r) in labels.items() if (q, str(r)) == (question, turn)]
            assert len(verdicts) == counted["read"]
            assert verdicts.count("right") == counted["right_when_read"]
            assert counted["right"] <= counted["found_by_these_rules"] <= counted["read"]
    assert all(len(sha) == 64 and int(sha, 16) for _, sha in labels)


def test_the_last_round_is_scored_in_full() -> None:
    final = PUBLIC["read"]["waiting"]["3"]
    assert final["tests_these_rules"]
    assert final["read"] == 100
    # Every message of the sample is still on the list, but for finds a later fix dropped.
    assert final["found_by_these_rules"] >= 98


def test_the_two_halves_are_fixed() -> None:
    assert public.half("enron-owner-a") == public.half("enron-owner-a")
    names = [f"enron-{i}" for i in range(200)]
    assert 70 < sum(public.half(n) == "test" for n in names) < 130


def test_what_the_list_leaves_out(tmp_path: Path) -> None:
    messages = [
        *(email(OWNER, to=person, subject=f"Hi {person}", date=day(1)) for person in (ASHA, ROHAN)),
        email(ASHA, subject="Trip", body="Are you in?", date=day(20)),
        email(ROHAN, subject="Photos", body="Here they are.", message_id="<p@x>", date=day(21)),
        email("news@brief.example", subject="Issue 1", date=day(21)),
        # Neither is an ask that the list could have missed: one is to someone else, and
        # the other is older than the list looks.
        email(ASHA, to=ROHAN, subject="Between us", body="Are you in?", date=day(21)),
        email(ASHA, subject="Long ago", body="Here it is.", date="Mon, 1 Jul 2024 10:00:00 +0000"),
    ]
    path = tmp_path / "mail.mbox"
    path.write_bytes(b"".join(b"From x\n" + raw + b"\n" for raw in messages))
    now = datetime(2026, 12, 23, tzinfo=UTC)
    with InboxStore(tmp_path / "inbox.db") as store:
        import_mbox(store, path)
        signals.refresh_signals(store)
        found = waiting.people_waiting(store, now)
        assert len(found) == 1
        [row_id] = public.left_out(store, found, now)
        message = store.get_message(row_id)
    assert message is not None
    assert message["message_id"] == "<p@x>"


def test_the_estimate_of_what_is_missed() -> None:
    def item(question: str, number: int) -> public.Item:
        return public.Item(question, "x", number, f"{number:064x}", "")

    box = next(n for n in (f"b{i}" for i in range(50)) if public.half(n) == "test")
    items = [item("waiting", i) for i in range(1, 11)]
    items += [item("left_out", i) for i in range(101, 201)]
    labels = {("waiting", f"{i:064x}"): ("right" if i <= 8 else "wrong", 3) for i in range(1, 11)}
    labels |= {
        ("left_out", f"{i:064x}"): ("right" if i == 101 else "wrong", 2) for i in range(101, 151)
    }
    document = public.report([(box, 500, items, (1, 4))], labels)
    assert document["read"]["waiting"]["3"]["share_right"] == 0.8
    # 8 of 10 on the list are right, and 1 in 50 of the 100 left out should be on it.
    assert document["waiting_recall"]["estimate"] == 0.8
    assert document["risky"]["new_addresses"] == {"total": 4, "in_mailboxes": 1, "most": 4}


# --- The speed measurement ----------------------------------------------------------


def test_the_recorded_run_is_large_enough_and_meets_its_gate() -> None:
    result = json.loads((EVIDENCE / "import-speed.json").read_text(encoding="utf-8"))["result"]
    assert result["messages"] >= 100_000
    assert result["file_bytes"] > 4 * 2**30
    assert result["mean_text_chars"] >= 3_800
    assert result["found"]["imported"] == result["messages"]
    assert result["found"]["problems"] == 0
    assert result["first_result_seconds"] <= 120


def test_the_mailbox_it_builds_is_what_it_says(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(measure_import, "SEED_MESSAGES", 300)
    path = tmp_path / "mail.mbox"
    about = measure_import.build(path, 600, 3 * 2**20)
    with InboxStore(tmp_path / "inbox.db") as store:
        assert import_mbox(store, path).with_problems == 0
        rows = list(store.iter_messages(("from_addr", "to_addrs", "text", "attachments")))
    assert len(rows) == about["messages"]
    assert 600 <= len(rows) <= 602
    assert sum(r["from_addr"].startswith("news@letter") for r in rows) == about["newsletters"] == 150
    files = [r for r in rows if r["from_addr"] == "news@scanner.example"]
    assert len(files) == about["with_a_large_file"] == 15
    assert about["in_large_files_bytes"] > 3 * 2**20
    letters = [len(r["text"]) for r in rows if r["from_addr"].startswith("news@letter")]
    assert min(letters) >= measure_import.LETTER_CHARS
    assert all(a.endswith(".example") for r in rows for a in (r["from_addr"], *r["to_addrs"]))
    # Asked for again, it isn't built again.
    written = path.stat().st_mtime_ns
    assert measure_import.build(path, 600, 3 * 2**20) == about
    assert path.stat().st_mtime_ns == written


def test_peak_memory_is_read_for_this_process_and_another() -> None:
    assert measure_import.peak_memory() > 10 * 2**20
    if sys.platform != "darwin":
        assert measure_import.peak_memory(os.getpid()) > 10 * 2**20
