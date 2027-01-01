"""The README and the two pages it leads to: links that work, and a settings table that
matches the code.

PyPI shows README.md as the project page and resolves no relative link, so every
link is absolute there, and a link into this repository must name a file that exists.
"""

import re
import tomllib
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel

from quietpost.config.settings import _RENAMED_MODEL_SETTINGS, Settings

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")
CONFIGURATION = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
PAGES = [ROOT / "docs" / "agent.md", ROOT / "docs" / "configuration.md"]
REPOSITORY: str = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
    "urls"
]["Repository"]
# How the README points into this repository, and whether each kind names a file.
_INTO_REPOSITORY = {
    f"{REPOSITORY}/blob/main/": True,
    f"{REPOSITORY}/tree/main/": False,
    REPOSITORY.replace("https://github.com/", "https://raw.githubusercontent.com/") + "/main/": True,
}


def _prose(markdown: str) -> str:
    """The text outside code blocks and code spans, where a link is a link."""
    without_blocks = re.sub(r"^```.*?^```", "", markdown, flags=re.DOTALL | re.MULTILINE)
    return re.sub(r"`[^`\n]*`", "", without_blocks)


def _link_targets(markdown: str = README) -> list[str]:
    return re.findall(r"\]\(([^)\s]+)\)", _prose(markdown))


def _anchor(heading: str) -> str:
    """The anchor GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def _headings(page: Path) -> set[str]:
    """The anchors of a page's headings."""
    text = page.read_text(encoding="utf-8")
    return {_anchor(heading) for heading in re.findall(r"^#+ (.+)$", text, flags=re.MULTILINE)}


def test_every_link_is_absolute_so_it_works_on_pypi() -> None:
    targets = _link_targets()

    assert len(targets) > 20  # the pattern still finds the links
    assert [target for target in targets if not target.startswith("https://")] == []


def test_links_into_the_repository_name_files_and_headings_that_exist() -> None:
    checked = 0
    for target in _link_targets():
        for prefix, names_a_file in _INTO_REPOSITORY.items():
            if not target.startswith(prefix):
                continue
            path, _, anchor = target.removeprefix(prefix).partition("#")
            local = ROOT / path
            assert local.is_file() if names_a_file else local.is_dir(), target
            if anchor:
                assert anchor in _headings(local), target
            checked += 1

    assert checked > 15


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_links_between_the_pages_name_files_and_headings_that_exist(page: Path) -> None:
    checked = 0
    for target in _link_targets(page.read_text(encoding="utf-8")):
        if target.startswith("https://"):
            assert not target.startswith(REPOSITORY + "/blob/"), "a relative link follows a branch"
            continue
        path, _, anchor = target.partition("#")
        linked = (page.parent / path) if path else page
        assert linked.exists(), target
        assert not anchor or anchor in _headings(linked), target
        checked += 1

    assert checked > 3


def test_the_install_texts_ask_for_the_python_versions_that_ci_tests() -> None:
    """A newer Python isn't promised: a package that Chroma needs may have no build for it."""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    tested = yaml.safe_load(workflow)["jobs"]["test"]["strategy"]["matrix"]["python-version"]
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    named = f"You need Python {', '.join(tested[:-1])} or {tested[-1]} and "

    assert named in README
    assert named in CONFIGURATION
    assert [
        line.removeprefix("Programming Language :: Python :: ")
        for line in project["classifiers"]
        if line.startswith("Programming Language :: Python :: 3.")
    ] == tested


def _documented_settings() -> set[str]:
    table = CONFIGURATION.split("\n## All settings\n", 1)[1]
    names: set[str] = set()
    for row in table.split("\n## ", 1)[0].splitlines():
        if row.startswith("| `"):
            names.update(re.findall(r"`([a-z_.]+)`", row.split("|")[1]))
    return names


def _settings_in_code() -> set[str]:
    names: set[str] = set()
    for name, field in Settings.model_fields.items():
        if name in _RENAMED_MODEL_SETTINGS:
            continue
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            names.update(f"{name}.{nested}" for nested in annotation.model_fields)
        else:
            names.add(name)
    return names


def test_the_settings_table_lists_every_setting_and_nothing_else() -> None:
    assert _documented_settings() == _settings_in_code()
    # The 1.x names are still read, and a sentence on the page says so.
    for old_name in _RENAMED_MODEL_SETTINGS:
        assert f"`{old_name}`" in CONFIGURATION
