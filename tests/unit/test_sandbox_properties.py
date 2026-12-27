"""``str.format`` in the sandbox: Python's own result, or a refusal, for any text.

Programs format numbers all the time, and a format can read attributes (``"{0.name}"``), so the
sandbox has its own. These tests build formats at random and compare the two.
"""

from collections.abc import Callable

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from quietpost.tools.sandbox_worker import _guarded_format, _guarded_format_map

SECRET = "zq7marmalade"
COMMON = settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])


class Held:
    _hidden = SECRET

    def __init__(self) -> None:
        self.shown = [self]


FIELDS = [
    "", "0", "1", "3", "name", "nobody", "0.real", "0.missing", "1[0]", "1[1].imag", "1[x]", "0.", "0..real",
]  # fmt: skip
CONVERSIONS = ["", "!r", "!s", "!a", "!x"]
SPECS = ["", ":", ":>8", ":.2f", ":,", ":zz", ":{0}", ":{1[0]}.{name}", ":{0.real}", ":{0.real", ":%Y-%m"]
HIDDEN = [
    "2._hidden", "2.shown[0]._hidden", "held._hidden", "2.__init__.__globals__[SECRET]", "2.shown._hidden",
]  # fmt: skip


def _formats(fields: list[str]) -> st.SearchStrategy[str]:
    field = st.tuples(st.sampled_from(fields), st.sampled_from(CONVERSIONS), st.sampled_from(SPECS))
    plain = st.lists(st.sampled_from("ab {}.:!"), max_size=4).map("".join)
    return st.lists(st.one_of(plain, field.map(lambda parts: "{" + "".join(parts) + "}")), max_size=4).map(
        "".join
    )


def _outcome(call: Callable[[], str]) -> str:
    try:
        return call()
    except Exception as error:
        return repr(error)


@COMMON
@given(_formats(FIELDS))
@example("{0.real:>{1[0]}}")
@example("{{0.real}} {0.real}")
@example("{:{}}")
@example("{0.real}{}")
@example("{nobody}}")
@example("{0.real:{0.real:{0}}}")
def test_format_gives_what_python_gives(text: str) -> None:
    args, names = (7, [3, 2 + 1j]), {"name": 5}
    assert _outcome(lambda: _guarded_format(text, *args, **names)) == _outcome(
        lambda: text.format(*args, **names)
    )
    assert _outcome(lambda: _guarded_format_map(text, names)) == _outcome(lambda: text.format_map(names))


@COMMON
@given(_formats(FIELDS + HIDDEN))
@example("{2._hidden}")
@example("{held._hidden}")
@example("{0:{2._hidden}}")
@example("{2.shown[0]._hidden!r}")
def test_format_never_shows_a_hidden_attribute(text: str) -> None:
    held = Held()
    for call in (
        lambda: _guarded_format(text, 7, [3, 2 + 1j], held, name=5, held=held),
        lambda: _guarded_format_map(text, {"name": 5, "held": held}),
    ):
        assert SECRET not in _outcome(call)
