"""Who wrote the text in a model call, and the rule that follows from it (I1).

A file, a web page, a document or an email can hold text that tells a model what to do. A
call with such text in it therefore offers the model no tools. The text can still mislead
the model about what to say, but the model has nothing to act with.

Both model clients call ``refuse_tools_on_outside_text`` before they send a request, so a
new piece of code that calls a model can't leave the rule out.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from quietpost.exceptions import QuietpostRuleError

if TYPE_CHECKING:
    from quietpost.models.provider import Message


class Origin(StrEnum):
    """Who wrote the text of a message."""

    # The user typed it, or pasted it: the two can't always be told apart.
    USER = "user"
    # Quietpost's own code, or a model that had no text from outside to go by.
    QUIETPOST = "quietpost"
    # A file, a page, a document or an email, or a model that was shown one.
    OUTSIDE = "outside"


def is_outside(message: Message) -> bool:
    """Whether a message can hold text from outside. One that doesn't say counts as such."""
    return message.origin not in (Origin.USER, Origin.QUIETPOST)


def origin_of_reply(sent: Iterable[Message]) -> Origin:
    """The origin of what a model writes in reply to these messages."""
    return Origin.OUTSIDE if any(is_outside(message) for message in sent) else Origin.QUIETPOST


def without_outside_text(messages: Iterable[Message]) -> list[Message]:
    """The messages as a call with tools may have them.

    Text from outside is replaced by the message's ``stand_in``, which code writes from
    what it knows about the text: which tool returned it and how long it is.
    """
    return [
        message.model_copy(
            update={
                "content": message.stand_in or _KEPT_BACK.format(len(message.content)),
                "origin": Origin.QUIETPOST,
                "whole": None,
                # What a model that was shown the text put into a call is outside text too.
                "tool_calls": None,
            }
        )
        if is_outside(message)
        else message
        for message in messages
    ]


_KEPT_BACK = "({:,} characters about a file, a page or a document, kept back while you have tools.)"


def refuse_tools_on_outside_text(
    messages: Sequence[Message], tools: list[dict[str, Any]] | None
) -> None:
    """Raise QuietpostRuleError for a call that has both text from outside and tools."""
    if not tools:
        return
    at = [n for n, message in enumerate(messages, 1) if is_outside(message)]
    if at:
        # Where, not what: the text stays out of logs and error messages.
        raise QuietpostRuleError(
            "Nothing was sent to the model: a call can't have both tools and text from a "
            f"file, a page, a document or an email (message {', '.join(map(str, at))} of "
            f"{len(messages)}). This is a mistake in Quietpost. Please report it."
        )


def refuse_outside_text(messages: Sequence[Message], reply: str) -> None:
    """Raise QuietpostRuleError if text from outside would shape a reply that steers tools.

    A plan, a branch of a search or a subtask decides what a call with tools is asked to do.
    Written from outside text, it would carry that text's orders into the call.
    """
    if origin_of_reply(messages) is Origin.OUTSIDE:
        raise QuietpostRuleError(
            f"Nothing was sent to the model: {reply} can't be made from the text of a file, a "
            "page, a document or an email. This is a mistake in Quietpost. Please report it."
        )
