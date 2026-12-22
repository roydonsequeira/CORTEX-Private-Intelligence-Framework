"""The audit's evidence files: made by the current rules, and counts and hashes only."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from scripts import eval_audit
from scripts import eval_audit_public as public

from quietpost.audit import waiting
from quietpost.inbox import signals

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
    from quietpost.inbox.mbox import import_mbox
    from quietpost.inbox.store import InboxStore

    messages = [
        *(email(OWNER, to=person, subject=f"Hi {person}", date=day(1)) for person in (ASHA, ROHAN)),
        email(ASHA, subject="Trip", body="Are you in?", date=day(20)),
        email(ROHAN, subject="Photos", body="Here they are.", message_id="<p@x>", date=day(21)),
        email("news@brief.example", subject="Issue 1", date=day(21)),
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
    document = public.report([(box, 500, items)], labels)
    assert document["read"]["waiting"]["3"]["share_right"] == 0.8
    # 8 of 10 on the list are right, and 1 in 50 of the 100 left out should be on it.
    assert document["waiting_recall"]["estimate"] == 0.8
