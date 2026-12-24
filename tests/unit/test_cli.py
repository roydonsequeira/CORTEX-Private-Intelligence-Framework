"""The quietpost command: what `serve` and `doctor` say about the config and the model server."""

import socket
from pathlib import Path

import httpx
import pytest

from quietpost import cli
from quietpost.config import settings as settings_module
from quietpost.exceptions import QuietpostModelError
from quietpost.models import factory
from quietpost.trust import disk, guard
from tests.unit._fake_ollama import OLLAMA_COM, FakeOllama, route_ollama


def _doctor_stays_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """No look at port 8000, where a real Quietpost may be running."""
    monkeypatch.setattr(cli, "_port_free", lambda host, port: True)


def _no_server(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The port of each server `serve` would have started."""
    started: list[int] = []
    monkeypatch.setattr("uvicorn.run", lambda *args, **kwargs: started.append(kwargs["port"]))
    monkeypatch.setattr(cli, "_port_free", lambda host, port: True)
    return started


def _refuse(request: httpx.Request) -> httpx.Response:
    """Nothing listening at the address."""
    raise httpx.ConnectError("connection refused")


def test_doctor_names_the_config_it_uses_or_every_place_it_looked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An installed Quietpost reads the user config folder from any folder."""

    async def ask_model_server(_settings: object) -> cli._ServerReport:
        return cli._ServerReport({"qwen2.5:7b", "nomic-embed-text"}, cloud_off=True)

    monkeypatch.setattr(cli, "_ask_model_server", ask_model_server)
    _doctor_stays_offline(monkeypatch)
    # Looked up at call time: conftest points it into tmp_path, never the real folder.
    user_file = settings_module.user_config_file()
    assert user_file.is_relative_to(tmp_path)

    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert f"no quietpost.yaml in {Path.cwd()} or above it, or in {user_file.parent}" in out

    user_file.parent.mkdir(parents=True)
    user_file.write_text("api_port: 9500\n", encoding="utf-8")
    assert cli.main(["doctor"]) == 0
    assert f"[ ok ] Config: {user_file}" in capsys.readouterr().out


@pytest.mark.parametrize("state", ["on", "off", "unknown"])
def test_doctor_says_whether_the_data_is_on_an_encrypted_drive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    async def ask_model_server(_settings: object) -> cli._ServerReport:
        return cli._ServerReport({"qwen2.5:7b", "nomic-embed-text"}, cloud_off=True)

    asked = []

    def encryption(folder: Path) -> disk.Encryption:
        asked.append(folder)
        drive = "D:" if folder == tmp_path / "mail" else "C:"
        advice = "" if state == "on" else "How to turn it on,\nin two lines."
        return disk.Encryption(state, f"It says this about {drive}", advice)  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "_ask_model_server", ask_model_server)
    monkeypatch.setattr(disk, "encryption", encryption)
    _doctor_stays_offline(monkeypatch)
    # Not a failure: the drive is the owner's choice, and memory works either way.
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    # Mail, memory and Chroma are on one drive, so it is said once.
    assert asked == [tmp_path, tmp_path, tmp_path / "chroma"]
    assert out.count("It says this about") == 1
    assert ("[ ok ] It says" in out) == (state == "on")
    assert ("       in two lines.\n" in out) == (state != "on")
    assert ("can read what Quietpost" in out) == (state != "on")

    monkeypatch.setenv("QUIETPOST_INBOX_PATH", str(tmp_path / "mail" / "inbox.db"))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "about C:" in out and "about D:" in out

    async def no_server(_settings: object) -> cli._ServerReport:
        raise QuietpostModelError("nothing answers")

    # The audit needs no model server, so doctor says it without one too.
    monkeypatch.setattr(cli, "_ask_model_server", no_server)
    assert cli.main(["doctor"]) == 1
    assert "about C:" in capsys.readouterr().out
    # Without a config there is no data folder yet.
    monkeypatch.delenv("QUIETPOST_INBOX_PATH")
    _fresh_start(monkeypatch)
    assert cli.main(["doctor"]) == 2
    assert "It says this about" not in capsys.readouterr().out


def _fresh_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """No config, no QUIETPOST_* settings and no memory: a first start after pipx install."""
    from quietpost.config import get_settings

    monkeypatch.delenv("QUIETPOST_CHROMA_PATH")
    monkeypatch.delenv("QUIETPOST_DB_PATH")
    get_settings.cache_clear()


def test_doctor_connects_to_example_com_only_with_online(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The HTTPS check is the one connection doctor makes off this computer."""
    fetched: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        return httpx.Response(200)

    guarded, transport = guard.client, httpx.MockTransport(answer)
    monkeypatch.setattr(
        guard, "client", lambda route, **kwargs: guarded(route, transport=transport, **kwargs)
    )
    monkeypatch.setattr(cli, "_port_free", lambda host, port: True)
    route_ollama(monkeypatch, factory, FakeOllama({"qwen2.5:7b": None, "nomic-embed-text": None}).transport())

    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert fetched == []
    assert "[skip] HTTPS for web_fetch: not checked, because the check connects to example.com." in out
    assert "Run `quietpost doctor --online` to include it." in out

    assert cli.main(["doctor", "--online"]) == 0
    assert fetched == ["https://example.com"]
    assert "[ ok ] HTTPS works for web_fetch (connected to https://example.com)" in capsys.readouterr().out


def test_serve_without_a_config_says_to_run_init_and_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The defaults would put memory in the start folder, where a later init wouldn't look."""
    _fresh_start(monkeypatch)
    started = _no_server(monkeypatch)
    fake = FakeOllama({"qwen2.5:7b": None, "nomic-embed-text": None})
    route_ollama(monkeypatch, factory, fake.transport())

    assert cli.main(["serve", "--port", "8019"]) == 1
    out = capsys.readouterr().out
    assert f"[FAIL] No config found: no quietpost.yaml in {tmp_path} or above it" in out
    assert "Run `quietpost init` first." in out
    assert "`quietpost init --no-model`" in out
    assert "create an empty quietpost.yaml here." in out
    assert started == []
    assert fake.requests == []
    assert list(tmp_path.iterdir()) == []

    # doctor reports the same, and doesn't create the folders either.
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] No config found" in out
    assert "[skip] Folders: not checked until there's a config" in out
    assert not (tmp_path / ".quietpost").exists()
    assert not (tmp_path / "workspace").exists()

    # An empty quietpost.yaml keeps everything in this folder.
    (tmp_path / "quietpost.yaml").write_text("", encoding="utf-8")
    assert cli.main(["serve", "--port", "8019"]) == 0
    assert "No config" not in capsys.readouterr().out
    assert started == [8019]


def test_serve_without_a_config_still_starts_on_memory_from_1x(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A 1.x install kept memory in .cortex/ under the start folder; it is used where it is."""
    _fresh_start(monkeypatch)
    (tmp_path / ".cortex").mkdir()
    (tmp_path / ".cortex" / "cortex.db").write_bytes(b"")
    started = _no_server(monkeypatch)
    route_ollama(monkeypatch, factory, FakeOllama({"qwen2.5:7b": None}).transport())

    assert cli.main(["serve", "--port", "8019"]) == 0
    out = capsys.readouterr().out
    assert "[warn] No config file (no quietpost.yaml in" in out
    assert f"Memory: {tmp_path / '.cortex'}" in out
    assert started == [8019]


def test_serve_without_a_config_still_starts_when_variables_configure_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _fresh_start(monkeypatch)
    monkeypatch.setenv("QUIETPOST_DB_PATH", str(tmp_path / "data" / "quietpost.db"))
    started = _no_server(monkeypatch)
    route_ollama(monkeypatch, factory, FakeOllama({"qwen2.5:7b": None}).transport())

    assert cli.main(["serve", "--port", "8019"]) == 0
    out = capsys.readouterr().out
    assert "so the defaults and any QUIETPOST_* settings apply" in out
    assert f"Memory: {tmp_path / 'data'}" in out
    assert started == [8019]


@pytest.mark.parametrize("variable", ["QUIETPOST_CONFIG", "CORTEX_CONFIG"])
def test_a_config_variable_naming_a_missing_file_is_an_error(
    variable: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Falling back to the defaults would hide a typo in the path."""
    missing = tmp_path / "quiettpost.yaml"
    monkeypatch.setenv(variable, str(missing))
    started = _no_server(monkeypatch)

    assert cli.main(["serve", "--port", "8019"]) == 1
    assert f"[FAIL] {variable} names {missing}, which doesn't exist." in capsys.readouterr().out
    assert started == []

    assert cli.main(["doctor"]) == 1
    assert f"[FAIL] {variable} names {missing}, which doesn't exist." in capsys.readouterr().out


def test_version_prints_the_installed_version(capsys: pytest.CaptureFixture[str]) -> None:
    import quietpost

    with pytest.raises(SystemExit) as stopped:
        cli.main(["--version"])

    assert stopped.value.code == 0
    assert capsys.readouterr().out == f"quietpost {quietpost.__version__}\n"


def test_serve_says_to_open_the_ui_only_when_the_browser_can_use_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The UI can't send an API key, so with one set only the API is useful."""
    from quietpost.api import web
    from quietpost.config import get_settings

    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text("<!doctype html>", encoding="utf-8")
    monkeypatch.setattr(web, "WEB_DIR", tmp_path / "web")
    started = _no_server(monkeypatch)

    async def models_run_here(_settings: object) -> None:
        pass

    monkeypatch.setattr(cli, "_check_model_server", models_run_here)

    assert cli.main(["serve", "--port", "8019"]) == 0
    assert "Quietpost -> http://localhost:8019  (open it in your browser)" in capsys.readouterr().out

    monkeypatch.setenv("QUIETPOST_API_KEY", "a-test-key")
    get_settings.cache_clear()
    assert cli.main(["serve", "--port", "8019"]) == 0
    out = capsys.readouterr().out
    assert "Quietpost API -> http://localhost:8019" in out
    assert "open it in your browser" not in out
    assert "The UI can't send an API key yet" in out
    assert started == [8019, 8019]


def test_serve_starts_without_a_model_server_and_says_what_works(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.create_server(("127.0.0.1", 0)) as taken:
        port = taken.getsockname()[1]
    monkeypatch.setenv("QUIETPOST_MODEL_SERVER_URL", f"http://127.0.0.1:{port}")
    started = _no_server(monkeypatch)

    assert cli.main(["serve", "--port", "8019"]) == 0
    out = capsys.readouterr().out
    assert f"No model server answers at http://127.0.0.1:{port}. The agent needs one;" in out
    assert "the mail audit doesn't" in out
    assert started == [8019]


def test_serve_refuses_a_public_model_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUIETPOST_MODEL_SERVER_URL", "http://8.8.8.8:11434")

    assert cli.main(["serve", "--port", "8019"]) == 1
    assert "public internet address" in capsys.readouterr().out


def test_doctor_refuses_a_public_model_server(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUIETPOST_MODEL_SERVER_URL", "http://8.8.8.8:11434")

    assert cli.main(["doctor"]) == 1
    assert "[FAIL] Quietpost only uses models on this computer" in capsys.readouterr().out


def test_doctor_lists_the_names_another_server_uses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """LM Studio calls the default model qwen2.5-7b-instruct, not qwen2.5:7b."""
    monkeypatch.setenv("QUIETPOST_MODEL_SERVER", "openai-compatible")

    async def ask_model_server(_settings: object) -> cli._ServerReport:
        return cli._ServerReport({"qwen2.5-7b-instruct", "text-embedding-nomic-embed-text-v1.5"})

    monkeypatch.setattr(cli, "_ask_model_server", ask_model_server)
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "[ ok ] Model server reachable at http://localhost:1234/v1 (2 models)" in out
    assert "[FAIL] chat_model: 'qwen2.5:7b' is missing.  Fix: load qwen2.5:7b" in out
    assert "The server lists: qwen2.5-7b-instruct, text-embedding-nomic-embed-text-v1.5" in out
    assert "OLLAMA_NO_CLOUD" not in out  # a setting of Ollama's


def test_serve_refuses_a_cloud_model_without_asking_ollama(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The name is enough, and asking Ollama about it would itself reach ollama.com."""
    monkeypatch.setenv("QUIETPOST_CHAT_MODEL", "gpt-oss:120b-cloud")
    fake = FakeOllama({"gpt-oss:120b-cloud": OLLAMA_COM, "nomic-embed-text": None})
    route_ollama(monkeypatch, factory, fake.transport())
    started = _no_server(monkeypatch)

    assert cli.main(["serve", "--port", "8019"]) == 1

    assert (
        "[FAIL] chat_model: Ollama passes gpt-oss:120b-cloud on to ollama.com instead of "
        "running it on this computer"
    ) in capsys.readouterr().out
    assert started == []
    assert fake.requests == []


def test_serve_refuses_a_model_ollama_passes_on_to_another_computer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A cloud model copied under another name keeps running on ollama.com."""
    monkeypatch.setenv("QUIETPOST_CHAT_MODEL", "my-assistant")
    fake = FakeOllama({"my-assistant": OLLAMA_COM, "nomic-embed-text": None})
    route_ollama(monkeypatch, factory, fake.transport())
    started = _no_server(monkeypatch)

    assert cli.main(["serve", "--port", "8019"]) == 1

    out = capsys.readouterr().out
    assert f"[FAIL] chat_model: Ollama passes my-assistant on to {OLLAMA_COM} instead" in out
    assert "Set chat_model to a model that runs on this computer, such as qwen2.5:7b." in out
    assert started == []
    assert set(fake.paths()) == {"/api/tags", "/api/show"}


def test_serve_starts_when_the_models_run_here_or_ollama_is_not_running_yet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without Ollama the server still starts; it logs how to start Ollama."""
    started = _no_server(monkeypatch)
    route_ollama(monkeypatch, factory, FakeOllama({"qwen2.5:7b": None}).transport())
    assert cli.main(["serve", "--port", "8019"]) == 0

    route_ollama(monkeypatch, factory, httpx.MockTransport(_refuse))
    assert cli.main(["serve", "--port", "8019"]) == 0
    assert started == [8019, 8019]


def test_doctor_fails_a_model_ollama_passes_on_and_recommends_ollamas_switch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUIETPOST_CODE_MODEL", "my-assistant")
    models = {"qwen2.5:7b": None, "nomic-embed-text:latest": None, "my-assistant": OLLAMA_COM}
    fake = FakeOllama(models)
    route_ollama(monkeypatch, factory, fake.transport())
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert "[ ok ] chat_model: qwen2.5:7b" in out
    assert "[ ok ] embed_model: nomic-embed-text" in out
    assert (
        f"[FAIL] code_model: Ollama passes my-assistant on to {OLLAMA_COM} instead of running "
        "it on this computer, so everything Quietpost sent it would leave this computer. Set "
        "code_model to a model that runs on this computer, such as qwen2.5:7b."
    ) in out
    assert "[warn] Ollama can also run models on ollama.com. Quietpost won't use them" in out
    assert "set OLLAMA_NO_CLOUD=1 for Ollama and restart it." in out
    assert "1 problem(s) found." in out
    # Asked about the models; sent nothing to one.
    assert set(fake.paths()) == {"/api/tags", "/api/show", "/api/status"}


@pytest.mark.parametrize(
    ("cloud_off", "line"),
    [
        (True, "[ ok ] Ollama's cloud models are switched off"),
        (None, "[warn] Ollama didn't say whether its cloud models are switched off."),
    ],
)
def test_doctor_says_whether_ollamas_cloud_models_are_switched_off(
    cloud_off: bool | None,
    line: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeOllama({"qwen2.5:7b": None, "nomic-embed-text": None}, cloud_off=cloud_off)
    route_ollama(monkeypatch, factory, fake.transport())
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 0
    assert line in capsys.readouterr().out


def test_doctor_fails_a_model_ollama_will_not_describe(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """With its cloud switched off, Ollama lists a cloud-backed model but won't describe it."""
    monkeypatch.setenv("QUIETPOST_CHAT_MODEL", "my-assistant")
    models = {"my-assistant": OLLAMA_COM, "nomic-embed-text": None}
    route_ollama(monkeypatch, factory, FakeOllama(models, cloud_off=True).transport())
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert "[FAIL] chat_model: Ollama didn't say where 'my-assistant' runs, so Quietpost" in out
    assert "Ollama returned HTTP 403 for model 'my-assistant': ollama cloud is disabled" in out
    assert "[ ok ] embed_model: nomic-embed-text" in out


def test_doctor_refuses_a_cloud_model_without_asking_ollama(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUIETPOST_EMBED_MODEL", "my-embedder:cloud")
    fake = FakeOllama({"qwen2.5:7b": None, "my-embedder:cloud": OLLAMA_COM})
    route_ollama(monkeypatch, factory, fake.transport())
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert "[FAIL] embed_model: Ollama passes my-embedder:cloud on to ollama.com" in out
    assert "such as nomic-embed-text." in out
    assert fake.requests == []


def test_doctor_shows_what_answered_at_ollamas_address_instead_of_calling_it_unreachable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Ollama asks for no key, so a 401 there comes from something else."""
    fake = FakeOllama({})
    fake.refusal = (401, '{"error": "unauthorized"}')
    route_ollama(monkeypatch, factory, fake.transport())
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert (
        '[FAIL] Ollama at http://localhost:11434 answered HTTP 401: {"error": "unauthorized"}'
    ) in out
    assert "Ollama itself doesn't ask for a key: is http://localhost:11434 your Ollama?" in out
    assert "not reachable" not in out
    assert "QUIETPOST_MODEL_SERVER_API_KEY" not in out


def test_doctor_says_how_to_give_another_model_server_its_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("QUIETPOST_MODEL_SERVER", "openai-compatible")

    async def refused(_settings: object) -> cli._ServerReport:
        request = httpx.Request("GET", "http://127.0.0.1:1234/v1/models")
        response = httpx.Response(401, text='{"error": "Invalid API key"}', request=request)
        cause = httpx.HTTPStatusError("HTTP 401", request=request, response=response)
        raise QuietpostModelError(f"Failed to list the models: {cause}") from cause

    monkeypatch.setattr(cli, "_ask_model_server", refused)
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert (
        "[FAIL] Model server at http://localhost:1234/v1 answered HTTP 401: "
        '{"error": "Invalid API key"}'
    ) in out
    assert "Fix: set QUIETPOST_MODEL_SERVER_API_KEY (or model_server_api_key) to its API key." in out


def test_doctor_says_how_to_start_ollama_when_nothing_answers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    route_ollama(monkeypatch, factory, httpx.MockTransport(_refuse))
    _doctor_stays_offline(monkeypatch)

    assert cli.main(["doctor"]) == 1

    out = capsys.readouterr().out
    assert "[FAIL] Ollama not reachable at http://localhost:11434" in out
    assert "The mail audit works without it." in out
    assert "Fix: Start Ollama (`ollama serve` or the Ollama app)." in out


# --- Data that an earlier version left in the start folder ------------------------------


@pytest.fixture
def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A start folder below an empty config file, and a model server that answers."""
    _fresh_start(monkeypatch)
    _doctor_stays_offline(monkeypatch)
    _no_server(monkeypatch)
    route_ollama(monkeypatch, factory, FakeOllama({"qwen2.5:7b": None}).transport())
    (tmp_path / "quietpost.yaml").write_text("", encoding="utf-8")
    folder = tmp_path / "it's a sub folder"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


def _memory(folder: Path) -> Path:
    (folder / ".quietpost").mkdir(parents=True)
    (folder / ".quietpost" / "quietpost.db").write_bytes(b"x")
    return folder / ".quietpost"


def test_serve_uses_the_same_folders_wherever_it_is_started(
    start: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from quietpost.config import get_settings

    used = []

    def run(*_: object, **__: object) -> None:
        settings = get_settings()
        used.append((settings.db_path, settings.chroma_path, settings.allowed_root))
        # What the server makes as it starts.
        settings.db_path.parent.mkdir(parents=True, exist_ok=True)
        settings.db_path.write_bytes(b"x")
        settings.allowed_root.mkdir(exist_ok=True)

    monkeypatch.setattr("uvicorn.run", run)
    for folder in (start, tmp_path, start):
        monkeypatch.chdir(folder)
        get_settings.cache_clear()
        assert cli.main(["serve", "--port", "8019"]) == 0
    data = tmp_path / ".quietpost"
    assert used == [(data / "quietpost.db", data / "chroma", tmp_path / "workspace")] * 3
    assert list(start.iterdir()) == []
    assert "[warn]" not in capsys.readouterr().out


@pytest.mark.parametrize("command", [["serve", "--port", "8019"], ["doctor"]])
def test_memory_in_the_start_folder_is_used_and_named(
    start: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], command: list[str]
) -> None:
    from quietpost.config import get_settings

    memory = _memory(start)
    cli.main(command)
    out = capsys.readouterr().out
    assert f"so it is used: {memory}\n" in out
    # The lines it suggests, put into the config file, give the same folders from anywhere.
    lines = [line.strip() for line in out.splitlines() if line.startswith("         ")]
    assert [line.partition(":")[0] for line in lines] == ["db_path", "chroma_path", "allowed_root"]
    (tmp_path / "quietpost.yaml").write_text("\n".join(lines), encoding="utf-8")
    get_settings.cache_clear()
    settings = get_settings()
    assert (settings.db_path, settings.allowed_root) == (memory / "quietpost.db", start / "workspace")
    cli.main(command)
    assert "earlier version" not in capsys.readouterr().out


def test_memory_that_is_no_longer_used_is_named(
    start: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from quietpost.config import get_settings

    _memory(start)
    used = _memory(tmp_path)
    assert cli.main(["serve", "--port", "8019"]) == 0
    out = capsys.readouterr().out
    assert "This folder has memory from an earlier version, which isn't used." in out
    assert f"{used}, next to the config file" in out
    # Not from the config's own folder, and not when a config line or a variable decides.
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    assert cli.main(["serve", "--port", "8019"]) == 0
    assert "earlier version" not in capsys.readouterr().out
    monkeypatch.chdir(start)
    monkeypatch.setenv("QUIETPOST_DB_PATH", str(tmp_path / "other" / "quietpost.db"))
    get_settings.cache_clear()
    assert cli.main(["serve", "--port", "8019"]) == 0
    assert "earlier version" not in capsys.readouterr().out


def test_a_workspace_that_moved_is_named_once(
    start: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from quietpost.config import get_settings

    (start / "workspace").mkdir()
    assert cli.main(["serve", "--port", "8019"]) == 0
    assert "workspace" not in capsys.readouterr().out  # an empty one holds nothing to miss
    (start / "workspace" / "notes.md").write_text("mine", encoding="utf-8")
    assert cli.main(["serve", "--port", "8019"]) == 0
    out = capsys.readouterr().out
    assert f"The workspace is now {tmp_path / 'workspace'}" in out
    assert f"An earlier version used {start / 'workspace'}. Its files are still there." in out
    # A workspace that the config names was next to the file before, too.
    (tmp_path / "quietpost.yaml").write_text("allowed_root: ./workspace\n", encoding="utf-8")
    get_settings.cache_clear()
    assert cli.main(["serve", "--port", "8019"]) == 0
    assert "workspace is now" not in capsys.readouterr().out
    (tmp_path / "quietpost.yaml").write_text("", encoding="utf-8")
    get_settings.cache_clear()
    # The server makes the folder as it starts.
    (tmp_path / "workspace").mkdir()
    assert cli.main(["serve", "--port", "8019"]) == 0
    assert "workspace" not in capsys.readouterr().out
