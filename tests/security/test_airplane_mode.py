"""Reading a mailbox and auditing it uses no network (I4), and neither does memory (I10).

scripts/airplane_mode.py takes the network away and compares the result with a run that has
one. These tests run it on a small mailbox, and check that it would notice an attempt.
"""

import ast
import json
import os
import sys
from pathlib import Path

import pytest
from scripts import airplane_mode

import quietpost
from quietpost.memory.chroma import close_chroma_client, get_chroma_client

# An address for documentation (RFC 5737), which no computer has.
_CONNECT = "import socket; socket.create_connection(('192.0.2.1', 9), timeout=5)"
_ASYNCIO = "import asyncio; asyncio.run(asyncio.open_connection('192.0.2.1', 9))"
_LOOK_UP = "import socket; socket.getaddrinfo('mail.example', 443)"
_SURVIVED = f"""
try:
    {_CONNECT}
except OSError:
    print('went on without it')
"""
_CHILD = f"""
import subprocess, sys
raise SystemExit(subprocess.run([sys.executable, '-c', {_CONNECT!r}]).returncode)
"""
_MEMORY = """
from quietpost.memory.chroma import get_chroma_client
notes = get_chroma_client('chroma').get_or_create_collection('notes')
notes.add(ids=['1', '2'], documents=['tea', 'coffee'], embeddings=[[1.0, 0.0], [0.0, 1.0]])
print(notes.query(query_embeddings=[[0.9, 0.1]], n_results=1)['documents'])
"""


def test_an_import_and_its_audit_need_no_network(tmp_path: Path) -> None:
    found = airplane_mode.check(tmp_path, size=400)

    for name, run in found["runs"].items():
        assert run["finished"], name
        assert run["same_result"], name
        assert not run["attempts"], name
    # Counted, and not only unseen.
    assert found["runs"]["one process"]["attempts"] == 0
    assert found["runs"]["several processes"]["attempts"] == 0
    assert found["runs"]["one process"]["processes"] == 1
    if (os.cpu_count() or 1) > 2:
        assert found["runs"]["several processes"]["processes"] > 1
    # It did read and audit something: the breach list is matched too.
    assert found["printed"][0] == "Read 400 emails; 400 in the store."
    assert any("known breach" in line for line in found["printed"])


@pytest.mark.parametrize("script", [_CONNECT, _ASYNCIO, _LOOK_UP, _SURVIVED, _CHILD])
def test_an_attempt_would_be_noticed(tmp_path: Path, script: str) -> None:
    """Also one that the program survives, one by asyncio, and one by a process it starts."""
    done = airplane_mode.run(script, tmp_path, offline=True)

    assert done.attempts
    assert (done.code == 0) == (script == _SURVIVED)


def test_the_namespace_has_no_way_out(tmp_path: Path) -> None:
    prefix = airplane_mode.namespace()
    if prefix is None:
        # CI has to be able to: without it, nothing covers sockets that are opened in C.
        assert not (sys.platform == "linux" and os.environ.get("CI")), "no network namespace on CI"
        pytest.skip("this computer can't take the network away from a process")

    done = airplane_mode.run(_CONNECT, tmp_path, offline=False, prefix=prefix)

    assert done.code != 0
    assert "Network is unreachable" in done.errors


def test_memory_works_without_a_network(tmp_path: Path) -> None:
    prefix = airplane_mode.namespace() or ()

    done = airplane_mode.run(_MEMORY, tmp_path, offline=True, prefix=prefix)

    assert done.output.strip() == "[['tea']]", done.errors
    assert done.attempts == []


def test_chromas_usage_reports_are_off_in_code(tmp_path: Path) -> None:
    try:
        client = get_chroma_client(tmp_path / "chroma")
        assert client.get_settings().anonymized_telemetry is False
    finally:
        close_chroma_client(tmp_path / "chroma")


def test_every_chroma_client_is_made_in_one_place() -> None:
    """So that a new one can't bring the default back."""
    makers = {
        path.relative_to(Path(quietpost.__file__).parent).as_posix()
        for path in Path(quietpost.__file__).parent.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and ast.unparse(node.func).startswith("chromadb.")
    }

    assert makers == {"memory/chroma.py"}


def test_the_evidence_is_from_a_run_that_passed() -> None:
    evidence = json.loads(airplane_mode.EVIDENCE.read_text(encoding="utf-8"))

    assert {"Linux", "Windows"} <= evidence["results"].keys()
    for found in evidence["results"].values():
        assert found["runs"]
        for run in found["runs"].values():
            assert run["finished"] and run["same_result"] and not run["attempts"]
        assert found["runs"]["one process"]["attempts"] == 0
    assert "no network for the whole process" in evidence["results"]["Linux"]["runs"]
