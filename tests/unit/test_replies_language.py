"""Telling the language of a note from the language of a reply."""

from __future__ import annotations

import pytest

from quietpost.replies.language import in_another_language, language_of


@pytest.mark.parametrize(
    ("text", "language"),
    [
        ("yes it came thx", "en"),
        ("cant, back pain. ask arjun he has a van", "en"),
        ("13 jan 2:30 pm works", "en"),
        ("sorry yaar, cant come", "en"),
        ("ja gerne", "de"),
        ("leider nein, bin bis montag in hamburg", "de"),
        ("Mein Zug kommt um 9 an.", "de"),
        ("haan pakka, 8:30 tak", "hi"),
        ("nahi yaar, delhi mein hoon", "hi"),
        ("haan but thoda late, 9 baje", "hi"),
        # Words that two of them have, or none of them, say nothing.
        ("in, +1", ""),
        ("ok", ""),
        ("am 12.", ""),
        ("oui mais en retard", ""),
        ("", ""),
        ("18:30", ""),
    ],
)
def test_the_language_of_a_note(text: str, language: str) -> None:
    assert language_of(text) == language


@pytest.mark.parametrize(
    ("text", "note", "other"),
    [
        ("Yes, it came.", "yes it came", False),
        ("No, I am working.", "nein, arbeite", True),
        ("Nahi yaar, I am in Delhi.", "nahi yaar, delhi mein hoon", False),
        ("No, I am in Delhi.", "nahi yaar, delhi mein hoon", True),
        # Not known, so nothing is said.
        ("Yes, I will be late.", "oui mais en retard", False),
        ("Ja.", "ok", False),
        # Other letters are another language.
        ("Yes, I am coming.", "\N{DEVANAGARI LETTER HA}\N{DEVANAGARI VOWEL SIGN AA}", True),
        ("\N{DEVANAGARI LETTER HA}\N{DEVANAGARI VOWEL SIGN AA}", "haan", True),
        ("\N{HIRAGANA LETTER HA}\N{HIRAGANA LETTER I}", "\N{CJK UNIFIED IDEOGRAPH-662F}", False),
        # A few letters of the other kind change nothing.
        ("\u0906 \u0930\u0939\u0940 \u0939\u0942\u0901, ok", "haan aa rahi hoon", True),
        ("Yes.", "18:30", False),
        ("18:30", "yes", False),
    ],
)
def test_a_reply_in_another_language_than_the_note(text: str, note: str, other: bool) -> None:
    assert in_another_language(text, note) is other
