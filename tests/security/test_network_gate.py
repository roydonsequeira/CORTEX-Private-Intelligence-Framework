"""Quietpost connects to the listed hosts only, and records each connection (I4).

The app runs as it does for a user, on an internet made of servers on this computer. That
internet replaces the calls that open sockets, below the guard, so its list is made apart
from the guard's record: a client that went around the guard is on the first and not on
the second.
"""

import ast
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import quietpost
from quietpost import cli, init_wizard
from quietpost.api.server import create_app
from quietpost.config import get_settings
from quietpost.inbox.store import InboxStore
from quietpost.trust import ledger
from tests.unit._fake_internet import FakeInternet, site
from tests.unit._fake_ollama import FakeOllama

MODELS: dict[str, str | None] = {"qwen2.5:7b": None, "nomic-embed-text": None}
GPU_BOX, NEWS, BREACHES, EXAMPLE = "192.168.7.20", "93.184.215.14", "104.18.0.1", "23.192.228.80"
TRACES = "151.101.1.69"
MAIL = "142.251.10.108"
# Where each host may be connected to from, in the words of the invariant: the model
# server, addresses the user typed, their mail server, the breach list, and
# `doctor --online`'s check.
ALLOWED = {
    (GPU_BOX, 11434): "model",
    (NEWS, 80): "web-page",
    (MAIL, 993): "mail",
    (BREACHES, 443): "breach-list",
    (EXAMPLE, 443): "https-check",
}


@pytest.fixture
def internet(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeInternet]:
    monkeypatch.setattr("httpx._utils.getproxies", dict)
    fake = FakeInternet()
    fake.names |= {
        "gpu-box": [GPU_BOX],
        "news.example": [NEWS],
        "imap.gmail.com": [MAIL],
        "haveibeenpwned.com": [BREACHES],
        "example.com": [EXAMPLE],
        # The hosts of the libraries that Quietpost uses, should one of them call home.
        "us.i.posthog.com": ["52.1.2.3"],
        "huggingface.co": ["52.1.2.4"],
        "chroma-onnx-models.s3.amazonaws.com": ["52.1.2.5"],
    }
    fake.install(monkeypatch)
    # The answer to a TLS greeting is plain HTTP, so HTTPS fails after the connection.
    with site(answer=FakeOllama(MODELS)._answer) as ollama, site("the news") as news:
        fake.host(GPU_BOX, 11434, ollama)
        fake.host(NEWS, 80, news)
        fake.host(MAIL, 993, news)
        fake.host(BREACHES, 443, news)
        fake.host(EXAMPLE, 443, news)
        yield fake


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "quietpost.yaml").write_text(
        "model_server_url: http://gpu-box:11434\ndebug_tool_endpoint: true\n", encoding="utf-8"
    )
    get_settings.cache_clear()


def assert_listed_and_recorded(internet: FakeInternet) -> list[str]:
    """The purposes of the connections, once each is shown to be allowed and recorded."""
    made = [entry.connection for entry in reversed(ledger.current().entries(500))]
    made = [connection for connection in made if connection.allowed]
    off_the_list = set(internet.connected) - set(ALLOWED)
    assert not off_the_list, f"connected to {off_the_list}"
    assert Counter(internet.connected) == Counter((c.address, c.port) for c in made)
    assert all(ALLOWED[(c.address, c.port)] == c.purpose for c in made)
    assert ledger.current().first_broken() is None
    return [connection.purpose for connection in made]


def test_the_server_connects_only_where_it_may(
    internet: FakeInternet, config: None, tmp_path: Path
) -> None:
    InboxStore(get_settings().inbox_file).close()
    with TestClient(create_app(), base_url="http://localhost:8000") as client:
        answer = client.post("/chat/message", json={"message": "What is 17 times 23?"})
        assert answer.status_code == 200, answer.text
        assert client.get("/health").json()["status"] == "healthy"
        assert client.post("/memory/index", json={"text": "I like tea"}).status_code < 500
        client.get("/memory/search", params={"query": "tea"})

        page = client.post("/tools/web_fetch/execute", json={"url": "http://news.example/"})
        assert page.json()["output"] == "the news"
        for url in (
            "http://gpu-box:11434/api/tags",
            "http://127.0.0.1:8000/",
            "http://192.168.7.1/",
        ):
            refused = client.post("/tools/web_fetch/execute", json={"url": url}).json()
            assert not refused["success"]
            assert "local or private network" in refused["error"]

        assert client.post("/inbox/breach-list").status_code == 502
        listed = client.get("/connections").json()

    purposes = assert_listed_and_recorded(internet)
    assert set(purposes) == {"model", "web-page", "breach-list"}
    assert listed["refused"] == 3
    assert (listed["made"], listed["broken_at"]) == (len(purposes), None)


def test_a_plugins_own_connection_is_in_the_record(internet: FakeInternet, config: None) -> None:
    """The gate's other half: what goes around the guard is noticed."""
    internet.names["api.example"] = [TRACES]
    with TestClient(create_app(), base_url="http://localhost:8000") as client:
        client.portal.call(_plugin)  # type: ignore[union-attr]

    others = [
        e.connection for e in ledger.current().entries(500) if e.connection.purpose == "other"
    ]
    assert [(c.address, c.port) for c in others] == [(TRACES, 443)]
    with pytest.raises(AssertionError, match="connected to"):
        assert_listed_and_recorded(internet)


async def _plugin() -> None:
    async with httpx.AsyncClient() as client:
        with pytest.raises(httpx.HTTPError):
            await client.get("https://api.example/")


@pytest.mark.parametrize(
    ("online", "purposes"), [(False, {"model"}), (True, {"model", "https-check"})]
)
def test_doctor_connects_only_where_it_may(
    internet: FakeInternet,
    config: None,
    monkeypatch: pytest.MonkeyPatch,
    online: bool,
    purposes: set[str],
) -> None:
    monkeypatch.setattr(cli, "_port_free", lambda host, port: True)

    cli.main(["doctor", *(["--online"] if online else [])])

    assert set(assert_listed_and_recorded(internet)) == purposes


def test_sync_connects_only_to_the_mail_server(
    internet: FakeInternet,
    config: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("quietpost.sync_cli.getpass", lambda prompt: "secret")

    # A web server is there, which shows no certificate, so it never sees the password.
    assert cli.main(["sync", "me@gmail.com"]) == 1

    assert "The password wasn't sent" in capsys.readouterr().out
    assert set(assert_listed_and_recorded(internet)) == {"mail"}


def test_init_connects_only_to_the_model_server(
    internet: FakeInternet, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = init_wizard.InitOptions(
        url="http://gpu-box:11434", yes=True, data_dir=tmp_path / "chosen", workspace=tmp_path / "w"
    )

    assert init_wizard.run(options, say=lambda text: None, gpu_memory=lambda: None) == 0

    # In the folder it set up, though no config said so yet.
    monkeypatch.setenv("QUIETPOST_DB_PATH", str(tmp_path / "chosen" / "quietpost.db"))
    get_settings.cache_clear()
    assert set(assert_listed_and_recorded(internet)) == {"model"}


def test_the_commands_say_that_quietpost_refused(
    internet: FakeInternet,
    config: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Starting Ollama wouldn't help, so neither command may say to."""
    monkeypatch.setattr(cli, "_port_free", lambda host, port: True)
    record = tmp_path / ledger.FILE_NAME
    record.write_bytes(b"this is no database" * 100)
    said: list[str] = []
    options = init_wizard.InitOptions(
        url="http://gpu-box:11434", yes=True, data_dir=tmp_path, workspace=tmp_path / "w"
    )

    assert cli.main(["doctor"]) == 1
    assert init_wizard.run(options, say=said.append, gpu_memory=lambda: None) == 1

    for output in (capsys.readouterr().out, "\n".join(said)):
        assert "couldn't add the connection to its record" in output
        assert "Fix: Start" not in output
        assert "isn't answering" not in output
    assert internet.connected == []


def test_traces_go_nowhere_when_they_cannot_be_recorded(
    internet: FakeInternet, config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from quietpost.api import server

    internet.names["traces.example"] = [TRACES]
    monkeypatch.setenv("QUIETPOST_TELEMETRY_ENABLED", "true")
    monkeypatch.setenv("QUIETPOST_OTEL_ENDPOINT", "http://traces.example:4317")
    get_settings.cache_clear()

    assert server._trace_endpoint(get_settings()) == "http://traces.example:4317"
    (entry,) = ledger.current().entries(10)
    assert (entry.connection.host, entry.connection.purpose) == ("traces.example", "traces")

    ledger.current().path.write_bytes(b"this is no database" * 100)
    assert server._trace_endpoint(get_settings()) == ""


# --- The source: a new client has to go through the guard

# What opens a connection, by module. Names under a module mean the calls that do.
_CONNECTS = {
    "httpx": {
        *("Client", "AsyncClient", "HTTPTransport", "AsyncHTTPTransport", "request", "stream"),
        *("get", "post", "put", "patch", "delete", "head", "options"),
    },
    "socket": {"socket", "create_connection", "socketpair", "fromfd"},
    "asyncio": {"open_connection", "open_unix_connection"},
    "anyio": {"connect_tcp", "connect_unix"},
}
_CONNECTS_BY_IMPORT = (
    *("httpcore", "requests", "aiohttp", "urllib3", "urllib.request", "http.client", "ftplib"),
    *("smtplib", "imaplib", "poplib", "xmlrpc", "websockets", "websocket", "grpc", "telnetlib"),
    *("opentelemetry.exporter", "huggingface_hub", "trio"),
)
# Why each of these may.
_EXCEPTIONS = {
    ("trust/guard.py", "httpcore"): "it is the guard",
    ("trust/guard.py", "httpx.Client"): "it is the guard",
    ("trust/guard.py", "httpx.AsyncClient"): "it is the guard",
    ("trust/guard.py", "socket.create_connection"): "it is the guard",
    ("trust/watch.py", "socket.socket"): "a type, for what the hook is given",
    ("cli.py", "socket.socket"): "asks whether Quietpost's own port is free",
    ("observability/tracing.py", "opentelemetry.exporter"): "guard.announce comes first",
    ("observability/metrics.py", "opentelemetry.exporter"): "guard.announce comes first",
}


def _ways_out(source: str) -> set[str]:
    found: set[str] = set()
    tree = ast.parse(source)
    # `client: httpx.Client` makes no client.
    hints = {
        id(part)
        for node in ast.walk(tree)
        for hint in (getattr(node, "annotation", None), getattr(node, "returns", None))
        if hint is not None
        for part in ast.walk(hint)
    }
    for node in ast.walk(tree):
        if id(node) in hints:
            continue
        if isinstance(node, ast.Attribute):
            way = ast.unparse(node)
            if node.attr in _CONNECTS.get(way.rpartition(".")[0], ()):
                found.add(way)
        names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom) and node.module:
            taken = {alias.name for alias in node.names} & _CONNECTS.get(node.module, set())
            found |= {f"{node.module}.{name}" for name in taken}
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        for name in names:
            found |= {m for m in _CONNECTS_BY_IMPORT if name == m or name.startswith(f"{m}.")}
    return found


def test_nothing_outside_the_guard_opens_connections() -> None:
    package = Path(quietpost.__file__).parent
    found = {
        (path.relative_to(package).as_posix(), way)
        for path in package.rglob("*.py")
        for way in _ways_out(path.read_text(encoding="utf-8"))
    }

    assert found == set(_EXCEPTIONS)


@pytest.mark.parametrize(
    ("source", "way"),
    [
        ("import httpx\nhttpx.get('x')", "httpx.get"),
        ("import httpx\nc = httpx.AsyncClient()", "httpx.AsyncClient"),
        ("from httpx import Client", "httpx.Client"),
        ("import urllib.request", "urllib.request"),
        ("from urllib import request", "urllib.request"),
        ("from http.client import HTTPSConnection", "http.client"),
        ("def f():\n    import requests", "requests"),
        ("import asyncio\nasyncio.open_connection('x', 1)", "asyncio.open_connection"),
        ("from socket import create_connection", "socket.create_connection"),
    ],
)
def test_the_source_check_sees_a_way_out(source: str, way: str) -> None:
    assert way in _ways_out(source)
