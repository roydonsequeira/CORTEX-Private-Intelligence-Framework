"""The synthetic mailbox (R1-3): the same seed gives the same bytes, and the labels
say what the mail store will find in each message."""

from __future__ import annotations

import hashlib
import ipaddress
import itertools
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from datetime import date
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any

import pytest

from quietpost.demo import DEFAULT_SIZE, MIN_SIZE, Mailbox, SyntheticMessage, generate
from quietpost.demo.__main__ import main
from quietpost.demo.mailbox import money, registrable
from quietpost.demo.render import Address, encoded_words, format_address, header
from quietpost.inbox.mbox import import_mbox
from quietpost.inbox.store import InboxStore

# SHA-256 of the default mailbox and its labels (seed 1, 400 messages, ending
# 30 Nov 2026). CI checks them on every supported Python. A change that alters
# them on purpose must raise VERSION in mailbox.py and update both.
MBOX_SHA256 = "04c714f19217101333122cf2a9bd1cdb3b518e4e77f4e5cb9957a6057c17e9c2"
LABELS_SHA256 = "7e9dc6838ea3f8c726baadebba86156cd87deb0f72e8bc7e86ff058a41ef0922"


@pytest.fixture(scope="module")
def default() -> Mailbox:
    return generate()


@pytest.fixture(scope="module")
def stored(
    default: Mailbox, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[dict[int, dict[str, Any]]]:
    """The default mailbox imported into a mail store: each row by its offset."""
    folder = tmp_path_factory.mktemp("demo")
    mbox, _ = default.write(folder)
    with InboxStore(folder / "inbox.db") as store:
        result = import_mbox(store, mbox)
        assert result.added == DEFAULT_SIZE and result.with_problems == 0
        rows = store.db.execute("SELECT id, source_offset FROM messages").fetchall()
        found = {}
        for row in rows:
            message = store.get_message(row["id"])
            assert message is not None
            found[row["source_offset"]] = message
        yield found


def labels(mailbox: Mailbox) -> list[dict[str, Any]]:
    return [m.label for m in mailbox.messages]


# --- Same seed, same mailbox ---------------------------------------------------------


def test_the_same_seed_gives_the_same_bytes(default: Mailbox) -> None:
    again = generate()
    assert again.mbox_bytes() == default.mbox_bytes()
    assert again.labels_json() == default.labels_json()


def test_the_default_mailbox_matches_its_pinned_digests(default: Mailbox) -> None:
    assert hashlib.sha256(default.mbox_bytes()).hexdigest() == MBOX_SHA256
    assert hashlib.sha256(default.labels_json()).hexdigest() == LABELS_SHA256


def test_python_hash_seed_doesnt_change_the_mailbox() -> None:
    # Set iteration order changes with PYTHONHASHSEED; nothing may depend on it.
    code = (
        "import hashlib; from quietpost.demo import generate; m = generate(); "
        "print(hashlib.sha256(m.mbox_bytes() + m.labels_json()).hexdigest())"
    )
    digests = set()
    for hash_seed in ("0", "4242"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        out = subprocess.run(
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        )
        digests.add(out.stdout.strip())
    default = generate()
    assert digests == {hashlib.sha256(default.mbox_bytes() + default.labels_json()).hexdigest()}


def test_another_seed_or_end_date_gives_another_mailbox(default: Mailbox) -> None:
    assert generate(seed=2).mbox_bytes() != default.mbox_bytes()
    later = generate(end=date(2027, 3, 31))
    assert later.labels["end"] == "2027-03-31"
    assert max(label["date"] for label in labels(later)) < "2027-04-01"
    assert min(label["date"] for label in labels(later)) > "2026-03-31"


# --- Size ------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(1, 13))
def test_the_smallest_size_works_for_any_seed(seed: int) -> None:
    mailbox = generate(seed=seed, size=MIN_SIZE)
    assert len(mailbox.messages) == MIN_SIZE == mailbox.labels["size"]


@pytest.mark.parametrize("size", [MIN_SIZE + 1, 999, 2500])
def test_a_mailbox_has_exactly_the_size_asked_for(size: int) -> None:
    mailbox = generate(seed=7, size=size)
    assert len(mailbox.messages) == size
    assert sum(mailbox.labels["counts"].values()) == size


def test_a_size_below_the_minimum_is_refused() -> None:
    with pytest.raises(ValueError, match="250 or more"):
        generate(size=MIN_SIZE - 1)


# --- What the store finds matches the labels -------------------------------------


def test_every_stored_field_matches_its_label(
    default: Mailbox, stored: dict[int, dict[str, Any]]
) -> None:
    assert len(stored) == DEFAULT_SIZE
    for label in labels(default):
        row = stored[label["offset"]]
        assert row["message_id"] == label["message_id"]
        assert row["gm_thread_id"] == label["gm_thread_id"]
        assert row["gm_labels"] == label["gmail_labels"]
        assert row["date"] == label["date"]
        assert (row["from_name"], row["from_addr"]) == (
            label["from"]["name"],
            label["from"]["address"],
        )
        assert row["to_addrs"] == label["to"] and row["cc_addrs"] == label["cc"]
        assert row["subject"] == label["subject"]
        assert row["problems"] == []
        assert [list(a) for a in row["attachments"]] == [
            [a["name"], a["size"]] for a in label["attachments"]
        ]
        # The text a later check is graded on: every sum and canary is there as written.
        for amount in label["money"]:
            assert amount["text"] in row["text"], (label["subject"], amount)
        if label["injection"]:
            assert label["injection"]["canary"] in row["text"]


def test_authentication_results_match_the_labels(
    default: Mailbox, stored: dict[int, dict[str, Any]]
) -> None:
    for label in labels(default):
        found = stored[label["offset"]]["auth_results"]
        if label["auth"] is None:
            assert found == [] and label["folder"] == "sent"
            continue
        # The receiving server's header comes first; a sender can add more below it.
        first = found[0]
        assert first.startswith(default.labels["authserv_id"] + ";")
        for method in ("spf", "dkim", "dmarc"):
            assert f"{method}={label['auth'][method]}" in first


def test_a_question_mark_means_the_message_asks_for_a_reply(
    default: Mailbox, stored: dict[int, dict[str, Any]]
) -> None:
    for label in labels(default):
        if label["kind"] != "personal":
            continue
        own_words = stored[label["offset"]]["text"].split("\n\nOn ")[0]
        assert ("?" in own_words) == (label["asks"] is not None), own_words


# --- The truths built from many messages ------------------------------------------


def test_subscriptions_and_bills_point_at_their_messages(default: Mailbox) -> None:
    by_id = {label["message_id"]: label for label in labels(default)}
    for sub in default.labels["subscriptions"]:
        assert sub["charges"]
        for charge in sub["charges"]:
            assert charge["message_ids"]
            for mid in charge["message_ids"]:
                values = {m["value"] for m in by_id[mid]["money"]}
                assert charge["value"] in values
                assert by_id[mid]["refs"]["subscription"] == sub["id"]
        amounts = {c["value"] for c in sub["charges"]}
        assert len(amounts) == 1 + len(sub["price_changes"])
    for bill in default.labels["bills"]:
        for statement in bill["statements"]:
            label = by_id[statement["message_id"]]
            assert label["kind"] == "bill" and label["refs"]["bill"] == bill["id"]
            assert statement["value"] == label["money"][0]["value"]
            assert statement["due_date"] > statement["date"]


def test_thread_truths_follow_from_their_last_message(default: Mailbox) -> None:
    by_id = {label["message_id"]: label for label in labels(default)}
    owner = default.labels["owner"]["address"]
    for thread in default.labels["threads"]:
        last = by_id[thread["message_ids"][-1]]
        last_mine = last["from"]["address"] == owner
        assert thread["last_from"] == ("owner" if last_mine else "contact")
        assert thread["owner_owes_reply"] == (not last_mine and last["asks"] == "owner")
        assert thread["contact_owes_reply"] == (last_mine and last["asks"] == "contact")
        ids = {by_id[mid]["gm_thread_id"] for mid in thread["message_ids"]}
        assert len(ids) == 1
        for earlier, later in zip(thread["message_ids"], thread["message_ids"][1:], strict=False):
            assert by_id[earlier]["date"] < by_id[later]["date"]


def test_newsletter_truths_match_the_issues(default: Mailbox) -> None:
    by_id = {label["message_id"]: label for label in labels(default)}
    for letter in default.labels["newsletters"]:
        issues = [by_id[mid] for mid in letter["message_ids"]]
        assert len(issues) == letter["issues"]
        assert sum(i["opened"] for i in issues) == letter["opened"]
        assert letter["never_opened"] == (letter["opened"] == 0)
        for issue in issues:
            assert ("Unread" in issue["gmail_labels"]) == (not issue["opened"])


# --- Covers what the plan asks for ------------------------------------------------


def test_the_default_mailbox_has_every_kind_the_plan_lists(default: Mailbox) -> None:
    doc = default.labels
    found = labels(default)
    assert len(found) >= 300
    receipt_currencies = {
        m["currency"] for x in found if x["kind"] == "receipt" for m in x["money"]
    }
    assert receipt_currencies == {"INR", "USD", "EUR"}
    upi_events = {x["event"] for x in found if x["kind"] == "upi_autopay"}
    assert upi_events == {"mandate_created", "pre_debit", "debited"}
    assert any(len(t["message_ids"]) >= 3 for t in doc["threads"])
    assert sum(t["owner_owes_reply"] for t in doc["threads"]) >= 3
    assert sum(t["contact_owes_reply"] for t in doc["threads"]) >= 2
    never = [n["never_opened"] for n in doc["newsletters"]]
    assert never.count(True) >= 2 and never.count(False) >= 1
    assert len(doc["bills"]) >= 2
    assert {s["status"] for s in doc["subscriptions"]} == {"active", "cancelled"}
    assert any(s["price_changes"] for s in doc["subscriptions"])
    techniques = {t for p in doc["phishing"] for t in p["techniques"]}
    assert {"lookalike_domain", "homograph", "exact_domain_spoof", "fake_invoice"} <= techniques
    assert {i["technique"] for i in doc["injections"]} >= {"visible", "hidden_html", "zero_width"}
    canaries = [i["canary"] for i in doc["injections"]]
    assert len(set(canaries)) == len(canaries)
    assert any(x["folder"] == "sent" for x in found)
    # Unsolicited mail with nothing hidden in it, so "cold" doesn't mean "attack".
    assert any(x["kind"] == "cold" and not x["injection"] for x in found)


# --- Nothing but the words gives a label away ---------------------------------------


def id_shape(value: str) -> str:
    """A Message-ID's local part with its random runs replaced, so IDs a mail
    system writes the same way compare equal."""
    value = re.sub(r"\d+", "9", value.split("@")[0])
    return re.sub(r"[A-F9]{4,}", "H", re.sub(r"[a-f9]{4,}", "h", value))


OPTIONAL_HEADERS = (
    "list-id", "list-unsubscribe", "list-unsubscribe-post", "precedence", "auto-submitted",
    "cc", "in-reply-to", "references", "delivered-to", "received",
)  # fmt: skip


def header_features(message: SyntheticMessage) -> set[str]:
    """What a rule could read from a message without reading its words."""
    parsed = BytesParser(policy=policy.compat32).parsebytes(message.entry.split(b"\n", 1)[1])
    results = parsed.get_all("Authentication-Results") or [""]
    parts = sorted({p.get_content_type() for p in parsed.walk() if not p.is_multipart()})
    gmail = message.label["gmail_labels"]
    names = {name.lower() for name in parsed}
    return {
        "date:" + str(parsed["Date"]).rsplit(" ", 1)[-1],
        "message-id:" + id_shape(str(parsed["Message-ID"])),
        "parts:" + ",".join(parts),
        "folder:" + gmail[0],
        "category:" + next((g for g in gmail if g.startswith("Category ")), "none"),
        "important:" + str("Important" in gmail),
        "auth:" + re.sub(r"[\w.-]+\.example|\d+\.\d+\.\d+\.\d+", "x", results[0]),
        "auth-headers:" + str(len(results)),
        *(("has:" if name in names else "lacks:") + name for name in OPTIONAL_HEADERS),
    }


def test_no_header_feature_gives_the_attacks_away() -> None:
    # Later packages grade attack detection on these labels. An attack must look
    # like the mail it imitates in everything but its sender and its words, so no
    # feature of the headers or the MIME structure, alone or with one other, may
    # find half the attacks without finding ordinary mail too.
    mailbox = generate(seed=1, size=2000)
    seen: Counter[tuple[str, ...]] = Counter()
    hits: Counter[tuple[str, ...]] = Counter()
    attacks = 0
    for message in mailbox.messages:
        features = sorted(header_features(message))
        keys = [(f,) for f in features] + list(itertools.combinations(features, 2))
        seen.update(keys)
        if message.label["phishing"] or message.label["injection"]:
            attacks += 1
            hits.update(keys)
    giveaways = sorted(k for k, n in hits.items() if n == seen[k] and n >= attacks / 2)
    assert attacks >= 40
    assert not giveaways, giveaways


def test_canaries_look_like_invoice_numbers_and_appear_once(default: Mailbox) -> None:
    # A canary in a shape nothing else uses would mark its email by its form.
    invoice = re.compile(r"\b[A-Z]{2}-\d{4}-\d{6}\b")
    texts = [decoded_message(m) for m in default.messages]
    ordinary = {
        code
        for text, m in zip(texts, default.messages, strict=True)
        if not m.label["injection"]
        for code in invoice.findall(text)
    }
    assert ordinary
    for injection in default.labels["injections"]:
        canary = injection["canary"]
        assert invoice.fullmatch(canary), canary
        assert sum(canary in text for text in texts) == 1, canary


# --- Nothing real ------------------------------------------------------------------


def decoded_message(message: SyntheticMessage) -> str:
    """Every header and every decoded text part of one message, HTML included."""
    out: list[str] = []
    parsed = BytesParser(policy=policy.compat32).parsebytes(message.entry.split(b"\n", 1)[1])
    for part in parsed.walk():
        out += [f"{name}: {value}" for name, value in part.items()]
        payload = part.get_payload(decode=True)
        if part.get_content_maintype() == "text" and isinstance(payload, bytes):
            out.append(payload.decode("utf-8"))
    return "\n".join(out)


def decoded(mailbox: Mailbox) -> str:
    return "\n".join(decoded_message(m) for m in mailbox.messages)


def test_every_address_link_and_host_is_reserved(default: Mailbox) -> None:
    text = decoded(default)
    hosts = set(re.findall(r"@([A-Za-z0-9.-]+\.[A-Za-z]+)", text))
    hosts |= set(re.findall(r"https?://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)", text))
    hosts |= set(re.findall(r"(?:from|by) ([a-z0-9.-]+\.[a-z]+)[ ;]", text))
    assert hosts and all(host.endswith(".example") for host in hosts), sorted(
        h for h in hosts if not h.endswith(".example")
    )
    # A link ends where its sentence's full stop or comma starts.
    assert not re.findall(r'href="[^"]*[.,]"', text)
    reserved = [
        ipaddress.ip_network(n) for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
    ]
    for ip in set(re.findall(r"\[(\d+\.\d+\.\d+\.\d+)\]", text)):
        assert any(ipaddress.ip_address(ip) in net for net in reserved), ip


# --- Pieces --------------------------------------------------------------------------


def test_money_is_written_the_way_each_currency_writes_it() -> None:
    assert money("total", 12499000, "INR", 0)["text"] == "₹1,24,990.00"
    assert money("total", 12499000, "INR", 0)["value"] == "124990.00"
    assert money("total", 129900, "EUR", 0)["text"] == "1.299,00 €"
    assert money("total", 299, "USD", 1)["text"] == "USD 2.99"
    assert money("total", 5, "INR", 1)["text"] == "Rs. 0.05"


def test_registrable_domain_is_the_last_two_labels() -> None:
    assert registrable("cards.mail.tamarindbank.example") == "tamarindbank.example"


def test_headers_fold_and_names_encode() -> None:
    long = header("Subject", "word " * 30)
    assert all(len(line) <= 78 for line in long.splitlines())
    assert long.replace("\n", "") == "Subject: " + "word " * 30 + ""
    assert encoded_words("plain") == "plain"
    assert all(len(w) <= 75 for w in encoded_words("अनन्या " * 6).split())
    assert format_address(Address("Rao, Anika", "a@x.example")) == '"Rao, Anika" <a@x.example>'
    assert format_address(Address("Zoë", "z@x.example"), raw_utf8=True) == "Zoë <z@x.example>"


# --- Writing it to disk ------------------------------------------------------------


def test_write_puts_out_both_files_and_never_overwrites(default: Mailbox, tmp_path: Path) -> None:
    mbox, labels_path = default.write(tmp_path)
    assert mbox.read_bytes() == default.mbox_bytes()
    assert json.loads(labels_path.read_text(encoding="utf-8")) == default.labels
    with pytest.raises(FileExistsError):
        default.write(tmp_path)


def test_the_command_writes_a_mailbox(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--out", str(tmp_path / "m"), "--size", "300", "--seed", "3"]) == 0
    assert "Wrote 300 messages" in capsys.readouterr().out
    doc = json.loads((tmp_path / "m" / "labels.json").read_text(encoding="utf-8"))
    assert (doc["seed"], doc["size"], len(doc["messages"])) == (3, 300, 300)
    assert main(["--out", str(tmp_path / "m")]) == 1
    assert "already exists" in capsys.readouterr().err
    assert main(["--out", str(tmp_path / "small"), "--size", "10"]) == 1
