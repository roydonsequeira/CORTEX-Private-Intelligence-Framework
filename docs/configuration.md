# Install, commands and settings

## Install

You need Python 3.12, 3.13 or 3.14 and [Ollama](https://ollama.com), or another model server ([Other model servers](#other-model-servers)). The two default models take about 5 GB of disk. A GPU with 6 GB of VRAM is recommended; CPU-only works, slowly.

```bash
pipx install quietpost
quietpost init
quietpost serve
```

Then open http://localhost:8000.

[pipx](https://pipx.pypa.io/stable/installation/) installs Quietpost into an environment of its own. On Ubuntu, install pipx with `sudo apt install pipx` first: the system Python has no `ensurepip`, so it can't create that environment. `pip install quietpost` in a virtual environment of your own works too.

Python 3.15 doesn't work yet. Chroma needs `onnxruntime`, which has no build for it (version 1.32.0, checked on 1 Jan 2027). If your Python is 3.15, install an older one too and name it in pipx's `--python` option.

`quietpost init` checks that the model server answers and suggests a chat model for your GPU. For models Ollama doesn't have yet, it shows their size (4.7 GB for `qwen2.5:7b`, 0.3 GB for `nomic-embed-text`) and downloads them only after you say yes. It writes `quietpost.yaml` to your user config folder, keeps memory in your user data folder and the workspace in a `Quietpost` folder in your home folder, and prints all three paths. Run it before the first `quietpost serve`, which stops when it finds no config. Without a model server it offers to set up the mail audit alone, as `--no-model` does. The workspace is the only folder the agent's tools can read and write, so put the documents you want it to work with there.

## Commands

| Command | What it does |
|---|---|
| `quietpost init` | Sets up the models and writes the config, as above. `--data-dir` and `--workspace` choose other folders, `--yes` accepts every suggestion, `--no-model` skips the model server and `--force` replaces an existing config. |
| `quietpost serve` | Runs the API, and the UI that ships in the package, on port 8000 unless the config or `--port` says otherwise. It uses the uvicorn installed next to Quietpost; starting `uvicorn` directly can pick up another Python's copy and fail with `No module named 'quietpost'`. It refuses a port that's already in use and a model that doesn't run on this computer or your network, warns if you bind beyond loopback without an `api_key`, and loads the chat model in the background. |
| `quietpost sync ADDRESS` | Reads a mailbox from its server. Run again, it reads what is new and takes out what you deleted. `--months` and `--all` choose how far back. Attachments stay on the server. [How it works](design/inbox.md#reading-a-mailbox-from-its-server). |
| `quietpost import FILE` | Reads a Takeout file. A stopped import goes on where it stopped. The store holds one mailbox: `--replace` removes the mail from an earlier one first. |
| `quietpost check-audit FILE` | Measures how often the audit is right on your own mail. It reads the `.mbox` file into a temporary folder, shows you a random sample of the emails in the terminal and asks what each one is. It writes counts to a JSON file, nothing from an email, and deletes the folder. A first round asks about 20 emails of each kind; you can stop at any of them. [How it works](design/audit.md#checking-it-on-your-own-mail). |
| `quietpost delete-mail` | Deletes the mail store with its search index and everything the audit worked out, and the saved password for the mail server. It shows what is there and asks first; `--yes` skips the question. Memory, the record of connections and the `.mbox` file stay. |
| `quietpost doctor` | Checks Python, the config file, the model server, each configured model, the data folders and the API port, and prints a fix for each failure. It also says whether the drive with your data is encrypted, as far as the system tells a normal program. `--online` adds an HTTPS check for `web_fetch`, which connects to example.com. |
| `quietpost reset-memory --yes` | Deletes all stored memory (episodic, semantic and procedural). Stop the server first. |
| `quietpost --version` | Prints the installed version. |

`quietpost demo` needs none of this: it makes up a mailbox, serves its audit and deletes everything when you stop it.

## Run from a clone

For development, or to run the live battery:

```bash
git clone https://github.com/roydonsequeira/CORTEX-Private-Intelligence-Framework.git
cd CORTEX-Private-Intelligence-Framework
ollama pull qwen2.5:7b && ollama pull nomic-embed-text

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

quietpost doctor
quietpost serve                    # API on http://localhost:8000

cd ui && npm install && npm run dev   # UI on http://localhost:3000 (second terminal)
```

Started inside the clone, Quietpost reads the clone's own `quietpost.yaml`, which keeps memory in `.quietpost/` and the workspace in `workspace/`, next to the file. The UI needs Node.js 20.9 or newer. `npm run build:bundle` in `ui/` builds it into the package instead, and `quietpost serve` then serves it on port 8000; run it again after you pull UI changes.

## Docker Compose

This runs from a clone and needs Docker with the NVIDIA Container Toolkit, plus `make`, `bash` and `curl`.

```bash
make up            # API, UI, Ollama and Jaeger
make pull-models   # qwen2.5:7b and nomic-embed-text, into the Ollama container
```

The UI is on http://localhost:3000, the API docs on http://localhost:8000/docs and the Jaeger traces on http://localhost:16686. Every port is published on 127.0.0.1 only.

`make demo` and `make pull-models-demo` start a CPU-only stack that uses `llama3.2:1b` for chat, planning and code. It shows the moving parts (planning, streaming, tool calls, memory, traces) on a machine without a GPU, but a 1B model's answers are much weaker. The first request is slow while the model loads.

## Upgrading from CORTEX 1.x

A 1.x setup keeps working. A `cortex.yaml`, the `CORTEX_*` variables and memory in `.cortex/` are read where they are, and the new names win when both are set; nothing is moved or copied. The command is now `quietpost`. With Docker, the data volume is now `quietpost_data`, and [CHANGELOG.md](../CHANGELOG.md) has the command that copies 1.x memory into it.

## Where settings live

Settings live in `quietpost.yaml` and can be overridden with `QUIETPOST_*` environment variables, for example `QUIETPOST_API_PORT=8001`; lists and nested settings take JSON. Quietpost reads the file `QUIETPOST_CONFIG` names, else the nearest `quietpost.yaml` in the current folder or above it, else the one `quietpost init` wrote in your user config folder: `%LOCALAPPDATA%\quietpost` on Windows, `~/Library/Application Support/quietpost` on macOS and `~/.config/quietpost` on Linux. Relative paths in the file are resolved against the file's own folder, and so are the default folders of the settings it leaves out. The settings you're most likely to change are the model names, `allowed_root`, `code_sandbox`, `api_key` and `telemetry_enabled`.

The 1.x names `ollama_base_url`, `ollama_model` and `ollama_timeout_seconds` are still read. When the new name is also set, the new one wins.

## Other model servers

Ollama is the default. Any server with an OpenAI-compatible API works too, such as LM Studio, llama.cpp's `llama-server` or vLLM:

```yaml
model_server: openai-compatible
model_server_url: http://localhost:1234/v1   # LM Studio. llama-server: :8080/v1, vLLM: :8000/v1
chat_model: qwen2.5-7b-instruct              # the model's name as the server lists it
embed_model: text-embedding-nomic-embed-text-v1.5
```

`quietpost init --model-server openai-compatible` writes these settings for you. The chat model has to support tool calls. Start `llama-server` with `--jinja`, and vLLM with `--enable-auto-tool-choice` and the `--tool-call-parser` for your model (`hermes` for Qwen2.5). For a server started with an API key, set `QUIETPOST_MODEL_SERVER_API_KEY`. `quietpost doctor` checks that every configured model is there and lists the names the server uses.

Give the model a context window of at least 8,192 tokens when you load it: LM Studio's Context Length setting, `llama-server -c 8192`, or vLLM's `--max-model-len 8192`. With Ollama, Quietpost sets this itself (`ollama_num_ctx`). Other servers decide it when they load the model, and a 4,096-token default is close to the size of Quietpost's longer prompts.

To turn off cloud models in Ollama itself as well, set `OLLAMA_NO_CLOUD=1` for Ollama and restart it (Ollama 0.16.2 and later); `quietpost doctor` says whether that switch is off. Through Ollama's OpenAI-compatible API (`model_server: openai-compatible`), Quietpost can check only the model names.

## All settings

| Key | Default | Description |
|---|---|---|
| `model_server` | `ollama` | `ollama`, or `openai-compatible` for LM Studio, llama.cpp's `llama-server`, vLLM and similar servers |
| `model_server_url` | Ollama: `http://localhost:11434`; openai-compatible: `http://localhost:1234/v1` | The model server's address, on this computer or your local network |
| `model_server_api_key` | `null` | Bearer key for a server started with one (vLLM's `--api-key`) |
| `chat_model` | `qwen2.5:7b` | Chat and tool-calling model (FAST capability) |
| `reasoning_model` | `chat_model` | Planner and LATS model (REASONING capability; the UI's Reasoning toggle) |
| `code_model` | `chat_model` | Code model (CODE capability) |
| `extract_model` | `chat_model` | Model for extraction with no tools (EXTRACT capability). Nothing uses it yet |
| `embed_model` | `nomic-embed-text` | Embedding model |
| `model_timeout_seconds` | `300` | Per-request model timeout (covers a cold model load) |
| `ollama_num_ctx` | `8192` | Ollama only: the context window, set on every call |
| `ollama_keep_alive` | `30m` | Ollama only: how long the model stays loaded between requests |
| `ollama_think` | `false` | Ollama only: let a thinking model (qwen3, qwen3.5) reason before it answers. Much slower on a small GPU; a model that can't think rejects `true` |
| `warmup_on_startup` | `true` | Load the chat model in the background at startup, so the first request is fast |
| `max_agent_steps` | `10` | ReAct step budget; at the limit Quietpost writes a best-effort answer |
| `max_run_seconds` | `120` | Time budget per request; past it Quietpost writes a best-effort answer |
| `history_turns` | `6` | Earlier turns of the session replayed into each request |
| `memory_consolidation` | `true` | Extract facts about you into semantic memory after each exchange, in the background |
| `semantic_min_relevance` | `0.0` | Facts below this relevance (1 / (1 + distance)) aren't added to the context |
| `procedural_memory_enabled` | `true` | Learn tool sequences and offer them to the planner |
| `procedural_min_relevance` | `0.6` | Only sequences from near-duplicate past tasks become planner hints |
| `chroma_path` | `./.quietpost/chroma` | ChromaDB folder |
| `db_path` | `./.quietpost/quietpost.db` | SQLite file for episodic memory |
| `inbox_path` | `null` | The mail store that `quietpost import` and `quietpost sync` write; unset, it is `inbox.db` next to `db_path` |
| `task_store` | `memory` | Background task results: `memory` (lost on restart) or `sqlite` (durable) |
| `task_db_path` | `./.quietpost/tasks.db` | SQLite file for the durable task store |
| `allowed_root` | `./workspace` | The only folder the tools can read and write |
| `allowed_write_extensions` | `.txt`, `.md`, `.json`, `.csv`, `.py` | File types the agent may write |
| `plugins_dir` | `null` | A folder of your own tool plugins, loaded at startup after the ones that ship with Quietpost |
| `tool_timeout_seconds` | `30` | Time limit per tool call |
| `code_exec_timeout_seconds` | `10` | Time limit per Python snippet, and never more than the limit per tool call. Raise both to allow more than 30 s. |
| `code_sandbox` | `restricted` | Code execution backend: `restricted` (a Python process of its own) or `container` (Docker) |
| `code_sandbox_image` | `python:3.12-slim` | Image for the `container` backend |
| `code_sandbox_mem_limit` / `code_sandbox_cpus` / `code_sandbox_pids_limit` | `256m` / `0.5` / `128` | Resource limits for the `container` backend |
| `stream_tokens` | `true` | Stream final-answer tokens as the model server generates them |
| `api_host` / `api_port` | `127.0.0.1` / `8000` | Bind address; loopback only by default |
| `api_key` | `null` | When set, require `Authorization: Bearer <key>` on every route except `/health` and the docs |
| `cors_origins` | `["http://localhost:3000", "http://127.0.0.1:3000"]` | Browser origins allowed to call the API (the UI's dev server) |
| `cors_origin_regex` | loopback on any port | Also allows `http://localhost:<port>` and `127.0.0.1:<port>` (the UI moves to `:3001` if `:3000` is busy); `null` uses `cors_origins` only |
| `allowed_hosts` | `["localhost", "127.0.0.1"]` | Accepted `Host` names (blocks DNS rebinding); add your host name to expose the API, or `["*"]` to turn the check off |
| `debug_tool_endpoint` | `false` | Enable `POST /tools/{name}/execute`, which runs a tool directly, bypassing the agent |
| `log_level` | `INFO` | Log level |
| `telemetry_enabled` | `false` | Export OpenTelemetry traces and metrics to `otel_endpoint`; the Docker stacks turn it on |
| `otel_endpoint` | `http://localhost:4317` | OTLP gRPC endpoint |
| `lats.enabled` | `false` | Use LATS for every request, instead of only as a fallback |
| `lats.escalate_on_stall` | `true` | Hand a stalled ReAct run to LATS |
| `lats.escalation_timeout_seconds` | `60` | Time limit for that fallback search |
| `lats.max_depth` | `5` | LATS tree depth |
| `lats.n_branches` | `3` | LATS branching factor |
| `lats.budget` | `10` | LATS simulation budget |
| `lats.evaluator` | `model` | How LATS scores states: `model` (LLM) or `heuristic` (fast, no LLM) |
| `supervisor.max_workers` | `3` | Parallel worker limit for supervisor tasks |
| `rate_limit.enabled` | `true` | API rate limiting |
| `rate_limit.requests_per_minute` | `200` | Default per-IP limit |
| `rate_limit.chat_requests_per_minute` | `60` | Per-IP limit for `/chat` |

## Reaching the API from another computer

The API binds to 127.0.0.1, accepts browser calls only from local origins (CORS), and answers only to local host names, which blocks DNS rebinding from web pages. The Docker stack publishes every port on 127.0.0.1. To expose the API, set `api_key` (for example with `QUIETPOST_API_KEY`) and widen `api_host`, `allowed_hosts` and `cors_origins` deliberately; `quietpost serve` warns if you bind beyond loopback without a key. The key is then required as a bearer token on every route except `/health` and the docs. The UI can't send it, so to use Quietpost remotely, put an authenticating reverse proxy in front of both the API and the UI. Direct tool execution (`POST /tools/{name}/execute`) is off unless `debug_tool_endpoint` is set.

## What connects to what

- The UI talks only to the API. Its Content-Security-Policy allows connections to itself and the API origin, and no remote images.
- The API talks to the model server (`model_server_url`), which must be on this computer or your local network. When `telemetry_enabled` is on, it also sends traces to an OpenTelemetry collector (`otel_endpoint`, localhost by default). Tracing is off by default.
- `web_fetch` is the only tool with network access. The process of the default Python sandbox refuses every socket, and the `container` sandbox runs with networking disabled.
- `quietpost init` asks Ollama to download the models you agreed to, and Ollama fetches them from its own registry. `quietpost doctor --online` connects to example.com; without `--online`, `doctor` connects only to this computer and the model server.
- `quietpost sync` connects to the mail server that you name, or to imap.gmail.com for a Gmail address. The connection has to be encrypted unless the server is on this computer.
- Every connection that Quietpost makes to another computer is recorded before it is made, and the UI's Trust page lists them with the time, the host, the address and the reason, refusals included. The record is `connections.db`, next to `db_path`. Name lookups and what other programs do, Ollama among them, aren't in it. [What it covers](design/inbox.md#the-record-of-connections).
- In a clone, Next.js sends anonymous usage statistics about its build tooling (not your prompts) to Vercel when you run the UI's dev server or a build, unless you run `npx next telemetry disable` once in `ui/`. The UI's Docker image turns it off. The UI inside the Python package is already built, so an installed Quietpost runs no Next.js tooling.

## Logs and traces

Logs are JSON, with a request ID on every line; a well-formed `X-Request-ID` from the client is kept. With `telemetry_enabled`, OpenTelemetry spans cover HTTP requests, the kernel, the planner, executor steps and tool calls, the reflector, model calls, the episodic, semantic and procedural memory, both sandboxes, LATS and the supervisor, plus metrics for model latency and agent steps. Tracing is off by default, since a native setup runs no collector. The Docker stacks turn it on and send the spans to Jaeger.
