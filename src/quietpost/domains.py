"""Which part of a domain an organisation registered, from the Public Suffix List.

`mail.example.co.uk` and `example.co.uk` belong to the same organisation, two names
right under `co.uk` don't. Only a list can tell: `data/public_suffix_list.dat` is the
one browsers use, from https://publicsuffix.org, unchanged and under the Mozilla
Public License 2.0. Its private section counts too, so two sites under `github.io`
are two organisations. Nothing here downloads a newer copy; RELEASING.md says how a
release gets one.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

LIST_FILE = "public_suffix_list.dat"
# The longest rule has five labels. Longer names are looked up by their last labels,
# so a name made of thousands of dots costs no more than a real one.
_MAX_RULE_LABELS = 8


@dataclass(frozen=True)
class SuffixRules:
    """The list's rules, each in lower case and as ASCII (`xn--...`)."""

    exact: frozenset[str]
    # "*.ck" is kept as "ck": every name directly under it is a public suffix...
    wildcard: frozenset[str]
    # ...except these: "!www.ck" is kept as "www.ck".
    exception: frozenset[str]
    version: str


def _ascii(label: str) -> str:
    """A label as DNS holds it. One that can't be converted stays as it is, and then
    matches no rule."""
    if label.isascii():
        return label
    try:
        return label.encode("idna").decode("ascii")
    except UnicodeError:
        return label


def parse_rules(text: str) -> SuffixRules:
    """Read the list's format: one rule a line, up to the first space; "//" comments."""
    exact, wildcard, exception = set(), set(), set()
    version = ""
    for line in text.splitlines():
        if line.startswith("//"):
            if line.startswith("// VERSION:"):
                version = line.partition(":")[2].strip()
            continue
        words = line.split()
        if not words:
            continue
        rule = ".".join(_ascii(label) for label in words[0].lower().split("."))
        if rule.startswith("!"):
            exception.add(rule[1:])
        elif rule.startswith("*."):
            wildcard.add(rule[2:])
        else:
            exact.add(rule)
    return SuffixRules(frozenset(exact), frozenset(wildcard), frozenset(exception), version)


@lru_cache(maxsize=1)
def suffix_rules() -> SuffixRules:
    """The rules of the list that ships with Quietpost, read once."""
    source = resources.files("quietpost").joinpath("data", LIST_FILE)
    return parse_rules(source.read_text(encoding="utf-8"))


def _suffix_labels(labels: list[str], rules: SuffixRules) -> int:
    """How many of the last labels are the public suffix. An exception beats every
    other rule, then the longest match wins, and a name no rule covers has a suffix of
    one label."""
    count = len(labels)
    names = [".".join(labels[i:]) for i in range(count)]
    for i, name in enumerate(names):
        if name in rules.exception:
            return count - i - 1
    for i, name in enumerate(names):
        if name in rules.exact or (i + 1 < count and names[i + 1] in rules.wildcard):
            return count - i
    return 1


@lru_cache(maxsize=65_536)
def registrable_domain(domain: str) -> str:
    """The public suffix and one label more: mail.example.co.uk gives example.co.uk.

    In lower case, and otherwise written the way it came. A name that is a public
    suffix itself, a single label or an IP address comes back whole.
    """
    name = domain.lower().strip().strip(".")
    labels = [label for label in name.split(".") if label]
    if name.startswith("[") or not labels or labels[-1].isdigit():
        return name
    tail = [_ascii(label) for label in labels[-_MAX_RULE_LABELS:]]
    return ".".join(labels[-(_suffix_labels(tail, suffix_rules()) + 1) :])


# Mail providers whose domain says nothing about who is writing: anyone can open an
# address there, and its mail passes DMARC. Compared without the suffix, so yahoo
# covers yahoo.co.in.
MAIL_PROVIDERS = frozenset(
    {
        "126", "163", "aol", "att", "bellsouth", "btinternet", "comcast", "cox", "earthlink",
        "fastmail", "free", "gmail", "gmx", "googlemail", "hey", "hotmail", "icloud", "laposte",
        "libero", "live", "mac", "mail", "me", "msn", "naver", "orange", "outlook", "pm", "proton",
        "protonmail", "qq", "rediffmail", "rocketmail", "sbcglobal", "t-online", "tuta",
        "tutanota", "verizon", "web", "yahoo", "yandex", "ymail", "zoho", "zohomail",
    }
)  # fmt: skip


def is_mail_provider(registrable: str) -> bool:
    """Whether anyone can open an address at this registrable domain."""
    return registrable.partition(".")[0] in MAIL_PROVIDERS
