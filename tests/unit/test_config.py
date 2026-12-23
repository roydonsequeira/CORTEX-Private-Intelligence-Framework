"""Tests for the Quietpost config module."""

from pathlib import Path

import pytest
import yaml

from quietpost.config import get_settings
from quietpost.config.settings import Settings  # noqa: F401


def test_settings_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings load with built-in defaults when no yaml or env vars present."""
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    s = get_settings()
    assert s.model_server == "ollama"
    assert s.model_url == "http://localhost:11434"
    assert s.api_port == 8000
    assert s.log_level == "INFO"
    assert s.telemetry_enabled is False


@pytest.mark.parametrize("compose", ["docker-compose.yml", "docker-compose.demo.yml"])
def test_the_docker_stacks_turn_tracing_on_for_their_jaeger(compose: str) -> None:
    """Tracing is off by default, so each stack with a Jaeger has to switch it on."""
    infra = Path(__file__).resolve().parents[2] / "infra"
    stack = yaml.safe_load((infra / compose).read_text(encoding="utf-8"))
    assert "jaeger" in stack["services"]
    api = stack["services"]["quietpost-api"]
    assert "QUIETPOST_TELEMETRY_ENABLED=true" in api["environment"]
    assert "QUIETPOST_OTEL_ENDPOINT=http://jaeger:4317" in api["environment"]


def test_settings_load_from_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings load values from quietpost.yaml."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "quietpost.yaml").write_text(
        yaml.dump({"chat_model": "qwen2.5:14b", "api_port": 9000})
    )
    get_settings.cache_clear()
    s = get_settings()
    assert s.chat_model == "qwen2.5:14b"
    assert s.api_port == 9000


def test_env_var_overrides_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Environment variables take precedence over quietpost.yaml values."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "quietpost.yaml").write_text(yaml.dump({"api_port": 9000}))
    monkeypatch.setenv("QUIETPOST_API_PORT", "7777")
    get_settings.cache_clear()
    s = get_settings()
    assert s.api_port == 7777


def test_settings_load_from_parent_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """quietpost.yaml is discovered by walking up from a nested working directory."""
    (tmp_path / "quietpost.yaml").write_text(yaml.dump({"api_port": 9100}))
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)
    get_settings.cache_clear()
    s = get_settings()
    assert s.api_port == 9100


def test_relative_yaml_paths_are_relative_to_the_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Starting Quietpost from a subfolder must not move its memory or workspace."""
    # conftest points these at tmp_path through env vars, which override the file.
    monkeypatch.delenv("QUIETPOST_DB_PATH")
    monkeypatch.delenv("QUIETPOST_CHROMA_PATH")
    (tmp_path / "quietpost.yaml").write_text(
        yaml.dump(
            {
                "db_path": "./.quietpost/quietpost.db",
                "chroma_path": ".quietpost/chroma",
                "allowed_root": "./workspace",
                "plugins_dir": "./plugins",
                "task_db_path": str(tmp_path / "abs" / "tasks.db"),
            }
        )
    )
    nested = tmp_path / "ui"
    nested.mkdir()
    monkeypatch.chdir(nested)
    get_settings.cache_clear()
    s = get_settings()
    assert s.db_path == tmp_path / ".quietpost" / "quietpost.db"
    assert s.chroma_path == tmp_path / ".quietpost" / "chroma"
    assert s.allowed_root == tmp_path / "workspace"
    assert s.plugins_dir == tmp_path / "plugins"
    assert s.task_db_path == tmp_path / "abs" / "tasks.db"  # absolute paths are kept


def test_plugins_dir_is_unset_by_default_and_when_blank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No plugins folder unless one is named: Path("") would load every .py file in
    the current folder."""
    assert Settings().plugins_dir is None
    monkeypatch.setenv("QUIETPOST_PLUGINS_DIR", "")
    assert Settings().plugins_dir is None
    monkeypatch.setenv("QUIETPOST_PLUGINS_DIR", "  ")
    assert Settings().plugins_dir is None
    (tmp_path / "quietpost.yaml").write_text("plugins_dir: ''\n")
    monkeypatch.delenv("QUIETPOST_PLUGINS_DIR")
    assert Settings().plugins_dir is None


def test_yaml_paths_expand_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`~/quietpost-data` means the home folder, not a directory literally named ~."""
    monkeypatch.delenv("QUIETPOST_DB_PATH")
    (tmp_path / "quietpost.yaml").write_text(yaml.dump({"db_path": "~/quietpost-data/quietpost.db"}))
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    assert get_settings().db_path == Path.home() / "quietpost-data" / "quietpost.db"


def test_default_workspace_is_a_dedicated_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without configuration the agent's files live in ./workspace, not the project root."""
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    assert get_settings().allowed_root == Path("workspace")


def test_settings_load_from_quietpost_config_env_var(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QUIETPOST_CONFIG points the loader at an explicit config file anywhere."""
    config_file = tmp_path / "custom-config.yaml"
    config_file.write_text(yaml.dump({"api_port": 9200}))
    work_dir = tmp_path / "elsewhere"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)
    monkeypatch.setenv("QUIETPOST_CONFIG", str(config_file))
    get_settings.cache_clear()
    s = get_settings()
    assert s.api_port == 9200


def test_get_settings_is_singleton() -> None:
    """get_settings() returns the same instance on repeated calls."""
    s1 = get_settings()
    s2 = get_settings()
    assert s1 is s2


def test_invalid_log_level_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An invalid log_level value raises a validation error."""
    from pydantic import ValidationError

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("QUIETPOST_LOG_LEVEL", "VERBOSE")
    get_settings.cache_clear()
    with pytest.raises(ValidationError):
        get_settings()


def test_a_cortex_yaml_from_before_the_rename_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upgrade from 1.x keeps working without renaming cortex.yaml."""
    (tmp_path / "cortex.yaml").write_text(yaml.dump({"api_port": 9300}))
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    assert get_settings().api_port == 9300


def test_quietpost_yaml_wins_over_cortex_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "cortex.yaml").write_text(yaml.dump({"api_port": 9300}))
    (tmp_path / "quietpost.yaml").write_text(yaml.dump({"api_port": 9400}))
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    assert get_settings().api_port == 9400


def test_cortex_env_vars_from_before_the_rename_are_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CORTEX_* still works, below QUIETPOST_*; so does CORTEX_CONFIG."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CORTEX_API_PORT", "7001")
    get_settings.cache_clear()
    assert get_settings().api_port == 7001

    monkeypatch.setenv("QUIETPOST_API_PORT", "7002")
    get_settings.cache_clear()
    assert get_settings().api_port == 7002

    config_file = tmp_path / "old-config.yaml"
    config_file.write_text(yaml.dump({"log_level": "DEBUG"}))
    monkeypatch.setenv("CORTEX_CONFIG", str(config_file))
    get_settings.cache_clear()
    assert get_settings().log_level == "DEBUG"


def test_data_from_before_the_rename_is_used_until_the_new_folder_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is moved on upgrade: memory in .cortex/ keeps working where it is."""
    monkeypatch.delenv("QUIETPOST_CHROMA_PATH")
    monkeypatch.delenv("QUIETPOST_DB_PATH")
    (tmp_path / "quietpost.yaml").write_text(
        yaml.dump({"chroma_path": "./.quietpost/chroma", "db_path": "./.quietpost/quietpost.db"})
    )
    (tmp_path / ".cortex" / "chroma").mkdir(parents=True)
    (tmp_path / ".cortex" / "cortex.db").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.chroma_path == tmp_path / ".cortex" / "chroma"
    assert settings.db_path == tmp_path / ".cortex" / "cortex.db"

    (tmp_path / ".quietpost" / "chroma").mkdir(parents=True)
    (tmp_path / ".quietpost" / "quietpost.db").write_bytes(b"")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.chroma_path == tmp_path / ".quietpost" / "chroma"
    assert settings.db_path == tmp_path / ".quietpost" / "quietpost.db"


def test_model_url_defaults_to_the_usual_address_of_the_chosen_server() -> None:
    assert Settings().model_url == "http://localhost:11434"
    assert Settings(model_server="openai-compatible").model_url == "http://localhost:1234/v1"
    assert (
        Settings(model_server="openai-compatible", model_server_url="http://localhost:8080/v1").model_url
        == "http://localhost:8080/v1"
    )


def test_an_unknown_model_server_is_rejected() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(model_server="openai")  # type: ignore[arg-type]


def test_1x_model_setting_names_are_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 1.x cortex.yaml names the model settings after Ollama; they still apply."""
    (tmp_path / "cortex.yaml").write_text(
        yaml.dump(
            {
                "ollama_base_url": "http://gpu-box:11434",
                "ollama_model": "qwen2.5:14b",
                "ollama_timeout_seconds": 600,
            }
        )
    )
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    s = get_settings()
    assert (s.model_url, s.chat_model, s.model_timeout_seconds) == (
        "http://gpu-box:11434",
        "qwen2.5:14b",
        600,
    )

    monkeypatch.setenv("QUIETPOST_OLLAMA_MODEL", "llama3.1:8b")
    get_settings.cache_clear()
    assert get_settings().chat_model == "llama3.1:8b"


def test_new_model_setting_names_win_over_1x_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "quietpost.yaml").write_text(
        yaml.dump({"ollama_model": "old-m", "chat_model": "new-m"})
    )
    monkeypatch.setenv("CORTEX_OLLAMA_BASE_URL", "http://old:11434")
    monkeypatch.setenv("QUIETPOST_MODEL_SERVER_URL", "http://new:11434")
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    s = get_settings()
    assert (s.chat_model, s.model_url) == ("new-m", "http://new:11434")


def test_a_fresh_install_uses_the_new_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QUIETPOST_CHROMA_PATH")
    monkeypatch.delenv("QUIETPOST_DB_PATH")
    monkeypatch.chdir(tmp_path)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.chroma_path == Path(".quietpost/chroma")
    assert settings.db_path == Path(".quietpost/quietpost.db")


def test_the_user_config_from_quietpost_init_is_used_outside_a_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An installed Quietpost finds its settings from any folder."""
    from quietpost.config import settings as settings_module

    user_file = settings_module.user_config_file()  # conftest points it into tmp_path
    user_file.parent.mkdir(parents=True)
    user_file.write_text(yaml.dump({"api_port": 9500}))
    elsewhere = tmp_path / "somewhere" / "else"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    get_settings.cache_clear()
    assert get_settings().api_port == 9500

    # A project's own quietpost.yaml still wins, and QUIETPOST_CONFIG wins over both.
    (tmp_path / "somewhere" / "quietpost.yaml").write_text(yaml.dump({"api_port": 9600}))
    get_settings.cache_clear()
    assert get_settings().api_port == 9600
    explicit = tmp_path / "explicit.yaml"
    explicit.write_text(yaml.dump({"api_port": 9700}))
    monkeypatch.setenv("QUIETPOST_CONFIG", str(explicit))
    get_settings.cache_clear()
    assert get_settings().api_port == 9700


# --- Folders the config file doesn't name ----------------------------------------

FOLDERS = ("db_path", "chroma_path", "task_db_path", "inbox_file", "allowed_root")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with an empty config file, and no variable that names a folder."""
    monkeypatch.delenv("QUIETPOST_DB_PATH")
    monkeypatch.delenv("QUIETPOST_CHROMA_PATH")
    folder = tmp_path / "project"
    (folder / "ui" / "src").mkdir(parents=True)
    (folder / "quietpost.yaml").write_text("", encoding="utf-8")
    return folder


def started_in(folder: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    monkeypatch.chdir(folder)
    get_settings.cache_clear()
    settings = get_settings()
    return {name: getattr(settings, name) for name in FOLDERS}


def expected(folder: Path, data: str = ".quietpost", db: str = "quietpost.db") -> dict[str, Path]:
    return {
        "db_path": folder / data / db,
        "chroma_path": folder / data / "chroma",
        "task_db_path": folder / data / "tasks.db",
        "inbox_file": folder / data / "inbox.db",
        "allowed_root": folder / "workspace",
    }


@pytest.mark.parametrize("text", ["", "api_port: 9000\n", "db_path:\nallowed_root: ''\nchroma_path: ' '\n"])
def test_folders_the_config_leaves_out_are_next_to_it(
    project: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """One config has one memory and one workspace, wherever Quietpost is started."""
    (project / "quietpost.yaml").write_text(text, encoding="utf-8")
    for start in (project, project / "ui", project / "ui" / "src"):
        assert started_in(start, monkeypatch) == expected(project), start


def test_a_config_named_by_a_variable_keeps_its_folders_too(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QUIETPOST_CONFIG", str(project / "quietpost.yaml"))
    assert started_in(tmp_path, monkeypatch) == expected(project)


def test_a_folder_the_config_names_is_kept(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (project / "quietpost.yaml").write_text("db_path: ./data/q.db\n", encoding="utf-8")
    found = started_in(project / "ui", monkeypatch)
    assert found["db_path"] == project / "data" / "q.db"
    assert found["inbox_file"] == project / "data" / "inbox.db"
    assert found["chroma_path"] == project / ".quietpost" / "chroma"


def test_a_variable_wins_over_the_folder_next_to_the_config(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("QUIETPOST_ALLOWED_ROOT", "CORTEX_TASK_DB_PATH"):
        monkeypatch.setenv(name, str(tmp_path / name))
    found = started_in(project / "ui", monkeypatch)
    assert found["allowed_root"] == tmp_path / "QUIETPOST_ALLOWED_ROOT"
    assert found["task_db_path"] == tmp_path / "CORTEX_TASK_DB_PATH"
    assert found["db_path"] == project / ".quietpost" / "quietpost.db"


@pytest.mark.parametrize(("data", "db"), [(".quietpost", "quietpost.db"), (".cortex", "cortex.db")])
def test_data_in_the_start_folder_is_used_until_the_config_has_its_own(
    project: Path, monkeypatch: pytest.MonkeyPatch, data: str, db: str
) -> None:
    """An earlier version put it there, and an upgrade mustn't seem to lose it."""
    start = project / "ui"
    for name in (db, "chroma/index", "tasks.db"):
        (start / data / name).parent.mkdir(parents=True, exist_ok=True)
        (start / data / name).write_bytes(b"x")
    assert started_in(start, monkeypatch) == expected(start, data, db)
    # Nothing is there for a start in another folder.
    assert started_in(project, monkeypatch) == expected(project)
    # Folders alone, as `quietpost doctor` makes them, aren't data.
    (project / ".quietpost" / "chroma").mkdir(parents=True)
    assert started_in(start, monkeypatch)["db_path"] == start / data / db
    (project / ".quietpost" / "inbox.db").write_bytes(b"x")
    assert started_in(start, monkeypatch) == expected(project)


def test_a_number_for_a_folder_is_an_error(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    (project / "quietpost.yaml").write_text("db_path: 5\n", encoding="utf-8")
    with pytest.raises(ValidationError, match="db_path"):
        started_in(project, monkeypatch)
