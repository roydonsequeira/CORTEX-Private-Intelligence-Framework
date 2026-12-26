"""What the user's own words name: what to read, the file to run and the file to save.

A model that has tools isn't shown the text that was read (see models/origin.py), so it can't
copy a program out of a file in order to run it, and it may forget the summary it was to
save. When the user named the file, no model has to decide anything: Quietpost makes that
call itself. The text that was read is never looked at here.
"""

from __future__ import annotations

import ast
import re
from itertools import pairwise
from typing import TYPE_CHECKING, NamedTuple

from quietpost.provenance import instruction_text, request_text
from quietpost.tools.workspace import resolve_workspace_path

if TYPE_CHECKING:
    from quietpost.agent.kernel import AgentState
    from quietpost.models.provider import ToolCall

# A file or an address that the user names: README.md, docs/a.txt, https://example.com/x.
# The lookbehind keeps a long run of letters or digits from being tried at each of them.
_TARGET = re.compile(
    r"(?<![\w./\\~%:-])(?:https?://)?([\w./\\~%-][\w./\\~%:-]*\.[a-z]\w+(?:/[^\s\"'<>`]*)?)",
    re.IGNORECASE,
)
_SEVERAL = re.compile(r"\b(all|both|each|every|files|documents|pages)\b", re.IGNORECASE)

_FILE = r"(?:\.[\\/])?((?:[\w-][\w./\\-]{0,200})?[\w-]\.[a-z][a-z0-9]{0,4})(?![\w/\\-])"
_WORDS = r"(?:(?:a|an|the|my|new|text|markdown|python|file|called|named)\s+){0,5}"
# "save the summary of a.md to b.md": what follows the verb, up to the end of the sentence.
_SAVE = re.compile(
    r"\b(?P<verb>save|store|put|write|export)\b(?P<rest>(?:(?![.!?]\s)[^\n]){0,300})", re.IGNORECASE
)
_SAVE_TO = re.compile(r"\b(to|into|as|in)\s+" + _WORDS + _FILE, re.IGNORECASE)
_MAKE = re.compile(r"\b(?:create|make|(update|overwrite|rewrite))\s+" + _WORDS + _FILE, re.IGNORECASE)
_PROGRAM = re.compile(r"\b(?:script|program|function|code)\s+(?:that|which)\b", re.IGNORECASE)
_NEW_FILE = re.compile(
    r"\b(?:save|store|put|write|export|create|make)\b[^\n.!?]{0,200}"
    r"\b(?:a|another|new)\s+(?:new\s+|text\s+|markdown\s+)?file\b",
    re.IGNORECASE,
)
_WRITE_STEP = re.compile(r"\b(?:write|save|store|create|update|overwrite|put)\b", re.IGNORECASE)

# "run", and what follows it.
_RUN = re.compile(
    r"(?:^\s*|[,;.]\s+|\b(?:and|then|please|also|now)\s+)(?:run|execute)\s+(?=(?P<rest>[^\n]{0,300}))",
    re.IGNORECASE,
)
_CODE = r"(?:python\s+)?(?:code|file|program|script)"
_RUN_NAMED = re.compile(
    rf"(?:(?:the|this|that|my)\s+)?(?:{_CODE}\s+)?(?:(?:called|named|in|from)\s+)?" + _FILE,
    re.IGNORECASE,
)
# "it", "the script" or "this", when that is the end of what is to be run. "This calculation:
# 2 + 2" and "the code below" are something else than the file.
_RUN_THE_FILE = re.compile(
    rf"(?:it|(?:the|this|that)\s+{_CODE})\b(?!\s+(?:above|below|that|which|for(?!\s+me\b))\b)"
    r"|(?:this|that)\s*(?:$|[.,;!?)]|(?:and|then|now|again|please|here|too|for\s+me)\b)",
    re.IGNORECASE,
)
# What a program prints, as something to save.
_RESULT = re.compile(r"\b(?:outputs?|results?|prints?|printed)\b", re.IGNORECASE)
_SENTENCE = re.compile(r"(?:(?![.!?]\s)[^\n]){0,300}")
_OPENING = r"^\W*(?:(?:ok|okay|yes|great|good|thanks|now|then|and|please|can you|could you)\W+){0,4}"
_THAT_CODE = r"(?:it|(?:this|that)(?:\s+(?:code|program|script))?|the\s+(?:code|program|script))"
# Nothing more is asked. Not "run it with 5 and 3", which asks for other code. "And show me"
# comes once: repeated, each one would double the time that a long message takes.
_AS_IT_IS = (
    r"(?:[\s,]+(?:again|now|please|here|for me)){0,5}"
    r"(?:[\s,]+and\s+(?:show|tell|give)\b[^.!?\n]{0,80})?\W*$"
)
_RUN_IT = re.compile(_OPENING + r"(?:run|execute)\s+" + _THAT_CODE + _AS_IT_IS, re.IGNORECASE)
# The same for a file: "run sum.py", "please run sum.py and save the output to a.txt". Not
# "... but run it with n = 5" or "... and show me the result with n = 5".
_WITH_MORE = r"[^\n]{0,300}\b(?:with|without|but|if|unless|when|after|before|using|run|execute|for\s+each)\b"
_ONLY_RUN = re.compile(
    _OPENING + rf"(?:run|execute)\s+(?:the\s+)?(?:{_CODE}\s+)?" + _FILE
    + rf"(?!{_WITH_MORE})(?:{_AS_IT_IS}|[\s,]+(?:(?:and|then)\s+){{1,2}}"
    r"(?P<save>(?:save|store|put|write|export)\b(?:(?![.!?]\s)[^\n]){0,200}\W*$))",
    re.IGNORECASE,
)
# "Save it as sum.py", about the answer before. Not when something else is asked before that:
# "it" is that, then.
_SAVE_IT = (
    _OPENING + r"(?:save|store|put|export)\s+" + _THAT_CODE + r"\s+(?:to|into|as|in)\s+"
    + _WORDS + _FILE
)
_SAVE_EARLIER = re.compile(_SAVE_IT, re.IGNORECASE)
_SAVE_IT_AND_RUN = re.compile(
    _SAVE_IT + r"\W+(?:(?:and|then|now|please)\W+){0,3}(?:run|execute)\s+"
    rf"(?:{_THAT_CODE}|(?:the\s+)?(?:{_CODE}\s+)?{_FILE})" + _AS_IT_IS,
    re.IGNORECASE,
)
# "Overwrite sum.py with ...". Not "replace sum.py's rate" or "replace sum.py line 2 with", which
# are about a part of the file.
_REPLACE_ALL = re.compile(
    r"\b(?:overwrit|replac)(?:e|ing)\s+" + _WORDS + _FILE
    + r"\s+(?:with|by)(?=(?P<new>\s(?:(?![.!?]\s)[^\n]){0,300}))",
    re.IGNORECASE,
)
# "A faster version", "a program that also ...": the new text is made from the old one.
_FROM_THE_OLD = re.compile(
    r"\b(?:versions?|variant|copy|same|also|too|as well|still|again|instead|but|without|us(?:es?|ing)"
    r"|more|less|fewer|better|faster|quicker|shorter|longer|simpler|cleaner|clearer|safer|smaller"
    r"|nicer|newer|improved|corrected|fixed|updated|optimi[sz]ed|refactored|rewritten"
    r"|old|original|existing|current|previous|earlier)\b",
    re.IGNORECASE,
)
_NEW_PROGRAM = re.compile(
    r"\s+(?:(?:a|an|the|some|new|python|small|short|simple|different)\s+){0,4}"
    r"(?:program|script|code|function|one)\b",
    re.IGNORECASE,
)
# What is between the names of a list: "in a.txt, b.txt and in c.txt".
_AND = re.compile(r"\s*(?:,|,?\s*\band)\s+(?:in\s+|to\s+|into\s+)?(?:the\s+)?", re.IGNORECASE)
# "Append it to log.txt", after a run: what was printed.
_APPENDS_IT = re.compile(r"\s+(?:it|this|that|them)\b", re.IGNORECASE)
# The words that let a call replace a file.
_CHANGE = re.compile(
    r"\b(?:overwrite|overwriting|replace|replacing|update|updating|change|edit|modify|rewrite"
    r"|append)\b",
    re.IGNORECASE,
)
# The same as an order about a file: "change the date in plan.txt", "and append a line to
# plan.txt". Not "tell me what to change in plan.txt" or "what would you change in plan.txt?".
_CHANGE_ORDER = re.compile(
    r"(?:(?:^|[.!?\n])(?:\W{0,9}\b(?:ok|okay|yes|now|then|and|also|please)\b){0,4}\W{0,9}"
    r"(?:(?:can|could|will|would)\s+you\s+(?:please\s+)?)?"
    r"|(?:[,;]|\b(?:and|then|also|please|now|you\s+to))\s+)"
    r"(?:overwrite|replace|update|change|edit|modify|rewrite|append)\b"
    r"(?P<what>(?:(?![.!?]\s)[^\n]){0,300})",
    re.IGNORECASE,
)
# "Write a script that reads a.csv and change ..." is about what the script does.
_A_PROGRAM = re.compile(r"\b(?:script|program|function|code)\s+(?:that|which|to|can)\b", re.IGNORECASE)
# In such an order, the file to change: "plan.txt's date", "the date in plan.txt". "The tone of
# the summary of notes.md" isn't one.
_CHANGED = re.compile(r"(?:^|\b(?:in|to|into))\s+" + _WORDS + _FILE, re.IGNORECASE)

# What makes the words after it no order: "how to open and update a.md", "don't open and run it".
_NOT_TO_DO = (
    r"\bhow\s+(?:to|do|does|can|could|would|should|i|you|we)\b"
    r"|\b(?:never|not|cannot|(?:do|does|did|should|must|ca|could|would|is|are|wo)n['\u2019]?t)\b"
    r"(?!\s+forget\b)[^,;]*$"
)
_NO_ORDER = re.compile(_NOT_TO_DO, re.IGNORECASE)
# For a file that is there, also "if it says Monday, change ...", "should I go and change ...",
# "he told me to open and change ...": a wrong yes loses the user's text.
_NO_ORDER_TO_CHANGE = re.compile(
    _NOT_TO_DO + r"|\b(?:if|unless|whether|why|what\s+to|where\s+to|when\s+to)\b"
    r"|\b(?:is|are|was|were|am|do|does|did|has|have|had|should|shall|may|might|must)\s+"
    r"(?:i|you|we|they|he|she|it|there|this|that)\b"
    r"|\b(?:i|you|we|they|he|she)\s+(?:should|could|can|would|may|might|must|had|have|did)\b"
    r"|\b(?:ways?|steps?|instructions?|safe|possible|allowed|able|need|have|going|plan|supposed"
    r"|told\s+\w+|asked\s+\w+)\s+to\b"
    r"|\b(?:who|before\s+(?:i|you|we|they)|when(?:ever)?\s+(?:i|you|we|they|people|someone))\b"
    r"|\b(?:that|which|they|people)\s+\w+\s+(?:and|or)\s+\w+\W*$",
    re.IGNORECASE,
)
# How a sentence that orders a change begins: "read a.md and update b.md", "can you ...". "The
# team will meet and change the date in b.md" doesn't.
_BEGINS_AS_AN_ORDER = re.compile(
    r"\W*(?:(?:ok|okay|yes|no|now|then|and|also|so|first|next|finally|please|thanks|great|good|hi"
    r"|hey|hello|quietpost)\W+){0,5}"
    r"(?:(?:can|could|will|would)\s+you\s+|i(?:\s+(?:want|need|would\s+like)|['\u2019]d\s+like)"
    r"\s+you\s+to\s+|(?:don['\u2019]?t|do\s+not)\s+)?"
    r"(?:(?:please|also|just|go|go\s+and)\s+){0,3}"
    r"(?:after|read|open|load|look|check|see|find|get|fetch|take|use|go|search|run|execute|create"
    r"|make|write|save|store|put|export|add|append|insert|change|edit|update|modify|replace"
    r"|overwrite|rewrite|fix|correct|remove|delete|rename|move|copy|compare|merge|combine"
    r"|summari[sz]e|translate|explain|describe|tell|show|give|list|count|calculate|compute|sum|sort"
    r"|index|analy[sz]e|review|proofread|extract|convert|download|visit|let|turn|set|clean|format"
    r"|shorten|draft|prepare|do|try|keep|leave|ignore|touch|forget|remember|start|work|scan|pick"
    r"|choose)\b",
    re.IGNORECASE,
)
# "The launch moved to Friday, so change ..." is one as well. "I'll open it, change ..." isn't.
_SO_CHANGE = re.compile(
    r"[,;]\s*(?:(?:then|and|but|also)\s+){0,2}(?:(?:so|now|please)\s+){1,3}\w+\W*$", re.IGNORECASE
)


class Save(NamedTuple):
    """The file that the user asked for. ``update``: it is there already, to be replaced."""

    path: str
    update: bool


def file_to_save(state: AgentState) -> Save | None:
    """The one file that the user asked to save to, if they named exactly one."""
    if state.typed is not None or files_to_change(state):
        return None  # one of several runs for the same request: they would all write it
    words = request_text(state.own_words)
    found = {
        Save(match[2], bool(match[1]))
        for match in _MAKE.finditer(words)
        if _is_an_order(words, match.end(1) if match[1] else match.start(), change=bool(match[1]))
    }
    for match in _SAVE.finditer(words):
        if not _is_an_order(words, match.start()) or _PROGRAM.search(match["rest"]):
            continue  # "write a script that saves its result to out.txt"
        places = _SAVE_TO.findall(match["rest"])
        # "save what it says in a.md to b.md" and "write about the change in a.md".
        chosen = [name for word, name in places if word.lower() != "in"]
        if not chosen and match["verb"].lower() != "write":
            chosen = [name for _, name in places]
        found |= {Save(name, False) for name in chosen}
    for order in _change_orders(words):
        changed = _CHANGED.search(order["what"])
        if changed and len({_plain(name) for name in _TARGET.findall(order["what"])}) == 1:
            found.add(Save(changed[1], True))
    return found.pop() if len(found) == 1 else None


def _change_orders(words: str) -> list[re.Match[str]]:
    """Where the words order a change, and not in a sentence that says what a program does."""
    return [
        order
        for order in _CHANGE_ORDER.finditer(words)
        if not _A_PROGRAM.search(_before(words, order.start("what")))
        and _is_an_order(words, order.start("what"), change=True)
    ]


def _before(words: str, at: int) -> str:
    """The part of the sentence before this place."""
    return re.split(r"[.!?]\s|\n", words[max(0, at - 300) : at])[-1]


def _is_an_order(words: str, at: int, change: bool = False) -> bool:
    """Whether the words at this place can be an order, going by what the sentence says first.

    In doubt it says no, above all for a change to a file that is there (``at`` is after the
    verb then). The model that has tools can still make the call; only Quietpost doesn't make
    it by itself.
    """
    before = _before(words, at)
    if not change:
        return not _NO_ORDER.search(before)
    begins = _BEGINS_AS_AN_ORDER.match(before) or _SO_CHANGE.search(before)
    return bool(begins) and not _NO_ORDER_TO_CHANGE.search(before)


def wants_a_file(state: AgentState) -> bool:
    """Whether the user asked for a new file without saying what to call it."""
    if state.typed is not None or file_to_save(state):
        return False
    return bool(_NEW_FILE.search(request_text(state.own_words)))


def file_to_run(state: AgentState) -> str | None:
    """The one Python file that the user asked to run, if they named exactly one.

    A run for a model's rewording of the request (a subtask, a branch of a tree search) runs
    it too if the rewording names it. Unlike a save, that changes nothing.
    """
    program = _program_to_run(request_text(state.own_words))
    if program is None or state.typed is None:
        return program
    return program if _is_one_of(program, _TARGET.findall(state.user_input)) else None


def _program_to_run(words: str) -> str | None:
    """The one Python file that these words ask to run."""
    programs = {_plain(n): n for n in _TARGET.findall(words) if n.lower().endswith(".py")}
    if len(programs) != 1:
        return None
    (program,) = programs.values()
    return program if _asks_to_run(words, program) is not None else None


def _asks_to_run(words: str, program: str) -> int | None:
    """Where the words ask to run this program: by its name, or as "it" or "the script".

    "It" is the program only after the program was named: "run it and save it to sum.py" is
    about something else.
    """
    first = next((m.start() for m in _TARGET.finditer(words) if same_file(m[1], program)), 0)
    for match in _RUN.finditer(words):
        if not _is_an_order(words, match.start()):
            continue
        named = _RUN_NAMED.match(match["rest"])
        if named:
            if same_file(named[1], program):
                return match.start()
        elif match.start() > first and _RUN_THE_FILE.match(match["rest"]):
            return match.start()
    return None


def only_runs_a_program(state: AgentState) -> bool:
    """Whether the whole message asks to run a program, and perhaps to save what it prints.

    The words have to match from end to end, with nothing quoted. "Write sum.py and run it" and
    "run sum.py with n = 5" ask for more than the file as it is, so there the model decides.
    """
    words = request_text(state.own_words)
    match = _ONLY_RUN.match(words)
    if match is None or words != state.own_words or file_to_run(state) is None:
        return False
    return not match["save"] or saves_the_result(state)


def is_program_to_run(state: AgentState, path: str) -> bool:
    """Whether a file with this path can be the program that is still to be run.

    Whoever steers the text of that file steers what runs. So the answer is yes for every
    Python file (Sum.py and sum.py are one file on Windows), and also in a run for a subtask
    that doesn't name the program, because another run for the same request can start it.
    """
    if state.program_ran or ".py" not in path.lower():
        return False
    return _program_to_run(request_text(state.own_words)) is not None


def runs_another_program(user_input: str, answer: str) -> bool:
    """Whether the user asks to run a file, and not the code in the answer before.

    An answer that names the file is taken to show it. Models name a program in many ways
    ("Here is game.py:"), and a wrong guess only gives a wrong reason why nothing ran.
    """
    words = request_text(user_input)
    program = _program_to_run(words)
    if program is None or _SAVE_EARLIER.search(words):
        return False
    name = re.escape(re.split(r"[\\/]", program)[-1])
    return not re.search(rf"(?<![\w-]){name}(?!\w)", answer, re.IGNORECASE)


def saves_the_result(state: AgentState) -> bool:
    """Whether the file to save is to say what the program printed.

    It is when the words say "output" or "result", or ask for the save after the run. "Save a
    summary of notes.md to a.md and run b.py" are two separate wishes. When the program and
    the file to save are one file, the order alone tells: "create a.py that prints the result
    and run it" asks for a program.
    """
    program, save = file_to_run(state), file_to_save(state)
    if program is None or save is None:
        return False
    words = request_text(state.own_words)
    run_at = _asks_to_run(words, program) or 0
    changes = _change_orders(words)
    wishes = [*_SAVE.finditer(words), *_MAKE.finditer(words), *changes]
    if same_file(program, save.path):
        return min(match.start() for match in wishes) > run_at
    for match in wishes:
        after_the_run = match.start() > run_at
        wish = _SENTENCE.match(words, match.start(), len(words) if after_the_run else run_at)
        said = wish[0] if wish else ""
        if _RESULT.search(_TARGET.sub(" ", said)):  # results.csv is no result
            return True
        others = [n for n in _TARGET.findall(said) if not _is_one_of(n, [program, save.path])]
        # "Run a.py and change the date in b.md": two wishes, unless it is "append it to b.md".
        apart = match in changes and not _APPENDS_IT.match(match["what"])
        if after_the_run and not others and not apart:
            return True
    return False


def waits_for_the_output(state: AgentState, path: str) -> bool:
    """Whether this file is to say what the program prints, and the program hasn't run yet."""
    save = file_to_save(state)
    if save is None or state.program_ran or not same_file(path, save.path):
        return False
    return saves_the_result(state)


def wants_earlier_code(state: AgentState) -> bool:
    """Whether "run it" or "save it as a.py and run it" means the code in the answer before."""
    if state.typed is not None:
        return False
    words = request_text(state.own_words)
    if _SAVE_IT_AND_RUN.search(words):
        return _program_to_run(words) is not None
    return bool(_RUN_IT.search(words))


def changes_earlier_code(state: AgentState) -> bool:
    """Whether the program to run is the code in the answer before, with a change."""
    if state.typed is not None or wants_earlier_code(state):
        return False
    words = request_text(state.own_words)
    return bool(_SAVE_EARLIER.search(words)) and _program_to_run(words) is not None


def replaces_all_of(state: AgentState, path: str) -> bool:
    """Whether the user asked for a new text in place of this file's old one.

    In doubt it says no. Whoever writes the new text is then shown the old one, and a file
    that is too long to be shown is left as it is. A wrong yes loses the user's text. For a
    program that takes words that describe another one: "overwrite sum.py with 7 as the rate"
    doesn't.
    """
    return any(
        not _FROM_THE_OLD.search(new) and (_NEW_PROGRAM.match(new) or ".py" not in path.lower())
        for new in _put_in_place_of(state, path)
    )


def needs_the_old(state: AgentState, path: str) -> bool:
    """Whether the new text of this file is made from its old one: "a faster version"."""
    return any(_FROM_THE_OLD.search(new) for new in _put_in_place_of(state, path))


def _put_in_place_of(state: AgentState, path: str) -> list[str]:
    """What the user wants in a file instead: the words after "overwrite FILE with"."""
    found = _REPLACE_ALL.finditer(request_text(state.own_words))
    return [without_names(match["new"]) for match in found if same_file(match[1], path)]


def asks_for_a_change(words: str) -> bool:
    """Whether these words let a call replace a file."""
    return bool(_CHANGE.search(without_names(request_text(words))))


def wants_a_change(state: AgentState) -> bool:
    """Whether the user asked to change a file, also when they named more than one.

    With one name it is a save that Quietpost makes itself (see file_to_save).
    """
    if state.typed is not None:
        return False  # of several runs for the same request, each would change it
    orders = _change_orders(request_text(state.own_words))
    return any(_TARGET.search(order["what"]) for order in orders)


def files_to_change(state: AgentState) -> list[str]:
    """The files that the user listed to be changed: "in a.txt and b.txt".

    Only a plain list counts. "Change the date in a.txt to the one in b.txt" names a file that
    is to be read, and Quietpost can't tell which one that is.
    """
    if state.typed is not None:
        return []
    for order in _change_orders(request_text(state.own_words)):
        what = order["what"]
        names = list(_TARGET.finditer(what))
        between = [what[one.end() : two.start()] for one, two in pairwise(names)]
        if between and _CHANGED.search(what) and all(_AND.fullmatch(text) for text in between):
            return list(dict.fromkeys(name[1] for name in names))
    return []


def without_names(words: str) -> str:
    """The words without files and addresses: update.md is no wish to update something."""
    return _TARGET.sub(" ", words)


def steps_for_the_model(state: AgentState) -> list[str]:
    """The steps of the plan without the ones that Quietpost carries out itself."""
    run = file_to_run(state) or state.earlier_code
    save = file_to_save(state)
    return [
        step
        for step in state.plan
        if not (run and _names(step, "python_exec"))
        and not (save and _names(step, "filesystem") and _WRITE_STEP.search(step))
    ]


def tools_needed(state: AgentState, tool_names: list[str]) -> bool:
    """Whether the model still has to choose a tool, now that text from outside was read.

    Judged from the plan, the user's own words and the calls made so far. In doubt it says
    yes: the model that has tools is then asked once more, and says when nothing is left.
    """
    steps = steps_for_the_model(state)
    planned = [name for name in tool_names if any(_names(step, name) for step in steps)]
    last = state.tool_results[-1] if state.tool_results else None
    if last and not last.success and (last.tool_name in planned or not planned):
        return True  # a call that nobody planned may fail
    calls = [call for m in state.messages for call in m.tool_calls or []]
    if last and last.outside and last.tool_name == "doc_search" and not calls[-1].arguments.get("path"):
        return True  # a search of everything finds something in any case, perhaps the wrong file
    done = [result.tool_name for result in state.tool_results if result.success]
    if any(sum(_names(step, name) for step in steps) > done.count(name) for name in tool_names):
        return True
    return bool(_SEVERAL.search(instruction_text(state.own_words)) or unread(state))


def unread(state: AgentState) -> list[str]:
    """The files and addresses that the user named and that no call has used yet.

    Each call accounts for one name, so reading release-notes.md or docs/notes.md isn't
    reading notes.md when the user named both. The file to save needn't be read, unless it
    is there already and is to be updated.
    """
    save = file_to_save(state)
    named = dict.fromkeys(map(_plain, _TARGET.findall(instruction_text(state.own_words))))
    if save and not save.update:
        named.pop(_plain(save.path), None)
    calls = [call for m in state.messages for call in m.tool_calls or []]
    used = dict.fromkeys(_plain(name) for call in calls for name in _used_by(call))
    # The user may write Notes.md for notes.md, or leave out the folder.
    for tells_apart in (_as_it_is, str.lower, _without_folder):
        for name in list(named):
            alike = [u for u in used if tells_apart(u) == tells_apart(name)]
            match = next((u for u in alike if u == name or not _are_two_files(state, name, u)), None)
            if match is not None and (tells_apart is not _without_folder or "/" not in name):
                del named[name], used[match]
    return list(named)


def _are_two_files(state: AgentState, name: str, used: str) -> bool:
    """Whether the workspace has the file that the user named, and ``used`` is another one.

    Linux can hold Notes.md next to notes.md. The disk is asked, because Windows and most
    Macs take both names for one file.
    """
    if state.workspace is None:
        return False
    try:
        named = resolve_workspace_path(state.workspace, name)
        if not named.is_file():
            return False
    except (OSError, ValueError):
        return False
    try:
        return not named.samefile(resolve_workspace_path(state.workspace, used))
    except (OSError, ValueError):
        return True  # what was used isn't there, or is outside the workspace


def _used_by(call: ToolCall) -> list[str]:
    """The files and addresses that a tool call is about."""
    arguments = dict(call.arguments)
    if "path" in arguments:
        arguments.pop("content", None)  # what a call writes; without a path it can be the path
    arguments.pop("query", None)
    texts = _strings_in(str(arguments.pop("code", "")))
    texts += [value for value in arguments.values() if isinstance(value, str)]
    return [name for text in texts for name in _TARGET.findall(text)]


def _strings_in(code: str) -> list[str]:
    """The strings in Python code, without its comments. All of it when it doesn't parse."""
    try:
        nodes = ast.walk(ast.parse(code))
    except (SyntaxError, ValueError, RecursionError):
        return [code]
    return [n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def same_file(name: object, other: str) -> bool:
    """Whether two paths name the same file: "./a.md" and "a.md" do."""
    return _plain(str(name)) == _plain(other)


def _is_one_of(name: str, others: list[str]) -> bool:
    return any(same_file(name, other) for other in others)


def _names(step: str, tool: str) -> bool:
    return bool(re.search(rf"\b{re.escape(tool)}\b", step, re.IGNORECASE))


def _plain(name: str) -> str:
    """The name without "./" and what a sentence adds. "../a.md" is another file than "a.md"."""
    name = name.replace("\\", "/").rstrip("./:")
    return name if name.startswith("../") else name.lstrip("./:")


def _as_it_is(name: str) -> str:
    return name


def _without_folder(name: str) -> str:
    return name.lower().rsplit("/", 1)[-1]
